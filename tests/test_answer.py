from types import SimpleNamespace

import pytest

from papertrail import answer as answer_module
from papertrail.answer import AnswerError, answer, cited_numbers, format_papers

PAPERS = [
    {"title": "Paper One", "year": 2024, "authors": [f"Author {i}" for i in range(7)], "abstract": "First."},
    {"title": "Paper Two", "year": None, "authors": [], "abstract": "Second."},
]


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def fake_client(response):
    messages = FakeMessages(response)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


@pytest.fixture
def with_key_and_papers(monkeypatch):
    monkeypatch.setattr(answer_module, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(answer_module, "search", lambda question, k: PAPERS[:k])


def test_format_papers_numbers_sources_and_truncates_authors():
    text = format_papers(PAPERS)
    assert text.startswith("[1] Paper One (2024)")
    assert "Author 4 et al." in text and "Author 5" not in text
    assert "[2] Paper Two (None)" in text


class NoCredentialsMessages:
    """What the SDK does when it finds no key, no token, and no `ant auth login` profile."""

    def create(self, **kwargs):
        raise TypeError("Could not resolve authentication method. Expected one of api_key, auth_token, ...")


def no_credentials_client():
    return SimpleNamespace(beta=SimpleNamespace(messages=NoCredentialsMessages()))


def test_no_credentials_gives_clear_error(monkeypatch):
    monkeypatch.setattr(answer_module, "search", lambda question, k: PAPERS[:k])
    monkeypatch.setattr(answer_module, "_client", no_credentials_client)
    with pytest.raises(AnswerError, match="ant auth login"):
        answer("anything")


def test_other_type_errors_are_not_hidden(monkeypatch):
    class BrokenMessages:
        def create(self, **kwargs):
            raise TypeError("unexpected keyword argument")

    monkeypatch.setattr(answer_module, "search", lambda question, k: PAPERS[:k])
    monkeypatch.setattr(answer_module, "_client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=BrokenMessages())))
    with pytest.raises(TypeError, match="unexpected keyword"):
        answer("anything")


def test_blank_key_lets_the_sdk_find_an_ant_sign_in(monkeypatch):
    """An empty string would stop the SDK looking for an `ant auth login` profile; None lets it look."""
    built = {}
    monkeypatch.setattr(answer_module, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(answer_module.anthropic, "Anthropic", lambda **kwargs: built.update(kwargs))
    answer_module._client.cache_clear()
    try:
        answer_module._client()
    finally:
        answer_module._client.cache_clear()
    assert built == {"api_key": None}


def test_answer_sends_papers_and_returns_text(monkeypatch, with_key_and_papers):
    response = SimpleNamespace(
        stop_reason="end_turn",
        model="claude-opus-5-5",
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text="RAG helps [1].")],
    )
    client, messages = fake_client(response)
    monkeypatch.setattr(answer_module, "_client", lambda: client)

    result = answer("What helps?", k=2)

    assert result["answer"] == "RAG helps [1]."
    assert result["cited"] == [1]
    assert result["papers"] == PAPERS
    sent = messages.calls[0]
    assert sent["model"] == "claude-opus-5-5"
    assert "[1] Paper One" in sent["messages"][0]["content"]
    assert "Question: What helps?" in sent["messages"][0]["content"]


def test_refusal_raises(monkeypatch, with_key_and_papers):
    client, _ = fake_client(SimpleNamespace(stop_reason="refusal", model="x", content=[]))
    monkeypatch.setattr(answer_module, "_client", lambda: client)
    with pytest.raises(AnswerError, match="declined"):
        answer("question")


def test_cited_numbers_keeps_only_papers_that_were_given():
    text = "Reranking helps [2][1]. So does chunking [1, 3]. Claude slipped here [7] and here [0]."
    assert cited_numbers(text, paper_count=3) == [2, 1, 3]
    assert cited_numbers("The papers don't say.", paper_count=3) == []
    assert cited_numbers("Uses arrays like x[12] in 2024 [sic].", paper_count=3) == []


def test_cli_prints_the_error_without_a_traceback(monkeypatch, capsys):
    monkeypatch.setattr(answer_module, "search", lambda question, k: PAPERS[:k])
    monkeypatch.setattr(answer_module, "_client", no_credentials_client)
    with pytest.raises(SystemExit) as exit_info:
        answer_module.main(["anything"])
    assert exit_info.value.code == 1
    assert "ant auth login" in capsys.readouterr().err


def test_no_papers_means_no_claude_call(monkeypatch):
    """A search with no results used to be sent to Claude anyway: paid for, with nothing to cite."""
    client, messages = fake_client(SimpleNamespace(stop_reason="end_turn", model="x", content=[]))
    monkeypatch.setattr(answer_module, "_client", lambda: client)
    monkeypatch.setattr(answer_module, "search", lambda question, k, **filters: [])

    result = answer("anything", min_year=2099)

    assert messages.calls == []
    assert result["papers"] == [] and result["cited"] == [] and result["model"] is None
    assert "No papers matched" in result["answer"]
