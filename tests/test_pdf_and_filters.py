"""Unit tests for full-text PDF chunking, metadata filtering, deduplication, and multi-topic API."""

from pathlib import Path
from fastapi.testclient import TestClient

from papertrail import api
from papertrail import pdf_parser
from papertrail import search as search_module
from papertrail.schema import Paper

client = TestClient(api.app)


def test_split_text_respects_size_and_overlap():
    sentences = [f"Sentence number {i} discusses retrieval augmented generation." for i in range(25)]
    text = " ".join(sentences)
    chunks = pdf_parser.split_text(text, chunk_size=200, overlap=50)

    assert len(chunks) > 1
    assert all(len(c) <= 200 for c in chunks)
    # Adjacent chunks should share overlapping content
    assert chunks[0][-30:] in chunks[1]


def test_chunk_paper_falls_back_to_abstract_without_pdf(monkeypatch):
    paper = Paper(
        title="OpenAlex Only Paper",
        abstract="This paper has no arXiv PDF link.",
        authors=["Alice"],
        year=2024,
        source="openalex",
        citation_count=12,
        url="https://doi.org/10.1234/example",
    )
    chunks = pdf_parser.chunk_paper(paper, pid="abc123", use_full_text=True)

    assert len(chunks) == 1
    assert chunks[0].chunk_id == "abc123:0"
    assert chunks[0].section == "abstract"
    assert chunks[0].text == paper.abstract
    assert chunks[0].citation_count == 12


def test_chunk_paper_extracts_sections_and_skips_references(monkeypatch, tmp_path):
    fake_pdf = tmp_path / "2401.00001.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 fake")

    monkeypatch.setattr(pdf_parser, "download_pdf", lambda url: fake_pdf)
    monkeypatch.setattr(
        pdf_parser,
        "extract_sections",
        lambda path: [
            ("abstract", "Duplicate abstract text."),
            ("introduction", "Introductory background on LLMs."),
            ("methodology", "We propose a two-stage hybrid retriever."),
            ("results", "Our method improves Hit@5 by 20 points."),
        ],
    )

    paper = Paper(
        title="Full Text RAG",
        abstract="Main abstract.",
        authors=["Bob"],
        year=2025,
        source="arxiv",
        url="https://arxiv.org/abs/2401.00001",
    )
    chunks = pdf_parser.chunk_paper(paper, pid="pid1", use_full_text=True)

    sections = [c.section for c in chunks]
    assert sections == ["abstract", "introduction", "methodology", "results"]
    assert chunks[0].text == "Main abstract."
    assert chunks[2].text == "We propose a two-stage hybrid retriever."


def test_build_where_filter_single_and_combined():
    assert search_module.build_where_filter() is None

    single = search_module.build_where_filter(min_year=2024)
    assert single == {"year": {"$gte": 2024}}

    combined = search_module.build_where_filter(
        min_year=2023,
        max_year=2025,
        min_citations=10,
        source="ArXiv",
        section="Methodology",
    )
    assert combined == {
        "$and": [
            {"year": {"$gte": 2023}},
            {"year": {"$lte": 2025}},
            {"citation_count": {"$gte": 10}},
            {"source": {"$in": search_module.source_values("arxiv")}},
            {"section": {"$eq": "methodology"}},
        ]
    }


