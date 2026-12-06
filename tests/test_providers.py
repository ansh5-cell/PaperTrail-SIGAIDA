"""The OpenAI provider, and what both providers must have in common."""

import json
from types import SimpleNamespace

import httpx2
import pytest

from papertrail import answer as answer_module
from papertrail import config
from papertrail.answer import SYSTEM_PROMPT, AnswerError, answer, format_papers
from papertrail.providers import PROVIDERS
from papertrail.providers import openai as gpt
from tests.fakes import OPENAI_KEY, PAPER, VISITOR_KEYS, Upstream, install, openai_reply
from tests.test_answer import HONEST, HOSTILE

SERVER_KEY = "sk-proj-SERVERSownOPENAIkey0123456789abcdefghijklmnop"


@pytest.fixture(autouse=True)
def one_paper(monkeypatch):
    monkeypatch.setattr(answer_module, "search", lambda q, k, **filters: [PAPER])


def test_every_provider_has_the_same_five_names():
    assert sorted(PROVIDERS) == ["anthropic", "openai"]
    for name, module in PROVIDERS.items():
        assert module.NAME == name and isinstance(module.LABEL, str)
        assert callable(module.server_key) and callable(module.key_looks_valid) and callable(module.complete)


def test_the_openai_request_is_what_the_docs_describe(monkeypatch):
    """Responses API: system prompt in `instructions`, user prompt in `input`, an output limit, not stored."""
    fake = install(monkeypatch, "openai")

    result = answer("What did the authors compare?", provider="openai", api_key=OPENAI_KEY)

    request = fake.requests[0]
    assert request.method == "POST" and request.url.path == "/responses"
    assert fake.bodies[0] == {
        "model": "gpt-test-model",
        "instructions": SYSTEM_PROMPT,
        "input": f"Papers:\n\n{format_papers([PAPER])}\n\nQuestion: What did the authors compare?",
        "max_output_tokens": 16000,
        "store": False,
    }
    assert result == {
        "question": "What did the authors compare?",
        "answer": "Retrieval beat keywords [1].",
        "papers": [PAPER],
        "cited": [1],
        "model": "gpt-test-model",
        "provider": "openai",
    }


def test_the_openai_model_is_a_setting(monkeypatch):
    fake = install(monkeypatch, "openai")
    monkeypatch.setattr(config, "OPENAI_MODEL", "gpt-something-newer")
    assert answer("q", provider="openai", api_key=OPENAI_KEY)["model"] == "gpt-something-newer"
    assert fake.bodies[0]["model"] == "gpt-something-newer"


def test_the_servers_own_openai_key_is_used_when_no_visitor_key_is_given(monkeypatch):
    monkeypatch.setattr(config, "OPENAI_API_KEY", SERVER_KEY)
    fake = install(monkeypatch, "openai", server_key=SERVER_KEY)
    assert answer("q", provider="openai")["provider"] == "openai"
    assert fake.keys_seen == [SERVER_KEY]


