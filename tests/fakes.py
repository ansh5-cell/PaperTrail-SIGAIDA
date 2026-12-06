"""Stand-ins for the two providers' APIs, so /ask can be driven end to end with no network.

Both real SDKs are used, each on a transport that answers from a function. What the SDK would
send over the wire, headers included, is recorded for the test to inspect.
"""

import json

import anthropic
import httpx2
import openai

from papertrail.providers import anthropic as claude
from papertrail.providers import openai as gpt

PAPER = {
    "title": "Comparing Search Methods",
    "authors": ["Example Author"],
    "year": 2024,
    "abstract": "We compared semantic retrieval with keyword search.",
    "url": "https://example.org/search-methods",
}
# Shaped like real keys, and obviously not real
CLAUDE_KEY = "sk-ant-api03-VISITORclaudeKEY0123456789abcdefghijklmnopqrstuvwxyzABCD-EFGH_ijkl"
OPENAI_KEY = "sk-proj-VISITORopenaiKEY0123456789abcdefghijklmnopqrstuvwxyzABCD-EFGH_ijkl"
VISITOR_KEYS = {"anthropic": CLAUDE_KEY, "openai": OPENAI_KEY}
MODULES = {"anthropic": claude, "openai": gpt}


def claude_reply(text: str, body: dict) -> dict:
    return {
        "id": "msg_demo",
        "type": "message",
        "role": "assistant",
        "model": body["model"],
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 80, "output_tokens": 20},
    }


def openai_reply(text: str, body: dict, **changes) -> dict:
    return {
        "id": "resp_demo",
        "object": "response",
        "created_at": 0,
        "model": body["model"],
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "output": [
            {"id": "rs_1", "type": "reasoning", "summary": []},
            {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            },
        ],
        "usage": {"input_tokens": 80, "output_tokens": 20, "total_tokens": 100},
        **changes,
    }


class Upstream:
    """A fake provider API. Records every request, answers with `reply` or with `error`."""

    def __init__(self, provider: str, reply: str = "Retrieval beat keywords [1].", error: tuple[int, dict] | None = None, raises: Exception | None = None):
        self.provider = provider
        self.reply = reply
        self.error = error
        self.raises = raises
        self.requests: list[httpx2.Request] = []

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises
        if self.error is not None:
            return httpx2.Response(self.error[0], json=self.error[1])
        body = json.loads(request.content)
        make = claude_reply if self.provider == "anthropic" else openai_reply
        return httpx2.Response(200, json=make(self.reply, body))

    def sdk(self, api_key: str):
        build = anthropic.Anthropic if self.provider == "anthropic" else openai.OpenAI
        return build(
            api_key=api_key,
            base_url=f"https://{self.provider}.test",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self.respond)),
        )

    @property
    def keys_seen(self) -> list[str]:
        return [request.headers["authorization"].removeprefix("Bearer ") for request in self.requests]

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.requests]


def install(monkeypatch, provider: str, server_key: str = "", **upstream) -> Upstream:
    """Point one provider module at a fake API, for visitor keys and for the server's own key."""
    fake = Upstream(provider, **upstream)
    module = MODULES[provider]
    monkeypatch.setattr(module, "_visitor_client", fake.sdk)
    monkeypatch.setattr(module, "_server_client", lambda: fake.sdk(server_key or "server-key-not-set"))
    return fake


def install_both(monkeypatch, **upstream) -> dict[str, Upstream]:
    return {provider: install(monkeypatch, provider, **upstream) for provider in MODULES}