def test_search_deduplicates_chunks_by_paper_id(monkeypatch):
    class FakeCollection:
        def __init__(self):
            self.last_kwargs = None

        def query(self, **kwargs):
            self.last_kwargs = kwargs
            return {
                "metadatas": [[
                    {
                        "paper_id": "p1",
                        "section": "methodology",
                        "title": "Paper One",
                        "abstract": "Abstract 1",
                        "authors": "Alice; Bob",
                        "year": 2025,
                        "source": "arxiv",
                        "citation_count": 15,
                        "url": "https://arxiv.org/abs/2501.00001",
                    },
                    {
                        "paper_id": "p1",
                        "section": "results",
                        "title": "Paper One",
                        "abstract": "Abstract 1",
                        "authors": "Alice; Bob",
                        "year": 2025,
                        "source": "arxiv",
                        "citation_count": 15,
                        "url": "https://arxiv.org/abs/2501.00001",
                    },
                    {
                        "paper_id": "p2",
                        "section": "abstract",
                        "title": "Paper Two",
                        "abstract": "Abstract 2",
                        "authors": "Carol",
                        "year": 2024,
                        "source": "openalex",
                        "citation_count": 40,
                        "url": "https://doi.org/10.1000/p2",
                    },
                ]],
                "documents": [[
                    "Methodology chunk from Paper One.",
                    "Results chunk from Paper One.",
                    "Abstract 2",
                ]],
                "distances": [[0.10, 0.15, 0.25]],
            }

    fake_col = FakeCollection()
    monkeypatch.setattr(search_module, "_collection", lambda name: fake_col)
    monkeypatch.setattr(search_module, "embed", lambda texts: [[0.1, 0.2]])

    results = search_module.search("hybrid retrieval", k=2, rerank=False, min_year=2024, source="arxiv")

    assert len(results) == 2
    assert [r["paper_id"] for r in results] == ["p1", "p2"]
    assert results[0]["matched_section"] == "methodology"
    assert results[0]["matched_chunk"] == "Methodology chunk from Paper One."
    assert fake_col.last_kwargs["where"] == {
        "$and": [
            {"year": {"$gte": 2024}},
            {"source": {"$in": search_module.source_values("arxiv")}},
        ]
    }


def test_api_topics_search_and_ask_filters(monkeypatch, local):
    monkeypatch.setattr(
        api,
        "list_topics",
        lambda: [{"topic": "LLMs & RAG", "collection": "papers", "count": 42}],
    )
    topics_resp = client.get("/topics")
    assert topics_resp.status_code == 200
    assert topics_resp.json() == {"topics": [
        {"topic": "All research", "collection": None, "count": None, "live": True, "sources": ["openalex"], "optional_sources": ["arxiv", "semantic_scholar"]},  # looked up live, so nothing to count
        {"topic": "LLMs & RAG", "collection": "papers", "count": 42},
    ]}

    # The topic parameter only accepts topics that /topics lists
    monkeypatch.setattr(
        api,
        "list_topics",
        lambda: [
            {"topic": "LLMs & RAG", "collection": "papers", "count": 42},
            {"topic": "AI Agents & Reasoning", "collection": "papers_ai_agents_reasoning", "count": 7},
        ],
    )

    captured_search = {}

    def fake_search(q, k, **kwargs):
        captured_search.update({"q": q, "k": k, **kwargs})
        return [{"title": "Filtered Paper"}]

    monkeypatch.setattr(api, "search", fake_search)
    search_resp = client.get(
        "/search",
        params={
            "q": "hallucination",
            "k": 3,
            "topic": "AI Agents & Reasoning",
            "min_year": 2024,
            "min_citations": 5,
            "source": "arxiv",
            "section": "results",
        },
    )
    assert search_resp.status_code == 200
    body = search_resp.json()
    assert body["papers"] == [{"title": "Filtered Paper"}]
    assert captured_search == {
        "q": "hallucination",
        "k": 3,
        "topic": "AI Agents & Reasoning",
        "min_year": 2024,
        "min_citations": 5,
        "source": "arxiv",
        "section": "results",
    }

    captured_ask = {}

    def fake_answer(q, k, **kwargs):
        captured_ask.update({"q": q, "k": k, **kwargs})
        return {"question": q, "answer": "Grounded answer [1].", "papers": [], "model": "claude-opus-5-5"}

    monkeypatch.setattr(api, "answer", fake_answer)
    ask_resp = local.post(
        "/ask",
        json={
            "q": "rag grounding",
            "k": 4,
            "topic": "LLMs & RAG",
            "min_year": 2023,
            "source": "openalex",
        },
    )
    assert ask_resp.status_code == 200
    assert ask_resp.json()["answer"] == "Grounded answer [1]."
    assert captured_ask == {
        "q": "rag grounding",
        "k": 4,
        "topic": "LLMs & RAG",
        "min_year": 2023,
        "source": "openalex",
        "provider": "anthropic",
        "api_key": None,
    }