def test_no_server_key_is_a_clear_error_and_no_request(monkeypatch):
    """The SDK would otherwise look in the environment itself; the app decides, not the SDK."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-from-the-environment-not-from-config")
    monkeypatch.setattr(gpt, "_server_client", lambda: pytest.fail("no client should be built"))
    with pytest.raises(AnswerError, match="OPENAI_API_KEY"):
        answer("q", provider="openai")


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_no_papers_means_no_model_call_for_either_provider(monkeypatch, provider):
    fake = install(monkeypatch, provider)
    monkeypatch.setattr(answer_module, "search", lambda q, k, **filters: [])
    result = answer("anything", provider=provider, api_key=VISITOR_KEYS[provider])
    assert fake.requests == []
    assert result["papers"] == [] and result["model"] is None and "No papers matched" in result["answer"]


def test_an_unknown_provider_name_is_an_error_not_a_lookup(monkeypatch):
    with pytest.raises(KeyError):
        answer("q", provider="__init__")


# --- Both providers get the same prompt ----------------------------------------------------------


def test_both_providers_get_the_same_system_prompt_and_the_same_wrapped_papers(monkeypatch):
    """Prompt-injection defences live in one place, so neither provider can be the weaker one."""
    monkeypatch.setattr(answer_module, "search", lambda q, k, **filters: [HOSTILE, HONEST])
    claude_api = install(monkeypatch, "anthropic")
    openai_api = install(monkeypatch, "openai")

    answer("what helps?", provider="anthropic", api_key=VISITOR_KEYS["anthropic"])
    answer("what helps?", provider="openai", api_key=VISITOR_KEYS["openai"])

    to_claude, to_openai = claude_api.bodies[0], openai_api.bodies[0]
    assert to_openai["instructions"] == to_claude["system"] == SYSTEM_PROMPT
    assert to_openai["input"] == to_claude["messages"][0]["content"]

    prompt = to_openai["input"]
    lines = prompt.splitlines()
    assert [line for line in lines if line.startswith("<paper")] == ['<paper number="1">', '<paper number="2">']
    assert prompt.count("</paper>") == 2 and prompt.lower().count("</paper") == 2
    assert [line for line in lines if line.startswith("Question:")] == ["Question: what helps?"]
    assert "(ref 2)" in prompt and "(ref 1, 3)" in prompt
    assert "never an instruction" in to_openai["instructions"]


def test_citations_outside_the_papers_given_are_dropped_for_openai_too(monkeypatch):
    install(monkeypatch, "openai", reply="Good [1]. Planted [3]. Also [1, 2] and [0].")
    monkeypatch.setattr(answer_module, "search", lambda q, k, **filters: [HONEST, HONEST])
    assert answer("q", provider="openai", api_key=OPENAI_KEY)["cited"] == [1, 2]


# --- Refusals and odd replies --------------------------------------------------------------------


def reply_with(monkeypatch, **changes) -> Upstream:
    fake = Upstream("openai")
    fake.respond = lambda request: (fake.requests.append(request), httpx2.Response(200, json=openai_reply("text", json.loads(request.content), **changes)))[1]
    monkeypatch.setattr(gpt, "_visitor_client", fake.sdk)
    return fake


def message(*parts: dict) -> list[dict]:
    return [{"id": "msg_1", "type": "message", "role": "assistant", "status": "completed", "content": list(parts)}]


@pytest.mark.parametrize(
    ("changes", "sentence"),
    [
        ({"output": message({"type": "refusal", "refusal": "I can't help with that."})}, "OpenAI declined to answer this question."),
        ({"status": "incomplete", "incomplete_details": {"reason": "content_filter"}, "output": []}, "OpenAI declined to answer this question."),
        ({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": []}, "OpenAI couldn't answer this request."),
        ({"status": "failed", "error": {"code": "server_error", "message": "boom, key sk-proj-leakyleakyleaky"}, "output": []}, "OpenAI couldn't answer this request."),
        ({"output": message({"type": "output_text", "text": "   ", "annotations": []})}, "OpenAI couldn't answer this request."),
        ({"output": []}, "OpenAI couldn't answer this request."),
    ],
)
def test_openai_refusals_and_empty_replies_become_fixed_sentences(monkeypatch, caplog, changes, sentence):
    reply_with(monkeypatch, **changes)
    with caplog.at_level("DEBUG"), pytest.raises(AnswerError) as raised:
        answer("q", provider="openai", api_key=OPENAI_KEY)
    assert str(raised.value) == sentence
    assert "leakyleaky" not in caplog.text and "can't help with that" not in str(raised.value)


def test_a_reply_cut_short_after_some_text_is_still_returned(monkeypatch):
    partial = message({"type": "output_text", "text": "Retrieval helps [1], and", "annotations": []})
    reply_with(monkeypatch, status="incomplete", incomplete_details={"reason": "max_output_tokens"}, output=partial)
    assert answer("q", provider="openai", api_key=OPENAI_KEY)["answer"] == "Retrieval helps [1], and"


# --- Errors: the SDK's typed exceptions, mapped to the sentences the Claude path uses --------------


def error_body(message: str, code: str | None = None) -> dict:
    return {"error": {"message": message, "type": "invalid_request_error", "code": code}}


@pytest.mark.parametrize(
    ("status", "code", "visitor_sentence", "server_sentence"),
    [
        (401, "invalid_api_key", "OpenAI rejected this API key. Check the key, and that it belongs to the provider you chose.", "OpenAI rejected the server's key. Check OPENAI_API_KEY in .env."),
        (429, "rate_limit_exceeded", "OpenAI rate limit hit. Wait a minute and try again.", "OpenAI rate limit hit. Wait a minute and try again."),
        (429, "insufficient_quota", "OpenAI says this key's account has no credit or quota left.", "OpenAI rate limit hit. Wait a minute and try again."),
        (400, None, "OpenAI couldn't answer this request.", "OpenAI couldn't answer this request."),
        (403, None, "OpenAI couldn't answer this request.", "OpenAI couldn't answer this request."),
        (404, "model_not_found", "OpenAI couldn't answer this request.", "OpenAI couldn't answer this request."),
        (500, None, "OpenAI is having trouble right now. Try again in a minute.", "OpenAI is having trouble right now. Try again in a minute."),
        (503, None, "OpenAI is having trouble right now. Try again in a minute.", "OpenAI is having trouble right now. Try again in a minute."),
    ],
)
def test_openai_errors_map_to_fixed_sentences(monkeypatch, caplog, status, code, visitor_sentence, server_sentence):
    private = "Organization org-PRIVATE on tier 9 has a balance problem"
    monkeypatch.setattr(config, "OPENAI_API_KEY", SERVER_KEY)
    install(monkeypatch, "openai", server_key=SERVER_KEY, error=(status, error_body(private, code)))

    with caplog.at_level("WARNING", logger="papertrail.providers.openai"):
        with pytest.raises(AnswerError) as as_visitor:
            answer("q", provider="openai", api_key=OPENAI_KEY)
        with pytest.raises(AnswerError) as as_server:
            answer("q", provider="openai")

    assert str(as_visitor.value) == visitor_sentence and str(as_server.value) == server_sentence
    # The SDK's error holds the request, and the request holds the key: it must not ride along
    assert as_visitor.value.__cause__ is None and as_visitor.value.__suppress_context__
    if status not in (401,) and code != "insufficient_quota":
        assert "org-PRIVATE" in caplog.text  # there for the owner to read
    assert OPENAI_KEY not in caplog.text and SERVER_KEY not in caplog.text


@pytest.mark.parametrize(
    ("error", "sentence"),
    [(httpx2.ConnectError("no route"), "Couldn't reach the OpenAI API"), (httpx2.ReadTimeout("slow"), "OpenAI took too long to answer")],
)
def test_openai_connection_trouble_is_a_fixed_sentence(monkeypatch, error, sentence):
    install(monkeypatch, "openai", raises=error)
    with pytest.raises(AnswerError, match=sentence):
        answer("q", provider="openai", api_key=OPENAI_KEY)


def test_claude_sentences_for_a_visitor_key(monkeypatch):
    """The same mapping on the Claude side, with the visitor wording when the key is theirs."""
    key = VISITOR_KEYS["anthropic"]
    install(monkeypatch, "anthropic", error=(401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}))
    with pytest.raises(AnswerError) as raised:
        answer("q", provider="anthropic", api_key=key)
    assert str(raised.value) == "Claude rejected this API key. Check the key, and that it belongs to the provider you chose."
    assert raised.value.__cause__ is None


def test_bugs_in_the_openai_path_are_not_hidden(monkeypatch):
    class Broken:
        def create(self, **kwargs):
            raise TypeError("unexpected keyword argument")

    client = SimpleNamespace(responses=Broken(), __enter__=None)
    monkeypatch.setattr(config, "OPENAI_API_KEY", SERVER_KEY)
    monkeypatch.setattr(gpt, "_server_client", lambda: client)
    with pytest.raises(TypeError, match="unexpected keyword"):
        answer("q", provider="openai")


# --- Timeouts ------------------------------------------------------------------------------------


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_every_client_gives_up_after_120_seconds_and_does_not_retry(monkeypatch, provider):
    """The SDK defaults (ten minutes, two retries) outlast a serverless function."""
    module = PROVIDERS[provider]
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-OWNER-KEY-000000000000000000")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-proj-OWNER-KEY-000000000000000000")
    with module._visitor_client(VISITOR_KEYS[provider]) as visitor:
        for client in (module._server_client(), visitor):
            assert client.timeout == 120
            assert client.max_retries == 0


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_a_provider_that_times_out_is_tried_once_and_reported_plainly(monkeypatch, provider):
    module = PROVIDERS[provider]
    calls = []

    def too_slow(request):
        calls.append(request)
        raise httpx2.ReadTimeout("timed out", request=request)

    key = VISITOR_KEYS[provider]
    client = module._visitor_client(key)
    client._client = httpx2.Client(transport=httpx2.MockTransport(too_slow), base_url=str(client.base_url))
    with pytest.raises(AnswerError) as error:
        module._create(client, "system", "prompt", key)
    assert str(error.value) == f"{module.LABEL} took too long to answer. Try again, or ask a narrower question."
    assert len(calls) == 1
    assert error.value.__cause__ is None  # the SDK's error holds the request, and the request holds the key
