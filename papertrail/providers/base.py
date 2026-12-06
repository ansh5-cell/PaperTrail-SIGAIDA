"""What every answer provider shares: the result type, the error type, and the fixed sentences.

A provider module (anthropic.py, openai.py) turns a system prompt and a user prompt into text. It
knows its own SDK, request shape and error types. Everything a caller can see when something goes
wrong is one of the sentences below, so no provider can pass its upstream's error text, which may
describe an account or repeat part of a key, to someone on the internet.
"""

import logging
from dataclasses import dataclass

from papertrail.collectors.common import without_secrets


class AnswerError(Exception):
    """Raised when a provider can't produce an answer (bad key, refusal, network trouble).

    Its message is always one of the fixed sentences in this module and is safe to show a caller.
    """


@dataclass(frozen=True)
class Completion:
    text: str
    model: str


def rejected_visitor_key(label: str) -> str:
    return f"{label} rejected this API key. Check the key, and that it belongs to the provider you chose."


def rate_limited(label: str) -> str:
    return f"{label} rate limit hit. Wait a minute and try again."


def out_of_credit(label: str) -> str:
    return f"{label} says this key's account has no credit or quota left."


def unavailable(label: str) -> str:
    return f"{label} is having trouble right now. Try again in a minute."


def failed(label: str) -> str:
    return f"{label} couldn't answer this request."


def unreachable(label: str) -> str:
    return f"Couldn't reach the {label} API. Check your internet connection."


def timed_out(label: str) -> str:
    return f"{label} took too long to answer. Try again, or ask a narrower question."


def declined(label: str) -> str:
    return f"{label} declined to answer this question."


def log_api_error(log: logging.Logger, label: str, status: object, request_id: object, message: object, api_key: str | None) -> None:
    """Write an upstream error to the server log, with every key blanked first.

    The message goes through without_secrets, which removes the server's own secrets, this
    request's visitor key, and anything key-shaped (OpenAI's 401 text carries a masked key).
    """
    log.warning("%s API error %s (request %s): %s", label, status, request_id, without_secrets(message, api_key))
