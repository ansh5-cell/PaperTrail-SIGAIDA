"""Look papers up when the question is asked, on any subject.

Try it with:  python -m papertrail.live "do statins prevent a first heart attack?"

The curated collections hold a few hundred AI papers collected ahead of time. This is the other
scope, "All research": the question goes to OpenAlex (and to Semantic Scholar when it answers in
time), which between them cover every field. They search by keyword, so what comes back shares
words with the question and is a pool of candidates, not a ranking. The same cross-encoder that
reranks the curated search reads each abstract next to the question and puts the pool in order.

    fetch_candidates   one call per source, side by side; only OpenAlex has to answer
    merge_candidates   the same paper from both sources becomes one (DOI, then title)
    rank               drop what the filters exclude, rerank, and weigh in the sources' own order
    live_search        the above behind a short-lived cache, returning what search() returns

Nothing fetched is stored on disk. Everything that comes back from a source is third-party text:
it is cut to a bounded size here, and papertrail/answer.py and the page treat it as untrusted the
same way they treat an indexed paper.
"""

import hashlib
import json
import logging
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

import requests

from papertrail import config
from papertrail.clean import clean_abstract
from papertrail.collectors import openalex, semantic_scholar
from papertrail.collectors.common import phrase, without_secrets
from papertrail.embeddings import embed
from papertrail.merge import combine, normalize_title
from papertrail.rerank import rerank_scores
from papertrail.schema import Paper
from papertrail.search import web_url

log = logging.getLogger(__name__)

# The only two addresses this module ever requests. The question is sent as a URL parameter.
OPENALEX_URL = openalex.API_URL
SEMANTIC_SCHOLAR_URL = semantic_scholar.API_URL

# How many candidates each source is asked for. The reranker reads every one of them, and that is
# where the CPU goes: 30 abstracts take about half a second on a laptop with onnxruntime on one
# thread, the same as a search of a collection, which takes 2.3 to 3.4 seconds on the deploy.
# Fifty candidates changed one or two of the top five on some questions and cost two thirds
# more. docs/superpowers/specs/2026-12-06-all-research-live-search-design.md has the measurements.
OPENALEX_CANDIDATES = 30
SEMANTIC_SCHOLAR_CANDIDATES = 15

# A person is waiting, so nothing is retried and every wait has an end.
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 6.0
OPENALEX_SECONDS = 8.0  # the whole call, however slowly the bytes arrive
SEMANTIC_SCHOLAR_SECONDS = 3.0  # a bonus source isn't worth waiting longer for
# The most that is read from one response. Thirty works with every author and affiliation come to
# a few hundred kilobytes; a reply much larger than that is not what was asked for.
MAX_RESPONSE_BYTES = 4_000_000

# A Semantic Scholar key allows one request a second (the collector keeps the same gap). A search
# that arrives sooner goes without Semantic Scholar: making it wait would queue every visitor
# behind the one before. After a "too many requests" or no answer in time it is left alone for a
# minute, so a Semantic Scholar that is down slows one search and not every search.
SEMANTIC_SCHOLAR_GAP_SECONDS = 1.1
SEMANTIC_SCHOLAR_REST_SECONDS = 60.0

# Ranking. The reranker reads the title and the start of the abstract: on ten questions from ten
# fields the first 1,200 characters gave the same top five as the whole abstract for a quarter
# less CPU. Its order is then blended with the order the source gave (reciprocal rank fusion, the
# source counting half as much). The reranker knows what the question asks; the source knows which
# papers are central to a field, and without it a thesis nobody cites that repeats the question
# in its title outranks the review everybody cites.
RERANK_CHARS = 1200
FUSION_CONSTANT = 60  # the usual one; it sets how fast a lower rank stops mattering
SOURCE_WEIGHT = 0.5

# Bounds on third-party text. An abstract goes to the page and, on /ask, into a prompt somebody
# pays for by the token.
MAX_QUERY_CHARS = 300
MAX_TITLE_CHARS = 300
MAX_ABSTRACT_CHARS = 2500
MAX_AUTHORS = 10
MAX_AUTHOR_CHARS = 100

# Recent searches, so that Search followed by Ask, or the same question from the next visitor,
# costs no request and no reranking. Small and short-lived: an entry is a few dozen abstracts.
CACHE_SECONDS = 600.0
CACHE_ENTRIES = 64

