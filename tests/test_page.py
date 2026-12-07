"""The page's key and passcode handling, checked by running its own script under Node.

The script is taken from what GET / serves, so this tests the code a browser would run. Node is
only needed for the tests that execute it; they are skipped where Node isn't installed.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from papertrail import api

HARNESS = Path(__file__).parent / "page_harness.js"
KEY = "sk-ant-api03-PAGEtestKEY0123456789abcdefghijklmnopqrstuvwxyz"
OPENAI_KEY = "sk-proj-PAGEtestKEY0123456789abcdefghijklmnopqrstuvwxyz"
PASSCODE = "the-owner-passcode"
PAPERS = [
    {"title": f"Paper {n}", "authors": ["A"], "year": 2024, "abstract": "Text.", "url": "https://example.org/p", "source": "arxiv"}
    for n in (1, 2, 3)
]


def page() -> str:
    return TestClient(api.app).get("/").text


def page_script() -> str:
    return page().split("<script>")[1].split("</script>")[0]


@pytest.fixture
def play(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("Node isn't installed")
    (tmp_path / "page.js").write_text(page_script())

    def run(*steps) -> dict:
        (tmp_path / "steps.json").write_text(json.dumps(steps))
        done = subprocess.run(
            ["node", str(HARNESS), str(tmp_path / "page.js"), str(tmp_path / "steps.json")],
            capture_output=True, text=True, timeout=30,
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    return run


def asks(result: dict) -> list[dict]:
    return [request for request in result["requests"] if request["url"].startswith("/ask")]


# --- What the page is made of ----------------------------------------------------------------------


def test_the_page_still_has_one_inline_script_and_no_inline_handlers():
    html = page()
    assert html.count("<script") == 1 and html.count("</script>") == 1
    assert not re.search(r"\son[a-z]+\s*=\s*[\"']", html)
    assert "javascript:" not in html
    assert "http://" not in html.replace("http://www.w3.org", "") and "https://" not in html
    assert not re.search(r"<(link|iframe|img|object|embed)\b", html)


def test_the_key_fields_do_not_invite_the_browser_to_remember_them():
    html = page()
    for field in ("apiKey", "passcode"):
        tag = re.search(rf'<input id="{field}"[^>]*>', html).group(0)
        assert 'type="password"' in tag and 'autocomplete="off"' in tag
        assert "value=" not in tag and "name=" not in tag
    # The fields are outside the form, so nothing can submit them anywhere
    form = html[html.index('<form id="form">') : html.index("</form>")]
    assert "apiKey" not in form and "passcode" not in form


def test_the_script_keeps_secrets_in_session_storage_and_sends_them_only_to_ask():
    script = page_script()
    assert "localStorage" not in script.replace("never localStorage", "")
    assert "document.cookie" not in script and "indexedDB" not in script
    # One place sends a request with headers, and its address is a fixed, same-site path
    assert script.count("askHeaders()") == 2  # the definition and its one use
    assert 'await fetch("/ask", { method: "POST", headers: askHeaders()' in script
    assert script.count("fetch(") == 3  # /topics, /ask, /search
    assert "X-Api-Key" not in script.replace('headers["X-Api-Key"] = key', "")
    # The saved key is read in one function; nothing writes it into HTML or an address
    assert script.count("tab.get(STORE.key)") == 1
    assert script.count("tab.get(STORE.passcode)") == 2  # the state label (as a yes/no) and askHeaders


# --- The key flow, executed ------------------------------------------------------------------------


def test_saving_a_key_keeps_it_in_the_tab_and_sends_it_only_in_the_ask_headers(play):
    result = play(
        ["click", "toggleKey"],
        ["type", "apiKey", f"  {KEY}  "],
        ["click", "saveKey"],
        ["type", "q", "what helps?"],
        ["reply", 200, {"answer": "It helps [1].", "papers": PAPERS, "cited": [1], "provider": "anthropic"}],
        ["submit", "ask"],
        ["submit", "search"],
    )
    assert result["session"]["papertrail.key"] == KEY and result["session"]["papertrail.keyProvider"] == "anthropic"
    assert result["local"] == {} and all(where == "session" for where, _, _ in result["storageWrites"])

    (ask,) = asks(result)
    assert ask["url"] == "/ask" and ask["method"] == "POST" and ask["credentials"] == "omit"
    assert ask["headers"] == {"Content-Type": "application/json", "X-Provider": "anthropic", "X-Api-Key": KEY}
    assert json.loads(ask["body"]) == {"q": "what helps?", "k": 5}

    # Every other request, and everything on screen, is free of the key
    for request in result["requests"]:
        assert KEY not in request["url"] and KEY not in (request["body"] or "")
        if not request["url"].startswith("/ask"):
            assert request["headers"] == {}
    assert KEY not in json.dumps(result["shown"])
    assert result["shown"]["apiKey"]["value"] == ""  # the field is emptied once the key is saved
    assert result["shown"]["keyState"]["text"] == "Claude key saved for this tab"
    assert result["shown"]["forgetKey"]["hidden"] is False


def test_forget_my_key_empties_the_tab_and_the_next_ask_carries_nothing(play):
    result = play(
        ["type", "apiKey", KEY],
        ["key", "apiKey", "Enter"],
        ["click", "forgetKey"],
        ["type", "q", "what helps?"],
        ["reply", 401, {"detail": "Asking needs an API key."}],
        ["submit", "ask"],
    )
    assert "papertrail.key" not in result["session"] and "papertrail.keyProvider" not in result["session"]
    assert "papertrail.passcode" not in result["session"]
    assert KEY not in json.dumps(result["session"])
    (ask,) = asks(result)
    assert ask["headers"] == {"Content-Type": "application/json", "X-Provider": "anthropic"}
    assert result["shown"]["forgetKey"]["hidden"] is True
    assert result["shown"]["keyState"]["text"] == "No key yet"
    # The refusal is shown, and the drawer opens so a key can be added
    assert "Asking needs an API key." in result["shown"]["status"]["html"]
    assert result["shown"]["keyDrawer"]["drawerClosed"] is False


def test_switching_provider_drops_a_key_saved_for_the_other_one(play):
    """A Claude key must never be sent under OpenAI's name, or the other way round."""
    result = play(
        ["type", "apiKey", KEY],
        ["click", "saveKey"],
        ["change", "provider", "openai"],
        ["type", "q", "what helps?"],
        ["reply", 401, {"detail": "Asking needs an API key."}],
        ["submit", "ask"],
        ["change", "provider", "anthropic"],
        ["submit", "ask"],
    )
    first, second = asks(result)
    assert first["headers"] == {"Content-Type": "application/json", "X-Provider": "openai"}
    assert second["headers"] == {"Content-Type": "application/json", "X-Provider": "anthropic"}  # gone, not hidden
    assert "papertrail.key" not in result["session"]
    assert result["session"]["papertrail.provider"] == "anthropic"


