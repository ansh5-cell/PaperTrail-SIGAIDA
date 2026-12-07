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


# The first steps of a scenario that asks: without a key or a passcode the page sends nothing
KEYED = (["type", "apiKey", KEY], ["click", "saveKey"])
NEEDS_KEY = "To get a written answer, add your Claude or OpenAI key, or the owner passcode. Search works without one."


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
    assert script.count("tab.get(STORE.passcode)") == 1  # in savedPasscode, which the state label, the check before asking and askHeaders call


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


def test_forget_my_key_empties_the_tab_and_the_next_ask_is_not_sent(play):
    result = play(
        ["type", "apiKey", KEY],
        ["key", "apiKey", "Enter"],
        ["click", "forgetKey"],
        ["type", "q", "what helps?"],
        ["submit", "ask"],
    )
    assert "papertrail.key" not in result["session"] and "papertrail.keyProvider" not in result["session"]
    assert "papertrail.passcode" not in result["session"]
    assert KEY not in json.dumps(result["session"])
    assert asks(result) == []
    assert result["shown"]["forgetKey"]["hidden"] is True
    assert result["shown"]["keyState"]["text"] == "No key yet"
    # What to do is said, and the drawer opens so a key can be added
    assert NEEDS_KEY in result["shown"]["status"]["html"]
    assert result["shown"]["keyDrawer"]["drawerClosed"] is False


def test_asking_without_a_key_sends_nothing_keeps_the_papers_and_says_what_to_do(play):
    """Ask with no key showed a bare "Error 401" and cleared the results that a search had just found."""
    result = play(
        ["type", "q", "what helps?"],
        ["reply", 200, {"query": "what helps?", "papers": PAPERS}],
        ["submit", "search"],
        ["snapshot"],
        ["submit", "ask"],
    )
    (found,) = result["snapshots"]
    assert asks(result) == [] and len(result["requests"]) == 2  # /topics and the search
    assert result["shown"]["results"]["html"] == found["results"] and "Paper 1" in found["results"]
    assert result["shown"]["status"]["html"] == f'<div class="notice" role="status">{NEEDS_KEY}</div>'
    assert "error-banner" not in result["shown"]["status"]["html"]
    assert result["shown"]["keyDrawer"]["drawerClosed"] is False and result["shown"]["toggleKey"]["attributes"] == {"aria-expanded": "true"}
    assert f'const NEEDS_KEY = "{NEEDS_KEY}";' in page()


def test_pressing_enter_searches_and_search_is_the_first_and_the_primary_button(play):
    """Both buttons submit the form. Ask came first, so Enter asked, and Tab reached Ask before Search."""
    form = page()[page().index('<form id="form">') : page().index("</form>")]
    buttons = re.findall(r'<button type="submit" class="(\w+)" data-mode="(\w+)">', form)
    assert buttons == [("primary", "search"), ("secondary", "ask")]  # a form's first submit button is the one Enter presses
    assert "tabindex" not in form

    result = play(["type", "q", "do statins work?"], ["reply", 200, {"query": "x", "papers": PAPERS}], ["submit", None])  # Enter: no button was pressed
    assert [request["url"] for request in result["requests"] if not request["url"].startswith("/topics")] == ["/search?q=do+statins+work%3F&k=5"]


def test_the_ask_button_has_a_still_icon():
    """Eight short lines around a centre read as a spinner, on a button that wasn't doing anything."""
    form = page()[page().index('<form id="form">') : page().index("</form>")]
    ask = form[form.index('data-mode="ask"') :]
    assert "<svg" in ask and "M12 3v3m0 12v3" not in page()
    assert "animation" not in ask and "<animate" not in page()


def test_a_failed_answer_leaves_the_papers_it_was_to_be_written_from(play):
    result = play(
        *KEYED,
        ["type", "q", "what helps?"],
        ["reply", 200, {"query": "what helps?", "papers": PAPERS}],
        ["submit", "search"],
        ["snapshot"],
        ["reply", 502, {"detail": "Claude could not be reached."}],
        ["submit", "ask"],
        ["snapshot"],
        ["type", "q", "something else"],
        ["submit", "ask"],
    )
    found, failed = result["snapshots"]
    assert failed["results"] == found["results"] and "Claude could not be reached." in failed["status"]
    # A different question has no papers of its own on screen to go back to
    assert result["shown"]["results"]["html"] == "" and "Claude could not be reached." in result["shown"]["status"]["html"]


