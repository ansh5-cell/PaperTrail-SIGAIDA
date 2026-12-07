"""The serving path's index, export and model download, checked offline with no models.

The same synthetic papers are put in a real Chroma database and exported, and every search is
run against both. Whatever Chroma answers, the exported index must answer too: filters, order,
scores, widening over full-text chunks, and the papers that have no year or citation count.
"""

import hashlib
import io
import itertools
import json
import random

import chromadb
import numpy as np
import pytest
from fastapi.testclient import TestClient

from papertrail import api, config
from papertrail import search as search_module
from papertrail.index import get_collection
from papertrail.serving import export as export_module
from papertrail.serving import fetch_models
from papertrail.serving import index as serving_index
from papertrail.serving.index import ArtifactCollection, IndexMismatch, _matches

DIMENSIONS = 8
SOURCES = ["arxiv", "openalex", "semantic_scholar", "arxiv,openalex", "openalex,arxiv", "arxiv,semantic_scholar,openalex"]
SECTIONS = ["abstract", "abstract", "abstract", "introduction", "results"]


def unit(vector) -> list[float]:
    vector = np.asarray(vector, dtype=np.float32)
    return (vector / np.linalg.norm(vector)).tolist()


def synthetic_rows(papers: int = 60) -> list[dict]:
    """Papers with every mix of source, year and citation count, some with full-text chunks."""
    rng = random.Random(7)
    rows = []
    for number in range(papers):
        base = {"paper_id": f"p{number}", "title": f"Paper {number}", "authors": "A. Author; B. Author" if number % 3 else "",
                "source": SOURCES[number % len(SOURCES)], "url": f"https://example.org/{number}", "abstract": f"Abstract of paper {number}."}
        if number % 5:  # every fifth paper has no year
            base["year"] = 2015 + number % 11
        if number % 4:  # every fourth has no citation count (arXiv gives none)
            base["citation_count"] = (number * 37) % 500
        for chunk in range(1 + number % 4):
            section = "abstract" if chunk == 0 else SECTIONS[(number + chunk) % len(SECTIONS)]
            rows.append({
                "id": f"p{number}:{chunk}",
                "vector": unit([rng.gauss(0, 1) for _ in range(DIMENSIONS)]),
                "document": f"Text of chunk {chunk} of paper {number}.",
                "metadata": {**base, "section": section, "chunk_index": chunk},
            })
    return rows


def fill_chroma(path, rows, name="papers"):
    collection = get_collection(chromadb.PersistentClient(path=str(path)), name)
    collection.add(
        ids=[row["id"] for row in rows],
        embeddings=[row["vector"] for row in rows],
        documents=[row["document"] for row in rows],
        metadatas=[row["metadata"] for row in rows],
    )
    return collection


def as_artifact(rows, name="papers") -> ArtifactCollection:
    return ArtifactCollection(
        name,
        np.array([row["vector"] for row in rows], dtype=np.float32),
        [row["id"] for row in rows],
        [row["document"] for row in rows],
        [row["metadata"] for row in rows],
    )


@pytest.fixture(scope="module")
def both(tmp_path_factory):
    """The same rows as a real Chroma collection and as an exported one."""
    rows = synthetic_rows()
    return fill_chroma(tmp_path_factory.mktemp("chroma"), rows), as_artifact(rows)


def close(left: list[dict], right: list[dict]) -> bool:
    """The same papers in the same order, with scores equal to the four decimals the API shows (give or take float32)."""
    if [(p["paper_id"], p["matched_section"], p["matched_chunk"]) for p in left] != [(p["paper_id"], p["matched_section"], p["matched_chunk"]) for p in right]:
        return False
    drop = lambda paper: {key: value for key, value in paper.items() if key != "similarity"}  # noqa: E731
    return all(drop(a) == drop(b) and abs(a["similarity"] - b["similarity"]) <= 1.001e-4 for a, b in zip(left, right))


FILTERS = [
    {},
    {"min_year": 2020},
    {"max_year": 2018},
    {"min_year": 2017, "max_year": 2021},
    {"min_year": 2100},  # nothing matches
    {"min_citations": 0},  # no filter at all: papers with no count stay
    {"min_citations": 1},
    {"min_citations": 250},
    {"source": "arxiv"},
    {"source": "openalex"},
    {"source": "semantic_scholar"},
    {"source": "OpenAlex"},
    {"section": "abstract"},
    {"section": "results"},
    {"section": "Introduction"},
    {"section": "limitations"},  # no such chunks
    {"source": "arxiv", "min_year": 2019},
    {"source": "openalex", "min_citations": 100, "max_year": 2022, "section": "abstract"},
    {"min_year": 2016, "max_year": 2024, "min_citations": 10, "source": "semantic_scholar", "section": "results"},
]


