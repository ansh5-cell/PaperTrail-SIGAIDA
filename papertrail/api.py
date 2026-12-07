"""The Paper Trail web API.

Run it with:  uvicorn papertrail.api:app --reload
Then open http://127.0.0.1:8000 for the web page, or http://127.0.0.1:8000/docs to try the endpoints.
"""

import base64
import hashlib
import logging
import re
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from papertrail import access, config, logsafe
from papertrail.answer import AnswerError, answer
from papertrail.collectors.common import without_secrets
from papertrail.config import topic_to_collection
from papertrail.retrieve import EXTRA_SOURCES, LiveSearchError, allowed_extra_sources, is_live, live_sources, live_topic, nothing_found, search, sources_missed, worth_repeating
from papertrail.search import index_size, list_topics

log = logging.getLogger(__name__)
# Before anything can log: keys are blanked in every log record, the SDKs' debug output included
logsafe.install()

# Limits on what a caller can send. The API is public, and on /ask the question and the number of
# papers decide how much text is sent to the model, which is paid for per token.
MAX_QUESTION_CHARS = 500
MAX_SEARCH_PAPERS = 20
MAX_ASK_PAPERS = 10
MAX_CITATIONS_FILTER = 10_000_000
SOURCE_PATTERN = "^(arxiv|semantic_scholar|openalex)?$"
# An answer is made with someone's key and is theirs: no cache, shared or private, should keep it.
# The same goes for a search made while a source wasn't answering.
NO_STORE = {"Cache-Control": "no-store"}
SECTION_PATTERN = "^[A-Za-z ]{0,40}$"
MAX_TOPIC_CHARS = 100
# The largest valid /ask body (500 four-byte characters and every filter) is under 3 KB
MAX_ASK_BODY_BYTES = 16_384
TOO_LARGE = "The request is too large. A question is at most 500 characters."
UNKNOWN_FIELD = "Unknown field. /ask takes q, k, topic, min_year, max_year, min_citations, source, section, arxiv and semantic_scholar."
SOURCE_NAMES = {"arxiv": "arXiv", "semantic_scholar": "Semantic Scholar"}
# All research asks OpenAlex, and arXiv or Semantic Scholar only when the search says so
SOURCE_NOT_ASKED = "All research searches {name} only when asked to: add {parameter}=1 (the Also search box on the page), or leave the source out."
SOURCE_NOT_ALLOWED = "This server doesn't search {name} live. Leave {parameter} out, or choose a topic."



def docs_urls(production: bool) -> dict:
    """Where the interactive API docs live: nowhere on a public deploy.

    /docs is a ready-made console for scripting /ask, loads Swagger UI from a CDN, and gets no
    Content-Security-Policy. It stays on for local development.
    """
    if production:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}


app = FastAPI(title="Paper Trail", description="Look up real research papers for an LLM.", **docs_urls(config.PRODUCTION))

INDEX_PAGE = Path(__file__).parent / "static" / "index.html"


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    """A 422 that says what was wrong and where, without repeating what was sent.

    FastAPI's own 422 includes each rejected value as "input". A client that put its API key in
    the wrong place (a body field, a query parameter) would get the key back in the response, and
    from there it reaches browser consoles, proxies and error trackers.
    """
    detail = []
    for problem in error.errors():
        entry = {"type": problem.get("type"), "loc": problem.get("loc"), "msg": problem.get("msg")}
        if entry["type"] == "extra_forbidden":
            # The place of an unknown field is its name, which the caller chose: don't repeat it
            entry = {"type": "extra_forbidden", "loc": ["body"], "msg": UNKNOWN_FIELD}
        if entry not in detail:
            detail.append(entry)
    return JSONResponse(status_code=422, content={"detail": detail})