def test_build_index_keeps_the_old_index_when_embedding_fails(tmp_path, monkeypatch):
    import json

    import chromadb
    import pytest

    from papertrail import index as index_module

    papers = tmp_path / "papers.jsonl"
    papers.write_text(json.dumps({"title": "Paper", "abstract": "An abstract.", "source": "arxiv"}) + "\n")
    monkeypatch.setattr(index_module, "CHROMA_DIR", tmp_path / "chroma")
    monkeypatch.setattr(index_module, "embed", lambda texts: [[1.0, 0.0] for _ in texts])
    index_module.build_index(input_path=papers)

    def broken(texts):
        raise RuntimeError("model download failed")

    monkeypatch.setattr(index_module, "embed", broken)
    with pytest.raises(RuntimeError):
        index_module.build_index(input_path=papers)

    client = chromadb.PersistentClient(path=str(tmp_path / "chroma"))
    assert [c.name for c in client.list_collections()] == ["papers"]
    assert client.get_collection("papers").count() == 1

    # A later successful build replaces the old index and leaves no temporary collection behind
    monkeypatch.setattr(index_module, "embed", lambda texts: [[1.0, 0.0] for _ in texts])
    papers.write_text(papers.read_text() + json.dumps({"title": "Second", "abstract": "More.", "source": "arxiv"}) + "\n")
    index_module.build_index(input_path=papers)
    assert [c.name for c in client.list_collections()] == ["papers"]
    assert client.get_collection("papers").count() == 2


def make_pdf(path, pages):
    """Write a real PDF with PyMuPDF, one list of lines per page."""
    import fitz

    with fitz.open() as doc:
        for lines in pages:
            page = doc.new_page()
            for i, line in enumerate(lines):
                page.insert_text((72, 72 + 20 * i), line)
        doc.save(path)


def test_extract_sections_reads_a_real_pdf(tmp_path):
    pdf = tmp_path / "paper.pdf"
    make_pdf(pdf, [
        ["A Paper Title", "Abstract", "We study retrieval.", "1 Introduction", "RAG is popular."],
        ["3 Method", "We rerank candidates.", "4.1 Result", "Hit rate improves.", "6. Conclusions", "It works."],
        ["References", "[1] Someone. A cited paper."],
        ["Appendix text that comes after the references."],
    ])

    sections = pdf_parser.extract_sections(pdf)

    # Names match the options of the web page's section filter, whatever variant the paper used
    assert sections == [
        ("body", "A Paper Title"),
        ("abstract", "We study retrieval."),
        ("introduction", "RAG is popular."),
        ("methodology", "We rerank candidates."),
        ("results", "Hit rate improves."),
        ("conclusion", "It works."),
    ]
    # The page limit is applied: only page 1 is read
    assert [name for name, _ in pdf_parser.extract_sections(pdf, max_pages=1)] == ["body", "abstract", "introduction"]


import pytest


class FakeResponse:
    """Stands in for the HTTP response; read(n) hands the body out in pieces like a socket does."""

    def __init__(self, body: bytes):
        self.body = body
        self.given = 0

    def read(self, amount=-1):
        end = len(self.body) if amount is None or amount < 0 else self.given + amount
        piece = self.body[self.given : end]
        self.given += len(piece)
        return piece

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def record_requests(monkeypatch, body=b"%PDF-1.4 " + b"x" * 2000):
    requested = []

    def fake_open(request, timeout):
        requested.append(request.full_url)
        return FakeResponse(body)

    monkeypatch.setattr(pdf_parser, "open_url", fake_open)
    return requested


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/?x=arxiv.org",
        "http://localhost:8000/arxiv.org/pdf/2401.00001",
        "file:///etc/hosts#arxiv.org",
        "ftp://arxiv.org/pdf/2401.00001",
        "https://evil.example/arxiv.org/2401.00001",
        "https://arxiv.org.evil.example/pdf/2401.00001",
        "https://evil.example/?https://arxiv.org/pdf/2401.00001",
        "https://arxiv.org@evil.example/pdf/2401.00001",
        "https://user@arxiv.org/pdf/2401.00001",
        "https://arxiv.org:8443/pdf/2401.00001",
        "https://arxiv.org/pdf/../../etc/passwd",
        "https://arxiv.org/a/user_1",
        "https://doi.org/10.48550/arXiv.2401.00001",
        "",
    ],
)
def test_only_arxiv_papers_are_ever_requested(monkeypatch, tmp_path, url):
    """Every one of these contains "arxiv.org", which used to be the whole check."""
    requested = record_requests(monkeypatch)
    paper = Paper(title="Poisoned", abstract="An abstract.", url=url)

    assert pdf_parser.arxiv_pdf_url(url) is None
    assert pdf_parser.download_pdf(url, cache_dir=tmp_path) is None
    assert len(pdf_parser.chunk_paper(paper, pid="p", use_full_text=True)) == 1  # the abstract only
    assert requested == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://arxiv.org/pdf/2401.00001v2", "https://arxiv.org/pdf/2401.00001v2.pdf"),
        ("http://arxiv.org/abs/2401.00001", "https://arxiv.org/pdf/2401.00001.pdf"),
        ("https://www.arxiv.org/pdf/2401.00001.pdf?download=1#page=2", "https://arxiv.org/pdf/2401.00001.pdf"),
        ("http://export.arxiv.org/abs/hep-th/9901001v3", "https://arxiv.org/pdf/hep-th/9901001v3.pdf"),
        ("https://arxiv.org/abs/math.GT/0309136", "https://arxiv.org/pdf/math.GT/0309136.pdf"),
    ],
)
def test_arxiv_urls_are_rebuilt_from_the_paper_id(monkeypatch, tmp_path, url, expected):
    requested = record_requests(monkeypatch)
    assert pdf_parser.arxiv_pdf_url(url) == expected
    assert pdf_parser.download_pdf(url, cache_dir=tmp_path) is not None
    assert requested == [expected]