def test_a_key_saved_for_openai_is_sent_as_openai(play):
    result = play(
        ["change", "provider", "openai"],
        ["type", "apiKey", OPENAI_KEY],
        ["click", "saveKey"],
        ["type", "q", "what helps?"],
        ["reply", 200, {"answer": "It helps [2].", "papers": PAPERS, "cited": [2], "provider": "openai"}],
        ["submit", "ask"],
    )
    (ask,) = asks(result)
    assert ask["headers"] == {"Content-Type": "application/json", "X-Provider": "openai", "X-Api-Key": OPENAI_KEY}
    assert result["shown"]["askLabel"]["text"] == "Ask OpenAI"
    assert "OpenAI Synthesis" in result["shown"]["results"]["html"]


def test_the_key_and_provider_survive_a_reload_of_the_tab_but_only_in_session_storage(play):
    result = play(
        ["change", "provider", "openai"],
        ["type", "apiKey", OPENAI_KEY],
        ["click", "saveKey"],
        ["reload"],
        ["type", "q", "again"],
        ["submit", "ask"],
    )
    (ask,) = asks(result)
    assert ask["headers"]["X-Provider"] == "openai" and ask["headers"]["X-Api-Key"] == OPENAI_KEY
    assert result["local"] == {}


def test_a_tampered_stored_provider_cannot_send_the_key_under_another_name(play):
    """sessionStorage edited by hand (or by an extension): the key stays tied to the provider it was saved for."""
    result = play(
        ["type", "apiKey", KEY],
        ["click", "saveKey"],
        ["change", "provider", "gemini<script>"],
        ["type", "q", "x"],
        ["submit", "ask"],
    )
    (ask,) = asks(result)
    assert ask["headers"]["X-Provider"] == "anthropic"
    assert "<script>" not in json.dumps(result["shown"]["askLabel"])


