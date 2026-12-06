"""Helpers shared by all collectors."""

import json
import re
import time
from urllib.parse import quote

import requests

from papertrail import config
from papertrail.config import DATA_DIR
from papertrail.schema import Paper


def phrase(term: str) -> str:
    """A topic term that is safe to put between double quotes in a search query.

    The arXiv and OpenAlex queries wrap each term in quotes to search for it as a phrase. A quote
    inside the term (custom topics are typed by the user) closes the phrase early, and the API
    then quietly runs a loose keyword search instead of failing.

    The other characters with a meaning in those query languages go too: "|" (OpenAlex "or"),
    ":" (field names), parentheses, "!", "<", ">", "*", "\\" and the rest. Only letters, digits,
    spaces, hyphens, dots, commas and apostrophes are kept, which is all a phrase needs.
    """
    return " ".join(re.sub(r"[^\w\s.,'-]|_", " ", term).split())


SECRET_PARAMETER = re.compile(r"((?:api[_-]?key|token)=)[^&\s]+", re.IGNORECASE)
# Anything shaped like a provider key, whole or masked: "sk-ant-api03-...", "sk-proj-abc...", and
# the "sk-proj-****WXYZ" form OpenAI prints in its own 401 message. Even four real characters of a
# visitor's key are too many to keep in a log.
KEY_SHAPED = re.compile(r"\bsk-[A-Za-z0-9_*.\-]{3,}")
BEARER = re.compile(r"(Bearer\s+)[^\s\"',}]+", re.IGNORECASE)
SERVER_SECRETS = ("OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OWNER_PASSCODE")


def without_secrets(message: object, *also: str | None) -> str:
    """An error message that is safe to log, print or paste into a bug report.

    OpenAlex takes its key as a query parameter, and `requests` puts the full URL in its error
    messages, so printing the error printed the key. The answer providers do the same in their
    own way: OpenAI's "incorrect API key" message repeats part of the key it was sent.

    Blanked: every secret the server holds, anything passed in `also` (the visitor's key or the
    passcode of the request being handled), anything shaped like a provider key, bearer tokens,
    and key or token URL parameters.
    """
    text = str(message)
    secrets = [getattr(config, name, "") for name in SERVER_SECRETS] + list(also)
    # Longest first, so a secret that contains another one is blanked whole
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, "***").replace(quote(secret, safe=""), "***")
    text = KEY_SHAPED.sub("sk-***", text)
    text = BEARER.sub(r"\1***", text)
    return SECRET_PARAMETER.sub(r"\1***", text)


def get_with_retry(url: str, params: dict, headers: dict | None = None, tries: int = 6) -> requests.Response:
    """GET a URL, retrying on timeouts, server errors, and "too many requests" (HTTP 429)."""
    wait = 5
    for attempt in range(tries):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=60)
        except (requests.Timeout, requests.ConnectionError) as error:
            if attempt == tries - 1:
                raise
            print(f"  {type(error).__name__}, retrying in {wait}s...")
            time.sleep(wait)
            wait *= 2
            continue
        if response.status_code != 429 and response.status_code < 500:
            response.raise_for_status()
            return response
        if attempt < tries - 1:
            print(f"  got HTTP {response.status_code}, retrying in {wait}s...")
            time.sleep(wait)
            wait *= 2
    response.raise_for_status()
    return response


def save(papers: list[Paper], filename: str) -> None:
    if not papers:
        print(f"No papers collected, so {filename} was left unchanged")
        return
    DATA_DIR.mkdir(exist_ok=True)
    path = DATA_DIR / filename
    with path.open("w") as f:
        for paper in papers:
            f.write(json.dumps(paper.to_dict()) + "\n")
    print(f"Saved {len(papers)} papers to {path}")