@pytest.mark.parametrize(
    "target",
    ["http://169.254.169.254/latest/meta-data/", "https://evil.example/x.pdf", "file:///etc/passwd", "http://arxiv.org/pdf/1"],
)
def test_a_redirect_away_from_arxiv_is_refused(target):
    from urllib.error import URLError
    from urllib.request import Request

    handler = pdf_parser.ArxivOnlyRedirects()
    with pytest.raises(URLError, match="refused redirect"):
        handler.redirect_request(Request("https://arxiv.org/pdf/2401.00001.pdf"), None, 302, "Found", {}, target)


def test_a_redirect_within_arxiv_is_followed():
    from urllib.request import Request

    handler = pdf_parser.ArxivOnlyRedirects()
    followed = handler.redirect_request(
        Request("https://arxiv.org/pdf/2401.00001.pdf"), None, 301, "Moved", {}, "https://export.arxiv.org/pdf/2401.00001v1"
    )
    assert followed.full_url == "https://export.arxiv.org/pdf/2401.00001v1"


def test_another_url_cannot_plant_a_papers_cached_pdf(monkeypatch, tmp_path):
    """The cache was keyed by the last URL segment, so this URL wrote the file 2401.00001 is read from."""
    requested = record_requests(monkeypatch, body=b"%PDF-1.4 attacker text " + b"x" * 2000)
    assert pdf_parser.download_pdf("https://evil.example/arxiv.org/2401.00001.pdf", cache_dir=tmp_path) is None
    assert list(tmp_path.iterdir()) == []

    requested = record_requests(monkeypatch, body=b"%PDF-1.4 the real paper " + b"x" * 2000)
    real = pdf_parser.download_pdf("https://arxiv.org/pdf/2401.00001", cache_dir=tmp_path)
    assert requested == ["https://arxiv.org/pdf/2401.00001.pdf"]  # fetched, not served from a planted file
    assert real.read_bytes().startswith(b"%PDF-1.4 the real paper")


def test_old_style_ids_from_different_archives_get_their_own_cache_file(monkeypatch, tmp_path):
    record_requests(monkeypatch, body=b"%PDF-1.4 physics " + b"x" * 2000)
    physics = pdf_parser.download_pdf("https://arxiv.org/abs/hep-th/9901001", cache_dir=tmp_path)
    requested = record_requests(monkeypatch, body=b"%PDF-1.4 computing " + b"x" * 2000)
    computing = pdf_parser.download_pdf("https://arxiv.org/abs/cs/9901001", cache_dir=tmp_path)

    assert requested == ["https://arxiv.org/pdf/cs/9901001.pdf"]
    assert physics != computing
    assert physics.parent == computing.parent == tmp_path  # no sub-directories from the "/" in the id
    assert computing.read_bytes().startswith(b"%PDF-1.4 computing")