def test_the_passcode_is_sent_instead_of_a_key_and_can_be_forgotten(play):
    result = play(
        ["type", "apiKey", KEY],
        ["click", "saveKey"],
        ["type", "passcode", PASSCODE],
        ["key", "passcode", "Enter"],
        ["type", "q", "what helps?"],
        ["reply", 200, {"answer": "Yes [3].", "papers": PAPERS, "cited": [3], "provider": "openai"}],
        ["submit", "ask"],
        ["click", "forgetKey"],
        ["submit", "ask"],
    )
    with_passcode, after_forgetting = asks(result)
    assert with_passcode["headers"] == {"Content-Type": "application/json", "X-Provider": "anthropic", "X-Owner-Passcode": PASSCODE}
    assert after_forgetting["headers"] == {"Content-Type": "application/json", "X-Provider": "anthropic"}
    assert result["session"] == {} or set(result["session"]) <= {"papertrail.provider"}
    assert PASSCODE not in json.dumps(result["shown"]) and KEY not in json.dumps(result["shown"])


def test_with_storage_switched_off_the_key_still_works_for_this_page_load(play):
    result = play(
        ["storage", "throws"],
        ["type", "apiKey", KEY],
        ["click", "saveKey"],
        ["type", "q", "x"],
        ["submit", "ask"],
        ["click", "forgetKey"],
        ["submit", "ask"],
    )
    first, second = asks(result)
    assert first["headers"]["X-Api-Key"] == KEY and "X-Api-Key" not in second["headers"]


@pytest.mark.parametrize(
    ("status", "body", "shown", "opens_drawer"),
    [
        (401, {"detail": "Asking needs an API key."}, "Asking needs an API key.", True),
        (403, {"detail": "That passcode isn't right."}, "That passcode isn&#39;t right.", True),
        (400, {"detail": "That doesn't look like an API key for the chosen provider."}, "That doesn&#39;t look like an API key", True),
        (502, {"detail": "OpenAI rejected this API key."}, "OpenAI rejected this API key.", False),
        (422, {"detail": [{"type": "string_too_long", "loc": ["body", "q"], "msg": "String should have at most 500 characters"}]}, "String should have at most 500 characters", False),
        (500, {"detail": "<img src=x onerror=alert(1)>"}, "&lt;img src=x onerror=alert(1)&gt;", False),
        # Replies from the hosting platform, which carry no sentence of the app's own
        (503, "not json", "The service isn&#39;t available right now.", False),
        (429, "not json", "Too many requests from this address. Wait a minute and try again.", False),
        (504, "not json", "The answer took too long and the server gave up.", False),
        (500, {"detail": {"nested": "object"}}, "Something went wrong on the server.", False),
        (418, "not json", "Error 418", False),
        (200, {"unexpected": "shape"}, "couldn&#39;t read", False),
    ],
)
def test_error_states_render_as_text(play, status, body, shown, opens_drawer):
    result = play(["type", "q", "x"], ["reply", status, body], ["submit", "ask"])
    banner = result["shown"]["status"]["html"]
    assert shown in banner and "<img" not in banner and "[object Object]" not in banner
    assert result["shown"]["results"]["html"] == ""
    assert result["shown"]["keyDrawer"]["drawerClosed"] is (not opens_drawer)


@pytest.mark.parametrize("provider", ["anthropic", "openai", None, "evil<b>"])
def test_citations_link_to_the_right_cards_whoever_answered(play, provider):
    answer = "First [1]. Both [2][3]. Out of range [4] and [0]. Not a citation: x[12]."
    result = play(
        ["type", "q", "x"],
        ["reply", 200, {"answer": answer, "papers": PAPERS, "cited": [1, 2, 3], "provider": provider}],
        ["submit", "ask"],
    )
    html = result["shown"]["results"]["html"]
    assert re.findall(r'href="#paper-(\d+)" data-target="paper-\d+">\[(\d+)\]', html) == [("1", "1"), ("2", "2"), ("3", "3")]
    assert re.findall(r'<li class="paper" id="paper-(\d+)">', html) == ["1", "2", "3"]
    assert html.count("Cited in answer") == 3
    assert "[4]" in html and "[0]" in html and 'href="#paper-4"' not in html
    heading = {"anthropic": "Claude Synthesis", "openai": "OpenAI Synthesis"}.get(provider, "Answer")
    assert f'<h2 class="section-title">{heading}</h2>' in html and "evil" not in html