@pytest.mark.parametrize("filters", FILTERS, ids=lambda f: ",".join(f"{k}={v}" for k, v in f.items()) or "none")
@pytest.mark.parametrize("rerank", [False, True])
@pytest.mark.parametrize("k", [1, 5, 20])
def test_the_exported_index_answers_every_search_as_chroma_does(monkeypatch, both, filters, rerank, k):
    chroma, artifact = both
    question = unit([1, -0.5, 0.25, 0, 0.75, -1, 0.5, 0.1])
    monkeypatch.setattr(search_module, "embed", lambda texts: [question])
    # A stand-in reranker that depends only on the text, so both sides get the same scores
    monkeypatch.setattr(search_module, "rerank_scores", lambda q, texts: [int(hashlib.sha1(t.encode()).hexdigest()[:8], 16) for t in texts])

    monkeypatch.setattr(search_module, "_collection", lambda name: chroma)
    from_chroma = search_module.search("q", k, rerank=rerank, **filters)
    monkeypatch.setattr(search_module, "_collection", lambda name: artifact)
    from_artifact = search_module.search("q", k, rerank=rerank, **filters)

    assert close(from_chroma, from_artifact)
    if not filters:
        assert len(from_artifact) == k


@pytest.mark.parametrize("n_results", [1, 7, 30, 500])
def test_raw_queries_match_chroma_including_the_filter_syntax(both, n_results):
    chroma, artifact = both
    question = [unit([0.3, 1, -1, 0.2, 0, 0.5, -0.4, 0.9])]
    wheres = [None] + [search_module.build_where_filter(**filters) for filters in FILTERS if filters and filters != {"min_citations": 0}]
    for where in wheres:
        kwargs = {"query_embeddings": question, "n_results": n_results, **({"where": where} if where else {})}
        expected, got = chroma.query(**kwargs), artifact.query(**kwargs)
        assert got["ids"] == expected["ids"], where
        assert got["documents"] == expected["documents"]
        assert got["metadatas"] == [list(map(dict, expected["metadatas"][0]))]
        assert np.allclose(got["distances"][0], expected["distances"][0], atol=1e-5)


def test_an_unknown_filter_is_an_error_not_an_empty_result():
    for where in ({"year": {"$gt": 2020}}, {"$or": [{"year": {"$gte": 1}}]}, {"year": 2020}, {"year": {"$gte": 1}, "source": {"$eq": "arxiv"}}):
        with pytest.raises(ValueError, match="Unsupported filter"):
            _matches({"year": 2021, "source": "arxiv"}, where)


def test_a_chunk_without_the_field_never_passes_a_filter_on_it():
    assert not _matches({"title": "No year"}, {"year": {"$gte": 1900}})
    assert not _matches({"title": "No year"}, {"year": {"$lte": 2100}})
    assert not _matches({"title": "No count"}, {"citation_count": {"$gte": 1}})


def test_results_are_copies_so_a_caller_cannot_change_the_index(both):
    _, artifact = both
    first = artifact.query([[1.0] + [0.0] * (DIMENSIONS - 1)], 1)
    first["metadatas"][0][0]["title"] = "changed"
    assert artifact.query([[1.0] + [0.0] * (DIMENSIONS - 1)], 1)["metadatas"][0][0]["title"] != "changed"


# --- Export --------------------------------------------------------------------------------------


@pytest.fixture
def exported(tmp_path, monkeypatch):
    """A Chroma database with three collections, exported, with the serving path pointed at the result."""
    rows = synthetic_rows(30)
    chroma_dir, out_dir = tmp_path / "chroma", tmp_path / "index"
    fill_chroma(chroma_dir, rows)
    fill_chroma(chroma_dir, synthetic_rows(4), name="papers_graph_neural_networks")
    get_collection(chromadb.PersistentClient(path=str(chroma_dir)), "papers_nonexistent_thing")  # empty, as on the laptop
    fill_chroma(chroma_dir, synthetic_rows(2), name=config.BUILDING_NAME)
    out_dir.mkdir()
    (out_dir / "papers_gone.npy").write_bytes(b"stale")
    (out_dir / "papers_gone.json").write_text("{}")
    manifest = export_module.export(chroma_dir, out_dir)

    monkeypatch.setattr(config, "SERVING_INDEX_DIR", out_dir)
    monkeypatch.setattr(config, "SEARCH_BACKEND", "onnx")
    monkeypatch.setattr(search_module, "CHROMA_DIR", tmp_path / "must-not-be-created")
    serving_index.forget()
    yield {"rows": rows, "dir": out_dir, "manifest": manifest, "chroma_dir": chroma_dir}
    serving_index.forget()


