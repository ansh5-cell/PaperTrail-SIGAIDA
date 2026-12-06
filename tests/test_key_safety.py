"""A visitor's key is someone else's money. It must never be stored, logged or sent back."""

import inspect
import logging

import httpx2
import pytest

from papertrail import access, api, config
from papertrail import answer as answer_module
from papertrail.collectors.common import without_secrets
from papertrail.providers import PROVIDERS
from tests.fakes import CLAUDE_KEY, MODULES, OPENAI_KEY, PAPER, VISITOR_KEYS, claude_reply, install, install_both, openai_reply

ASK = {"q": "What did the authors compare?"}
PROVIDER_NAMES = ["anthropic", "openai"]


@pytest.fixture(autouse=True)
def one_paper(monkeypatch):
    monkeypatch.setattr(answer_module, "search", lambda q, k, **filters: [PAPER])


@pytest.fixture(autouse=True)
def like_production(monkeypatch):
    monkeypatch.setattr(config, "PRODUCTION", True)


@pytest.fixture
def everything_logged(caplog):
    """Capture every logger at DEBUG, the SDKs' and the HTTP library's included."""
    caplog.set_level(logging.DEBUG)
    for name in ("openai", "anthropic", "httpx2", "httpcore2", "httpx", "httpcore", "papertrail"):
        caplog.set_level(logging.DEBUG, logger=name)
    return caplog


def fragments(key: str) -> list[str]:
    """The key and the pieces of it a provider's error message might repeat."""
    return [key, key[:12], key[-4:], key[-8:], key[8:24]]


def masked(key: str) -> str:
    return f"{key[:8]}****{key[-4:]}"


def upstream_errors(key: str) -> list[tuple[int, dict]]:
    """Error replies whose text contains the key: whole, masked the way OpenAI masks it, and as a header."""
    return [
        (401, {"error": {"message": f"Incorrect API key provided: {masked(key)}. You can find your API key at https://platform.openai.com/account/api-keys.", "type": "invalid_request_error", "code": "invalid_api_key"}}),
        (401, {"type": "error", "error": {"type": "authentication_error", "message": f"invalid x-api-key {key}"}}),
        (400, {"error": {"message": f"Bad request made with key {key} (Authorization: Bearer {key})", "type": "invalid_request_error", "code": None}}),
        (403, {"error": {"message": f"Key {masked(key)} may not use this model", "type": "invalid_request_error", "code": "model_not_found"}}),
        (429, {"error": {"message": f"Rate limit reached for {masked(key)} in organization org-abc", "type": "requests", "code": "rate_limit_exceeded"}}),
        (429, {"error": {"message": f"You exceeded your current quota, key {key}", "type": "insufficient_quota", "code": "insufficient_quota"}}),
        (500, {"error": {"message": f"Server error while handling Bearer {key}", "type": "server_error", "code": None}}),
        (529, {"type": "error", "error": {"type": "overloaded_error", "message": f"Overloaded; api_key={key}"}}),
    ]


CASES = [(provider, index) for provider in PROVIDER_NAMES for index in range(len(upstream_errors("x" * 40)))]


@pytest.mark.parametrize(("provider", "case"), CASES)
def test_an_upstream_error_that_repeats_the_key_reaches_neither_the_caller_nor_the_log(monkeypatch, remote, everything_logged, provider, case):
    key = VISITOR_KEYS[provider]
    status, body = upstream_errors(key)[case]
    fake = install(monkeypatch, provider, error=(status, body))

    response = remote.post("/ask", json=ASK, headers={"X-Provider": provider, "X-Api-Key": key})

    assert fake.keys_seen == [key]  # the request really was made, and really failed
    assert response.status_code == 502
    for piece in fragments(key):
        assert piece not in response.text
        assert piece not in everything_logged.text
    # One of the fixed sentences, nothing of the upstream's own wording
    assert response.json()["detail"].startswith(("Claude ", "OpenAI "))
    for upstream_wording in ("Incorrect API key", "organization", "quota,", "Bearer", "x-api-key"):
        assert upstream_wording not in response.text


@pytest.mark.parametrize("provider", PROVIDER_NAMES)
@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ReadTimeout, RuntimeError, ValueError])
def test_an_exception_that_carries_the_key_is_not_passed_on(monkeypatch, remote, everything_logged, provider, error):
    """Connection failures, and errors nobody planned for, whose message holds the key."""
    key = VISITOR_KEYS[provider]
    install(monkeypatch, provider, raises=error(f"could not send header 'Authorization: Bearer {key}'"))

    response = remote.post("/ask", json=ASK, headers={"X-Provider": provider, "X-Api-Key": key})

    assert response.status_code in (500, 502)
    for piece in fragments(key):
        assert piece not in response.text
        assert piece not in everything_logged.text
    if response.status_code == 500:
        # An unplanned error is still logged for the owner, traceback and all, with the key blanked
        assert "Unexpected error in /ask" in everything_logged.text and "Traceback" in everything_logged.text


