"""Who may use /ask and with whose key: visitor keys, the owner passcode, and local development."""

import hmac

import pytest

from papertrail import access, api, config
from papertrail import answer as answer_module
from tests.fakes import CLAUDE_KEY, OPENAI_KEY, PAPER, VISITOR_KEYS, install, install_both

OWNER_CLAUDE_KEY = "sk-ant-api03-OWNERSownCLAUDEkey0123456789abcdefghijklmnopqrstuvwxyz"
OWNER_OPENAI_KEY = "sk-proj-OWNERSownOPENAIkey0123456789abcdefghijklmnopqrstuvwxyz"
PASSCODE = "correct horse battery staple 42"
ASK = {"q": "What did the authors compare?"}


@pytest.fixture(autouse=True)
def one_paper(monkeypatch):
    monkeypatch.setattr(answer_module, "search", lambda q, k, **filters: [PAPER])


@pytest.fixture
def production(monkeypatch):
    """A public deploy: the production switch on, both server keys and a passcode set."""
    monkeypatch.setattr(config, "PRODUCTION", True)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", OWNER_CLAUDE_KEY)
    monkeypatch.setattr(config, "OPENAI_API_KEY", OWNER_OPENAI_KEY)
    monkeypatch.setattr(config, "OWNER_PASSCODE", PASSCODE)


def no_model_was_called(fakes) -> bool:
    return all(fake.requests == [] for fake in fakes.values())


# --- A visitor's own key -----------------------------------------------------------------------


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_a_visitor_key_answers_with_that_key_and_that_provider(monkeypatch, production, remote, provider):
    fakes = install_both(monkeypatch)
    key = VISITOR_KEYS[provider]

    response = remote.post("/ask", json=ASK, headers={"X-Provider": provider, "X-Api-Key": key})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Retrieval beat keywords [1]." and body["cited"] == [1]
    assert body["provider"] == provider and body["papers"] == [PAPER]
    assert set(body) == {"question", "answer", "papers", "cited", "model", "provider"}
    # The visitor's key went to the provider they chose, once, and nothing went to the other one
    other = "openai" if provider == "anthropic" else "anthropic"
    assert fakes[provider].keys_seen == [key] and fakes[other].requests == []
    assert key not in response.text


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_header_names_and_provider_names_are_not_case_sensitive(monkeypatch, production, remote, provider):
    fakes = install_both(monkeypatch)
    headers = {"x-PROVIDER": f" {provider.upper()} ", "X-API-KEY": f"  {VISITOR_KEYS[provider]}  "}
    assert remote.post("/ask", json=ASK, headers=headers).status_code == 200
    assert fakes[provider].keys_seen == [VISITOR_KEYS[provider]]


def test_a_key_and_a_passcode_together_use_the_key(monkeypatch, production, remote):
    """Sending your own key must never spend the owner's, even with the right passcode beside it."""
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    headers = {"X-Provider": "anthropic", "X-Api-Key": CLAUDE_KEY, "X-Owner-Passcode": PASSCODE}
    response = remote.post("/ask", json=ASK, headers=headers)
    assert response.status_code == 200 and response.json()["provider"] == "anthropic"
    assert fakes["anthropic"].keys_seen == [CLAUDE_KEY] and fakes["openai"].requests == []


@pytest.mark.parametrize(
    ("provider", "key"),
    [
        ("openai", CLAUDE_KEY),  # a Claude key under OpenAI: must not be forwarded to OpenAI
        ("anthropic", OPENAI_KEY),  # and the other way round
        ("openai", "not-a-key-at-all-but-long-enough-to-pass"),
        ("openai", "sk-short"),
        ("anthropic", "sk-ant-" + "a" * 400),
        ("openai", "sk-" + "a" * 100_000),
        ("openai", "sk-proj-has spaces in the middle of it 0123456789"),
        ("openai", "sk-proj-0123456789abcdefghij\tTAB0123456789"),
        ("openai", "sk-proj-0123456789abcdefghij<script>alert(1)</script>"),
        ("anthropic", "Bearer " + CLAUDE_KEY),
    ],
)
def test_a_malformed_or_wrong_provider_key_is_refused_locally(monkeypatch, production, remote, provider, key):
    fakes = install_both(monkeypatch)
    response = remote.post("/ask", json=ASK, headers={"X-Provider": provider, "X-Api-Key": key})
    assert response.status_code == 400
    assert response.json() == {"detail": access.MALFORMED_KEY}
    assert no_model_was_called(fakes)
    # Not even a fragment of what was sent comes back
    assert key[:12] not in response.text and key[-8:] not in response.text