UNAVAILABLE = (
    "The paper sources (OpenAlex and Semantic Scholar) couldn't be reached just now. "
    "Try again in a minute, or pick one of the collections, which don't need them."
)
OVER_LIMIT = (
    "The paper sources are over their request limit for now. "
    "Try again later, or pick one of the collections, which don't need them."
)


class LiveSearchError(Exception):
    """No source could be searched. The message is written for the person who asked."""


class SourceFailed(Exception):
    """One source didn't give a usable answer. `status` is the HTTP status when there was one."""

    def __init__(self, reason: str, status: int | None = None):
        super().__init__(reason)
        self.status = status


@dataclass
class Candidate:
    """A paper as a source returned it: the DOI that says which paper it is, and its place in that source's results."""

    paper: Paper
    doi: str = ""
    place: int = 1


def now() -> float:
    """The clock the time limits, the pacing and the cache all read. Tests replace it."""
    return time.monotonic()


# --- What is sent ------------------------------------------------------------------------------


def plain_query(question: str) -> str:
    """The question as plain lower-case words, safe to hand to either source's search.

    Both searches have a query language, and the question is typed by a visitor. phrase() removes
    the characters that mean something in it (quotes, "|", "*", ":", parentheses and the rest).
    Lower case turns OpenAlex's AND, OR and NOT into ordinary words. Hyphens become spaces:
    Semantic Scholar finds nothing for a hyphenated term, and a leading one means "without".
    """
    words = phrase(question).replace("-", " ").lower().split()
    return " ".join(words)[:MAX_QUERY_CHARS].strip()


def openalex_params(query: str, min_year: int | None, max_year: int | None, min_citations: int | None) -> dict:
    """The question goes in `search`. `filter` is built from whole numbers only, never from text."""
    filters = ["has_abstract:true"]
    if min_year is not None:
        filters.append(f"publication_year:>{int(min_year) - 1}")
    if max_year is not None:
        filters.append(f"publication_year:<{int(max_year) + 1}")
    if min_citations:
        filters.append(f"cited_by_count:>{int(min_citations) - 1}")
    params = {"search": query, "filter": ",".join(filters), "select": openalex.SELECT, "per-page": OPENALEX_CANDIDATES}
    if config.OPENALEX_API_KEY:
        params["api_key"] = config.OPENALEX_API_KEY
    return params


def semantic_scholar_params(query: str, min_year: int | None, max_year: int | None, min_citations: int | None) -> dict:
    params: dict = {"query": query, "fields": semantic_scholar.FIELDS, "limit": SEMANTIC_SCHOLAR_CANDIDATES}
    if min_year is not None or max_year is not None:
        first = "" if min_year is None else int(min_year)
        last = "" if max_year is None else int(max_year)
        params["year"] = f"{first}-{last}"
    if min_citations:
        params["minCitationCount"] = int(min_citations)
    return params


# --- Fetching ----------------------------------------------------------------------------------


def get_json(url: str, params: dict, headers: dict | None, seconds: float) -> dict:
    """One GET, no retries, no redirects, and no more than MAX_RESPONSE_BYTES read.

    `requests` times each wait for bytes, not the whole download, so a server that sends a byte
    every few seconds could hold the call open for as long as it liked. The clock is checked
    between chunks to end that at `seconds`.
    """
    give_up_at = now() + seconds
    with requests.get(
        url, params=params, headers=headers, timeout=(CONNECT_TIMEOUT, min(READ_TIMEOUT, seconds)), allow_redirects=False, stream=True
    ) as response:
        if response.status_code != 200:
            raise SourceFailed(f"HTTP {response.status_code}", response.status_code)
        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            body += chunk
            if len(body) > MAX_RESPONSE_BYTES:
                raise SourceFailed("the response was larger than any search result should be")
            if now() > give_up_at:
                raise SourceFailed("the response took too long to arrive")
    data = json.loads(bytes(body))
    if not isinstance(data, dict):
        raise SourceFailed("the response wasn't a JSON object")
    return data


