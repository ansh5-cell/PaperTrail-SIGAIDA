"""The deploy's search must return what the laptop's search returns.

These tests run the real models both ways: sentence-transformers on torch with Chroma (the local
stack), and onnxruntime with the exported index (the serving path). They need things a fresh
clone doesn't have, and are skipped without them:

- the ONNX models:        python -m papertrail.serving.fetch_models
- the torch models:       already in the Hugging Face cache after any local search
- the local Chroma index: data/chroma, for the tests that compare whole searches

Run them before every deploy. A failure here means the deploy would rank papers differently.
They take about a minute; `pytest -m "not parity"` leaves them out.
"""

import json
import os
import subprocess
import sys

import numpy as np
import pytest

from papertrail import config, embeddings, rerank
from papertrail import search as search_module
from papertrail.evaluate import QUESTIONS_FILE, score_question
from papertrail.merge import normalize_title
from papertrail.serving import fetch_models
from papertrail.serving import index as serving_index
from papertrail.serving import models as onnx_models

pytestmark = pytest.mark.parity
QUESTIONS = [item["question"] for item in json.loads(QUESTIONS_FILE.read_text())]
LONG = " ".join(f"Retrieval-augmented generation grounds answer {i} in retrieved passages to reduce hallucination." for i in range(120))
AWKWARD = [
    "rag",
    "",
    "   ",
    "Ünïcödé naïve café — “quotes” and emoji 🚀 in a question?",
    "检索增强生成如何减少幻觉",
    "a" * 3000,
    LONG,  # far past both models' token limits, so truncation has to match too
    "SELECT * FROM papers; <script>alert(1)</script> [3] (ref 3)",
]


def _models_present() -> bool:
    return all(
        (config.SERVING_MODELS_DIR / folder / local).is_file()
        for folder, (_, _, files) in fetch_models.MODELS.items()
        for _, local, _, _ in files
    )


needs_onnx = pytest.mark.skipif(not _models_present(), reason="no ONNX models: run python -m papertrail.serving.fetch_models")


@pytest.fixture(scope="module")
def torch_models():
    """The local stack's two models, from the Hugging Face cache. Skips if they were never downloaded."""
    before = os.environ.get("HF_HUB_OFFLINE")
    os.environ["HF_HUB_OFFLINE"] = "1"  # tests are offline: use the cache or skip, never download
    try:
        embeddings.get_model()
        rerank.get_reranker()
    except Exception as error:  # not cached, or torch isn't installed
        pytest.skip(f"the torch models aren't available offline: {type(error).__name__}")
    finally:
        if before is None:
            os.environ.pop("HF_HUB_OFFLINE", None)
        else:
            os.environ["HF_HUB_OFFLINE"] = before


def on(monkeypatch, backend: str):
    monkeypatch.setattr(config, "SEARCH_BACKEND", backend)
    serving_index.forget()


def exported_abstracts(limit: int = 40) -> list[str]:
    folder = config.SERVING_INDEX_DIR
    data = json.loads((folder / "papers.json").read_text(encoding="utf-8"))
    return [f"{m['title']}. {d}" for m, d in zip(data["metadatas"], data["documents"])][:limit]


@needs_onnx
def test_onnx_embeddings_equal_the_torch_embeddings(monkeypatch, torch_models):
    texts = QUESTIONS + AWKWARD + exported_abstracts()
    on(monkeypatch, "chroma")
    from_torch = np.array(embeddings.embed(texts))
    on(monkeypatch, "onnx")
    from_onnx = np.array(embeddings.embed(texts))

    assert from_onnx.shape == from_torch.shape == (len(texts), 384)
    assert np.abs(from_onnx - from_torch).max() < 1e-5
    assert np.allclose(np.linalg.norm(from_onnx, axis=1), 1.0, atol=1e-5)


@needs_onnx
def test_onnx_rerank_scores_equal_the_torch_scores(monkeypatch, torch_models):
    texts = exported_abstracts() + AWKWARD
    for question in QUESTIONS[:4] + [LONG, "🚀", ""]:
        on(monkeypatch, "chroma")
        from_torch = np.array(rerank.rerank_scores(question, texts))
        on(monkeypatch, "onnx")
        from_onnx = np.array(rerank.rerank_scores(question, texts))
        assert np.abs(from_onnx - from_torch).max() < 1e-3
        assert list(np.argsort(-from_onnx, kind="stable")) == list(np.argsort(-from_torch, kind="stable"))