def test_every_citation_the_server_counts_is_linked_by_the_page(play):
    """The server counts [1, 3] and [02] as citations; the page left the first as text and gave the second a dead link."""
    answer = "Grouped [1, 3]. Padded [02]. Spaced [ 1 ] is not a citation. Mixed [2, 9] and [0, 1]."
    result = play(
        ["type", "q", "x"],
        ["reply", 200, {"answer": answer, "papers": PAPERS, "cited": [1, 3, 2], "provider": "openai"}],
        ["submit", "ask"],
    )
    html = result["shown"]["results"]["html"]
    links = re.findall(r'<a class="cite-badge" href="#paper-(\d+)" data-target="paper-(\d+)">\[(\d+)\]</a>', html)
    # In order: [1, 3] -> 1 and 3; [02] -> 2; [2, 9] -> 2 only; [0, 1] -> 1 only
    assert links == [("1", "1", "1"), ("3", "3", "3"), ("2", "2", "2"), ("2", "2", "2"), ("1", "1", "1")]
    assert "paper-02" not in html and "paper-9" not in html and "paper-0" not in html
    assert "[ 1 ]" in html and "9" in html  # what isn't a citation stays as written


def test_a_key_typed_but_not_yet_saved_is_used_when_asking(play):
    """Pasting a key and pressing Ask, without "Use this key" first, sent the question with no key."""
    result = play(
        ["click", "toggleKey"],
        ["type", "apiKey", KEY],
        ["type", "q", "what helps?"],
        ["reply", 200, {"answer": "It helps [1].", "papers": PAPERS, "cited": [1], "provider": "anthropic"}],
        ["submit", "ask"],
    )
    (ask,) = asks(result)
    assert ask["headers"]["X-Api-Key"] == KEY
    assert result["shown"]["apiKey"]["value"] == "" and result["session"]["papertrail.key"] == KEY


def test_a_passcode_typed_but_not_yet_saved_is_used_when_asking(play):
    result = play(["type", "passcode", PASSCODE], ["type", "q", "x"], ["submit", "ask"])
    (ask,) = asks(result)
    assert ask["headers"]["X-Owner-Passcode"] == PASSCODE and "X-Api-Key" not in ask["headers"]
    assert result["shown"]["passcode"]["value"] == ""


def test_searching_does_not_touch_a_half_typed_key(play):
    result = play(["type", "apiKey", KEY], ["type", "q", "x"], ["submit", "search"])
    assert result["session"] == {} and result["shown"]["apiKey"]["value"] == KEY
    assert all(request["headers"] == {} for request in result["requests"])


# --- Slow and failed requests --------------------------------------------------------------------


@pytest.mark.parametrize(("mode", "note"), [("ask", "A long answer can take a minute or two."), ("search", "The first search after a quiet spell")])
def test_a_slow_request_says_it_is_still_working_and_then_shows_the_result(play, mode, note):
    result = play(
        ["type", "q", "x"],
        ["reply", "hang"],
        ["start", mode],
        ["advance", 7000],
        ["snapshot"],
        ["advance", 2000],
        ["snapshot"],
    )
    early, later = result["snapshots"]
    assert early["status"] == "" and "skeleton" in early["results"]
    assert note in later["status"] and "error-banner" not in later["status"]
    assert "skeleton" in later["results"]  # still loading


@pytest.mark.parametrize(
    ("mode", "limit", "message"),
    [("ask", 170_000, "The answer took too long, so the page stopped waiting."), ("search", 60_000, "The search took too long, so the page stopped waiting.")],
)
def test_a_request_that_never_comes_back_is_given_up_on(play, mode, limit, message):
    result = play(["type", "q", "x"], ["reply", "hang"], ["start", mode], ["advance", limit - 1000], ["snapshot"], ["advance", 2000], ["snapshot"])
    assert "error-banner" not in result["snapshots"][0]["status"]  # not yet
    assert message in result["snapshots"][1]["status"] and "aborted" not in result["snapshots"][1]["status"]
    assert result["snapshots"][1]["results"] == ""  # the loading cards are gone
    assert result["timersLeft"] == 0


def test_a_request_that_cannot_reach_the_server_says_so(play):
    result = play(["type", "q", "x"], ["reply", "network"], ["submit", "ask"])
    banner = result["shown"]["status"]["html"]
    assert "Couldn&#39;t reach the server." in banner and "Failed to fetch" not in banner
    assert result["shown"]["results"]["html"] == ""
    assert result["timersLeft"] == 0


