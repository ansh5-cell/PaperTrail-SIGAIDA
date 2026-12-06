"""Who may use /ask, and with whose key.

A request to /ask is answered with exactly one of these, checked in this order:

1. The visitor's own key: X-Provider names the provider (anthropic or openai) and X-Api-Key
   carries a key for it. The key is used for that one request and kept nowhere.
2. The owner's passcode: X-Owner-Passcode matches OWNER_PASSCODE, which unlocks the server's own
   key for OWNER_PROVIDER.
3. Local development only: no credentials at all, on a server that isn't in production, has no
   passcode set, and was reached from this machine. The server's own credentials are used, as
   they were before any of this existed.

Anything else is refused before a search is run or a model is called.

A key and a passcode together: the key wins and the passcode is not looked at. Sending your own
key can then never spend the owner's.

Nothing in this module logs, stores or repeats a header value. Every refusal is a fixed sentence.
"""

import hashlib
import hmac
import ipaddress
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from papertrail import config
from papertrail.providers import PROVIDERS

PROVIDER_HEADER = "x-provider"
KEY_HEADER = "x-api-key"
PASSCODE_HEADER = "x-owner-passcode"

# Real keys are 50 to 200 characters of letters, digits, "-" and "_". The limits are loose on
# purpose: they are here to turn away junk (a pasted paragraph, a megabyte of text, control
# characters that could split a header), not to track either provider's exact format.
KEY_CHARACTERS = re.compile(r"[A-Za-z0-9_\-]{20,300}")
MAX_PASSCODE_CHARS = 200
# Headers a proxy adds. A request carrying one did not come straight from this machine.
FORWARDED_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip")
LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1"}

PROVIDER_NAMES = " or ".join(sorted(PROVIDERS))
NO_CREDENTIALS = (
    "Asking needs an API key. Choose a provider and add your own key for it, or enter the owner passcode. "
    "Search works without one."
)
UNKNOWN_PROVIDER = f"Unknown provider. Choose {PROVIDER_NAMES}."
MALFORMED_KEY = "That doesn't look like an API key for the chosen provider. Check the key and the provider."
WRONG_PASSCODE = "That passcode isn't right."
OWNER_KEY_MISSING = "The owner's key for this server isn't set up, so the passcode can't be used right now."
REPEATED_HEADER = "Send each of X-Provider, X-Api-Key and X-Owner-Passcode at most once."


class AccessDenied(Exception):
    """The request may not use /ask. `detail` is a fixed sentence, safe to show the caller."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class Access:
    """Which provider answers, and with which key. api_key None means the server's own."""

    provider: str
    api_key: str | None = field(default=None, repr=False)  # never printed, also not by accident


def _one(headers, name: str) -> str:
    """The header's value with surrounding whitespace removed; "" if absent or blank."""
    values = headers.getlist(name)
    if len(values) > 1:
        # Two values could be read differently by a proxy and by this code. Refuse, don't pick.
        raise AccessDenied(400, REPEATED_HEADER)
    return values[0].strip() if values else ""


def passcode_matches(given: str) -> bool:
    """Compare in constant time. With no passcode configured, nothing matches.

    Both sides are hashed first so the comparison takes the same time whatever the length of
    the guess. The header is turned back into the bytes that were sent (HTTP headers arrive as
    latin-1) so a passcode with non-ASCII characters still compares correctly.
    """
    expected = config.OWNER_PASSCODE
    if not expected or not given or len(given) > MAX_PASSCODE_CHARS:
        return False
    try:
        sent = given.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(hashlib.sha256(sent).digest(), hashlib.sha256(expected.encode("utf-8")).digest())


def _hostname(address: str) -> str:
    """The host part of "localhost:8000", "[::1]:8000" or "http://127.0.0.1:8000"; "" if unreadable."""
    try:
        return (urlsplit(address if "//" in address else f"//{address}").hostname or "").lower()
    except ValueError:
        return ""


