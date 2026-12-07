import chromadb
import pytest

from papertrail import search as search_module
from papertrail.index import get_collection


class FakeCollection:
    def __init__(self, n):
        self.n = n
        self.asked_for = None

    def query(self, query_embeddings, n_results):
        self.asked_for = n_results
        count = min(n_results, self.n)
        return {
            "metadatas": [[{"title": f"Paper {i}", "authors": "A; B", "source": "arxiv", "url": f"u{i}",
                            "year": 2024} for i in range(count)]],
            "documents": [[f"abstract {i}" for i in range(count)]],
            "distances": [[0.1 * i for i in range(count)]],
        }


def setup(monkeypatch, n=40):
    collection = FakeCollection(n)
    monkeypatch.setattr(search_module, "_collection", lambda name: collection)
    monkeypatch.setattr(search_module, "embed", lambda texts: [[0.0]])
    return collection


def test_rerank_reorders_candidates(monkeypatch):
    collection = setup(monkeypatch)
    # Reranker prefers higher-numbered papers, the opposite of the embedding order
    monkeypatch.setattr(search_module, "rerank_scores", lambda q, texts: [float(i) for i in range(len(texts))])

    results = search_module.search("q", k=3)

    assert collection.asked_for == search_module.RERANK_CANDIDATES
    assert [p["title"] for p in results] == ["Paper 29", "Paper 28", "Paper 27"]
    assert results[0]["authors"] == ["A", "B"]
    assert results[0]["similarity"] == round(1 - 2.9, 4)  # cosine score kept for display


def test_without_rerank_keeps_embedding_order(monkeypatch):
    collection = setup(monkeypatch)
    results = search_module.search("q", k=3, rerank=False)
    assert collection.asked_for == 3
    assert [p["title"] for p in results] == ["Paper 0", "Paper 1", "Paper 2"]


def real_collection(tmp_path, monkeypatch, rows, name="papers"):
    """A real on-disk Chroma collection, so filters run through Chroma instead of a fake."""
    monkeypatch.setattr(search_module, "CHROMA_DIR", tmp_path)
    monkeypatch.setattr(search_module, "embed", lambda texts: [[1.0, 0.0]])
    collection = get_collection(chromadb.PersistentClient(path=str(tmp_path)), name)
    collection.add(
        ids=[row["title"] for row in rows],
        embeddings=[[1.0, 0.1 * i] for i in range(len(rows))],
        documents=[f"abstract of {row['title']}" for row in rows],
        metadatas=[{"authors": "A", "url": "u", "section": "abstract", **row} for row in rows],
    )
    return collection


def test_search_sees_an_index_rebuilt_while_running(tmp_path, monkeypatch):
    real_collection(tmp_path, monkeypatch, [{"title": "Old", "source": "arxiv"}])
    assert [p["title"] for p in search_module.search("q", rerank=False)] == ["Old"]

    # What `python -m papertrail.index` does from another process while the API keeps running
    chromadb.PersistentClient(path=str(tmp_path)).delete_collection("papers")
    real_collection(tmp_path, monkeypatch, [{"title": "New", "source": "arxiv"}])

    assert [p["title"] for p in search_module.search("q", rerank=False)] == ["New"]


def test_unknown_topic_finds_nothing_and_leaves_no_collection_behind(tmp_path, monkeypatch):
    real_collection(tmp_path, monkeypatch, [{"title": "Paper", "source": "arxiv"}])

    assert search_module.search("q", topic="No Such Topic") == []

    collections = [topic["collection"] for topic in search_module.list_topics()]
    assert "papers_no_such_topic" not in collections


def test_source_filter_keeps_papers_merged_from_several_sources(tmp_path, monkeypatch):
    real_collection(tmp_path, monkeypatch, [
        {"title": "Only arXiv", "source": "arxiv"},
        {"title": "Both", "source": "arxiv,openalex"},
        {"title": "Only OpenAlex", "source": "openalex"},
    ])
    found = {p["title"] for p in search_module.search("q", k=5, rerank=False, source="arxiv")}
    assert found == {"Only arXiv", "Both"}
    found = {p["title"] for p in search_module.search("q", k=5, rerank=False, source="OpenAlex")}
    assert found == {"Both", "Only OpenAlex"}


class ChunkedCollection:
    """A full-text index: 10 papers with 20 chunks each, the closest chunks all from the same papers."""

    def count(self):
        return 200

    def query(self, query_embeddings, n_results):
        return {
            "metadatas": [[{"paper_id": f"p{i // 20}", "title": f"Paper {i // 20}", "authors": "A",
                            "source": "arxiv", "url": "u", "section": "results"} for i in range(n_results)]],
            "documents": [[f"chunk {i}" for i in range(n_results)]],
            "distances": [[0.001 * i for i in range(n_results)]],
        }