def test_a_quick_answer_leaves_no_note_and_no_timer_behind(play):
    result = play(
        ["type", "q", "x"],
        ["reply", 200, {"answer": "Fine [1].", "papers": PAPERS, "cited": [1], "provider": "openai"}],
        ["submit", "ask"],
        ["advance", 300_000],
    )
    assert "slow-note" not in result["shown"]["status"]["html"] and "Fine" in result["shown"]["results"]["html"]
    assert result["timersLeft"] == 0


def test_the_page_waits_less_long_than_the_server_is_allowed_to_run():
    """vercel.json stops the function at maxDuration; the page must give up first, with its own message."""
    import json as json_module

    from papertrail import config

    script = page_script()
    ask_timeout = int(re.search(r"const ASK_TIMEOUT_MS = (\d+);", script).group(1)) / 1000
    max_duration = json_module.loads((config.ROOT / "vercel.json").read_text())["functions"]["papertrail/api.py"]["maxDuration"]
    assert config.PROVIDER_TIMEOUT_SECONDS < ask_timeout < max_duration <= 300


# --- All research, looked up live ------------------------------------------------------------------

TOPICS = [
    {"topic": "All research", "collection": None, "count": None, "live": True},
    {"topic": "LLMs & RAG", "collection": "papers", "count": 190},
    {"topic": "Robotics & Embodied AI", "collection": "papers_robotics_embodied_ai", "count": 0},
]
LIVE_PAPERS = [
    {"title": "Found by both", "authors": ["A"], "year": 2011, "abstract": "Text.", "url": "https://doi.org/10.1/x", "source": "openalex,semantic_scholar", "matched_section": "abstract"},
    {"title": "Found by one", "authors": ["B"], "year": 2020, "abstract": "Text.", "url": "javascript:alert(1)", "source": "semantic_scholar", "matched_section": "abstract"},
]


def test_the_picker_starts_on_all_research_before_the_topics_have_loaded():
    picker = re.search(r'<select id="topic">(.*?)</select>', page(), re.DOTALL).group(1)
    assert re.findall(r'<option value="([^"]*)">', picker) == ["All research"]


def test_the_picker_lists_all_research_first_as_live_and_the_collections_with_their_sizes(play):
    result = play(["topics", TOPICS], ["reload"])
    options = re.findall(r'<option value="([^"]*)">([^<]*)</option>', result["shown"]["topic"]["html"])
    assert options == [
        ("All research", "All research · live"),
        ("LLMs &amp; RAG", "LLMs &amp; RAG · 190 chunks"),
        ("Robotics &amp; Embodied AI", "Robotics &amp; Embodied AI · empty"),
    ]


def test_a_search_sends_the_scope_the_picker_shows(play):
    result = play(
        ["type", "q", "do statins work?"],
        ["change", "topic", "All research"],
        ["submit", "search"],
        ["change", "topic", "LLMs & RAG"],
        ["submit", "search"],
    )
    searches = [request["url"] for request in result["requests"] if request["url"].startswith("/search")]
    assert searches == ["/search?q=do+statins+work%3F&k=5&topic=All+research", "/search?q=do+statins+work%3F&k=5&topic=LLMs+%26+RAG"]


def test_each_result_says_which_source_found_it_and_links_only_to_web_addresses(play):
    result = play(["type", "q", "x"], ["reply", 200, {"query": "x", "papers": LIVE_PAPERS}], ["submit", "search"])
    cards = result["shown"]["results"]["html"]
    assert '<span class="pill">OpenAlex + Semantic Scholar</span>' in cards
    assert '<span class="pill">Semantic Scholar</span>' in cards
    assert 'href="https://doi.org/10.1/x"' in cards and cards.count("href=") == 1 and "javascript:" not in cards


@pytest.mark.parametrize(
    ("topic", "says", "does_not_say"),
    [("All research", "looked up live, and a source may be slow to answer", None), ("", "looked up live", None), ("LLMs & RAG", "The first search after a quiet spell", "looked up live")],
)
def test_the_slow_search_note_fits_the_scope_being_searched(play, topic, says, does_not_say):
    result = play(["type", "q", "x"], ["change", "topic", topic], ["reply", "hang"], ["start", "search"], ["advance", 7000], ["snapshot"], ["advance", 2000], ["snapshot"])
    early, later = result["snapshots"]
    assert early["status"] == ""  # a live search that takes a few seconds is normal, and gets no note
    assert says in later["status"] and "slow-note" in later["status"]
    assert does_not_say is None or does_not_say not in later["status"]