@needs_onnx
def test_an_exported_vector_is_what_the_onnx_model_would_make_of_that_paper(monkeypatch):
    """The index was embedded by torch on the laptop. Embedding the same text with ONNX must land on the same vector."""
    folder = config.SERVING_INDEX_DIR
    data = json.loads((folder / "papers.json").read_text(encoding="utf-8"))
    stored = np.load(folder / "papers.npy")
    on(monkeypatch, "onnx")
    texts = [f"{m['title']}. {d}" for m, d in zip(data["metadatas"], data["documents"])][:25]
    assert np.abs(np.array(onnx_models.embed(texts)) - stored[:25]).max() < 1e-4


def local_index_matches_export() -> str | None:
    """None if data/chroma holds exactly the abstracts that were exported, otherwise why not."""
    if not config.CHROMA_DIR.is_dir():
        return "no local index (data/chroma)"
    import chromadb

    client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
    serving_index.forget()
    for name, count in serving_index.counts().items():
        try:
            ids = client.get_collection(name).get(where={"section": {"$eq": "abstract"}}, include=[])["ids"]
        except Exception:
            return f"the local index has no collection {name}"
        if sorted(ids) != serving_index.collection(name)._ids:
            return f"serving/index is out of date for {name}: run python -m papertrail.serving.export"
    return None


@pytest.fixture(scope="module")
def same_data(torch_models):
    reason = local_index_matches_export()
    if reason:
        pytest.skip(reason)


class Recording:
    """A collection that remembers the ids its last query returned."""

    def __init__(self, collection):
        self.collection, self.ids = collection, None

    def count(self):
        return self.collection.count()

    def query(self, **kwargs):
        found = self.collection.query(**kwargs)
        self.ids = None if found is None else found.get("ids", [[]])[0]
        return found


def three_ways(monkeypatch, question, k, rerank_results=True, **filters):
    """One search run three ways. Returns (local, exact, served, chroma_was_exact).

    local   torch models, candidates from Chroma: what a laptop returns
    exact   torch models, candidates from the exported index
    served  ONNX models, candidates from the exported index: what the deploy returns

    Chroma finds candidates with an approximate index (HNSW). On this data about one query in
    fifty comes back with a neighbour missing or two near-ties swapped, and which query it is
    can change from run to run. The exported index looks at every vector, so it is exact.
    `chroma_was_exact` says whether Chroma's candidate list was the true one this time.
    """
    name = config.topic_to_collection(filters.get("topic"))
    real_collection = search_module._collection

    on(monkeypatch, "chroma")
    chroma = Recording(real_collection(name)) if real_collection(name) is not None else None
    monkeypatch.setattr(search_module, "_collection", lambda _: chroma)
    local = search_module.search(question, k, rerank=rerank_results, **filters)

    artifact = serving_index.collection(name)
    recorded = Recording(artifact) if artifact is not None else None
    monkeypatch.setattr(search_module, "_collection", lambda _: recorded)
    exact = search_module.search(question, k, rerank=rerank_results, **filters)

    on(monkeypatch, "onnx")
    served = search_module.search(question, k, rerank=rerank_results, **filters)
    monkeypatch.setattr(search_module, "_collection", real_collection)
    chroma_was_exact = (chroma.ids if chroma else None) == (recorded.ids if recorded else None)
    return local, exact, served, chroma_was_exact


def same(left, right) -> bool:
    """The same papers in the same order with the same fields; scores equal to the four decimals shown."""
    if [p["title"] for p in left] != [p["title"] for p in right]:
        return False
    rest = lambda paper: {key: value for key, value in paper.items() if key != "similarity"}  # noqa: E731
    return all(rest(a) == rest(b) and abs(a["similarity"] - b["similarity"]) <= 1.001e-4 for a, b in zip(left, right))


def check(monkeypatch, question, k, rerank_results=True, **filters) -> bool:
    """Assert the deploy's answer is right for this search. Returns whether the laptop's Chroma agreed.

    Always: ONNX models and torch models give the same papers from the same candidates.
    When Chroma's candidate list was the exact one: the whole local stack and the deploy agree.
    When it wasn't, the two may differ, and the deploy's list is the one built from the true
    nearest neighbours.
    """
    local, exact, served, chroma_was_exact = three_ways(monkeypatch, question, k, rerank_results, **filters)
    context = (question, k, rerank_results, filters)
    assert same(exact, served), context
    if chroma_was_exact:
        assert same(local, served), context
    return same(local, served)


