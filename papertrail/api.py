"""The Paper Trail web API.

Run it with:  uvicorn papertrail.api:app --reload
Then open http://127.0.0.1:8000 for the web page, or http://127.0.0.1:8000/docs to try the endpoints.
"""

import base64
import hashlib
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from papertrail.answer import AnswerError, answer
from papertrail.config import topic_to_collection
from papertrail.search import index_size, list_topics, search

# Limits on what a caller can send. The API is public, and on /ask the question and the number of
# papers decide how much text is sent to Claude, which is paid for per token.
MAX_QUESTION_CHARS = 500
MAX_SEARCH_PAPERS = 20
MAX_ASK_PAPERS = 10
MAX_CITATIONS_FILTER = 10_000_000
SOURCE_PATTERN = "^(arxiv|semantic_scholar|openalex)?$"
SECTION_PATTERN = "^[A-Za-z ]{0,40}$"
MAX_TOPIC_CHARS = 100

app = FastAPI(title="Paper Trail", description="Look up real research papers for an LLM.")

INDEX_PAGE = Path(__file__).parent / "static" / "index.html"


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

    It only opens the vector database, so it stays fast and free: no model is loaded and Claude is
    not called. An empty index is a failure, because every search would come back with nothing.
    """
    chunks = index_size()
    if not chunks:
        raise HTTPException(status_code=503, detail="The index is empty. Run python -m papertrail.pipeline first.")
    return {"status": "ok", "indexed_chunks": chunks}


@app.get("/topics")
def get_topics() -> dict:
    return {"topics": list_topics()}


def _check_topic(topic: str | None) -> None:
    """Reject a topic that is neither a preset nor a built collection.

    Any other string used to be accepted and searched as if it were a real topic, and the response
    repeated it back as the topic that was searched.
    """
    if not topic:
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
) -> dict:
    raw = {
        "topic": topic,
        "min_year": min_year,
        "max_year": max_year,
        "min_citations": min_citations,
        "source": source,
        "section": section,
    }
    _check_topic(topic)
    return {k: v for k, v in raw.items() if v is not None and v != ""}


@app.get("/search")
def search_papers(
    q: str = Query(..., min_length=1, max_length=MAX_QUESTION_CHARS, description="The question or topic to search for"),
    k: int = Query(5, ge=1, le=MAX_SEARCH_PAPERS, description="How many papers to return"),
    topic: str | None = Query(None, max_length=MAX_TOPIC_CHARS, description="Research topic collection to search"),
    min_year: int | None = Query(None, ge=1900, le=2100, description="Minimum publication year"),
    max_year: int | None = Query(None, ge=1900, le=2100, description="Maximum publication year"),
    min_citations: int | None = Query(None, ge=0, le=MAX_CITATIONS_FILTER, description="Minimum citation count"),
    source: str | None = Query(None, pattern=SOURCE_PATTERN, description="Filter by source (arxiv, semantic_scholar, openalex)"),
    section: str | None = Query(None, pattern=SECTION_PATTERN, description="Filter by matched section (abstract, methodology, results, etc.)"),
) -> dict:
    filters = _filter_kwargs(topic, min_year, max_year, min_citations, source, section)
    payload: dict = {"query": q, "papers": search(q, k, **filters)}
    if filters:
        payload["filters"] = filters
    return payload


@app.get("/ask")
def ask(
    q: str = Query(..., min_length=1, max_length=MAX_QUESTION_CHARS, description="The question to answer"),
    k: int = Query(5, ge=1, le=MAX_ASK_PAPERS, description="How many papers to give Claude"),
    topic: str | None = Query(None, max_length=MAX_TOPIC_CHARS, description="Research topic collection to search"),
    min_year: int | None = Query(None, ge=1900, le=2100, description="Minimum publication year"),
    max_year: int | None = Query(None, ge=1900, le=2100, description="Maximum publication year"),
    min_citations: int | None = Query(None, ge=0, le=MAX_CITATIONS_FILTER, description="Minimum citation count"),
    source: str | None = Query(None, pattern=SOURCE_PATTERN, description="Filter by source (arxiv, semantic_scholar, openalex)"),
    section: str | None = Query(None, pattern=SECTION_PATTERN, description="Filter by matched section (abstract, methodology, results, etc.)"),
) -> dict:
    filters = _filter_kwargs(topic, min_year, max_year, min_citations, source, section)
    try:
        return answer(q, k, **filters)
    except AnswerError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error