def test_a_live_search_that_cannot_reach_its_sources_shows_the_servers_sentence(play):
    sentence = "The paper sources (OpenAlex and Semantic Scholar) couldn't be reached just now. Try again in a minute, or pick one of the collections, which don't need them."
    result = play(["type", "q", "x"], ["reply", 502, {"detail": sentence}], ["submit", "search"])
    assert "couldn&#39;t be reached just now" in result["shown"]["status"]["html"]
    assert result["shown"]["results"]["html"] == ""


@pytest.mark.parametrize(
    ("topic", "heading", "advice"),
    [
        ("All research", "No close matches", "no paper that addresses this question closely enough to show. Try other words"),
        ("", "No close matches", "Try other words"),
        ("LLMs & RAG", "No matching papers found", "or search all research above"),
    ],
)
@pytest.mark.parametrize("mode", ["search", "ask"])
def test_finding_nothing_says_what_fits_the_scope(play, mode, topic, heading, advice):
    reply = {"query": "x", "papers": []} if mode == "search" else {"answer": "Nothing to answer from.", "papers": [], "cited": []}
    result = play(["type", "q", "x"], ["change", "topic", topic], ["reply", 200, reply], ["submit", mode])
    shown = result["shown"]["results"]["html"]
    assert f"<strong>{heading}</strong>" in shown and advice in shown


@pytest.mark.parametrize(
    ("note", "heading", "rest"),
    [
        ("Nothing to search for. The question has no words in it.", "Nothing to search for", "The question has no words in it."),
        ("No close matches from that source. Try it without the source filter, or with other words.", "No close matches from that source", "Try it without the source filter, or with other words."),
        ("One sentence only.", "One sentence only", ""),
        ("<img src=x onerror=alert(1)>. Second.", "&lt;img src=x onerror=alert(1)&gt;", "Second."),
        (None, "No close matches", "The sources had no paper that addresses this question closely enough to show. Try other words, a broader question, or looser filters."),
        ({"not": "a sentence"}, "No close matches", "The sources had no paper that addresses this question closely enough to show. Try other words, a broader question, or looser filters."),
    ],
)
def test_an_empty_live_result_shows_the_servers_reason_when_it_gives_one(play, note, heading, rest):
    """The page said "the sources had no paper close enough" for a question of question marks, which nobody was asked."""
    result = play(["type", "q", "???"], ["reply", 200, {"query": "???", "papers": [], "note": note}], ["submit", "search"])
    shown = result["shown"]["results"]["html"]
    assert f"<strong>{heading}</strong>" in shown and f">{rest}</p>" in shown and "<img" not in shown


def test_the_pages_own_sentence_for_no_close_matches_is_the_servers():
    from papertrail import live

    assert f'const NO_CLOSE_MATCHES = "{live.NO_CLOSE_MATCHES}";' in page()


def test_a_collection_with_nothing_to_show_does_not_borrow_the_live_searchs_note(play):
    reply = {"query": "x", "papers": [], "note": "No close matches. From the server."}
    result = play(["type", "q", "x"], ["change", "topic", "LLMs & RAG"], ["reply", 200, reply], ["submit", "search"])
    assert "<strong>No matching papers found</strong>" in result["shown"]["results"]["html"]


@pytest.mark.parametrize(
    ("mode", "reply", "said"),
    [
        ("search", {"query": "x", "papers": LIVE_PAPERS}, "2 papers found."),
        ("search", {"query": "x", "papers": LIVE_PAPERS[:1]}, "1 paper found."),
        ("search", {"query": "x", "papers": []}, "No papers found."),
        ("ask", {"answer": "Fine [1].", "papers": LIVE_PAPERS, "cited": [1], "provider": "openai"}, "Answer ready. 2 papers found."),
    ],
)
def test_a_screen_reader_is_told_when_the_results_are_in_and_how_many(play, mode, reply, said):
    """The results replace loading cards in a region that isn't announced, so nothing said the search had finished."""
    result = play(["type", "q", "x"], ["reply", 200, reply], ["submit", mode])
    assert result["shown"]["status"]["html"] == f'<span class="visually-hidden">{said}</span>'
    assert re.search(r'<div id="status" aria-live="polite">', page()) and ".visually-hidden {" in page()


def test_each_drawer_has_a_role_for_its_label_to_belong_to():
    """aria-label on a plain div is not announced."""
    assert '<div class="filter-drawer" id="filterDrawer" role="group" aria-label="Search filters">' in page()
    assert 'id="keyDrawer" role="group" aria-label="API key for answers">' in page()


