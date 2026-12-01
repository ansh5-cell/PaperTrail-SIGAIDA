"""The Paper Trail web API.

Run it with:  uvicorn papertrail.api:app --reload
Then open http://127.0.0.1:8000 for the web page, or http://127.0.0.1:8000/docs to try the endpoints.
"""

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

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


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(INDEX_PAGE)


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