def test_a_failed_search_shows_no_papers_from_the_search_before(play):
    result = play(
        ["type", "q", "x"], ["reply", 200, {"query": "x", "papers": PAPERS}], ["submit", "search"],
        ["reply", 502, {"detail": "The paper sources couldn't be reached."}], ["submit", "search"],
    )  # fmt: skip
    assert result["shown"]["results"]["html"] == "" and "error-banner" in result["shown"]["status"]["html"]


def test_switching_provider_drops_a_key_saved_for_the_other_one(play):
    """A Claude key must never be sent under OpenAI's name, or the other way round."""
    result = play(
        ["type", "apiKey", KEY],
        ["click", "saveKey"],
        ["change", "provider", "openai"],
        ["type", "q", "what helps?"],
        ["submit", "ask"],
        ["change", "provider", "anthropic"],
        ["submit", "ask"],
    )
    assert asks(result) == []  # gone, not hidden: there is nothing to ask with under either name
    assert KEY not in json.dumps(result["requests"])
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
    (with_passcode,) = asks(result)  # once forgotten there is nothing to ask with, and nothing is sent
    assert with_passcode["headers"] == {"Content-Type": "application/json", "X-Provider": "anthropic", "X-Owner-Passcode": PASSCODE}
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
    (only,) = asks(result)
    assert only["headers"]["X-Api-Key"] == KEY and NEEDS_KEY in result["shown"]["status"]["html"]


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
        (418, "not json", "The server answered with an error (418). Try again in a minute.", False),
        # A preview address behind its host's sign-in answers 401 itself, with nothing of the app's: not a question of keys
        (401, {"message": "Protected by Vercel Authentication", "error": {"code": "401"}}, "protected by its host", False),
        (401, "not json", "If it is a preview link, use the public address.", False),
        (403, "not json", "protected by its host", False),
        (200, {"unexpected": "shape"}, "couldn&#39;t read", False),
    ],
)
def test_error_states_render_as_text(play, status, body, shown, opens_drawer):
    result = play(*KEYED, ["type", "q", "x"], ["reply", status, body], ["submit", "ask"])
    banner = result["shown"]["status"]["html"]
    assert shown in banner and "<img" not in banner and "[object Object]" not in banner
    assert result["shown"]["results"]["html"] == "" and not re.search(r"Error \d", banner)
    assert result["shown"]["keyDrawer"]["drawerClosed"] is (not opens_drawer)


@pytest.mark.parametrize("provider", ["anthropic", "openai", None, "evil<b>"])
def test_citations_link_to_the_right_cards_whoever_answered(play, provider):
    answer = "First [1]. Both [2][3]. Out of range [4] and [0]. Not a citation: x[12]."
    result = play(
        *KEYED,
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
        *KEYED,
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
        *KEYED,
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
    result = play(*KEYED, ["type", "q", "x"], ["reply", "hang"], ["start", mode], ["advance", limit - 1000], ["snapshot"], ["advance", 2000], ["snapshot"])
    assert "error-banner" not in result["snapshots"][0]["status"]  # not yet
    assert message in result["snapshots"][1]["status"] and "aborted" not in result["snapshots"][1]["status"]
    assert result["snapshots"][1]["results"] == ""  # the loading cards are gone
    assert result["timersLeft"] == 0


def test_a_request_that_cannot_reach_the_server_says_so(play):
    result = play(*KEYED, ["type", "q", "x"], ["reply", "network"], ["submit", "ask"])
    banner = result["shown"]["status"]["html"]
    assert "Couldn&#39;t reach the server." in banner and "Failed to fetch" not in banner
    assert result["shown"]["results"]["html"] == ""
    assert result["timersLeft"] == 0


def test_a_quick_answer_leaves_no_note_and_no_timer_behind(play):
    result = play(
        *KEYED,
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
SETTINGS_CHANGED = '<div class="notice" role="status" data-stale>The settings changed. Press Search to see results for them.</div>'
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
        ("LLMs &amp; RAG", "LLMs &amp; RAG · 190 passages"),  # "chunks" is the indexer's word, not a reader's
    ]
    # A topic with nothing in it yet can be seen and not picked
    assert '<option value="Robotics &amp; Embodied AI" disabled>Robotics &amp; Embodied AI · coming soon</option>' in result["shown"]["topic"]["html"]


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
        ("LLMs & RAG", "No matching papers found", "or switch Search in to All research"),
    ],
)
@pytest.mark.parametrize("mode", ["search", "ask"])
def test_finding_nothing_says_what_fits_the_scope(play, mode, topic, heading, advice):
    reply = {"query": "x", "papers": []} if mode == "search" else {"answer": "Nothing to answer from.", "papers": [], "cited": []}
    result = play(*KEYED, ["type", "q", "x"], ["change", "topic", topic], ["reply", 200, reply], ["submit", mode])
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
        ("search", {"query": "x", "papers": LIVE_PAPERS}, "2 papers."),
        ("search", {"query": "x", "papers": LIVE_PAPERS[:1]}, "1 paper."),
        ("search", {"query": "x", "papers": LIVE_PAPERS * 3}, "Top 6 papers."),
        ("search", {"query": "x", "papers": []}, "No papers found."),
        ("ask", {"answer": "Fine [1].", "papers": LIVE_PAPERS, "cited": [1], "provider": "openai"}, "Answer ready. 2 papers."),
    ],
)
def test_a_screen_reader_is_told_when_the_results_are_in_and_how_many(play, mode, reply, said):
    """The results replace loading cards in a region that isn't announced, so nothing said the search had finished."""
    result = play(*KEYED, ["type", "q", "x"], ["reply", 200, reply], ["submit", mode])
    assert result["shown"]["status"]["html"] == f'<span class="visually-hidden">{said}</span>'
    assert re.search(r'<div id="status" aria-live="polite">', page()) and ".visually-hidden {" in page()


