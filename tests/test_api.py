import json
from pathlib import Path

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from papertrail import api, config
from papertrail import answer as answer_module
from papertrail.answer import AnswerError
from papertrail.providers import anthropic as claude

client = TestClient(api.app)
GOLDEN_CLAUDE_REQUEST = (Path(__file__).parent / "claude_request_golden.json").read_text().rstrip("\n")


def test_search_returns_papers(monkeypatch):
    monkeypatch.setattr(api, "search", lambda q, k: [{"title": f"{q} #{i}"} for i in range(k)])
    response = client.get("/search", params={"q": "rag", "k": 2})
    assert response.status_code == 200
    assert response.json() == {"query": "rag", "papers": [{"title": "rag #0"}, {"title": "rag #1"}]}


def test_search_validates_input():
    assert client.get("/search").status_code == 422
    assert client.get("/search", params={"q": ""}).status_code == 422
    assert client.get("/search", params={"q": "rag", "k": 50}).status_code == 422


def test_ask_returns_answer(monkeypatch, local):
    monkeypatch.setattr(api, "answer", lambda q, k, **how: {"question": q, "answer": "yes [1]", "papers": []})
    response = local.post("/ask", json={"q": "is rag good?"})
    assert response.status_code == 200
    assert response.json()["answer"] == "yes [1]"
    assert response.headers["cache-control"] == "no-store"


def test_ask_is_not_a_get(monkeypatch, local):
    """A GET puts the question in the URL and is fetched by crawlers and link previews."""
    monkeypatch.setattr(api, "answer", never_called)
    assert local.get("/ask", params={"q": "is rag good?"}).status_code == 405


@pytest.mark.parametrize(
    ("question", "reply"),
    [
        ("What did the authors compare?", "They compared retrieval with keyword search [1]."),
        ("What was the sample size?", "The supplied abstract does not report a sample size."),
    ],
)
def test_ask_round_trip_through_claude_sdk(monkeypatch, local, question, reply):
    paper = {
        "title": "Comparing Search Methods",
        "authors": ["Example Author"],
        "year": 2024,
        "abstract": "We compared semantic retrieval with keyword search.",
        "url": "https://example.org/search-methods",
    }

    def respond(request):
        assert request.url.path == "/v1/messages"
        if question == "What did the authors compare?":
            # Byte for byte the request main sent before credentials became per-request
            assert request.content.decode() == GOLDEN_CLAUDE_REQUEST
            assert request.headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
        body = json.loads(request.content)
        prompt = body["messages"][0]["content"]
        assert f"[1] {paper['title']}" in prompt
        assert paper["abstract"] in prompt
        assert prompt.endswith(f"Question: {question}")
        assert "don't contain enough information" in body["system"]
        return httpx2.Response(200, json={
            "id": "msg_demo",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": [{"type": "text", "text": reply}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 80, "output_tokens": 20},
        })

    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "offline-test-key")
    monkeypatch.setattr(answer_module, "search", lambda q, k: [paper])
    with anthropic.Anthropic(
        api_key="offline-test-key",
        base_url="https://api.anthropic.test",
        http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
    ) as sdk:
        monkeypatch.setattr(claude, "_server_client", lambda: sdk)
        response = local.post("/ask", json={"q": question})

    assert response.status_code == 200
    assert response.json() == {
        "question": question,
        "answer": reply,
        "papers": [paper],
        "cited": [1] if "[1]" in reply else [],
        "model": config.CLAUDE_MODEL,
        "provider": "anthropic",
    }


def test_ask_turns_errors_into_502(monkeypatch, local):
    def broken(q, k, **how):
        raise AnswerError("No Claude API key found.")

    monkeypatch.setattr(api, "answer", broken)
    response = local.post("/ask", json={"q": "anything"})
    assert response.status_code == 502
    assert response.json() == {"detail": "No Claude API key found."}


def test_home_serves_web_page():
    response = client.get("/")
    assert response.status_code == 200
    assert "<title>Paper Trail" in response.text


def test_health_reports_the_index_without_touching_models_or_claude(monkeypatch):
    monkeypatch.setattr(api, "index_size", lambda: 190)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "indexed_chunks": 190}


def test_health_fails_when_nothing_is_indexed(monkeypatch):
    monkeypatch.setattr(api, "index_size", lambda: 0)
    response = client.get("/health")
    assert response.status_code == 503
    assert "index is empty" in response.json()["detail"]


def test_health_says_only_ok_in_production(monkeypatch):
    monkeypatch.setattr(config, "PRODUCTION", True)
    monkeypatch.setattr(api, "index_size", lambda: 190)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

    monkeypatch.setattr(api, "index_size", lambda: 0)
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"detail": "Not ready."}


def never_called(*args, **kwargs):
    raise AssertionError("the request should have been rejected before any work was done")


def send(client, path, params):
    """The same question and filters, the way each endpoint takes them."""
    return client.post(path, json=params) if path == "/ask" else client.get(path, params=params)