@pytest.mark.parametrize("provider", PROVIDER_NAMES)
def test_a_successful_answer_leaves_no_trace_of_the_key(monkeypatch, remote, everything_logged, provider):
    key = VISITOR_KEYS[provider]
    install(monkeypatch, provider)
    response = remote.post("/ask", json=ASK, headers={"X-Provider": provider, "X-Api-Key": key})
    assert response.status_code == 200
    for piece in fragments(key):
        assert piece not in response.text
        assert piece not in everything_logged.text
        assert piece not in str(dict(response.headers))


@pytest.mark.parametrize("provider", PROVIDER_NAMES)
@pytest.mark.parametrize(
    "send",
    [
        {"json": {}},  # no question
        {"json": {"q": ""}},
        {"json": {"q": "x" * 501}},
        {"json": {"q": "rag", "k": 99}},
        {"json": {"q": "rag", "section": "<script>"}},
        {"json": {"q": "rag", "api_key": "KEY"}},  # the key put in the body by mistake
        {"json": {"q": "KEY" * 20}},  # ...or pasted into the question box, too long to accept
        {"json": {"q": "rag", "k": "KEY"}},
        {"json": ["KEY"]},
        {"content": "KEY", "headers": {"content-type": "application/json"}},
        {"content": '{"q": "rag", "api_key": "KEY"', "headers": {"content-type": "application/json"}},
        {"content": '{"q": "KEY"}', "headers": {"content-type": "text/plain"}},
        {"data": {"q": "rag", "api_key": "KEY"}},  # a form post
        {"json": {"q": "rag", "x-api-key": "KEY", "X-Owner-Passcode": "KEY"}},
    ],
)
def test_a_422_never_repeats_what_was_sent(monkeypatch, remote, everything_logged, provider, send):
    """FastAPI's own 422 echoes each rejected value. Ours says where the problem is and no more."""
    key = VISITOR_KEYS[provider]
    fakes = install_both(monkeypatch)
    send = eval(repr(send).replace("KEY", key))  # put the real key wherever the case says KEY
    headers = {"X-Provider": provider, "X-Api-Key": key, "X-Owner-Passcode": "the-passcode-guess", **send.pop("headers", {})}

    response = remote.post("/ask", headers=headers, **send)

    assert response.status_code == 422
    for piece in fragments(key) + ["the-passcode-guess"]:
        assert piece not in response.text
        assert piece not in everything_logged.text
    assert all(set(problem) == {"type", "loc", "msg"} for problem in response.json()["detail"])
    assert all(fake.requests == [] for fake in fakes.values())


def test_a_422_on_search_does_not_repeat_the_input_either(remote):
    response = remote.get("/search", params={"q": "rag", "k": "sk-proj-pasted-in-the-wrong-box"})
    assert response.status_code == 422
    assert "pasted-in-the-wrong-box" not in response.text
    assert response.json()["detail"][0]["loc"] == ["query", "k"]


def test_refusals_never_repeat_a_header(monkeypatch, remote, everything_logged):
    monkeypatch.setattr(config, "OWNER_PASSCODE", "the-real-passcode-0123456789")
    install_both(monkeypatch)
    secret_looking = "sk-proj-0123456789SECRETSECRET+not/valid=chars"
    for headers in (
        {"X-Provider": secret_looking, "X-Api-Key": OPENAI_KEY},
        {"X-Provider": "openai", "X-Api-Key": secret_looking},
        {"X-Owner-Passcode": secret_looking},
        {},
    ):
        response = remote.post("/ask", json=ASK, headers=headers)
        assert response.status_code in (400, 401, 403)
        for piece in ("SECRETSECRET", OPENAI_KEY[:12], "the-real-passcode"):
            assert piece not in response.text
            assert piece not in everything_logged.text


# --- No caching of visitor credentials -----------------------------------------------------------


@pytest.mark.parametrize("provider", PROVIDER_NAMES)
def test_each_visitor_request_builds_and_closes_its_own_client(monkeypatch, remote, provider):
    module = MODULES[provider]
    fake = install(monkeypatch, provider)
    built = []

    def building(api_key):
        client = fake.sdk(api_key)
        built.append((api_key, client))
        return client

    monkeypatch.setattr(module, "_visitor_client", building)
    monkeypatch.setattr(module, "_server_client", lambda: pytest.fail("a visitor request used the server's client"))
    first = VISITOR_KEYS[provider]
    second = first[:-6] + "SECOND"

    for key in (first, second, first):
        assert remote.post("/ask", json=ASK, headers={"X-Provider": provider, "X-Api-Key": key}).status_code == 200

    assert [key for key, _ in built] == [first, second, first]
    assert len({id(client) for _, client in built}) == 3  # a new client each time, also for a repeated key
    assert all(client.is_closed() for _, client in built)
    assert fake.keys_seen == [first, second, first]


@pytest.mark.parametrize("provider", PROVIDER_NAMES)
def test_only_the_servers_own_client_is_cached(provider):
    """Nothing in a provider module may be cached by key: no lru_cache with arguments, no dict of clients."""
    module = PROVIDERS[provider]
    assert hasattr(module._server_client, "cache_info")
    assert inspect.signature(module._server_client).parameters == {}  # a cache with no key to index by
    assert not hasattr(module._visitor_client, "cache_info")
    assert not hasattr(module.complete, "cache_info")
    source = inspect.getsource(module)
    assert source.count("lru_cache") == 2  # the import and the one decorator