def test_the_empty_state_is_for_the_scope_that_was_searched_not_the_one_picked_since(play):
    result = play(
        ["type", "q", "x"], ["change", "topic", "All research"], ["reply", 200, {"query": "x", "papers": []}],
        ["start", "search"],
        ["change", "topic", "LLMs & RAG"],  # while the reply is on its way
    )  # fmt: skip
    assert "<strong>No close matches</strong>" in result["shown"]["results"]["html"]


def test_arxiv_can_only_be_picked_as_a_source_while_a_collection_is_searched(play):
    """The server refuses source=arxiv for a live search. The page doesn't offer what would be refused."""
    option = re.search(r'<option id="arxivOption"[^>]*>', page()).group(0)
    assert " disabled" in option and " hidden" in option  # the page starts on all research

    result = play(["topics", TOPICS], ["reload"])
    assert result["shown"]["arxivOption"]["disabled"] is True and result["shown"]["arxivOption"]["hidden"] is True

    result = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"])
    assert result["shown"]["arxivOption"]["disabled"] is False and result["shown"]["arxivOption"]["hidden"] is False

    result = play(
        ["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "source", "arxiv"], ["change", "minYear", "2020"],
        ["change", "topic", "All research"],
        ["type", "q", "x"], ["submit", "search"],
    )  # fmt: skip
    assert result["shown"]["arxivOption"]["disabled"] is True and result["shown"]["source"]["value"] == ""
    assert "Source" not in result["shown"]["activeChips"]["html"] and "2020" in result["shown"]["activeChips"]["html"]
    assert result["requests"][-1]["url"] == "/search?q=x&k=5&topic=All+research&min_year=2020"


def test_sections_inside_a_paper_can_only_be_picked_while_a_collection_is_searched(play):
    """A live search reads abstracts, so "Methodology" could only ever find nothing. The page doesn't offer it."""
    group = re.search(r'<optgroup id="paperSections"[^>]*>(.*?)</optgroup>', page(), re.DOTALL)
    assert " disabled" in group.group(0).split(">")[0] and " hidden" in group.group(0).split(">")[0]  # the page starts on all research
    assert re.findall(r'value="(\w+)"', group.group(1)) == ["introduction", "methodology", "experiments", "results", "limitations", "conclusion"]
    section = re.search(r'<select id="section">(.*?)</select>', page(), re.DOTALL).group(1)
    assert section.index('value="abstract"') < section.index("<optgroup")  # the abstract is a choice in either scope

    result = play(["topics", TOPICS], ["reload"])
    assert result["shown"]["paperSections"]["disabled"] is True and result["shown"]["paperSections"]["hidden"] is True

    result = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"])
    assert result["shown"]["paperSections"]["disabled"] is False and result["shown"]["paperSections"]["hidden"] is False

    result = play(
        ["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "section", "methodology"], ["change", "minYear", "2020"],
        ["change", "topic", "All research"],
        ["type", "q", "x"], ["submit", "search"],
    )  # fmt: skip
    assert result["shown"]["paperSections"]["disabled"] is True and result["shown"]["section"]["value"] == ""
    assert "Section" not in result["shown"]["activeChips"]["html"] and "2020" in result["shown"]["activeChips"]["html"]
    assert result["requests"][-1]["url"] == "/search?q=x&k=5&topic=All+research&min_year=2020"

    result = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "section", "abstract"], ["change", "topic", "All research"])
    assert result["shown"]["section"]["value"] == "abstract"  # a choice that still means something is kept


def test_a_topic_count_that_is_not_a_number_is_not_written_into_the_page(play):
    hostile = [{"topic": "All research", "collection": None, "count": None, "live": True}, {"topic": "X", "collection": "papers_x", "count": "5<img src=x onerror=alert(1)>"}, {"topic": "Y", "collection": "papers_y", "count": "12"}]
    result = play(["topics", hostile], ["reload"])
    picker = result["shown"]["topic"]["html"]
    assert "<img" not in picker and "onerror" not in picker
    assert ">X · empty<" in picker and ">Y · 12 chunks<" in picker


def test_the_year_filters_accept_any_year_the_server_does():
    html = page()
    for field in ("minYear", "maxYear"):
        tag = re.search(rf'<input id="{field}"[^>]*>', html).group(0)
        assert 'min="1900"' in tag and 'max="2100"' in tag  # the server's own bounds: all research goes back further than AI papers
        assert not re.search(r'placeholder="\d', tag)  # no year that reads as a default