def refused(response, sent) -> bool:
    """422 for a value that isn't allowed; 413 when /ask was sent more than any question needs."""
    huge = len(str(sent)) > api.MAX_ASK_BODY_BYTES and response.request.method == "POST"
    return response.status_code == (413 if huge else 422)


@pytest.mark.parametrize("path", ["/search", "/ask"])
def test_an_oversized_question_is_rejected_before_any_work(monkeypatch, local, path):
    monkeypatch.setattr(api, "search", never_called)
    monkeypatch.setattr(api, "answer", never_called)
    assert send(local, path, {"q": "x" * 501}).status_code == 422
    assert refused(send(local, path, {"q": "x " * 30_000}), "x " * 30_000)


def test_ask_takes_fewer_papers_than_search(monkeypatch, local):
    monkeypatch.setattr(api, "search", lambda q, k: [])
    monkeypatch.setattr(api, "answer", never_called)
    assert local.get("/search", params={"q": "rag", "k": 20}).status_code == 200
    assert local.post("/ask", json={"q": "rag", "k": 11}).status_code == 422
    assert local.post("/ask", json={"q": "rag", "k": 20}).status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"source": "x" * 50_000},
        {"source": "arxiv,openalex"},
        {"section": "\x00<script>"},
        {"section": "s" * 41},
        {"min_citations": 10**30},
    ],
)
def test_filters_outside_their_known_values_are_rejected(monkeypatch, local, params):
    monkeypatch.setattr(api, "search", never_called)
    monkeypatch.setattr(api, "answer", never_called)
    assert local.get("/search", params={"q": "rag", **params}).status_code == 422
    assert refused(local.post("/ask", json={"q": "rag", **params}), params)


def test_known_filter_values_still_pass(monkeypatch):
    seen = {}
    monkeypatch.setattr(config, "LIVE_SEMANTIC_SCHOLAR", True)
    monkeypatch.setattr(api, "search", lambda q, k, **filters: seen.update(filters) or [])
    params = {"q": "x" * 500, "source": "semantic_scholar", "semantic_scholar": 1, "section": "Related Work", "min_citations": 10_000_000}
    assert client.get("/search", params=params).status_code == 200
    assert seen == {"source": "semantic_scholar", "semantic_scholar": True, "section": "Related Work", "min_citations": 10_000_000}
    assert client.get("/search", params={"q": "rag", "source": "", "section": ""}).status_code == 200


TOPICS = [
    {"topic": "LLMs & RAG", "collection": "papers", "count": 190},
    {"topic": "Robotics & Embodied AI", "collection": "papers_robotics_embodied_ai", "count": 0},
    {"topic": "Graph Neural Networks", "collection": "papers_graph_neural_networks", "count": 59},
]


@pytest.mark.parametrize("topic", ["???", "!!", "never built", "papers_", "x" * 101, "x" * 50_000])
@pytest.mark.parametrize("path", ["/search", "/ask"])
def test_a_topic_that_is_not_listed_is_rejected(monkeypatch, local, path, topic):
    """'???' used to slug to nothing and search the default collection under the wrong name."""
    monkeypatch.setattr(api, "list_topics", lambda: TOPICS)
    monkeypatch.setattr(api, "search", never_called)
    monkeypatch.setattr(api, "answer", never_called)
    assert refused(send(local, path, {"q": "rag", "topic": topic}), topic)


@pytest.mark.parametrize("topic", ["LLMs & RAG", "default", "robotics & embodied ai", "Graph Neural Networks"])
def test_listed_topics_are_accepted(monkeypatch, topic):
    monkeypatch.setattr(api, "list_topics", lambda: TOPICS)
    monkeypatch.setattr(api, "search", lambda q, k, **filters: [])
    assert client.get("/search", params={"q": "rag", "topic": topic}).status_code == 200


@pytest.mark.parametrize("status", [400, 403, 413, 500, 529])
def test_upstream_error_text_stays_in_the_server_log(monkeypatch, caplog, local, status):
    """The 502 used to repeat Anthropic's message, which can describe the owner's account."""
    private = "Your credit balance is too low (organization 1234-abcd, workspace wrkspc_01X)"

    def respond(request):
        return httpx2.Response(status, json={"type": "error", "error": {"type": "api_error", "message": private}})

    monkeypatch.setattr(answer_module, "search", lambda q, k: [{"title": "T", "authors": [], "year": 2024, "abstract": "A."}])
    with anthropic.Anthropic(
        api_key="offline-test-key",
        base_url="https://api.anthropic.test",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
    ) as sdk:
        monkeypatch.setattr(claude, "_server_client", lambda: sdk)
        with caplog.at_level("WARNING", logger="papertrail.providers.anthropic"):
            response = local.post("/ask", json={"q": "anything"})

    assert response.status_code == 502
    for leaked in ("credit", "1234-abcd", "wrkspc_01X", "organization"):
        assert leaked not in response.text
    assert "credit balance is too low" in caplog.text  # still there for the owner to read
    assert "offline-test-key" not in caplog.text


def page_script() -> str:
    return client.get("/").text.split("<script>")[1].split("</script>")[0]