def cut(text: str, limit: int) -> str:
    """The text, ended at a word and marked with "…" if it was longer than `limit` characters."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip() + " …"


def tidy(paper: Paper) -> Paper | None:
    """A paper from a source with every field the right type and a bounded size; None if unusable.

    The sources are trusted to be up, not to be right: a title that is a number or an author
    list a megabyte long would otherwise reach the reranker, the page and the prompt.
    """
    if not isinstance(paper.title, str) or not isinstance(paper.abstract, str) or not paper.title.strip():
        return None

    def whole_number(value) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    return Paper(
        title=cut(paper.title, MAX_TITLE_CHARS),
        abstract=cut(clean_abstract(paper.abstract[: MAX_ABSTRACT_CHARS * 2]), MAX_ABSTRACT_CHARS),
        authors=[a[:MAX_AUTHOR_CHARS] for a in paper.authors if isinstance(a, str)][:MAX_AUTHORS],
        year=whole_number(paper.year),
        source=paper.source,
        citation_count=whole_number(paper.citation_count),
        url=web_url(paper.url if isinstance(paper.url, str) else ""),
    )


def bare_doi(doi) -> str:
    """A DOI without its resolver address and in lower case, so both sources' forms compare equal."""
    if not isinstance(doi, str):
        return ""
    doi = doi.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        doi = doi.removeprefix(prefix)
    return doi


def candidates_from(items, parse, doi_of) -> list[Candidate]:
    """Parse each item a source returned, leaving out any that isn't shaped like a paper."""
    found = []
    for item in items if isinstance(items, list) else []:
        try:
            paper = tidy(parse(item))
            doi = bare_doi(doi_of(item))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if paper is not None:
            found.append(Candidate(paper, doi, place=len(found) + 1))
    return found


def fetch_openalex(query: str, min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None) -> list[Candidate]:
    data = get_json(OPENALEX_URL, openalex_params(query, min_year, max_year, min_citations), None, OPENALEX_SECONDS)
    return candidates_from(data.get("results"), openalex.parse_work, lambda work: work.get("doi"))


def fetch_semantic_scholar(query: str, min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None) -> list[Candidate]:
    headers = {"x-api-key": config.SEMANTIC_SCHOLAR_API_KEY} if config.SEMANTIC_SCHOLAR_API_KEY else None
    params = semantic_scholar_params(query, min_year, max_year, min_citations)
    try:
        data = get_json(SEMANTIC_SCHOLAR_URL, params, headers, SEMANTIC_SCHOLAR_SECONDS)
    except SourceFailed as failure:
        if failure.status == 429:
            _semantic_scholar.rest(SEMANTIC_SCHOLAR_REST_SECONDS)
        raise
    finally:
        _semantic_scholar.rest(SEMANTIC_SCHOLAR_GAP_SECONDS)
    return candidates_from(data.get("data"), semantic_scholar.parse_item, lambda item: (item.get("externalIds") or {}).get("DOI"))