def test_each_drawer_has_a_role_for_its_label_to_belong_to():
    """aria-label on a plain div is not announced."""
    assert '<div class="filter-drawer hidden" id="filterDrawer" role="group" aria-label="Search filters">' in page()
    assert 'id="keyDrawer" role="group" aria-label="API key for answers">' in page()


def test_the_empty_state_is_for_the_scope_that_was_searched_not_the_one_picked_since(play):
    result = play(
        ["type", "q", "x"], ["change", "topic", "All research"], ["reply", 200, {"query": "x", "papers": []}],
        ["start", "search"],
        ["change", "topic", "LLMs & RAG"],  # while the reply is on its way
    )  # fmt: skip
    assert "<strong>No close matches</strong>" in result["shown"]["results"]["html"]


def options(html: str) -> list[str]:
    return re.findall(r'<option value="([^"]*)"', html)


def test_arxiv_can_only_be_picked_as_a_source_while_a_collection_is_searched(play):
    """The server refuses source=arxiv for a live search. The page doesn't offer what would be refused."""
    source = re.search(r'<select id="source">(.*?)</select>', page(), re.DOTALL).group(1)
    assert options(source) == ["", "openalex"]  # the page starts on all research

    result = play(["topics", TOPICS], ["reload"])
    assert options(result["shown"]["source"]["html"]) == ["", "openalex"]

    result = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"])
    assert options(result["shown"]["source"]["html"]) == ["", "arxiv", "openalex", "semantic_scholar"]

    result = play(
        ["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "source", "arxiv"], ["change", "minYear", "2020"],
        ["change", "topic", "All research"],
        ["type", "q", "x"], ["submit", "search"],
    )  # fmt: skip
    assert "arxiv" not in options(result["shown"]["source"]["html"]) and result["shown"]["source"]["value"] == ""
    assert "Source" not in result["shown"]["activeChips"]["html"] and "2020" in result["shown"]["activeChips"]["html"]
    assert result["requests"][-1]["url"] == "/search?q=x&k=5&topic=All+research&min_year=2020"

    result = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "source", "openalex"], ["change", "topic", "All research"])
    assert result["shown"]["source"]["value"] == "openalex"  # a choice that still means something is kept


SECTIONED = [
    TOPICS[0],
    {"topic": "LLMs & RAG", "collection": "papers", "count": 190, "sections": ["abstract"]},
    {"topic": "AI Agents & Reasoning", "collection": "papers_ai_agents_reasoning", "count": 512, "sections": ["abstract", "experimental setup", "method", "results"]},
]


def test_only_the_sections_a_scope_can_match_are_offered(play):
    """Results could be picked under All research, and under a topic whose index holds abstracts only: either found nothing."""
    section = re.search(r'<select id="section">(.*?)</select>', page(), re.DOTALL).group(1)
    assert options(section) == ["", "abstract"] and "optgroup" not in page()  # the page starts on all research

    live = play(["topics", SECTIONED], ["reload"])
    assert options(live["shown"]["section"]["html"]) == ["", "abstract"]

    abstracts_only = play(["topics", SECTIONED], ["reload"], ["change", "topic", "LLMs & RAG"])
    assert options(abstracts_only["shown"]["section"]["html"]) == ["", "abstract"]

    read_in_full = play(["topics", SECTIONED], ["reload"], ["change", "topic", "AI Agents & Reasoning"])
    assert options(read_in_full["shown"]["section"]["html"]) == ["", "abstract", "experimental setup", "method", "results"]
    assert '<option value="experimental setup">Experimental setup</option>' in read_in_full["shown"]["section"]["html"]