def test_page_only_links_titles_to_web_urls():
    """The page must not put a paper's URL in an href without checking its scheme."""
    script = page_script()
    assert 'href="${escapeHtml(p.url)}"' not in script
    assert "const url = safeUrl(p.url);" in script
    assert "/^https?:\\/\\//i.test(text)" in script


@pytest.mark.parametrize("path", ["/", "/health", "/topics", "/search?q=rag", "/search", "/nope"])
def test_every_response_carries_the_security_headers(monkeypatch, path):
    monkeypatch.setattr(api, "search", lambda q, k: [])
    monkeypatch.setattr(api, "index_size", lambda: 1)
    monkeypatch.setattr(api, "list_topics", lambda: [])
    headers = client.get(path).headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cross-origin-opener-policy"] == "same-origin"
    assert "access-control-allow-origin" not in headers  # other sites must not read responses


def test_page_csp_allows_only_its_own_script():
    import base64
    import hashlib

    response = client.get("/")
    policy = dict(part.strip().split(" ", 1) for part in response.headers["content-security-policy"].split(";"))

    # The hash is of the script the browser will actually receive, so the page keeps working
    digest = base64.b64encode(hashlib.sha256(page_script().encode()).digest()).decode()
    assert policy["script-src"] == f"'sha256-{digest}'"
    # No unsafe-inline for scripts: an injected <script>, an onclick, or a javascript: link is refused
    assert "unsafe" not in policy["script-src"]
    assert policy["default-src"] == "'none'"
    assert policy["connect-src"] == "'self'"
    assert policy["frame-ancestors"] == "'none'"
    assert policy["base-uri"] == "'none'"
    # The page must not rely on anything the policy forbids
    assert response.text.count("<script") == 1
    assert not __import__("re").search(r"\son[a-z]+\s*=\s*[\"']", response.text)
    assert "http://" not in response.text.replace("http://www.w3.org", "") and "https://" not in response.text


def test_the_api_docs_are_off_in_production():
    from fastapi import FastAPI

    public = TestClient(FastAPI(**api.docs_urls(production=True)))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert public.get(path).status_code == 404
    assert TestClient(FastAPI(**api.docs_urls(production=False))).get("/openapi.json").status_code == 200
    # Credentials are read by hand, so the schema never describes them as validated parameters
    schema = api.app.openapi()  # built directly: the route itself is off unless .env says local
    assert "parameters" not in schema["paths"]["/ask"]["post"]


@pytest.mark.parametrize("blank", [" ", "   ", "\t\n", "  "])
def test_a_blank_question_is_not_sent_to_a_model(monkeypatch, local, blank):
    """Whitespace passed the one-character minimum, and /ask paid for an answer to nothing."""
    monkeypatch.setattr(api, "answer", never_called)
    response = local.post("/ask", json={"q": blank})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "q"]


def test_a_422_does_not_repeat_a_field_name_the_caller_made_up(local):
    """An unknown body field is named by the caller, so naming it back repeats their input."""
    response = local.post("/ask", json={"q": "rag", "sk-proj-PASTEDasAfieldNAME0123456789": 1, "another": 2})
    assert response.status_code == 422
    assert "PASTEDasAfieldNAME" not in response.text and "another" not in response.text
    assert response.json() == {"detail": [{"type": "extra_forbidden", "loc": ["body"], "msg": "Unknown field. /ask takes q, k, topic, min_year, max_year, min_citations, source, section, arxiv and semantic_scholar."}]}


@pytest.mark.parametrize("size", [api.MAX_ASK_BODY_BYTES + 1, 3_000_000])
def test_an_oversized_body_is_refused_before_it_is_read(monkeypatch, local, size):
    """A question is at most 500 characters. Megabytes of body were read and parsed before being rejected."""
    monkeypatch.setattr(api, "answer", never_called)
    read = []

    def body():
        read.append(1)
        yield b'{"q": "' + b"x" * size + b'"}'

    response = local.post("/ask", content=body(), headers={"Content-Type": "application/json", "Content-Length": str(size + 9)})
    assert response.status_code == 413
    assert response.json() == {"detail": "The request is too large. A question is at most 500 characters."}
    assert response.headers["x-content-type-options"] == "nosniff"


def test_a_body_with_no_declared_length_is_cut_off_at_the_limit(monkeypatch, local):
    """Chunked uploads carry no Content-Length, so the cap also has to hold while reading."""
    monkeypatch.setattr(api, "answer", never_called)

    def chunks():
        yield b'{"q": "'
        for _ in range(200):
            yield b"x" * 1024

    response = local.post("/ask", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413


def test_a_normal_question_fits_well_inside_the_limit(monkeypatch, local):
    monkeypatch.setattr(api, "answer", lambda q, k, **how: {"question": q, "answer": "ok", "papers": []})
    biggest = {"q": "é" * 500, "k": 10, "topic": "x" * 100, "min_year": 1900, "max_year": 2100, "min_citations": 10_000_000, "source": "semantic_scholar", "section": "s" * 40}
    monkeypatch.setattr(api, "_check_topic", lambda topic: None)
    assert local.post("/ask", json=biggest).status_code == 200