def test_export_writes_abstracts_only_and_skips_empty_and_half_built_collections(exported):
    abstracts = [row for row in exported["rows"] if row["metadata"]["section"] == "abstract"]
    assert exported["manifest"]["collections"] == {
        "papers": {"chunks": len(abstracts), "dimensions": DIMENSIONS},
        "papers_graph_neural_networks": {"chunks": len([r for r in synthetic_rows(4) if r["metadata"]["section"] == "abstract"]), "dimensions": DIMENSIONS},
    }
    assert exported["manifest"]["embedding_model"] == config.EMBEDDING_MODEL
    assert sorted(path.name for path in exported["dir"].iterdir()) == [
        "manifest.json", "papers.json", "papers.npy", "papers_graph_neural_networks.json", "papers_graph_neural_networks.npy",
    ]  # the stale collection's files are gone
    data = json.loads((exported["dir"] / "papers.json").read_text())
    assert data["ids"] == sorted(row["id"] for row in abstracts)
    assert {metadata["section"] for metadata in data["metadatas"]} == {"abstract"}
    vectors = np.load(exported["dir"] / "papers.npy", allow_pickle=False)
    assert vectors.dtype == np.float32 and vectors.shape == (len(abstracts), DIMENSIONS)
    by_id = {row["id"]: row["vector"] for row in abstracts}
    assert np.allclose(vectors, [by_id[i] for i in data["ids"]], atol=1e-6)


def test_exporting_twice_gives_the_same_files(exported, tmp_path):
    again = tmp_path / "again"
    export_module.export(exported["chroma_dir"], again)
    for name in ("papers.json", "papers.npy", "papers_graph_neural_networks.json"):
        assert (again / name).read_bytes() == (exported["dir"] / name).read_bytes()


def test_the_serving_path_searches_lists_topics_and_reports_health_without_chroma(exported, monkeypatch, tmp_path):
    monkeypatch.setattr(search_module, "embed", lambda texts: [unit([1] * DIMENSIONS)])
    monkeypatch.setattr(chromadb, "PersistentClient", lambda *a, **k: pytest.fail("the serving path opened Chroma"))

    found = search_module.search("q", k=3, rerank=False)
    assert len(found) == 3 and {p["matched_section"] for p in found} == {"abstract"}
    assert search_module.search("q", k=3, rerank=False, topic="Graph Neural Networks")
    assert search_module.search("q", k=3, rerank=False, topic="Robotics & Embodied AI") == []  # a preset that isn't built
    assert search_module.search("q", k=3, rerank=False, topic="Nonexistent Thing") == []  # the empty one wasn't exported

    topics = {topic["collection"]: topic["count"] for topic in search_module.list_topics()}
    assert topics["papers"] == search_module.index_size() == exported["manifest"]["collections"]["papers"]["chunks"]
    assert topics["papers_graph_neural_networks"] > 0 and topics["papers_robotics_embodied_ai"] == 0
    assert "papers_nonexistent_thing" not in topics and config.BUILDING_NAME not in topics
    # The export holds abstracts only, and says so, so the page offers no other section to filter by
    sections = {topic["collection"]: topic["sections"] for topic in search_module.list_topics()}
    assert sections["papers"] == sections["papers_graph_neural_networks"] == ["abstract"] and sections["papers_robotics_embodied_ai"] == []

    client = TestClient(api.app)
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/search", params={"q": "x", "topic": "../../etc/passwd"}).status_code == 422
    assert client.get("/search", params={"q": "x", "topic": "Nonexistent Thing"}).status_code == 422
    assert not (tmp_path / "must-not-be-created").exists()  # a read-only filesystem would have refused


@pytest.mark.parametrize("name", ["../papers", "papers/../../secret", "manifest", "papers.json", "/etc/passwd", ""])
def test_only_collections_in_the_manifest_are_ever_opened(exported, name):
    assert serving_index.collection(name) is None


def test_an_index_from_another_embedding_model_is_refused(exported):
    manifest = json.loads((exported["dir"] / "manifest.json").read_text())
    manifest["embedding_model"] = "some/other-model"
    (exported["dir"] / "manifest.json").write_text(json.dumps(manifest))
    serving_index.forget()
    with pytest.raises(IndexMismatch, match="Rebuild the index"):
        search_module.index_size()