def test_a_section_that_the_new_scope_cannot_match_is_dropped_with_its_chip(play):
    result = play(
        ["topics", SECTIONED], ["reload"], ["change", "topic", "AI Agents & Reasoning"], ["change", "section", "results"], ["change", "minYear", "2020"],
        ["change", "topic", "LLMs & RAG"],
        ["type", "q", "x"], ["submit", "search"],
    )  # fmt: skip
    assert result["shown"]["section"]["value"] == ""
    assert "Section" not in result["shown"]["activeChips"]["html"] and "2020" in result["shown"]["activeChips"]["html"]
    assert result["requests"][-1]["url"] == "/search?q=x&k=5&topic=LLMs+%26+RAG&min_year=2020"

    kept = play(["topics", SECTIONED], ["reload"], ["change", "topic", "AI Agents & Reasoning"], ["change", "section", "abstract"], ["change", "topic", "All research"])
    assert kept["shown"]["section"]["value"] == "abstract"  # a choice that still means something is kept


def test_a_topic_whose_sections_the_server_does_not_list_is_offered_the_usual_ones(play):
    result = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"])
    assert options(result["shown"]["section"]["html"]) == ["", "abstract", "introduction", "methodology", "experiments", "results", "limitations", "conclusion"]


def test_a_section_name_that_is_not_plain_words_is_not_offered(play):
    hostile = [TOPICS[0], {"topic": "X", "collection": "papers_x", "count": 3, "sections": ["abstract", '"><img src=x onerror=alert(1)>', 7, "Results", "x" * 41, "related work"]}]
    result = play(["topics", hostile], ["reload"], ["change", "topic", "X"])
    assert options(result["shown"]["section"]["html"]) == ["", "abstract", "related work"]
    assert "<img" not in result["shown"]["section"]["html"]


def test_a_curated_topic_says_that_it_is_a_fixed_set_of_papers(play):
    assert '<p class="scope-hint" id="scopeHint" hidden></p>' in page()

    live = play(["topics", TOPICS], ["reload"])
    assert live["shown"]["scopeHint"]["hidden"] is True and live["shown"]["scopeHint"]["text"] == ""

    curated = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"])
    assert curated["shown"]["scopeHint"]["hidden"] is False
    assert curated["shown"]["scopeHint"]["text"] == "Searching a fixed set of papers on LLMs & RAG. Switch to All research for any field."

    back = play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "topic", "All research"])
    assert back["shown"]["scopeHint"]["hidden"] is True


def test_the_filters_start_closed_and_their_button_counts_the_ones_at_work(play):
    """The open panel was the first thing on the page. Closed, nothing said that a filter was set."""
    assert '<span id="filtersLabel">Filters</span>' in page()

    result = play(["change", "minYear", "2015"], ["change", "source", "openalex"])
    assert result["shown"]["filterDrawer"]["drawerClosed"] is True
    assert result["shown"]["filtersLabel"]["text"] == "Filters · 2"

    cleared = play(["change", "minYear", "2015"], ["click", "resetFilters"])
    assert cleared["shown"]["filtersLabel"]["text"] == "Filters"


@pytest.mark.parametrize("change", [["change", "topic", "LLMs & RAG"], ["change", "maxYear", "1989"], ["change", "source", "openalex"], ["click", "resetFilters"]])
@pytest.mark.parametrize("papers", [[], LIVE_PAPERS])
def test_what_is_on_screen_goes_when_the_scope_or_a_filter_changes(play, change, papers):
    """After "No matches", switching scope still showed the advice for the old one; a max year of 1989 left the 2025 papers up."""
    result = play(["topics", TOPICS], ["reload"], ["type", "q", "x"], ["reply", 200, {"query": "x", "papers": papers}], ["submit", "search"], ["snapshot"], change)
    (before,) = result["snapshots"]
    assert before["results"] != ""
    assert result["shown"]["results"]["html"] == ""
    assert result["shown"]["status"]["html"] == SETTINGS_CHANGED
    assert len([request for request in result["requests"] if request["url"].startswith("/search")]) == 1  # nothing is searched until Search is pressed