def test_a_cached_pdf_is_reused_under_the_same_name_as_before(monkeypatch, tmp_path):
    (tmp_path / "2305.12147v2.pdf").write_bytes(b"%PDF-1.4 cached " + b"x" * 2000)
    requested = record_requests(monkeypatch)
    assert pdf_parser.download_pdf("https://arxiv.org/pdf/2305.12147v2", cache_dir=tmp_path) == tmp_path / "2305.12147v2.pdf"
    assert requested == []


def test_an_oversized_download_is_dropped_without_reading_it_all(monkeypatch, tmp_path, capsys):
    """resp.read() used to take whatever the server sent, into memory and then onto disk."""
    monkeypatch.setattr(pdf_parser, "MAX_PDF_BYTES", 10_000)
    response = FakeResponse(b"%PDF-1.4 " + b"x" * 1_000_000)
    monkeypatch.setattr(pdf_parser, "open_url", lambda request, timeout: response)

    assert pdf_parser.download_pdf("https://arxiv.org/pdf/2401.00001", cache_dir=tmp_path) is None
    assert response.given == 10_001  # stopped one byte past the limit
    assert list(tmp_path.iterdir()) == []
    assert "larger than" in capsys.readouterr().out


def test_a_pdf_at_the_size_limit_is_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(pdf_parser, "MAX_PDF_BYTES", 10_000)
    record_requests(monkeypatch, body=b"%PDF" + b"x" * 9_996)
    saved = pdf_parser.download_pdf("https://arxiv.org/pdf/2401.00001", cache_dir=tmp_path)
    assert saved.stat().st_size == 10_000
    assert [path.name for path in tmp_path.iterdir()] == ["2401.00001.pdf"]  # no .part file left


def test_a_failed_download_says_why(monkeypatch, tmp_path, capsys):
    """Every exception was swallowed, so a build that lost all its full text printed nothing."""
    from urllib.error import URLError

    def refuse(request, timeout):
        raise URLError("certificate verify failed")

    monkeypatch.setattr(pdf_parser, "open_url", refuse)
    assert pdf_parser.download_pdf("https://arxiv.org/pdf/2401.00001", cache_dir=tmp_path) is None
    assert "certificate verify failed" in capsys.readouterr().out

    record_requests(monkeypatch, body=b"<html>rate limited</html>")
    assert pdf_parser.download_pdf("https://arxiv.org/pdf/2401.00001", cache_dir=tmp_path) is None
    assert "not a PDF" in capsys.readouterr().out


def test_a_bug_in_the_downloader_is_not_hidden(monkeypatch, tmp_path):
    def broken(request, timeout):
        raise TypeError("a programming error")

    monkeypatch.setattr(pdf_parser, "open_url", broken)
    with pytest.raises(TypeError):
        pdf_parser.download_pdf("https://arxiv.org/pdf/2401.00001", cache_dir=tmp_path)


def test_a_malformed_pdf_costs_one_paper_its_full_text_not_the_whole_build(monkeypatch, tmp_path, capsys):
    """fitz.open raised on this file and nothing caught it, so one bad PDF stopped the index build."""
    bad = tmp_path / "2401.00001.pdf"
    bad.write_bytes(b"%PDF-1.4\n" + b"\xff" * 4000)

    assert pdf_parser.extract_sections(bad) == []
    assert "could not read 2401.00001.pdf" in capsys.readouterr().out

    monkeypatch.setattr(pdf_parser, "download_pdf", lambda url: bad)
    paper = Paper(title="Paper", abstract="Its abstract.", url="https://arxiv.org/abs/2401.00001")
    chunks = pdf_parser.chunk_paper(paper, pid="p", use_full_text=True)
    assert [chunk.section for chunk in chunks] == ["abstract"]


def test_extracted_text_is_capped(tmp_path, monkeypatch):
    pdf = tmp_path / "long.pdf"
    make_pdf(pdf, [["Introduction", "word " * 40], ["Method", "more " * 40], ["Results", "last " * 40]])
    everything = sum(len(text) for _, text in pdf_parser.extract_sections(pdf))

    monkeypatch.setattr(pdf_parser, "MAX_PDF_TEXT_CHARS", 150)
    capped = sum(len(text) for _, text in pdf_parser.extract_sections(pdf))
    assert everything > 300 and capped <= 150