class AskBodyLimit:
    """Stop reading the body of POST /ask once it is larger than any real question could be.

    Without this the whole body, however large, was read into memory and parsed before the
    500-character limit on the question could reject it. The declared Content-Length is checked
    first; a body sent in chunks has none, so the bytes are also counted as they arrive.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"].rstrip("/") != "/ask":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length", b"0")
        too_large = not declared.isdigit() or int(declared) > MAX_ASK_BODY_BYTES
        seen = 0

        async def limited_receive():
            nonlocal seen
            if too_large:
                raise HTTPException(status_code=413, detail=TOO_LARGE)
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > MAX_ASK_BODY_BYTES:
                    raise HTTPException(status_code=413, detail=TOO_LARGE)
            return message

        await self.app(scope, limited_receive, send)


app.add_middleware(AskBodyLimit)

for warning in access.configuration_warnings():
    log.warning(warning)


# Sent with every response. They cost nothing and close off whole classes of browser attacks:
# guessing a response's type, putting the page in a frame on another site to hijack clicks on
# "Ask Claude", and leaking the page address to the sites that paper links lead to.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}
INLINE_SCRIPT = re.compile(r"<script>(.*?)</script>", re.DOTALL)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


def page_csp(html: str) -> str:
    """A Content-Security-Policy that lets the page run its own script and nothing else.

    The page's script is inline, so it is allowed by its hash: any other script, including one
    injected through paper data or a javascript: link, is refused by the browser. The page only
    talks to this server, loads no outside resources, and can't be framed.
    """
    hashes = " ".join(
        "'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"
        for script in INLINE_SCRIPT.findall(html)
    )
    return (
        "default-src 'none'; "
        f"script-src {hashes}; "
        "style-src 'unsafe-inline'; "  # the page's <style> block and style attributes
        "connect-src 'self'; "
        "img-src 'self' data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


@app.get("/", include_in_schema=False)
def home() -> HTMLResponse:
    # Read per request so the hash always matches the file being served, also after an edit
    html = INDEX_PAGE.read_text(encoding="utf-8")
    return HTMLResponse(html, headers={"Content-Security-Policy": page_csp(html)})


@app.get("/health")
def health() -> dict:
    """Readiness check for deploys and uptime monitors.

    It only opens the index, so it stays fast and free: no model is loaded and no provider is
    called. An empty index is a failure, because every search of a collection would come back
    with nothing. It says nothing about All research, which needs OpenAlex and is not asked here.
    On a public deploy the answer is only "ok" or "not ready": how much is indexed is nobody's
    business but the owner's (SECURITY_AUDIT.md F15).
    """
    chunks = index_size()
    if config.PRODUCTION:
        if not chunks:
            raise HTTPException(status_code=503, detail="Not ready.")
        return {"status": "ok"}
    if not chunks:
        raise HTTPException(status_code=503, detail="The index is empty. Run python -m papertrail.pipeline first.")
    return {"status": "ok", "indexed_chunks": chunks}


@app.get("/topics")
def get_topics() -> dict:
    """What can be searched: all research, looked up live, then the collections built ahead of time."""
    return {"topics": [live_topic(), *list_topics()]}


def _check_topic(topic: str | None) -> None:
    """Reject a topic that is neither the live scope, a preset nor a built collection.

    Any other string used to be accepted and searched as if it were a real topic, and the response
    repeated it back as the topic that was searched.
    """
    if is_live(topic):
        return
    try:
        collection = topic_to_collection(topic)
    except ValueError:
        collection = None
    if collection not in {t["collection"] for t in list_topics()}:
        raise HTTPException(status_code=422, detail="Unknown topic. GET /topics lists the topics you can search.")


def _filter_kwargs(
    topic: str | None,
    min_year: int | None,
    max_year: int | None,
    min_citations: int | None,
    source: str | None,
    section: str | None,
    arxiv: bool | None = None,
    semantic_scholar: bool | None = None,
) -> dict:
    """The filters of a request that were set, checked against the scope they are for.

    `arxiv` and `semantic_scholar` say which extra sources a live search asks. One this server
    doesn't allow is refused in words, and so is a source filter for one the search didn't ask:
    either could only ever find nothing. For a collection the two mean nothing and are dropped.
    """
    raw = {
        "topic": topic,
        "min_year": min_year,
        "max_year": max_year,
        "min_citations": min_citations,
        "source": source,
        "section": section,
    }
    _check_topic(topic)
    if is_live(topic):
        for name, asked in (("arxiv", arxiv), ("semantic_scholar", semantic_scholar)):
            if asked and name not in allowed_extra_sources():
                raise HTTPException(status_code=422, detail=SOURCE_NOT_ALLOWED.format(name=SOURCE_NAMES[name], parameter=name))
            if asked is not None:
                raw[name] = asked
        if source in EXTRA_SOURCES and source not in live_sources(arxiv, semantic_scholar):
            sentence = SOURCE_NOT_ASKED if source in allowed_extra_sources() else SOURCE_NOT_ALLOWED
            raise HTTPException(status_code=422, detail=sentence.format(name=SOURCE_NAMES[source], parameter=source))
    return {k: v for k, v in raw.items() if v is not None and v != ""}


# How long a shared cache (Vercel's CDN on the deploy) may answer a repeated search itself. The
# live search keeps its own results for ten minutes, but per function instance, and the
# deploy starts a new instance every minute or two: an exact repeat five minutes later took 13.8
# seconds there and could come back in a different order. With this the repeat never reaches a
# function. A search has no key and no visitor in it, so one cached reply fits everyone who asks
# the same thing; /ask is never cached (NO_STORE below).
#
# A day, and for a day after that the old reply may be handed over at once while a new one is
# made behind it. Ten minutes was tried first and the same question still came back different
# within the hour. What changes in a day is a citation count and, now and then, a new paper.
# The cache's key is the whole URL, so every parameter that changes the result (q, k, topic and
# the five filters) is in it, and nothing else decides the reply: no header is read. A new
# deploy starts with an empty cache.
SEARCH_CACHE_SECONDS = 86400
SHARED_CACHE = {"Cache-Control": f"public, max-age=0, s-maxage={SEARCH_CACHE_SECONDS}, stale-while-revalidate={SEARCH_CACHE_SECONDS}"}


@app.get("/search")
def search_papers(
    q: str = Query(..., min_length=1, max_length=MAX_QUESTION_CHARS, description="The question or topic to search for"),
    k: int = Query(5, ge=1, le=MAX_SEARCH_PAPERS, description="How many papers to return"),
    topic: str | None = Query(None, max_length=MAX_TOPIC_CHARS, description="What to search: a collection from /topics, or leave it out to look papers up live in all research"),
    min_year: int | None = Query(None, ge=1900, le=2100, description="Minimum publication year"),
    max_year: int | None = Query(None, ge=1900, le=2100, description="Maximum publication year"),
    min_citations: int | None = Query(None, ge=0, le=MAX_CITATIONS_FILTER, description="Minimum citation count"),
    source: str | None = Query(None, pattern=SOURCE_PATTERN, description="Filter by source (arxiv, semantic_scholar, openalex)"),
    section: str | None = Query(None, pattern=SECTION_PATTERN, description="Filter by matched section (abstract, methodology, results, etc.)"),
    arxiv: bool | None = Query(None, description="All research only: also search arXiv (1 or true). Left out, it isn't asked"),
    semantic_scholar: bool | None = Query(None, description="All research only: also search Semantic Scholar (1 or true). Left out, it isn't asked"),
) -> JSONResponse:
    """Papers for a question, from all research (looked up now) or from one collection.

    A live search depends on OpenAlex answering. When no source can be reached the reply is a 502
    with a sentence to show, not a traceback: nothing the source said is passed on. It returns
    only papers that are close to the question, so fewer than k, or none (then with a "note").

    A reply that would be the same if asked again may be kept by a shared cache for a day.
    One made while a source was failing may not: asking again is how to get a better one.
    """
    filters = _filter_kwargs(topic, min_year, max_year, min_citations, source, section, arxiv, semantic_scholar)
    try:
        papers = search(q, k, **filters)
    except LiveSearchError as error:
        return JSONResponse(status_code=502, content={"detail": str(error)}, headers=NO_STORE)
    payload: dict = {"query": q, "papers": papers}
    if filters:
        payload["filters"] = filters
    if not papers and is_live(topic):
        # Why the list is empty, in words, so that it isn't mistaken for a failure or for "there
        # is no such research": usually the sources answered and nothing they had was close.
        payload["note"] = nothing_found(q, source, section, min_year, max_year, min_citations, arxiv, semantic_scholar)
    elif is_live(topic) and (missed := sources_missed(q, min_year, max_year, min_citations, arxiv, semantic_scholar)):
        # Papers, but not from every source that was asked for: say whose they are
        payload["note"] = missed
    repeatable = worth_repeating(q, topic, min_year, max_year, min_citations, section, arxiv, semantic_scholar)
    return JSONResponse(payload, headers=SHARED_CACHE if repeatable else NO_STORE)


class Question(BaseModel):
    """The body of POST /ask: the question and the same filters /search takes."""

    # An unknown field is an error, so a key sent in the body by mistake is noticed, not ignored
    model_config = ConfigDict(extra="forbid")

    # \S: at least one character that isn't whitespace. A blank question would still be answered, and paid for.
    q: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS, pattern=r"\S", description="The question to answer")
    k: int = Field(5, ge=1, le=MAX_ASK_PAPERS, description="How many papers to give the model")
    topic: str | None = Field(None, max_length=MAX_TOPIC_CHARS, description="What to search: a collection from /topics, or leave it out for all research")
    min_year: int | None = Field(None, ge=1900, le=2100, description="Minimum publication year")
    max_year: int | None = Field(None, ge=1900, le=2100, description="Maximum publication year")
    min_citations: int | None = Field(None, ge=0, le=MAX_CITATIONS_FILTER, description="Minimum citation count")
    source: str | None = Field(None, pattern=SOURCE_PATTERN, description="Filter by source (arxiv, semantic_scholar, openalex)")
    section: str | None = Field(None, pattern=SECTION_PATTERN, description="Filter by matched section (abstract, methodology, results, etc.)")
    arxiv: bool | None = Field(None, description="All research only: also search arXiv")
    semantic_scholar: bool | None = Field(None, description="All research only: also search Semantic Scholar")


@app.post("/ask")
def ask(question: Question, request: Request) -> JSONResponse:
    """Answer a question from the papers found for it.

    The question and filters are the JSON body. Credentials are request headers, read here by
    hand: X-Provider with X-Api-Key (your own key), or X-Owner-Passcode. They are deliberately
    not declared as FastAPI parameters, so no validation error can ever repeat one back.
    papertrail/access.py has the rules.
    """
    try:
        allowed = access.resolve(request.headers, request.client.host if request.client else None)
    except access.AccessDenied as denied:
        return JSONResponse(status_code=denied.status_code, content={"detail": denied.detail}, headers=NO_STORE)

    try:
        filters = _filter_kwargs(
            question.topic, question.min_year, question.max_year, question.min_citations, question.source, question.section, question.arxiv, question.semantic_scholar
        )
        result = answer(question.q, question.k, **filters, provider=allowed.provider, api_key=allowed.api_key)
    except (AnswerError, LiveSearchError) as error:
        # Both carry a sentence written for the visitor: the provider failed, or no paper source answered
        return JSONResponse(status_code=502, content={"detail": str(error)}, headers=NO_STORE)
    except HTTPException:
        raise
    except Exception:
        # A bug, or an SDK error nobody expected. Its message could hold anything, so the log gets
        # the traceback with every key blanked, and the caller gets a fixed sentence.
        log.error("Unexpected error in /ask:\n%s", without_secrets(traceback.format_exc(), allowed.api_key))
        return JSONResponse(status_code=500, content={"detail": "Something went wrong while answering."}, headers=NO_STORE)
    return JSONResponse(result, headers=NO_STORE)
