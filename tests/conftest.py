import pytest
from fastapi.testclient import TestClient

from papertrail import api, config, live
from papertrail.providers import anthropic as claude
from papertrail.providers import openai as gpt

# The real cached functions, kept here because tests replace the module attributes with fakes
SERVER_CLIENTS = (claude._server_client, gpt._server_client)


def forget_server_clients():
    for cached in SERVER_CLIENTS:
        cached.cache_clear()


@pytest.fixture(autouse=True)
def settings_from_nowhere(monkeypatch):
    """Every test starts with no keys, no passcode and the production switch off.

    The developer's own .env may hold real keys and a passcode. Tests must neither use them nor
    change their outcome because of them, so each test sets what it needs.
    """
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "")
    monkeypatch.setattr(config, "OPENAI_MODEL", "gpt-test-model")
    monkeypatch.setattr(config, "OWNER_PASSCODE", "")
    monkeypatch.setattr(config, "OWNER_PROVIDER", "openai")
    monkeypatch.setattr(config, "PRODUCTION", False)
    for name in ("OPENAI_API_KEY", "OPENAI_ADMIN_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    forget_server_clients()
    yield
    forget_server_clients()


@pytest.fixture(autouse=True)
def no_network_and_no_memory_of_other_tests(monkeypatch):
    """The live search calls OpenAlex and Semantic Scholar. No test may: each one fakes the replies.

    A test that reaches the real `requests.get` fails here, with the address it tried, and the
    live search's cache and pacing start empty so one test's papers can't answer another's question.
    """

    def refuse(url, *args, **kwargs):
        raise AssertionError(f"A test tried to make a real request to {url}")

    monkeypatch.setattr(live.requests, "get", refuse)
    live.forget()
    yield
    live.forget()


@pytest.fixture
def local():
    """A client on this machine talking to a local server: what `uvicorn` on a laptop sees."""
    return TestClient(api.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))


@pytest.fixture
def remote():
    """A client somewhere else on the internet talking to the public address."""
    return TestClient(api.app, base_url="https://papertrail.example", client=("203.0.113.9", 50000))
