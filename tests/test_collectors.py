import json
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import requests

from papertrail.collectors import arxiv, common, semantic_scholar
from papertrail.collectors.openalex import parse_work, rebuild_abstract
from papertrail.collectors.semantic_scholar import parse_item

ARXIV_ENTRY = """
<entry xmlns="http://www.w3.org/2005/Atom">
  <id>http://arxiv.org/abs/2401.00001v1</id>
  <published>2024-01-02T00:00:00Z</published>
  <title>A  Paper
    About RAG</title>
  <summary>  Line one
  line two. </summary>
  <author><name>Ada Lovelace</name></author>
  <author><name>Alan Turing</name></author>
  <link href="http://arxiv.org/abs/2401.00001v1" rel="alternate" type="text/html"/>
  <link title="pdf" href="https://arxiv.org/pdf/2401.00001v1" rel="related" type="application/pdf"/>
</entry>
"""


def test_arxiv_query_includes_every_term_and_categories():
    query = arxiv.build_query(["large language model", "rag"])
    assert 'abs:"large language model" OR abs:"rag"' in query
    assert "cat:cs.CL" in query


def test_arxiv_parse_entry():
    paper = arxiv.parse_entry(ET.fromstring(ARXIV_ENTRY))
    assert paper.title == "A Paper About RAG"
    assert paper.abstract == "Line one line two."
    assert paper.authors == ["Ada Lovelace", "Alan Turing"]
    assert paper.year == 2024
    assert paper.source == "arxiv"
    assert paper.citation_count is None
    assert paper.url == "https://arxiv.org/pdf/2401.00001v1"


def test_openalex_rebuild_abstract_orders_words():
    assert rebuild_abstract({"world": [1], "hello": [0], "again": [3], "hello,": [2]}) == "hello world hello, again"
    assert rebuild_abstract(None) == ""


def test_openalex_parse_work_prefers_doi_link():
    work = {
        "id": "https://openalex.org/W1",
        "title": "Graph RAG",
        "publication_year": 2025,
        "authorships": [{"author": {"display_name": "Grace Hopper"}}, {"author": {}}],
        "cited_by_count": 7,
        "doi": "https://doi.org/10.1/x",
        "abstract_inverted_index": {"Graphs": [0], "help.": [1]},
        "primary_location": {"landing_page_url": "https://example.org/paper"},
    }
    paper = parse_work(work)
    assert paper.abstract == "Graphs help."
    assert paper.authors == ["Grace Hopper"]
    assert paper.citation_count == 7
    assert paper.url == "https://doi.org/10.1/x"

    work["doi"] = None
    assert parse_work(work).url == "https://example.org/paper"


def test_semantic_scholar_parse_item():
    paper = parse_item({
        "paperId": "abc", "title": " RAG  for\nQA ", "abstract": "An abstract.", "year": 2024,
        "authors": [{"name": "A B"}, {"name": None}], "citationCount": 12,
        "url": "https://www.semanticscholar.org/paper/abc",
    })
    assert paper.title == "RAG for QA"
    assert paper.authors == ["A B"]
    assert paper.citation_count == 12
    assert paper.source == "semantic_scholar"


def test_semantic_scholar_saves_usable_results(monkeypatch, tmp_path):
    usable = {
        "paperId": "abc",
        "title": "RAG for QA",
        "abstract": "An abstract.",
        "url": "https://www.semanticscholar.org/paper/abc",
    }

    def respond(url, params, headers):
        assert url == semantic_scholar.API_URL
        assert params["query"] == "RAG"
        assert headers == {"x-api-key": "offline-test-key"}
        return SimpleNamespace(json=lambda: {"data": [usable, usable, {"paperId": "missing"}]})

    monkeypatch.setattr(semantic_scholar, "SEMANTIC_SCHOLAR_API_KEY", "offline-test-key")
    monkeypatch.setattr(semantic_scholar, "get_with_retry", respond)
    monkeypatch.setattr(common, "DATA_DIR", tmp_path)
    papers = semantic_scholar.fetch_papers(3, terms=["RAG"])
    common.save(papers, "semantic_scholar.jsonl")

    records = (tmp_path / "semantic_scholar.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(records) == 1
    record = json.loads(records[0])
    assert record["title"] == usable["title"]
    assert record["abstract"] == usable["abstract"]
    assert record["url"] == usable["url"]
    assert record["source"] == "semantic_scholar"


def test_semantic_scholar_rate_limit_preserves_cached_file(monkeypatch, tmp_path):
    cached = tmp_path / "semantic_scholar.jsonl"
    cached.write_bytes(b'{"title": "Previously collected paper"}\n')
    original = cached.read_bytes()

    def rate_limited(url, params, headers, timeout):
        assert headers is None
        response = requests.Response()
        response.status_code = 429
        return response

    monkeypatch.setattr(semantic_scholar, "SEMANTIC_SCHOLAR_API_KEY", "")
    monkeypatch.setattr(common, "DATA_DIR", tmp_path)
    monkeypatch.setattr(common.requests, "get", rate_limited)
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)

    papers = semantic_scholar.fetch_papers(3, terms=["RAG"])
    common.save(papers, cached.name)

    assert papers == []
    assert cached.read_bytes() == original