def test_each_live_result_says_where_it_was_published_and_what_kind_of_work_it_is(play):
    papers = [
        {**LIVE_PAPERS[0], "venue": "The Lancet <b>", "type": "article", "language": "en"},
        {**LIVE_PAPERS[1], "venue": "", "type": "book-chapter", "language": "de"},
        {**LIVE_PAPERS[1], "title": "A preprint", "venue": "bioRxiv", "type": "<i>preprint", "language": ""},
        PAPERS[0],  # a collection's result has none of the three
    ]
    result = play(["type", "q", "x"], ["reply", 200, {"query": "x", "papers": papers}], ["submit", "search"])
    first, second, third, fourth = result["shown"]["results"]["html"].split('<li class="paper"')[1:]
    assert "<span>The Lancet &lt;b&gt;</span>" in first and '<span class="pill">article</span>' not in first
    assert '<span class="pill">book chapter</span>' in second and '<span class="pill" title="Language of the paper">de</span>' in second
    assert "<span>bioRxiv</span>" in third and '<span class="pill">&lt;i&gt;preprint</span>' in third and "Language of the paper" not in third
    assert "Language of the paper" not in first + fourth and "undefined" not in fourth and "null" not in fourth


def test_a_result_with_no_abstract_says_so_and_offers_nothing_to_expand(play):
    papers = [{**LIVE_PAPERS[0], "abstract": ""}, LIVE_PAPERS[1]]
    result = play(["type", "q", "x"], ["reply", 200, {"query": "x", "papers": papers}], ["submit", "search"])
    without, with_one = result["shown"]["results"]["html"].split('<li class="paper"')[1:]
    assert "The sources have no abstract for this paper." in without and "data-toggle-abstract" not in without and "data-abstract" not in without
    assert '<p class="abstract" id="abstract-2" data-abstract>Text.</p>' in with_one
    assert '<button type="button" class="expand-hint" data-toggle-abstract aria-expanded="false" aria-controls="abstract-2">Show full abstract</button>' in with_one


def test_the_page_names_its_controls_for_a_screen_reader(play):
    html = page()
    assert re.search(r'<input id="q"[^>]*aria-label="[^"]+"', html)
    assert '<div id="status" aria-live="polite"></div>' in html
    assert re.search(r'<button type="button" id="toggleFilters"[^>]*aria-expanded="true" aria-controls="filterDrawer"', html)
    assert re.search(r'<button type="button" id="toggleKey"[^>]*aria-expanded="false" aria-controls="keyDrawer"', html)
    assert 'id="filterDrawer"' in html and 'id="keyDrawer"' in html

    closed = play(["click", "toggleFilters"], ["click", "toggleKey"])
    assert closed["shown"]["toggleFilters"]["attributes"] == {"aria-expanded": "false"} and closed["shown"]["filterDrawer"]["drawerClosed"]
    assert closed["shown"]["toggleKey"]["attributes"] == {"aria-expanded": "true"} and not closed["shown"]["keyDrawer"]["drawerClosed"]
    reopened = play(["click", "toggleFilters"], ["click", "toggleFilters"], ["click", "toggleKey"], ["type", "apiKey", KEY], ["click", "saveKey"])
    assert reopened["shown"]["toggleFilters"]["attributes"] == {"aria-expanded": "true"}
    assert reopened["shown"]["toggleKey"]["attributes"] == {"aria-expanded": "false"}  # saving a key closes its drawer
    refused = play(["type", "q", "x"], ["reply", 401, {"detail": "That key was refused."}], ["submit", "ask"])
    assert refused["shown"]["toggleKey"]["attributes"] == {"aria-expanded": "true"} and not refused["shown"]["keyDrawer"]["drawerClosed"]

    chips = play(["change", "minYear", "2015"], ["change", "minCitations", "50"])["shown"]["activeChips"]["html"]
    assert 'aria-label="Remove filter: Year ≥ 2015"' in chips and 'aria-label="Remove filter: Citations ≥ 50"' in chips


def test_the_live_search_cannot_outlast_the_pages_patience():
    """Both sources timing out is the slowest a live search gets before ranking; the page must still be waiting."""
    from papertrail import live

    search_timeout = int(re.search(r"const SEARCH_TIMEOUT_MS = (\d+);", page_script()).group(1)) / 1000
    assert live.OPENALEX_SECONDS + 1 + live.SEMANTIC_SCHOLAR_SECONDS < search_timeout / 2