@pytest.mark.parametrize("rerank", [False, True])
def test_full_text_search_still_returns_k_papers(monkeypatch, rerank):
    monkeypatch.setattr(search_module, "_collection", lambda name: ChunkedCollection())
    monkeypatch.setattr(search_module, "embed", lambda texts: [[0.0]])
    monkeypatch.setattr(search_module, "rerank_scores", lambda q, texts: [-float(i) for i in range(len(texts))])

    results = search_module.search("q", k=5, rerank=rerank)

    assert [p["title"] for p in results] == [f"Paper {i}" for i in range(5)]


def test_min_citations_zero_does_not_hide_papers_without_a_count(tmp_path, monkeypatch):
    real_collection(tmp_path, monkeypatch, [
        {"title": "arXiv only, count unknown", "source": "arxiv"},
        {"title": "Counted", "source": "openalex", "citation_count": 0},
    ])
    assert len(search_module.search("q", rerank=False, min_citations=0)) == 2
    # A real minimum still needs a known count
    assert search_module.search("q", rerank=False, min_citations=1) == []


def test_topics_hide_an_index_that_is_still_being_built(tmp_path, monkeypatch):
    real_collection(tmp_path, monkeypatch, [{"title": "Paper", "source": "arxiv"}], name="papertrail_building")
    assert "papertrail_building" not in [topic["collection"] for topic in search_module.list_topics()]


@pytest.mark.parametrize("topic", ["???", "!!", " _ "])
def test_a_topic_with_no_letters_or_digits_is_not_the_default_collection(tmp_path, monkeypatch, topic):
    from papertrail.config import topic_to_collection

    real_collection(tmp_path, monkeypatch, [{"title": "RAG paper", "source": "arxiv"}])
    assert len(search_module.search("rag", k=1, rerank=False)) == 1  # the default collection has a paper
    assert search_module.search("rag", k=1, rerank=False, topic=topic) == []
    with pytest.raises(ValueError, match="letter or digit"):
        topic_to_collection(topic)


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(document.domain)",
        "JavaScript:alert(1)//https://arxiv.org",
        " \tjava\nscript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "//evil.example/x",
        "https:alert(1)",
        "",
    ],
)
def test_only_web_links_leave_the_search(tmp_path, monkeypatch, url):
    """A javascript: URL in a stored record used to reach the page as a clickable link."""
    real_collection(tmp_path, monkeypatch, [{"title": "Poisoned", "source": "openalex", "url": url}])
    assert search_module.search("anything", k=1, rerank=False)[0]["url"] == ""


@pytest.mark.parametrize("url", ["https://arxiv.org/pdf/2401.00001v1", "http://dx.doi.org/10.1/x", " https://doi.org/10.1/x "])
def test_web_links_are_kept(tmp_path, monkeypatch, url):
    real_collection(tmp_path, monkeypatch, [{"title": "Fine", "source": "openalex", "url": url}])
    assert search_module.search("anything", k=1, rerank=False)[0]["url"] == url.strip()


def test_each_topic_lists_the_sections_its_chunks_come_from(tmp_path, monkeypatch):
    """The page offers only these: filtering a collection of abstracts to "results" found nothing, which read as "no such papers"."""
    real_collection(tmp_path, monkeypatch, [
        {"title": "Read in full", "source": "arxiv", "section": "results"},
        {"title": "Read in full, further on", "source": "arxiv", "section": "method"},
        {"title": "An abstract", "source": "arxiv"},
    ])

    topics = {topic["topic"]: topic for topic in search_module.list_topics()}

    assert topics["LLMs & RAG"]["sections"] == ["abstract", "method", "results"]
    assert topics["Robotics & Embodied AI"]["sections"] == [] and topics["Robotics & Embodied AI"]["count"] == 0


def test_the_sections_are_read_again_only_when_a_collection_changes_size(tmp_path, monkeypatch):
    real_collection(tmp_path, monkeypatch, [{"title": "An abstract", "source": "arxiv"}])
    assert search_module.list_topics()[0]["sections"] == ["abstract"]

    chromadb.PersistentClient(path=str(tmp_path)).delete_collection("papers")
    real_collection(tmp_path, monkeypatch, [{"title": "An abstract", "source": "arxiv"}, {"title": "Read in full", "source": "arxiv", "section": "results"}])

    assert search_module.list_topics()[0]["sections"] == ["abstract", "results"]