@pytest.mark.parametrize("provider", ["", "gemini", "anthropic,openai", "../openai", "__class__", "x" * 5000])
def test_an_unknown_or_missing_provider_is_refused(monkeypatch, production, remote, provider):
    fakes = install_both(monkeypatch)
    response = remote.post("/ask", json=ASK, headers={"X-Provider": provider, "X-Api-Key": OPENAI_KEY})
    assert response.status_code == 400
    assert response.json() == {"detail": access.UNKNOWN_PROVIDER}
    assert no_model_was_called(fakes)


@pytest.mark.parametrize("header", ["X-Api-Key", "X-Provider", "X-Owner-Passcode"])
def test_a_repeated_credential_header_is_refused(monkeypatch, production, remote, header):
    """Two values for one header could be read one way by a proxy and another way here."""
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    values = {"X-Api-Key": OPENAI_KEY, "X-Provider": "openai", "X-Owner-Passcode": PASSCODE}
    headers = [(name.encode(), value.encode()) for name, value in values.items()]
    headers.append((header.lower().encode(), values[header].encode()))
    response = remote.post("/ask", json=ASK, headers=headers)
    assert response.status_code == 400
    assert response.json() == {"detail": access.REPEATED_HEADER}
    assert no_model_was_called(fakes)


# --- The owner's passcode ----------------------------------------------------------------------


@pytest.mark.parametrize("owner_provider", ["openai", "anthropic"])
def test_the_passcode_unlocks_the_owners_provider(monkeypatch, production, remote, owner_provider):
    monkeypatch.setattr(config, "OWNER_PROVIDER", owner_provider)
    owner_key = {"openai": OWNER_OPENAI_KEY, "anthropic": OWNER_CLAUDE_KEY}[owner_provider]
    fakes = {p: install(monkeypatch, p, server_key={"openai": OWNER_OPENAI_KEY, "anthropic": OWNER_CLAUDE_KEY}[p]) for p in VISITOR_KEYS}

    # X-Provider is not what decides here: the passcode unlocks OWNER_PROVIDER and nothing else
    response = remote.post("/ask", json=ASK, headers={"X-Owner-Passcode": PASSCODE, "X-Provider": "anthropic"})

    assert response.status_code == 200
    assert response.json()["provider"] == owner_provider
    assert fakes[owner_provider].keys_seen == [owner_key]
    assert sum(len(fake.requests) for fake in fakes.values()) == 1
    assert owner_key not in response.text and PASSCODE not in response.text


@pytest.mark.parametrize(
    "guess",
    ["wrong", PASSCODE + " ", PASSCODE[:-1], PASSCODE.upper(), "x" * 201, "x" * 100_000, "café", "*", "null", "None"],
)
def test_a_wrong_passcode_is_refused_without_a_model_call(monkeypatch, production, remote, guess):
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    if guess == PASSCODE + " ":
        guess = PASSCODE + " x"  # trailing whitespace alone is trimmed, as HTTP does to header values
    response = remote.post("/ask", json=ASK, headers=[(b"x-owner-passcode", guess.encode("utf-8"))])
    assert response.status_code == 403
    assert response.json() == {"detail": access.WRONG_PASSCODE}
    assert no_model_was_called(fakes)
    assert PASSCODE not in response.text


def test_the_passcode_is_compared_with_compare_digest(monkeypatch, production, remote):
    install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    compared = []
    real = hmac.compare_digest

    def spy(a, b):
        compared.append((a, b))
        return real(a, b)

    monkeypatch.setattr(access.hmac, "compare_digest", spy)
    assert remote.post("/ask", json=ASK, headers={"X-Owner-Passcode": "wrong"}).status_code == 403
    assert remote.post("/ask", json=ASK, headers={"X-Owner-Passcode": PASSCODE}).status_code == 200
    assert len(compared) == 2
    # Fixed-length digests on both sides, so the time taken says nothing about the passcode's length
    assert all(len(a) == len(b) == 32 for a, b in compared)


