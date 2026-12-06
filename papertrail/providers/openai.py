"""OpenAI, through the official openai SDK and its Responses API.

Checked against OpenAI's docs on 2026-12-06 (developers.openai.com/api/docs): Responses is the API
recommended for new text generation, the system prompt goes in `instructions`, the user prompt in
`input`, and the output limit is `max_output_tokens`, which counts reasoning tokens as well as
the visible answer.
"""

import logging
from functools import lru_cache

import openai

from papertrail import config
from papertrail.providers import base
from papertrail.providers.base import AnswerError, Completion

NAME = "openai"
LABEL = "OpenAI"

# The same ceiling the Claude request uses. It covers reasoning and the answer together.
MAX_OUTPUT_TOKENS = 16000

log = logging.getLogger(__name__)

NO_CREDENTIALS = "No OpenAI key found. Add OPENAI_API_KEY to your .env file (see .env.example)."
REJECTED_SERVER_CREDENTIALS = "OpenAI rejected the server's key. Check OPENAI_API_KEY in .env."


def server_key() -> str:
    return config.OPENAI_API_KEY


def key_looks_valid(key: str) -> bool:
    """OpenAI keys start with "sk-" (sk-proj-, sk-svcacct-, and the older plain sk-).

    Anthropic's start with "sk-ant-", so that prefix is turned away here: a Claude key pasted
    under the wrong provider must not be sent to OpenAI.
    """
    return key.startswith("sk-") and not key.startswith("sk-ant-")


@lru_cache(maxsize=1)
def _server_client() -> openai.OpenAI:
    """The client for the server's own key. The only client that is ever cached."""
    return openai.OpenAI(api_key=config.OPENAI_API_KEY, timeout=config.PROVIDER_TIMEOUT_SECONDS, max_retries=config.PROVIDER_MAX_RETRIES)


def _visitor_client(api_key: str) -> openai.OpenAI:
    """A new client for one request with a visitor's key. Never cached, closed after the call."""
    return openai.OpenAI(api_key=api_key, timeout=config.PROVIDER_TIMEOUT_SECONDS, max_retries=config.PROVIDER_MAX_RETRIES)


def complete(system: str, prompt: str, api_key: str | None = None) -> Completion:
    """Ask OpenAI. `api_key` is a visitor's key; None means the server's own key."""
    if api_key is None:
        if not config.OPENAI_API_KEY:
            # The SDK would otherwise go looking in the environment by itself
            raise AnswerError(NO_CREDENTIALS)
        return _create(_server_client(), system, prompt, api_key)
    with _visitor_client(api_key) as client:
        return _create(client, system, prompt, api_key)


def _create(client, system: str, prompt: str, api_key: str | None) -> Completion:
    try:
        response = client.responses.create(
            model=config.OPENAI_MODEL,
            instructions=system,
            input=prompt,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            # Don't keep the question and the papers on OpenAI's side after the answer
            store=False,
        )
    except openai.AuthenticationError:
        # `from None` throughout: the SDK's error holds the request, and the request holds the key.
        # OpenAI's 401 text also repeats a masked copy of the key, so it is not logged at all.
        raise AnswerError(REJECTED_SERVER_CREDENTIALS if api_key is None else base.rejected_visitor_key(LABEL)) from None
    except openai.RateLimitError as error:
        # OpenAI answers 429 both for "slow down" and for an account with no credit left. A visitor
        # is told which, since it is their own account; the owner's account is not described.
        if api_key is not None and error.code == "insufficient_quota":
            raise AnswerError(base.out_of_credit(LABEL)) from None
        base.log_api_error(log, LABEL, error.status_code, error.request_id, error.message, api_key)
        raise AnswerError(base.rate_limited(LABEL)) from None
    except openai.APIStatusError as error:
        base.log_api_error(log, LABEL, error.status_code, error.request_id, error.message, api_key)
        if error.status_code >= 500:
            raise AnswerError(base.unavailable(LABEL)) from None
        raise AnswerError(base.failed(LABEL)) from None
    except openai.APITimeoutError:
        raise AnswerError(base.timed_out(LABEL)) from None
    except openai.APIConnectionError:
        raise AnswerError(base.unreachable(LABEL)) from None
    except openai.APIError as error:  # for example a reply the SDK couldn't parse
        base.log_api_error(log, LABEL, "-", None, error.message, api_key)
        raise AnswerError(base.failed(LABEL)) from None

    return Completion(text=_text(response, api_key), model=response.model)


def _text(response, api_key: str | None) -> str:
    """The answer text, or an AnswerError if the model refused or produced nothing."""
    refused = any(
        part.type == "refusal"
        for item in response.output
        if item.type == "message"
        for part in item.content
    )
    reason = getattr(response.incomplete_details, "reason", None)
    if refused or reason == "content_filter":
        raise AnswerError(base.declined(LABEL))
    if response.status == "failed":
        base.log_api_error(log, LABEL, "failed", getattr(response, "id", None), getattr(response.error, "message", ""), api_key)
        raise AnswerError(base.failed(LABEL))
    text = response.output_text
    if not text.strip():
        # Usually the output limit was spent on reasoning before any answer was written
        base.log_api_error(log, LABEL, response.status, getattr(response, "id", None), f"no text (incomplete: {reason})", api_key)
        raise AnswerError(base.failed(LABEL))
    return text