class Pacing:
    """Lets one caller through at a time, with a gap before the next. Shared by every request thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._free_at = 0.0

    def take_turn(self, gap: float) -> bool:
        """True if a request may go now; the next one may go `gap` seconds later. Never waits."""
        with self._lock:
            if now() < self._free_at:
                return False
            self._free_at = now() + gap
            return True

    def rest(self, seconds: float) -> None:
        """No request for at least this long from now."""
        with self._lock:
            self._free_at = max(self._free_at, now() + seconds)

    def reset(self) -> None:
        with self._lock:
            self._free_at = 0.0


_semantic_scholar = Pacing()


def _outcome(name: str, call: Future | None, wait: float) -> tuple[list[Candidate] | None, int | None]:
    """What a source returned, or None with the HTTP status (if any) when it didn't.

    Nothing a source does is allowed to stop the search: a refusal, a timeout, an answer that
    isn't JSON and a bug in the parsing all end here, as a line in the log with any key blanked.
    """
    if call is None:
        return None, None
    try:
        return call.result(timeout=max(wait, 0.0)), None
    except TimeoutError:
        log.warning("Live search: %s didn't answer in time.", name)
    except Exception as error:  # noqa: BLE001 - see the docstring
        log.warning("Live search: %s failed: %s: %s", name, type(error).__name__, without_secrets(error))
        return None, getattr(error, "status", None)
    return None, None


def fetch_candidates(query: str, min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None) -> tuple[list[Candidate], bool]:
    """Ask both sources at once. Returns the candidates, OpenAlex's first, and whether OpenAlex answered.

    OpenAlex is the one that has to answer. Semantic Scholar adds candidates when it is allowed a
    turn and replies within its few seconds; otherwise the search goes on without it.
    """
    started = now()
    workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="live-search")
    try:
        primary = workers.submit(fetch_openalex, query, min_year, max_year, min_citations)
        bonus = None
        if _semantic_scholar.take_turn(SEMANTIC_SCHOLAR_GAP_SECONDS):
            bonus = workers.submit(fetch_semantic_scholar, query, min_year, max_year, min_citations)
        from_openalex, status = _outcome("OpenAlex", primary, OPENALEX_SECONDS + 1.0)
        from_semantic_scholar, _ = _outcome("Semantic Scholar", bonus, started + SEMANTIC_SCHOLAR_SECONDS - now())
        if bonus is not None and not bonus.done():
            _semantic_scholar.rest(SEMANTIC_SCHOLAR_REST_SECONDS)
    finally:
        # A call still running is left to reach its own timeout; nobody is waiting for it
        workers.shutdown(wait=False, cancel_futures=True)

    if from_openalex is None and from_semantic_scholar is None:
        raise LiveSearchError(OVER_LIMIT if status == 429 else UNAVAILABLE)
    return (from_openalex or []) + (from_semantic_scholar or []), from_openalex is not None


# --- Merging and ranking -----------------------------------------------------------------------


def merge_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """One candidate per DOI, then per title, combined field by field the way papertrail/merge.py does.

    The DOI goes first because it is exact: two sources can punctuate a title differently. The
    title still catches a preprint and its published version, which have different DOIs. The
    first copy keeps its position and its link, so OpenAlex's candidates should come first. A
    paper both sources found keeps the better of its two places.
    """
    merged: list[Candidate] = []
    by_doi: dict[str, int] = {}
    by_title: dict[str, int] = {}
    for candidate in candidates:
        title = normalize_title(candidate.paper.title)
        if not title:
            continue
        at = by_doi.get(candidate.doi) if candidate.doi else None
        if at is None:
            at = by_title.get(title)
        if at is None:
            at = len(merged)
            merged.append(candidate)
        else:
            kept = merged[at]
            merged[at] = Candidate(combine(kept.paper, candidate.paper), kept.doi or candidate.doi, min(kept.place, candidate.place))
        if candidate.doi:
            by_doi.setdefault(candidate.doi, at)
        by_title.setdefault(title, at)
    return merged


def passes(paper: Paper, min_year: int | None, max_year: int | None, min_citations: int | None) -> bool:
    """The year and citation filters, checked here whatever the source was asked for.

    As in the curated search, a paper with no year can't pass a year filter and one with no
    citation count can't pass a citation minimum: nothing says it qualifies. A minimum of 0 asks
    for nothing.
    """
    if min_year is not None and (paper.year is None or paper.year < min_year):
        return False
    if max_year is not None and (paper.year is None or paper.year > max_year):
        return False
    if min_citations and (paper.citation_count is None or paper.citation_count < min_citations):
        return False
    return True


def as_result(paper: Paper) -> dict:
    """A paper in the shape papertrail.search.search() returns, so nothing downstream can tell."""
    return {
        "paper_id": hashlib.sha1(normalize_title(paper.title).encode()).hexdigest(),
        "title": paper.title,
        "abstract": paper.abstract,
        "matched_chunk": paper.abstract,
        "matched_section": "abstract",
        "authors": list(paper.authors),
        "year": paper.year,
        "source": paper.source,
        "citation_count": paper.citation_count,
        "url": paper.url,
    }


def rank(question: str, candidates: list[Candidate], min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None) -> list[dict]:
    """Every usable candidate as a search result, the one that best answers the question first."""
    usable = [c for c in candidates if c.paper.abstract and passes(c.paper, min_year, max_year, min_citations)]
    results = [as_result(c.paper) for c in usable]
    if len(results) < 2:
        return results
    scores = rerank_scores(question, [f"{p['title']}. {p['abstract'][:RERANK_CHARS]}" for p in results])
    by_score = sorted(range(len(results)), key=lambda i: -scores[i])
    fused = [0.0] * len(results)
    for place, i in enumerate(by_score, 1):
        fused[i] = 1 / (FUSION_CONSTANT + place) + SOURCE_WEIGHT / (FUSION_CONSTANT + usable[i].place)
    # by_score order breaks ties, so the reranker's choice comes first among equals
    return [results[i] for i in sorted(by_score, key=lambda i: -fused[i])]


def add_similarity(question: str, papers: list[dict]) -> None:
    """Fill in the cosine similarity the curated search reports, for the papers that lack it.

    Only the few papers being returned are embedded. Embedding the whole pool to choose
    candidates would cost nearly as much as reranking it, and the reranker does that job better.
    """
    missing = [p for p in papers if "similarity" not in p]
    if not missing:
        return
    asked, *vectors = embed([question] + [f"{p['title']}. {p['abstract']}" for p in missing])
    for paper, vector in zip(missing, vectors):
        paper["similarity"] = round(sum(a * b for a, b in zip(asked, vector)), 4)


# --- The cache ---------------------------------------------------------------------------------


class RecentSearches:
    """The ranked pools of the last few searches, each kept for a few minutes.

    In memory and per process: on a deploy each function instance has its own, and it is gone
    when the instance is. Oldest out first once it is full.
    """

    def __init__(self, entries: int = CACHE_ENTRIES, seconds: float = CACHE_SECONDS):
        self.entries = entries
        self.seconds = seconds
        self._lock = threading.Lock()
        self._kept: OrderedDict[tuple, tuple[float, list[dict]]] = OrderedDict()

    def get(self, key: tuple) -> list[dict] | None:
        with self._lock:
            kept = self._kept.get(key)
            if kept is None:
                return None
            if now() - kept[0] > self.seconds:
                del self._kept[key]
                return None
            self._kept.move_to_end(key)
            return kept[1]

    def put(self, key: tuple, ranked: list[dict]) -> None:
        with self._lock:
            self._kept[key] = (now(), ranked)
            self._kept.move_to_end(key)
            while len(self._kept) > self.entries:
                self._kept.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._kept.clear()

    def __len__(self) -> int:
        return len(self._kept)


recent = RecentSearches()


def cache_key(question: str, min_year: int | None, max_year: int | None, min_citations: int | None) -> tuple:
    """What decides the ranked pool: the words of the question and the filters sent upstream.

    Case and spacing don't count (the reranker ignores case too). k, source and section are
    applied to the pool afterwards, so they aren't part of the key.
    """
    return (" ".join(question.lower().split()), min_year, max_year, min_citations or None)


def forget() -> None:
    """Empty the cache and the pacing, for tests."""
    recent.clear()
    _semantic_scholar.reset()


# --- The search --------------------------------------------------------------------------------


def live_search(
    question: str,
    k: int = 5,
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    source: str | None = None,
    section: str | None = None,
) -> list[dict]:
    """The k papers that best answer the question, found on OpenAlex and Semantic Scholar just now.

    Returns what papertrail.search.search() returns. Raises LiveSearchError when no source
    could be searched; finding nothing is an empty list.
    """
    if section and section.strip().lower() != "abstract":
        return []  # only abstracts are fetched, so no other section can match
    query = plain_query(question)
    if not query:
        return []

    key = cache_key(question, min_year, max_year, min_citations)
    ranked = recent.get(key)
    if ranked is None:
        candidates, complete = fetch_candidates(query, min_year, max_year, min_citations)
        ranked = rank(question, merge_candidates(candidates), min_year, max_year, min_citations)
        if complete:  # a result made without OpenAlex isn't worth repeating for ten minutes
            recent.put(key, ranked)

    wanted = (source or "").strip().lower()
    top = [paper for paper in ranked if not wanted or wanted in paper["source"].split(",")][:k]
    add_similarity(question, top)
    # Copies: the cache keeps the originals, and a caller that changed one would change the cache
    return [{**paper, "authors": list(paper["authors"])} for paper in top]


if __name__ == "__main__":
    asked = " ".join(sys.argv[1:]) or "do statins prevent a first heart attack?"
    try:
        found = live_search(asked)
    except LiveSearchError as error:
        raise SystemExit(str(error)) from error
    for i, paper in enumerate(found, 1):
        print(f"{i}. [{paper['similarity']:.3f}] {paper['title']} ({paper['year']}) [{paper['source']}]\n   {paper['url']}")