@pytest.mark.parametrize("configured", ["", "   "])
@pytest.mark.parametrize("sent", ["", " ", "\t", "anything", "None", "null", "0"])
def test_with_no_passcode_configured_nothing_unlocks_the_server_key(monkeypatch, production, remote, configured, sent):
    """An unset or empty OWNER_PASSCODE turns the passcode path off. An empty guess never matches it."""
    monkeypatch.setattr(config, "OWNER_PASSCODE", configured.strip())
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    response = remote.post("/ask", json=ASK, headers={"X-Owner-Passcode": sent})
    assert response.status_code in (401, 403)
    assert no_model_was_called(fakes)
    assert not access.passcode_matches(sent) and not access.passcode_matches("")


def test_a_passcode_with_non_ascii_characters_still_works(monkeypatch, production, remote):
    monkeypatch.setattr(config, "OWNER_PASSCODE", "pässwörd-ünïcode")
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    sent = [(b"x-owner-passcode", "pässwörd-ünïcode".encode("utf-8"))]
    assert remote.post("/ask", json=ASK, headers=sent).status_code == 200
    assert len(fakes["openai"].requests) == 1


@pytest.mark.parametrize(("owner_provider", "status"), [("anthropic", 503), ("gemini", 503), ("", 503)])
def test_the_passcode_cannot_unlock_a_provider_with_no_server_key(monkeypatch, production, remote, owner_provider, status):
    """OWNER_PROVIDER names a provider the server has no key for, or one that doesn't exist."""
    monkeypatch.setattr(config, "OWNER_PROVIDER", owner_provider)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    fakes = install_both(monkeypatch)
    response = remote.post("/ask", json=ASK, headers={"X-Owner-Passcode": PASSCODE})
    assert response.status_code == status
    assert response.json() == {"detail": access.OWNER_KEY_MISSING}
    assert no_model_was_called(fakes)


# --- No credentials ----------------------------------------------------------------------------


def test_no_credentials_is_refused_without_a_search_or_a_model_call(monkeypatch, production, remote):
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    searched = []
    monkeypatch.setattr(answer_module, "search", lambda q, k, **filters: searched.append(q) or [PAPER])
    response = remote.post("/ask", json=ASK)
    assert response.status_code == 401
    assert response.json() == {"detail": access.NO_CREDENTIALS}
    assert no_model_was_called(fakes) and searched == []
    assert response.headers["cache-control"] == "no-store"


def test_search_stays_public_and_keyless(monkeypatch, production, remote):
    monkeypatch.setattr(api, "search", lambda q, k: [PAPER])
    response = remote.get("/search", params={"q": "rag"})
    assert response.status_code == 200 and response.json()["papers"] == [PAPER]


def test_local_development_needs_no_headers(monkeypatch, local):
    """On a developer's machine with no passcode set, /ask uses the server's credentials as before."""
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", OWNER_CLAUDE_KEY)
    monkeypatch.setattr(config, "OPENAI_API_KEY", OWNER_OPENAI_KEY)
    fakes = {p: install(monkeypatch, p, server_key={"openai": OWNER_OPENAI_KEY, "anthropic": OWNER_CLAUDE_KEY}[p]) for p in VISITOR_KEYS}

    assert local.post("/ask", json=ASK).json()["provider"] == "anthropic"  # Claude, as before
    assert local.post("/ask", json=ASK, headers={"X-Provider": "openai"}).json()["provider"] == "openai"
    assert fakes["anthropic"].keys_seen == [OWNER_CLAUDE_KEY] and fakes["openai"].keys_seen == [OWNER_OPENAI_KEY]