@pytest.mark.parametrize("provider", PROVIDER_NAMES)
def test_a_visitor_client_carries_nothing_of_the_servers(monkeypatch, provider):
    """With the server's own key and token in the environment, a visitor's client sends only the visitor's key."""
    module = PROVIDERS[provider]
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-OWNER-KEY-000000000000000000")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-proj-OWNER-KEY-000000000000000000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-OWNER-ENV-000000000000000000")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "owner-auth-token")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-OWNER-ENV-000000000000000000")
    seen = []

    def respond(request):
        seen.append(request)
        return httpx2.Response(401, json={"error": {"message": "no", "type": "x"}})

    key = VISITOR_KEYS[provider]
    client = module._visitor_client(key)
    client._client = httpx2.Client(transport=httpx2.MockTransport(respond), base_url=str(client.base_url))
    with pytest.raises(Exception):
        module._create(client.with_options(max_retries=0), "system", "prompt", key)

    sent = str(dict(seen[0].headers))
    assert f"Bearer {key}" in sent
    assert "OWNER" not in sent and "owner-auth-token" not in sent


def test_access_does_not_show_the_key_when_printed():
    allowed = access.Access("openai", OPENAI_KEY)
    assert OPENAI_KEY not in repr(allowed) and OPENAI_KEY not in str(allowed)


# --- Redaction -----------------------------------------------------------------------------------


def test_without_secrets_blanks_keys_in_every_shape(monkeypatch):
    monkeypatch.setattr(config, "OPENAI_API_KEY", "owner-openai-key-with-no-prefix")
    monkeypatch.setattr(config, "OWNER_PASSCODE", "hunter2-passcode")
    text = (
        f"Incorrect API key provided: sk-proj-****WXYZ. Also {CLAUDE_KEY} and {OPENAI_KEY}; "
        "Authorization: Bearer abc.def-ghi; https://x.test/?api_key=oa-123&q=1; "
        "owner-openai-key-with-no-prefix; passcode hunter2-passcode; visitor odd/key+value"
    )
    cleaned = without_secrets(text, "odd/key+value", None)
    for secret in ("WXYZ", CLAUDE_KEY[:12], OPENAI_KEY[-6:], "abc.def", "oa-123", "owner-openai", "hunter2", "odd/key"):
        assert secret not in cleaned
    assert "Incorrect API key provided: sk-***" in cleaned and "q=1" in cleaned
    # Ordinary text that merely contains "sk-" inside a word is left alone
    assert without_secrets("the task-oriented risk-aware desk-top model") == "the task-oriented risk-aware desk-top model"


# --- Concurrency -----------------------------------------------------------------------------------


def test_concurrent_visitors_are_each_answered_with_their_own_key(monkeypatch):
    """Many requests at once, each with a different key, the passcode, or nothing.

    Every fake provider reply is stamped with the key that made it, so an answer made with
    someone else's key would show up as the wrong stamp.
    """
    import hashlib
    import json
    import random
    import time
    from concurrent.futures import ThreadPoolExecutor

    from fastapi.testclient import TestClient

    owner_key = "sk-proj-OWNERSownOPENAIkey0123456789abcdefghijklmnop"
    monkeypatch.setattr(config, "OPENAI_API_KEY", owner_key)
    monkeypatch.setattr(config, "OWNER_PASSCODE", "the-passcode")

    def stamp(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    fakes = {}
    for provider in PROVIDER_NAMES:
        fake = install(monkeypatch, provider, server_key=owner_key)
        make_reply = claude_reply if provider == "anthropic" else openai_reply

        def respond(request, make_reply=make_reply):
            time.sleep(random.uniform(0, 0.02))  # let requests overlap
            key = request.headers["authorization"].removeprefix("Bearer ")
            return httpx2.Response(200, json=make_reply(f"stamp:{stamp(key)} [1]", json.loads(request.content)))

        fake.respond = respond
        fakes[provider] = fake

    def one_request(number: int) -> bool:
        kind = ["anthropic", "openai", "passcode", "nothing"][number % 4]
        client = TestClient(api.app, base_url="https://papertrail.example", client=("203.0.113.9", 40000 + number))
        if kind == "nothing":
            return client.post("/ask", json=ASK).status_code == 401
        if kind == "passcode":
            key, headers, provider = owner_key, {"X-Owner-Passcode": "the-passcode"}, "openai"
        else:
            key = VISITOR_KEYS[kind][:-8] + f"{number:08d}"
            headers, provider = {"X-Provider": kind, "X-Api-Key": key}, kind
        response = client.post("/ask", json=ASK, headers=headers)
        body = response.json()
        return response.status_code == 200 and body["answer"] == f"stamp:{stamp(key)} [1]" and body["provider"] == provider

    with ThreadPoolExecutor(max_workers=24) as pool:
        results = list(pool.map(one_request, range(120)))

    assert all(results), f"{results.count(False)} of {len(results)} requests got the wrong answer"