EVERY_SETTING = [
    ["change", "minYear", "2015"], ["change", "maxYear", "1989"], ["change", "minCitations", "50"], ["change", "source", "openalex"],
    ["change", "section", "abstract"], ["change", "topic", "LLMs & RAG"], ["click", "resetFilters"],
]  # fmt: skip


@pytest.mark.parametrize("first", EVERY_SETTING)
@pytest.mark.parametrize("second", EVERY_SETTING)
def test_a_second_change_does_not_take_the_notice_away(play, first, second):
    """The notice went up for the first change and vanished at the next: the results were gone and nothing said why."""
    result = play(["topics", TOPICS], ["reload"], ["type", "q", "x"], ["reply", 200, {"query": "x", "papers": LIVE_PAPERS}], ["submit", "search"], first, second)
    assert result["shown"]["results"]["html"] == ""
    assert result["shown"]["status"]["html"] == SETTINGS_CHANGED


def test_semantic_scholar_is_a_source_under_all_research_only_when_the_server_lists_it(play):
    """It is switched off on the server unless asked for: a source that is never asked can only find nothing."""
    assert "semantic_scholar" not in options(play(["topics", TOPICS], ["reload"])["shown"]["source"]["html"])

    both = [{**TOPICS[0], "sources": ["openalex", "semantic_scholar"]}, *TOPICS[1:]]
    assert options(play(["topics", both], ["reload"])["shown"]["source"]["html"]) == ["", "openalex", "semantic_scholar"]

    only = [{**TOPICS[0], "sources": ["openalex"]}, *TOPICS[1:]]
    picked_in_a_collection = play(["topics", only], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "source", "semantic_scholar"], ["change", "topic", "All research"])
    assert picked_in_a_collection["shown"]["source"]["value"] == "" and "Semantic" not in picked_in_a_collection["shown"]["activeChips"]["html"]
    assert "Semantic Scholar" not in page().split("<script>")[0].split('id="source"')[1].split("</select>")[0]