def test_the_production_switch_disables_the_server_key_fallback(monkeypatch, local):
    """The same local request, with nothing changed but the switch."""
    monkeypatch.setattr(config, "OPENAI_API_KEY", OWNER_OPENAI_KEY)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", OWNER_CLAUDE_KEY)
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    assert local.post("/ask", json=ASK).status_code == 200
    calls_before = sum(len(fake.requests) for fake in fakes.values())

    monkeypatch.setattr(config, "PRODUCTION", True)
    for headers in ({}, {"X-Provider": "openai"}, {"X-Provider": "anthropic"}):
        response = local.post("/ask", json=ASK, headers=headers)
        assert response.status_code == 401 and response.json() == {"detail": access.NO_CREDENTIALS}
    assert sum(len(fake.requests) for fake in fakes.values()) == calls_before


def test_setting_a_passcode_also_ends_the_fallback(monkeypatch, local):
    monkeypatch.setattr(config, "OPENAI_API_KEY", OWNER_OPENAI_KEY)
    monkeypatch.setattr(config, "OWNER_PASSCODE", PASSCODE)
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    assert local.post("/ask", json=ASK).status_code == 401
    assert no_model_was_called(fakes)


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Forwarded-For": "203.0.113.9"},  # came through a proxy
        {"Forwarded": "for=203.0.113.9"},
        {"X-Real-IP": "203.0.113.9"},
        {"X-Forwarded-Host": "papertrail.example"},
        {"Host": "papertrail.example"},  # the public name, or another site's name (DNS rebinding)
        {"Host": "localhost.evil.example:8000"},
        {"Host": "127.0.0.1.evil.example"},
        {"Host": "evil.example:127.0.0.1"},
    ],
)
def test_the_fallback_is_only_for_requests_from_this_machine_to_this_machine(monkeypatch, local, headers):
    monkeypatch.setattr(config, "OPENAI_API_KEY", OWNER_OPENAI_KEY)
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    assert local.post("/ask", json=ASK, headers=headers).status_code == 401
    assert no_model_was_called(fakes)


def test_a_remote_caller_never_gets_the_fallback_even_with_the_switch_off(monkeypatch, remote):
    """The switch was forgotten on a deploy: a caller from elsewhere is still refused."""
    monkeypatch.setattr(config, "OPENAI_API_KEY", OWNER_OPENAI_KEY)
    fakes = install_both(monkeypatch, server_key=OWNER_OPENAI_KEY)
    assert remote.post("/ask", json=ASK).status_code == 401
    assert remote.post("/ask", json=ASK, headers={"Host": "localhost:8000"}).status_code == 401
    assert no_model_was_called(fakes)


@pytest.mark.parametrize(
    ("env", "production"),
    [
        ({}, True),  # a deploy that sets nothing is locked
        ({"PAPERTRAIL_ENV": ""}, True),
        ({"PAPERTRAIL_ENV": "local"}, False),
        ({"PAPERTRAIL_ENV": " Local "}, False),
        ({"PAPERTRAIL_ENV": "Development"}, False),
        ({"PAPERTRAIL_ENV": "production"}, True),
        ({"PAPERTRAIL_ENV": " PRODUCTION "}, True),
        ({"PAPERTRAIL_ENV": "prod"}, True),  # a typo fails closed
        ({"PAPERTRAIL_ENV": "staging"}, True),
        ({"PAPERTRAIL_ENV": "0"}, True),
        ({"VERCEL": "1"}, True),  # Vercel sets this itself, so a forgotten switch is still locked
        ({"VERCEL": "1", "PAPERTRAIL_ENV": "local"}, True),
    ],
)
def test_the_production_switch_fails_closed(env, production):
    assert config.is_production(env) is production


