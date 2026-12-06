"""Claude, through the official anthropic SDK."""

import logging
from functools import lru_cache

import anthropic

from papertrail import config
from papertrail.providers import base
from papertrail.providers.base import AnswerError, Completion

NAME = "anthropic"
LABEL = "Claude"

log = logging.getLogger(__name__)

NO_CREDENTIALS = (
    "No Claude credentials found. Run `ant auth login`, or add ANTHROPIC_API_KEY to your .env file "
    "(see .env.example)."
)
REJECTED_SERVER_CREDENTIALS = (
    "Claude rejected the credentials. Check ANTHROPIC_API_KEY in .env, or run `ant auth login` again."
)


def server_key() -> str:
    return config.ANTHROPIC_API_KEY


def key_looks_valid(key: str) -> bool:
    """Anthropic keys start with "sk-ant-". Checked before any request, so a key for another
    provider is refused here instead of being sent to Anthropic."""
    return key.startswith("sk-ant-")


@lru_cache(maxsize=1)
def _server_client() -> anthropic.Anthropic:
    """The client for the server's own credentials. The only client that is ever cached.

    With no key, the SDK finds credentials itself: ANTHROPIC_AUTH_TOKEN or an `ant auth login`
    profile. Passing an empty string would block that, so pass None.
    """
    return anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY or None, timeout=config.PROVIDER_TIMEOUT_SECONDS, max_retries=config.PROVIDER_MAX_RETRIES)


def _visitor_client(api_key: str) -> anthropic.Anthropic:
    """A new client for one request with a visitor's key. Never cached, closed after the call.

    An explicit api_key stops the SDK looking anywhere else, so the server's own key, token or
    sign-in can't ride along on a visitor's request.
    """
    return anthropic.Anthropic(api_key=api_key, timeout=config.PROVIDER_TIMEOUT_SECONDS, max_retries=config.PROVIDER_MAX_RETRIES)


def complete(system: str, prompt: str, api_key: str | None = None) -> Completion:
    """Ask Claude. `api_key` is a visitor's key; None means the server's own credentials."""
    if api_key is None:
        return _create(_server_client(), system, prompt, api_key)
    with _visitor_client(api_key) as client:
        return _create(client, system, prompt, api_key)


def _create(client, system: str, prompt: str, api_key: str | None) -> Completion:
    try:
        response = client.beta.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=16000,
            system=system,
            output_config={"effort": "medium"},
            # If the model declines for policy reasons, let the API retry on its default fallback model
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        )
    except TypeError as error:
        # The SDK raises TypeError when it finds no credentials at all. Anything else is a real bug.
        if "Could not resolve authentication method" not in str(error):
            raise
        raise AnswerError(NO_CREDENTIALS) from None
    except anthropic.AuthenticationError:
        # `from None` throughout: the SDK's error holds the request, and the request holds the key
        raise AnswerError(REJECTED_SERVER_CREDENTIALS if api_key is None else base.rejected_visitor_key(LABEL)) from None
    except anthropic.RateLimitError:
        raise AnswerError(base.rate_limited(LABEL)) from None
    except anthropic.APIStatusError as error:
        # The API's own message can describe the account (billing, limits, model access). It goes
        # to the server log; the caller, who may be anyone on the internet, gets a fixed sentence.
        base.log_api_error(log, LABEL, error.status_code, getattr(error, "request_id", None), error.message, api_key)
        if error.status_code >= 500:
            raise AnswerError(base.unavailable(LABEL)) from None
        raise AnswerError(base.failed(LABEL)) from None
    except anthropic.APITimeoutError:
        raise AnswerError(base.timed_out(LABEL)) from None
    except anthropic.APIConnectionError:
        raise AnswerError(base.unreachable(LABEL)) from None

    if response.stop_reason == "refusal":
        raise AnswerError(base.declined(LABEL))

    text = "".join(block.text for block in response.content if block.type == "text")
    return Completion(text=text, model=response.model)