def test_a_chip_names_a_source_or_a_section_the_way_its_list_does(play):
    """The chip said "Source semantic_scholar": the value that is sent, not the label that was picked."""
    chips = play(
        ["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "source", "semantic_scholar"], ["change", "section", "methodology"]
    )["shown"]["activeChips"]["html"]  # fmt: skip
    assert "Source: Semantic Scholar " in chips and "Section: Methodology " in chips
    assert 'aria-label="Remove filter: Source: Semantic Scholar"' in chips
    assert "semantic_scholar" not in chips and "methodology" not in chips

    assert "Source: arXiv " in play(["topics", TOPICS], ["reload"], ["change", "topic", "LLMs & RAG"], ["change", "source", "arxiv"])["shown"]["activeChips"]["html"]


def test_changing_a_setting_with_nothing_on_screen_says_nothing(play):
    result = play(["topics", TOPICS], ["reload"], ["change", "minYear", "2015"], ["change", "topic", "LLMs & RAG"])
    assert result["shown"]["status"]["html"] == "" and result["shown"]["results"]["html"] == ""

    after_error = play(["type", "q", "x"], ["reply", 502, {"detail": "The paper sources couldn't be reached."}], ["submit", "search"], ["change", "minYear", "2015"])
    assert after_error["shown"]["status"]["html"] == ""  # the error was for the old settings too


def test_a_setting_changed_while_a_search_is_on_its_way_does_not_clear_it(play):
    result = play(["type", "q", "x"], ["reply", "hang"], ["start", "search"], ["change", "minYear", "2015"], ["snapshot"])
    assert "skeleton" in result["snapshots"][0]["results"]


def test_the_results_are_headed_by_how_many_there_are_and_five_are_the_top_five(play):
    """"5 papers found." read as "there are five", when five is all the page asks for."""
    five = play(["type", "q", "x"], ["reply", 200, {"query": "x", "papers": (LIVE_PAPERS * 3)[:5]}], ["submit", "search"])
    assert '<h2 class="section-title">Top 5 papers</h2>' in five["shown"]["results"]["html"]
    three = play(["type", "q", "x"], ["reply", 200, {"query": "x", "papers": PAPERS}], ["submit", "search"])
    assert '<h2 class="section-title">3 papers</h2>' in three["shown"]["results"]["html"]
    assert "found" not in five["shown"]["results"]["html"] + three["shown"]["results"]["html"]


def test_on_a_phone_the_badges_go_under_the_title_and_nothing_is_wider_than_the_screen():
    css = page().split("<style>")[1].split("</style>")[0]
    narrow = css[css.index("@media (max-width: 640px) {\n    .paper-top") :]
    assert "flex-direction: column" in narrow[: narrow.index("}")]
    assert "overflow-x: clip" in css and "overflow-wrap: anywhere" in css


def test_the_page_says_where_the_curated_topics_are_and_that_english_finds_the_most():
    hero = page()[page().index('<div class="hero">') : page().index('<form id="form">')]
    assert "choose a curated topic from Search in at the top" in hero and "pick a curated collection above" not in page()
    assert "Questions in English find the most." in hero


def test_a_topic_count_that_is_not_a_number_is_not_written_into_the_page(play):
    hostile = [{"topic": "All research", "collection": None, "count": None, "live": True}, {"topic": "X", "collection": "papers_x", "count": "5<img src=x onerror=alert(1)>"}, {"topic": "Y", "collection": "papers_y", "count": "12"}]
    result = play(["topics", hostile], ["reload"])
    picker = result["shown"]["topic"]["html"]
    assert "<img" not in picker and "onerror" not in picker
    assert ">X · coming soon<" in picker and ">Y · 12 passages<" in picker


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
    assert "<span>The Lancet &lt;b&gt;</span>" in first and '<span class="pill">article</span>' in first  # every live result says what kind of work it is
    assert '<span class="pill">book chapter</span>' in second and '<span class="pill" title="Language of the paper">de</span>' in second
    assert "<span>bioRxiv</span>" in third and '<span class="pill">&lt;i&gt;preprint</span>' in third and "Language of the paper" not in third
    assert "Language of the paper" not in first + fourth and "undefined" not in fourth and "null" not in fourth
    # A collection's paper has no kind to show, and one only arXiv found has no venue or citation count: it says what it is
    assert fourth.count('class="pill') == 2 and "<span>arXiv preprint</span>" in fourth and "citations" not in fourth
    assert '<span class="meta-sep">•</span></div>' not in fourth and '<div class="meta"><span class="meta-sep">' not in fourth


def test_a_result_with_no_abstract_says_so_and_offers_nothing_to_expand(play):
    papers = [{**LIVE_PAPERS[0], "abstract": ""}, LIVE_PAPERS[1]]
    result = play(["type", "q", "x"], ["reply", 200, {"query": "x", "papers": papers}], ["submit", "search"])
    without, with_one = result["shown"]["results"]["html"].split('<li class="paper"')[1:]
    assert '<p class="no-abstract">No abstract available.</p>' in without and "data-toggle-abstract" not in without and "data-abstract" not in without
    assert ">abstract</span>" not in without and ">abstract</span>" in with_one  # no "abstract" badge on a paper that has none
    assert '<p class="abstract" id="abstract-2" data-abstract>Text.</p>' in with_one
    assert '<button type="button" class="expand-hint" data-toggle-abstract aria-expanded="false" aria-controls="abstract-2">Show full abstract</button>' in with_one


def test_the_page_names_its_controls_for_a_screen_reader(play):
    html = page()
    assert re.search(r'<input id="q"[^>]*aria-label="[^"]+"', html)
    assert '<div id="status" aria-live="polite"></div>' in html
    assert re.search(r'<button type="button" id="toggleFilters"[^>]*aria-expanded="false" aria-controls="filterDrawer"', html)  # closed until asked for
    assert re.search(r'<button type="button" id="toggleKey"[^>]*aria-expanded="false" aria-controls="keyDrawer"', html)
    assert 'id="filterDrawer"' in html and 'id="keyDrawer"' in html

    opened = play(["click", "toggleFilters"], ["click", "toggleKey"])
    assert opened["shown"]["toggleFilters"]["attributes"] == {"aria-expanded": "true"} and not opened["shown"]["filterDrawer"]["drawerClosed"]
    assert opened["shown"]["toggleKey"]["attributes"] == {"aria-expanded": "true"} and not opened["shown"]["keyDrawer"]["drawerClosed"]
    closed_again = play(["click", "toggleFilters"], ["click", "toggleFilters"], ["click", "toggleKey"], ["type", "apiKey", KEY], ["click", "saveKey"])
    assert closed_again["shown"]["toggleFilters"]["attributes"] == {"aria-expanded": "false"} and closed_again["shown"]["filterDrawer"]["drawerClosed"]
    assert closed_again["shown"]["toggleKey"]["attributes"] == {"aria-expanded": "false"}  # saving a key closes its drawer
    refused = play(*KEYED, ["type", "q", "x"], ["reply", 401, {"detail": "That key was refused."}], ["submit", "ask"])
    assert refused["shown"]["toggleKey"]["attributes"] == {"aria-expanded": "true"} and not refused["shown"]["keyDrawer"]["drawerClosed"]

    chips = play(["change", "minYear", "2015"], ["change", "minCitations", "50"])["shown"]["activeChips"]["html"]
    assert 'aria-label="Remove filter: Year ≥ 2015"' in chips and 'aria-label="Remove filter: Citations ≥ 50"' in chips


def test_the_live_search_cannot_outlast_the_pages_patience():
    """Both sources timing out is the slowest a live search gets before ranking; the page must still be waiting."""
    from papertrail import live

    search_timeout = int(re.search(r"const SEARCH_TIMEOUT_MS = (\d+);", page_script()).group(1)) / 1000
    assert live.OPENALEX_SECONDS + 1 + live.SEMANTIC_SCHOLAR_SECONDS < search_timeout / 2


# --- "Also search": arXiv and Semantic Scholar, when ticked -----------------------------------------

ALLOWS_BOTH = [{**TOPICS[0], "sources": ["openalex"], "optional_sources": ["arxiv", "semantic_scholar"]}, *TOPICS[1:]]


def test_the_page_says_where_papers_are_looked_up_in_the_owners_words():
    said = re.search(r'<div class="hero">.*?<p>(.*?)</p>', page(), re.DOTALL).group(1)
    assert said == (
        "Ask about any field. Papers are looked up live on arXiv, OpenAlex, and Semantic Scholar and ranked by how well they answer, "
        "or choose a curated topic from Search in at the top. Claude or OpenAI can write a cited answer from them. Questions in English find the most."
    )


def test_also_search_has_a_box_for_arxiv_and_one_for_semantic_scholar_both_unticked_with_a_hint_each():
    control = re.search(r'<fieldset class="also-search" id="alsoSearch">(.*?)</fieldset>', page(), re.DOTALL).group(1)
    assert "<legend>Also search</legend>" in control
    boxes = re.findall(r'<label id="(\w+)"><input type="checkbox" id="(\w+)"> ([\w ]+) <span class="also-hint">\(may add a few seconds\)</span></label>', control)
    assert boxes == [("alsoArxivBox", "alsoArxiv", "arXiv"), ("alsoSemanticScholarBox", "alsoSemanticScholar", "Semantic Scholar")]
    assert "checked" not in control


def test_a_search_names_only_the_sources_that_are_ticked(play):
    result = play(
        ["topics", ALLOWS_BOTH], ["reload"], ["type", "q", "x"], ["submit", "search"],
        ["tick", "alsoArxiv", True], ["submit", "search"],
        ["tick", "alsoSemanticScholar", True], ["submit", "ask"], ["submit", "search"],
        ["tick", "alsoArxiv", False], ["submit", "search"],
    )  # fmt: skip
    asked = [r for r in result["requests"] if not r["url"].startswith("/topics")]
    assert [r["url"] for r in asked if r["method"] == "GET"] == [
        "/search?q=x&k=5",
        "/search?q=x&k=5&arxiv=1",
        "/search?q=x&k=5&arxiv=1&semantic_scholar=1",
        "/search?q=x&k=5&semantic_scholar=1",
    ]


def test_asking_sends_the_ticked_sources_in_the_body(play):
    result = play(["topics", ALLOWS_BOTH], ["reload"], ["type", "passcode", "p"], ["click", "savePasscode"], ["type", "q", "x"], ["tick", "alsoArxiv", True], ["submit", "ask"])
    (ask,) = [r for r in result["requests"] if r["method"] == "POST"]
    assert json.loads(ask["body"]) == {"q": "x", "k": 5, "arxiv": 1}


def test_the_boxes_are_only_shown_for_all_research_and_a_collection_is_not_sent_them(play):
    result = play(["topics", ALLOWS_BOTH], ["reload"])
    assert result["shown"]["alsoSearch"]["hidden"] is False

    result = play(["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True], ["change", "topic", "LLMs & RAG"], ["type", "q", "x"], ["submit", "search"])
    assert result["shown"]["alsoSearch"]["hidden"] is True
    assert result["requests"][-1]["url"] == "/search?q=x&k=5&topic=LLMs+%26+RAG"

    back = play(["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True], ["change", "topic", "LLMs & RAG"], ["change", "topic", "All research"])
    assert back["shown"]["alsoSearch"]["hidden"] is False and back["shown"]["alsoArxiv"]["checked"] is True


def test_what_is_ticked_is_remembered_for_the_tab_and_nowhere_else(play):
    result = play(["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True], ["reload"], ["type", "q", "x"], ["submit", "search"])
    assert result["shown"]["alsoArxiv"]["checked"] is True and result["shown"]["alsoSemanticScholar"]["checked"] is False
    assert result["requests"][-1]["url"].endswith("&arxiv=1")
    assert result["session"]["papertrail.also"] == "arxiv" and result["local"] == {}

    unticked = play(["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True], ["tick", "alsoArxiv", False], ["reload"])
    assert unticked["shown"]["alsoArxiv"]["checked"] is False


def test_the_boxes_still_work_where_the_tab_cannot_store_anything(play):
    result = play(["storage", "throws"], ["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True], ["type", "q", "x"], ["submit", "search"])
    assert result["requests"][-1]["url"].endswith("&arxiv=1")


def test_a_source_the_server_does_not_allow_has_no_box_and_is_never_sent(play):
    """LIVE_ARXIV=0 or LIVE_SEMANTIC_SCHOLAR=0 on the server. A box that could only be refused isn't shown, even if it was ticked before."""
    only_arxiv = [{**ALLOWS_BOTH[0], "optional_sources": ["arxiv"]}, *TOPICS[1:]]
    result = play(
        ["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoSemanticScholar", True], ["tick", "alsoArxiv", True],
        ["topics", only_arxiv], ["reload"], ["type", "q", "x"], ["submit", "search"],
    )  # fmt: skip
    assert result["shown"]["alsoSemanticScholarBox"]["hidden"] is True and result["shown"]["alsoArxivBox"]["hidden"] is False
    assert result["shown"]["alsoSearch"]["hidden"] is False
    assert result["requests"][-1]["url"] == "/search?q=x&k=5&arxiv=1"
    assert options(result["shown"]["source"]["html"]) == ["", "arxiv", "openalex"]

    neither = [{**ALLOWS_BOTH[0], "optional_sources": []}, *TOPICS[1:]]
    assert play(["topics", neither], ["reload"])["shown"]["alsoSearch"]["hidden"] is True


def test_the_source_filter_offers_arxiv_and_semantic_scholar_under_all_research_only_while_they_are_ticked(play):
    start = play(["topics", ALLOWS_BOTH], ["reload"])
    assert options(start["shown"]["source"]["html"]) == ["", "openalex"]

    ticked = play(["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True])
    assert options(ticked["shown"]["source"]["html"]) == ["", "arxiv", "openalex"]

    both = play(["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True], ["tick", "alsoSemanticScholar", True], ["change", "source", "arxiv"])
    assert options(both["shown"]["source"]["html"]) == ["", "arxiv", "openalex", "semantic_scholar"]
    assert "Source: arXiv " in both["shown"]["activeChips"]["html"]

    # Unticking a source takes a filter for it away: the server would refuse the pair
    unticked = play(["topics", ALLOWS_BOTH], ["reload"], ["tick", "alsoArxiv", True], ["change", "source", "arxiv"], ["tick", "alsoArxiv", False])
    assert unticked["shown"]["source"]["value"] == "" and unticked["shown"]["activeChips"]["html"] == ""


def test_ticking_a_box_clears_results_that_were_found_without_it(play):
    result = play(
        ["topics", ALLOWS_BOTH], ["reload"], ["type", "q", "x"], ["reply", 200, {"query": "x", "papers": LIVE_PAPERS}], ["submit", "search"],
        ["tick", "alsoArxiv", True],
    )  # fmt: skip
    assert result["shown"]["results"]["html"] == "" and result["shown"]["status"]["html"] == SETTINGS_CHANGED


def test_results_that_lack_a_ticked_source_say_so_above_the_papers(play):
    note = "arXiv was busy, so these results are from OpenAlex. Try again in a few seconds."
    result = play(
        ["topics", ALLOWS_BOTH], ["reload"], ["type", "q", "x"], ["tick", "alsoArxiv", True],
        ["reply", 200, {"query": "x", "papers": LIVE_PAPERS, "note": note + "<img src=x>"}], ["submit", "search"],
    )  # fmt: skip
    shown = result["shown"]["results"]["html"]
    assert f'<div class="notice source-note" role="status">{note}&lt;img src=x&gt;</div>' in shown
    assert shown.index("source-note") < shown.index("Found by both")

    without = play(["topics", ALLOWS_BOTH], ["reload"], ["type", "q", "x"], ["reply", 200, {"query": "x", "papers": LIVE_PAPERS}], ["submit", "search"])
    assert "source-note" not in without["shown"]["results"]["html"]