@pytest.fixture(scope="module")
def tally():
    """How many whole searches were compared with the laptop's Chroma, and how many differed. Printed with -s."""
    counts = {"searches": 0, "differed": 0}
    yield counts
    print(f"\nparity: {counts['searches']} searches compared with Chroma, {counts['differed']} differed (Chroma's approximate candidates)")
    # Far more than the few percent HNSW explains would mean something else is wrong
    assert counts["differed"] <= max(3, counts["searches"] // 10)


def count(tally, agreed: bool) -> None:
    tally["searches"] += 1
    tally["differed"] += not agreed


@needs_onnx
@pytest.mark.parametrize("rerank_results", [True, False])
def test_every_eval_question_gets_the_same_papers_in_the_same_order(monkeypatch, same_data, tally, rerank_results):
    for number, question in enumerate(QUESTIONS):
        for k in (5, 20) if number % 5 == 0 or not rerank_results else (5,):
            count(tally, check(monkeypatch, question, k, rerank_results))


@needs_onnx
@pytest.mark.parametrize(
    "filters",
    [
        {"min_year": 2024},
        {"max_year": 2022},
        {"min_year": 2021, "max_year": 2023},
        {"min_citations": 0},
        {"min_citations": 50},
        {"source": "arxiv"},
        {"source": "openalex"},
        {"source": "semantic_scholar"},
        {"section": "abstract"},
        {"section": "results"},
        {"source": "openalex", "min_year": 2023, "min_citations": 10},
        {"topic": "Graph Neural Networks"},
        {"topic": "Retrieval Dense Passage", "min_year": 2020},
        {"topic": "Robotics & Embodied AI"},  # a preset with nothing built
        # The laptop's AI Agents index is full text; the deploy has its abstracts. On abstracts they agree.
        {"topic": "AI Agents & Reasoning", "section": "abstract"},
    ],
    ids=lambda f: ",".join(f"{k}={v}" for k, v in f.items()),
)
def test_every_filter_gives_the_same_papers_on_real_data(monkeypatch, same_data, tally, filters):
    for question in (QUESTIONS[0], "graph neural networks for molecules and dense passage retrieval with agents"):
        count(tally, check(monkeypatch, question, 5, **filters))
        count(tally, check(monkeypatch, question, 5, rerank_results=False, **filters))


@needs_onnx
@pytest.mark.parametrize("rerank_results", [True, False])
def test_the_eval_scores_are_the_same_question_by_question(monkeypatch, same_data, rerank_results):
    """The quality gate: rank of the first right paper and Recall@5 per question, deploy against laptop models.

    Compared on the exact candidates, so the result doesn't depend on which neighbour Chroma's
    approximate search happened to miss in this run. `python -m papertrail.evaluate` with and
    without PAPERTRAIL_BACKEND=onnx prints the end-to-end numbers for both stacks.
    """
    available = {normalize_title(m["title"]) for m in serving_index.collection("papers")._metadatas}
    differences, scored = [], 0
    for item in json.loads(QUESTIONS_FILE.read_text()):
        relevant = [t for t in item["relevant"] if normalize_title(t) in available]
        if not relevant:
            continue
        scored += 1
        _, exact, served, _ = three_ways(monkeypatch, item["question"], 5, rerank_results)
        a = score_question([p["title"] for p in exact], relevant, 5)
        b = score_question([p["title"] for p in served], relevant, 5)
        if a != b:
            differences.append((item["question"], a, b))
    assert scored >= 10
    assert differences == []


@needs_onnx
def test_the_serving_path_runs_with_torch_and_chroma_not_installed(tmp_path):
    """What a deploy is: the app and a search, with every heavy package made impossible to import."""
    script = '''
import sys

BLOCKED = ("torch", "sentence_transformers", "transformers", "chromadb", "sklearn", "scipy", "fitz", "pymupdf", "huggingface_hub")


class NotInstalled:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError(f"No module named {name!r} (blocked: a deploy doesn't have it)")


sys.meta_path.insert(0, NotInstalled())

from fastapi.testclient import TestClient

from papertrail import api, config

assert config.SEARCH_BACKEND == "onnx" and config.PRODUCTION
client = TestClient(api.app)
assert client.get("/health").json() == {"status": "ok"}
topics = client.get("/topics").json()["topics"]
assert topics[0]["live"] and sum(topic["count"] for topic in topics[1:]) > 0
# A collection is named: with no topic the search would look papers up live, and this test stays offline
found = client.get("/search", params={"q": "how do you reduce hallucination in RAG?", "k": 5, "min_year": 2020, "topic": "LLMs & RAG"}).json()["papers"]
assert len(found) == 5 and all(paper["title"] and paper["similarity"] for paper in found)
assert client.post("/ask", json={"q": "anything"}).status_code == 401
assert not [name for name in sys.modules if name.split(".")[0] in BLOCKED]
print("ok", len(found))
'''
    env = {k: v for k, v in os.environ.items() if k not in ("PAPERTRAIL_ENV", "OWNER_PASSCODE", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")}
    env.update(VERCEL="1", PAPERTRAIL_ENV="production", OWNER_PASSCODE="", OPENAI_API_KEY="", ANTHROPIC_API_KEY="")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, cwd=config.ROOT, env=env)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip() == "ok 5"