# --- Other websites ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},  # what a browser sends when another site's page makes the request
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example"},
        {"Origin": "http://localhost.evil.example:8000"},
        {"Origin": "null"},
    ],
)
def test_a_page_on_another_site_cannot_use_the_local_fallback(monkeypatch, local, headers):
    """A developer has the app running locally and visits a hostile page, which posts to localhost.

    There is no cookie or stored key for such a page to borrow in production. The local fallback
    is the one place where a bare request spends a key, so it must be the developer's own page.
    """
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", OWNER_CLAUDE_KEY)
    fakes = install_both(monkeypatch, server_key=OWNER_CLAUDE_KEY)
    assert local.post("/ask", json=ASK, headers=headers).status_code == 401
    assert no_model_was_called(fakes)


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://127.0.0.1:8000"},  # the app's own page
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://localhost:8000"},
        {"Sec-Fetch-Site": "none"},
        {},  # curl
    ],
)
def test_the_apps_own_page_and_curl_can_use_the_local_fallback(monkeypatch, local, headers):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", OWNER_CLAUDE_KEY)
    fakes = install_both(monkeypatch, server_key=OWNER_CLAUDE_KEY)
    assert local.post("/ask", json=ASK, headers=headers).status_code == 200
    assert len(fakes["anthropic"].requests) == 1


@pytest.mark.parametrize(
    "send",
    [
        {"content": '{"q": "rag"}', "headers": {"Content-Type": "text/plain"}},
        {"content": '{"q": "rag"}', "headers": {"Content-Type": "application/x-www-form-urlencoded"}},
        {"data": {"q": "rag"}},
        {"files": {"q": ("q", b"rag")}},
        {"content": '{"q": "rag"}'},  # no content type at all
    ],
)
def test_a_form_post_from_another_site_is_never_read_as_a_question(monkeypatch, local, send):
    """The only bodies a page can post across sites without permission are form-like ones.

    /ask reads nothing but application/json, which a cross-site page can't send without a CORS
    preflight, and the server answers no preflight.
    """
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", OWNER_CLAUDE_KEY)
    fakes = install_both(monkeypatch, server_key=OWNER_CLAUDE_KEY)
    assert local.post("/ask", **send).status_code == 422
    assert no_model_was_called(fakes)


def test_cors_stays_closed(monkeypatch, production, remote):
    install_both(monkeypatch)
    preflight = remote.options(
        "/ask",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-api-key,content-type"},
    )
    assert preflight.status_code == 405
    answered = remote.post("/ask", json=ASK, headers={"Origin": "https://evil.example", "X-Provider": "openai", "X-Api-Key": OPENAI_KEY})
    for response in (preflight, answered):
        assert not [name for name in response.headers if name.lower().startswith("access-control-")]


def test_the_app_never_runs_in_debug_mode():
    """Debug mode would answer errors with a traceback page."""
    assert api.app.debug is False


# --- Configuration mistakes ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"OWNER_PASSCODE": "", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""}, []),
        ({"OWNER_PASSCODE": "x" * 40, "OPENAI_API_KEY": OWNER_OPENAI_KEY}, []),
        ({"OWNER_PASSCODE": "demo"}, ["shorter than 16 characters", "no key for OWNER_PROVIDER"]),
        ({"OWNER_PASSCODE": "x" * 40, "OWNER_PROVIDER": "gemini"}, ["OWNER_PROVIDER is 'gemini'"]),
        ({"OWNER_PASSCODE": "x" * 40, "OWNER_PROVIDER": "anthropic", "OPENAI_API_KEY": OWNER_OPENAI_KEY}, ["no key for OWNER_PROVIDER"]),
        ({"OWNER_PASSCODE": "", "OPENAI_API_KEY": OWNER_OPENAI_KEY}, ["OPENAI_API_KEY is set but OWNER_PASSCODE is not"]),
    ],
)
def test_startup_warns_about_settings_that_weaken_or_break_the_passcode(monkeypatch, settings, expected):
    monkeypatch.setattr(config, "PRODUCTION", True)
    for name, value in settings.items():
        monkeypatch.setattr(config, name, value)
    warnings = access.configuration_warnings()
    assert len(warnings) == len(expected)
    for warning, fragment in zip(warnings, expected):
        assert fragment in warning
    # A warning describes the problem without quoting the secret
    assert all(str(value) not in " ".join(warnings) for name, value in settings.items() if value and name != "OWNER_PROVIDER")


def test_no_startup_warnings_on_a_developers_machine(monkeypatch):
    monkeypatch.setattr(config, "OWNER_PASSCODE", "demo")
    monkeypatch.setattr(config, "OPENAI_API_KEY", OWNER_OPENAI_KEY)
    assert access.configuration_warnings() == []