def test_no_exported_index_means_an_empty_one_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SERVING_INDEX_DIR", tmp_path / "nothing-here")
    monkeypatch.setattr(config, "SEARCH_BACKEND", "onnx")
    serving_index.forget()
    try:
        assert search_module.index_size() == 0
        assert search_module.search("q") == []
        assert all(topic["count"] == 0 for topic in search_module.list_topics())
    finally:
        serving_index.forget()


# --- Choosing the backend ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "backend"),
    [
        ({}, "chroma"),
        ({"PAPERTRAIL_BACKEND": ""}, "chroma"),
        ({"VERCEL": "1"}, "onnx"),  # nothing else is installed there
        ({"PAPERTRAIL_BACKEND": " ONNX "}, "onnx"),
        ({"PAPERTRAIL_BACKEND": "chroma", "VERCEL": "1"}, "chroma"),
    ],
)
def test_the_backend_is_chroma_on_a_laptop_and_onnx_on_vercel(env, backend):
    assert config.search_backend(env) == backend


def test_a_misspelt_backend_stops_the_server_at_startup():
    with pytest.raises(ValueError, match="PAPERTRAIL_BACKEND must be one of"):
        config.search_backend({"PAPERTRAIL_BACKEND": "onx"})


# --- Downloading the models ----------------------------------------------------------------------


class FakeHub:
    """Serves bytes for each URL and records what was asked for."""

    def __init__(self, files: dict[str, bytes]):
        self.files, self.asked = files, []

    def __call__(self, request, timeout):
        self.asked.append(request.full_url)
        return io.BytesIO(self.files[request.full_url])


@pytest.fixture
def small_models(monkeypatch):
    """The real table of models, with small stand-in files so nothing is downloaded."""
    files, table = {}, {}
    for folder, (repository, commit, entries) in fetch_models.MODELS.items():
        new_entries = []
        for remote, local, _, _ in entries:
            body = f"{folder}/{local} contents".encode() * 50
            files[f"https://huggingface.co/{repository}/resolve/{commit}/{remote}"] = body
            new_entries.append((remote, local, hashlib.sha256(body).hexdigest(), len(body)))
        table[folder] = (repository, commit, new_entries)
    monkeypatch.setattr(fetch_models, "MODELS", table)
    return files


def test_models_are_fetched_from_a_pinned_commit_and_only_when_missing(tmp_path, small_models):
    hub = FakeHub(small_models)
    fetch_models.fetch(tmp_path, opener=hub)
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()) == [
        "embed/model.onnx", "embed/tokenizer.json", "rerank/model.onnx", "rerank/tokenizer.json",
    ]
    assert len(hub.asked) == 4
    for url in hub.asked:
        assert url.startswith("https://huggingface.co/") and "/resolve/main/" not in url
        assert any(f"/resolve/{commit}/" in url for _, commit, _ in fetch_models.MODELS.values())

    fetch_models.fetch(tmp_path, opener=hub)  # everything is there and matches
    assert len(hub.asked) == 4

    (tmp_path / "embed" / "model.onnx").write_bytes(b"corrupted on disk")
    fetch_models.fetch(tmp_path, opener=hub)
    assert len(hub.asked) == 5


@pytest.mark.parametrize("tamper", [lambda body: body[:-1] + b"X", lambda body: body + b"more", lambda body: body[:10], lambda body: b""])
def test_a_file_that_is_not_the_pinned_one_stops_the_fetch_and_is_not_kept(tmp_path, small_models, tamper):
    url = next(url for url in small_models if "all-MiniLM" in url and url.endswith("model.onnx"))
    small_models[url] = tamper(small_models[url])
    with pytest.raises(ValueError, match="expected"):
        fetch_models.fetch(tmp_path, opener=FakeHub(small_models))
    assert list((tmp_path / "embed").iterdir()) == []  # neither the file nor a partial download


def test_the_pinned_table_names_the_two_models_the_index_was_built_with():
    assert fetch_models.MODELS["embed"][0] == config.EMBEDDING_MODEL
    assert fetch_models.MODELS["rerank"][0] == config.RERANK_MODEL
    for _, commit, entries in fetch_models.MODELS.values():
        assert len(commit) == 40 and int(commit, 16) >= 0  # a full commit id, never a branch name
        assert all(len(sha) == 64 and size > 0 for _, _, sha, size in entries)