class FakeClock:
    """Stands in for the time module: sleeping moves the clock forward, nothing really waits."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert seconds >= 0
        self.now += seconds


def test_semantic_scholar_spaces_every_request_by_at_least_a_second(monkeypatch):
    # The key allows one request a second. Moving to the next term, or a term with no results,
    # used to send the next request at once; every request has to wait its turn.
    clock = FakeClock()
    sent_at = []

    def respond(url, params, headers):
        sent_at.append(clock.now)
        clock.now += 0.05  # the request itself takes a little time
        if params["query"] == "empty":
            return SimpleNamespace(json=lambda: {"data": []})
        if params["offset"] == 0:
            item = {"paperId": params["query"], "title": "T", "abstract": "A.", "url": ""}
            return SimpleNamespace(json=lambda: {"data": [item], "next": 100})
        return SimpleNamespace(json=lambda: {"data": []})

    monkeypatch.setattr(semantic_scholar, "time", clock)
    monkeypatch.setattr(semantic_scholar, "get_with_retry", respond)
    semantic_scholar.fetch_papers(30, terms=["one", "empty", "two", "three"])

    assert len(sent_at) >= 6  # pages within a term, an empty term, and term changes
    gaps = [later - earlier for earlier, later in zip(sent_at, sent_at[1:])]
    assert min(gaps) >= 1.0
    assert semantic_scholar.DELAY_SECONDS >= 1.0


def test_semantic_scholar_first_request_does_not_wait(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(semantic_scholar, "time", clock)
    monkeypatch.setattr(semantic_scholar, "get_with_retry", lambda *a: SimpleNamespace(json=lambda: {"data": []}))
    semantic_scholar.fetch_papers(5, terms=["one"])
    assert clock.now == 1000.0


def test_arxiv_query_drops_quotes_inside_a_term():
    # A quote inside the term would close the phrase early and turn it into a loose keyword match
    query = arxiv.build_query(['retrieval, "dense" passage'])
    assert query.count('"') == 2
    assert 'abs:"retrieval, dense passage"' in query


def test_openalex_filter_drops_quotes_inside_a_term():
    from papertrail.collectors import openalex

    assert openalex.build_filter('retrieval, "dense" passage') == (
        'title_and_abstract.search:"retrieval, dense passage",has_abstract:true'
    )


def refused(status=403):
    """A fake requests.get that answers with an error, keeping the real request URL on the response."""

    def get(url, params=None, headers=None, timeout=None):
        response = requests.Response()
        response.status_code = status
        response.reason = "Forbidden"
        response.url = requests.Request("GET", url, params=params).prepare().url
        return response

    return get


def test_openalex_key_is_not_printed_when_a_request_fails(monkeypatch, capsys):
    """The key is a query parameter, requests puts the URL in its error, and the collector printed it."""
    from papertrail.collectors import openalex

    monkeypatch.setattr(openalex, "OPENALEX_API_KEY", "oa-SECRET/KEY+123")
    monkeypatch.setattr(common.requests, "get", refused())

    assert openalex.fetch_papers(5, terms=["rag"]) == []
    printed = capsys.readouterr().out
    assert "OpenAlex stopped early: 403" in printed and "api.openalex.org" in printed  # still useful
    assert "api_key=***" in printed
    for form in ("oa-SECRET", "KEY+123", "KEY%2B123"):
        assert form not in printed


def test_openalex_key_is_not_printed_when_the_connection_fails(monkeypatch, capsys):
    from papertrail.collectors import openalex

    def unreachable(url, params=None, headers=None, timeout=None):
        full_url = requests.Request("GET", url, params=params).prepare().url
        raise requests.ConnectionError(f"Max retries exceeded with url: {full_url}")

    monkeypatch.setattr(openalex, "OPENALEX_API_KEY", "oa-SECRET-KEY-123")
    monkeypatch.setattr(common.requests, "get", unreachable)
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)

    assert openalex.fetch_papers(5, terms=["rag"]) == []
    assert "oa-SECRET-KEY-123" not in capsys.readouterr().out


def test_configured_keys_are_blanked_wherever_they_appear(monkeypatch):
    monkeypatch.setattr(common.config, "SEMANTIC_SCHOLAR_API_KEY", "s2-key-value")
    monkeypatch.setattr(common.config, "ANTHROPIC_API_KEY", "sk-ant-value")
    message = common.without_secrets("header x-api-key: s2-key-value, body sk-ant-value, url ?page=1&API_KEY=other&q=rag")
    assert message == "header x-api-key: ***, body ***, url ?page=1&API_KEY=***&q=rag"


def test_topic_terms_cannot_carry_query_syntax():
    """Only double quotes were removed, so "|", ":" and parentheses reached the upstream query."""
    from papertrail.collectors import openalex

    assert openalex.build_filter("rag|cats:x") == 'title_and_abstract.search:"rag cats x",has_abstract:true'
    assert openalex.build_filter("a!b<c>d*e\\f") == 'title_and_abstract.search:"a b c d e f",has_abstract:true'

    query = arxiv.build_query(["x) OR all:(secret", "a AND NOT b"])
    assert query == '(abs:"x OR all secret" OR abs:"a AND NOT b") AND (cat:cs.CL OR cat:cs.AI OR cat:cs.LG OR cat:cs.IR)'
    assert query.count("(") == query.count(")") == 2


def test_ordinary_topic_terms_are_unchanged():
    from papertrail.config import TOPICS

    for terms in TOPICS.values():
        for term in terms:
            assert common.phrase(term) == term
    assert common.phrase("sim-to-real  transfer, Bahdanau's attention v2.0") == "sim-to-real transfer, Bahdanau's attention v2.0"
    assert common.phrase("réseaux de neurones") == "réseaux de neurones"