def _is_local(headers, client_host: str | None) -> bool:
    """Whether the request came straight from this machine, to this machine's own address.

    The Host check stops a web page on another site reaching a developer's local server under
    its own domain name (DNS rebinding) and spending the developer's key. The Origin and
    Sec-Fetch-Site checks stop such a page posting to http://localhost directly: browsers set
    both, and a page cannot change them.
    """
    try:
        if not ipaddress.ip_address(client_host or "").is_loopback:
            return False
    except ValueError:
        return False
    if any(headers.get(name) for name in FORWARDED_HEADERS):
        return False
    if _hostname((headers.get("host") or "").strip()) not in LOCAL_HOSTNAMES:
        return False
    if (headers.get("sec-fetch-site") or "same-origin").strip().lower() not in ("same-origin", "none"):
        return False
    origin = headers.get("origin")
    return origin is None or _hostname(origin.strip()) in LOCAL_HOSTNAMES


def resolve(headers, client_host: str | None) -> Access:
    """Decide how this request may use /ask, or raise AccessDenied.

    `headers` is the request's Starlette Headers (case-insensitive, keeps repeated headers).
    """
    provider = _one(headers, PROVIDER_HEADER).lower()
    key = _one(headers, KEY_HEADER)
    passcode = _one(headers, PASSCODE_HEADER)

    if provider and provider not in PROVIDERS:
        raise AccessDenied(400, UNKNOWN_PROVIDER)

    if key:
        if not provider:
            raise AccessDenied(400, UNKNOWN_PROVIDER)
        if not KEY_CHARACTERS.fullmatch(key) or not PROVIDERS[provider].key_looks_valid(key):
            raise AccessDenied(400, MALFORMED_KEY)
        return Access(provider, key)

    if passcode:
        if not passcode_matches(passcode):
            raise AccessDenied(403, WRONG_PASSCODE)
        owner = PROVIDERS.get(config.OWNER_PROVIDER)
        if owner is None or not owner.server_key():
            raise AccessDenied(503, OWNER_KEY_MISSING)
        return Access(owner.NAME)

    if not config.PRODUCTION and not config.OWNER_PASSCODE and _is_local(headers, client_host):
        from papertrail.answer import DEFAULT_PROVIDER

        return Access(provider or DEFAULT_PROVIDER)

    raise AccessDenied(401, NO_CREDENTIALS)


MIN_PASSCODE_CHARS = 16


def configuration_warnings() -> list[str]:
    """Problems with a public deploy's /ask settings, for the server log at startup.

    Nothing here stops the server: each problem already fails closed. The warnings are so the
    owner finds out from the log and not from a demo that doesn't work, or from a bill.
    No secret is quoted in them.
    """
    if not config.PRODUCTION:
        return []
    warnings = []
    owner = PROVIDERS.get(config.OWNER_PROVIDER)
    if config.OWNER_PASSCODE:
        if len(config.OWNER_PASSCODE) < MIN_PASSCODE_CHARS:
            warnings.append(
                f"OWNER_PASSCODE is shorter than {MIN_PASSCODE_CHARS} characters. Nothing in the app limits guesses, "
                "so use a long random value and rate-limit POST /ask at the edge."
            )
        if owner is None:
            warnings.append(f"OWNER_PROVIDER is {config.OWNER_PROVIDER!r}, which is not one of {PROVIDER_NAMES}. The passcode unlocks nothing.")
        elif not owner.server_key():
            warnings.append(f"The server has no key for OWNER_PROVIDER ({owner.NAME}). The passcode unlocks nothing.")
    else:
        for module in PROVIDERS.values():
            if module.server_key():
                warnings.append(
                    f"{module.NAME.upper()}_API_KEY is set but OWNER_PASSCODE is not, so nothing can use that key. "
                    "Remove it from this server, or set a passcode."
                )
    return warnings
