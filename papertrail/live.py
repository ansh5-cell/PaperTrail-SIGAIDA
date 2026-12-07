"""Look papers up when the question is asked, on any subject.

Try it with:  python -m papertrail.live "do statins prevent a first heart attack?"
              python -m papertrail.live --arxiv "what bounds are known on gaps between primes?"

The curated collections hold a few hundred AI papers collected ahead of time. This is the other
scope, "All research": the question's words go to OpenAlex, which covers every field, and to
arXiv and Semantic Scholar as well when the search asks for them (the page's "Also search"
boxes; arxiv=1 and semantic_scholar=1 on /search and /ask). They search by keyword, so what comes
back shares words with the question and is a pool of candidates, not a ranking. The same
cross-encoder that reranks the curated search reads each candidate next to the question, and
the pool is put in order from that, how close each title is in meaning to the question, how
often each paper is cited and where the source placed it.

    search_terms       the question's content words, with every trace of query syntax removed
    fetch_candidates   two searches of OpenAlex, and one each of arXiv and Semantic Scholar if asked for, side by side
    merge_candidates   the same paper from two sources becomes one (DOI, then a careful title match)
    rank               filters, a relevance floor, and the order
    live_search        the above behind a short-lived cache, returning what search() returns

Nothing fetched is stored on disk. Everything that comes back from a source is third-party text:
it is type-checked and cut to a bounded size here, and papertrail/answer.py and the page treat
it as untrusted the same way they treat an indexed paper.

python -m papertrail.evaluate_live measures this module on labelled questions; the numbers
behind the constants below are in docs/superpowers/specs/2026-12-06-all-research-live-search-design.md.
"""

import hashlib
import json
import logging
import math
import re
import socket
import sys
import threading
import time
import unicodedata
from collections import OrderedDict
from contextvars import ContextVar
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace

import requests
import requests.adapters
import urllib3
import urllib3.connection
import xml.etree.ElementTree as ET

from papertrail import config
from papertrail.clean import ABSTRACT_PREFIX, CITATION
from papertrail.collectors import arxiv as arxiv_collector
from papertrail.collectors import openalex, semantic_scholar
from papertrail.collectors.common import phrase, without_secrets
from papertrail.embeddings import embed
from papertrail.merge import combine
from papertrail.rerank import rerank_scores
from papertrail.schema import Paper
from papertrail.search import web_url

log = logging.getLogger(__name__)

# The only two addresses this module ever requests. The question is sent as a URL parameter.
OPENALEX_URL = openalex.API_URL
SEMANTIC_SCHOLAR_URL = semantic_scholar.API_URL
ARXIV_URL = arxiv_collector.API_URL

# What OpenAlex is asked for. Type, language and the venue are shown on each result and used in
# the ranking. Works with no abstract are asked for too: publishers keep many abstracts out of
# OpenAlex (most of Elsevier's, so most of The Lancet), and a field's best-known paper is often
# one of those. They are ranked on their title. best_oa_location is where a copy can be read
# without signing in: it is the link for a work that has no DOI (see openalex_link).
OPENALEX_SELECT = openalex.SELECT + ",type,language,best_oa_location"
# Never papers: left out at the source. Books and chapters stay, the humanities publish in them.
# Retracted works are left out by OpenAlex itself; the filter says so in case that changes.
OPENALEX_EXCLUDED_TYPES = (
    "dissertation", "paratext", "editorial", "erratum", "retraction", "peer-review",
    "dataset", "software", "supplementary-materials", "study-registration", "standard",
)  # fmt: skip
# Sometimes what a reader wants, more often not: kept, and ranked lower (DEMOTION below).
DEMOTED_TYPES = frozenset({"preprint", "report", "other", "letter", "reference-entry", "book-review", "conference-abstract"})

# OpenAlex is searched twice, because one keyword search can't do both jobs:
#   - any of the question's words, best match first. Finds the paper whose title is the question,
#     and something for a question whose words never all appear in one abstract.
#   - every one of the words, most cited first. Finds the papers a field builds on, which the
#     first search ranks below newer papers that repeat the question's words more often.
# On the twelve labelled questions the first search alone held 10 of the 23 landmark papers and
# the two together 13 (asking for 50 and 25); the second also costs a second request from the
# daily allowance.
#
# No more is fetched than the reranker goes on to read. Fetching 50 and 25 and reading the 30
# placed highest left a paper that answered the question unread at place 35.
OPENALEX_CANDIDATES = 40
OPENALEX_CITED_CANDIDATES = 20
SEMANTIC_SCHOLAR_CANDIDATES = 15
ARXIV_CANDIDATES = 20
# The sources a visitor can add to a search, beside OpenAlex which is always asked. Each is asked
# only when the search says so (the page's "Also search" boxes; arxiv=1 and semantic_scholar=1
# on /search and /ask) and when config allows it (LIVE_ARXIV, LIVE_SEMANTIC_SCHOLAR).
EXTRA_SOURCES = ("arxiv", "semantic_scholar")
SOURCE_NAMES = {"openalex": "OpenAlex", "arxiv": "arXiv", "semantic_scholar": "Semantic Scholar"}
# The extra sources a search asks when it doesn't say either way. None: a search that says
# nothing asks OpenAlex alone, which answers the same thing each time.
ASKED_UNLESS_SAID: frozenset[str] = frozenset()
# The most candidates the reranker reads: all three searches' worth, so in practice every one
# (about 55 once merged; with arXiv ticked 68 to 80 were seen, and shortlist() cuts past 75). The reranker is where the CPU goes: with onnxruntime on one thread of
# a laptop, about 0.5 seconds for those 55 at the text length below, where the first 30 at 1,200
# characters took 0.4. A Vercel function is several times slower: about 3.5 to 5.5 seconds for
# the whole search (estimated from the laptop, not measured there).
RERANK_POOL = 75

# A person is waiting, so every wait has an end.
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 6.0
OPENALEX_SECONDS = 8.0  # the whole call, however slowly the bytes arrive
SEMANTIC_SCHOLAR_SECONDS = 3.0  # a bonus source isn't worth waiting longer for
ARXIV_SECONDS = 6.0  # it usually answers in under a second; the visitor asked for it, so it gets as long as OpenAlex's read
# The most that is read from one response, after decompression. Fifty works with every author
# and affiliation come to about 600 KB; a reply much larger than that is not what was asked for.
MAX_RESPONSE_BYTES = 4_000_000
READ_CHUNK = 65536

# A Semantic Scholar key allows one request a second (the collector keeps the same gap). A search
# that arrives sooner goes without Semantic Scholar: making it wait would queue every visitor
# behind the one before. After any failure it is left alone for a minute, so a Semantic Scholar
# that is down or busy slows one search and not every search.
SEMANTIC_SCHOLAR_GAP_SECONDS = 1.1
SEMANTIC_SCHOLAR_REST_SECONDS = 60.0
# arXiv asks for no more than one request every three seconds from one client, and the
# collector keeps to it. Here that is per running instance. A search that arrives sooner goes
# without arXiv and says so; after a refusal or a timeout it is left alone for a minute.
ARXIV_GAP_SECONDS = 3.0
ARXIV_REST_SECONDS = 60.0

# OpenAlex answers 429 for two reasons: a burst (it says to retry in a second or two) and the
# day's budget being spent (it doesn't). A short wait is taken once. Anything else closes OpenAlex
# for as long as it asked, at most a minute, and searches in that time fail at once instead of
# each spending a request to be told the same thing.
OPENALEX_RETRY_WITHIN_SECONDS = 2.0
OPENALEX_CLOSED_SECONDS = 30.0  # when a 429 doesn't say how long
OPENALEX_CLOSED_AT_MOST = 60.0
# When OpenAlex's own budget for the day is spent it answers 429 until midnight UTC, and the page
# said "try again in about 30 seconds" all day. After this many refusals with no answer between
# them, the sentence says "later today or tomorrow" instead.
OPENALEX_REFUSALS_THAT_MEAN_THE_DAY = 3
# A ceiling of our own on OpenAlex requests per UTC day, kept a little under what OpenAlex allows
# (1,000 requests a day with a free key, about 100 without; a question is two requests). A deploy has several instances and
# each counts for itself, so this bounds a runaway instance, not the whole deploy.
# OPENALEX_DAILY_CALLS in the environment overrides it.
OPENALEX_DAILY_CALLS_WITH_KEY = 900
OPENALEX_DAILY_CALLS_WITHOUT_KEY = 90

# Ranking. Each candidate's score is the reranker's (a logit: how well the text answers the
# question) plus a little for being cited and minus a little for being far down the source's own
# results or of a kind that is rarely what a reader wants. Measured on eval/live_questions.json.
#
# The reranker reads the title with the start and the end of the abstract: structured abstracts
# put their conclusion last. 800 characters and not 1,200, which is what pays for reading every
# candidate; on the labelled questions the order of the first results was no worse for it.
RERANK_HEAD_CHARS = 500
RERANK_TAIL_CHARS = 300
# Below this no candidate is shown. A question nobody has written about still gets fifty papers
# that share a word with it, and the reranker scores a paper that shares two of them ("Jazz cats"
# for "do left-handed cats prefer jazz?") at 2 or so, where a paper on the question scores 3.5 to
# 10. The line was at -3 until a made-up question came back with five such papers: on eight
# made-up questions (the floor_tuning set in eval/live_questions.json) it showed 37 papers and
# now shows 1.
# The price: a paper on the subject that the reranker doubts (a book the field starts from,
# whose abstract talks about something else, scored -2) is no longer shown either.
RELEVANCE_FLOOR = 2.5
# A candidate with only a title gives the reranker a dozen words to read, and it scored "Husbands,
# lovers and penguins: ... romantic comedy" 4.7 for "do penguins prefer watching romantic
# comedies?". So a title on its own must also name at least this share of the question's subject
# words before it is shown.
TITLE_ONLY_COVERS = 0.5
# Citations per year, on a log scale: 1 a year adds 0.7, 10 a year 2.4, and from 19 a year
# CITATION_MOST. On a pool where everything is on the subject the reranker gives fifteen papers
# the same score to within two points, and without this their order is chance: a paper cited five
# times came first and the one the field cites 1,800 times came twenty-second.
#
# It is a tie-break among papers that answer the question, and is kept from being more:
#   - it is capped. Uncapped it reached 5.7, where two papers on the subject are about 2 apart,
#     and a much-cited paper next to the subject came above the papers on it.
#   - it counts in full only from a relevance of CITATIONS_COUNT_IN_FULL, in part below that, and
#     not at all at CITATIONS_COUNT_FROM (the floor) or under. A paper that only just passes is
#     shown where its relevance puts it: citations never lift it. With the range at 0 to 2 a
#     much-cited book on the Eastern Roman Empire (relevance 3.5) came third for the fall of the
#     Western one, above papers on it.
#   - a paper from this year or last has had no time to be cited, and is given NEW_PAPER_BONUS
#     if it has earned less: a 2026 paper as relevant as the first result came tenth.
CITATION_WEIGHT = 1.0
CITATION_MOST = 3.0
CITATIONS_COUNT_FROM = 2.5
CITATIONS_COUNT_IN_FULL = 4.5
NEW_PAPER_BONUS = 1.5
# The source's own order, on a log scale: first place costs nothing, thirtieth 0.85.
PLACE_WEIGHT = 0.25
# Preprints, reports and the like, and a candidate whose text isn't in English, which the
# reranker (trained on English) scores more or less at random. Kept, but lower.
DEMOTION = 1.5
# What the reranker's score is moved by for how close the title is in meaning to the question:
# this many points for each 1.0 of cosine similarity (of the embedder's vectors) above or below
# MEANING_NEUTRAL. The reranker reads words: for "how do vaccines train the immune system?" it
# put a cancer-cell-membrane nanoparticle paper first (5.6, and 3 more for citations), whose
# title is 0.28 from the question where the titles of papers about vaccines are 0.55 to 0.75.
# The title alone is embedded, a dozen words: embedding the abstracts too gave a little more on
# the labelled questions (first landmark a place higher on average) for nearly twice the CPU of
# the whole ranking. It moves the order only. The floor stays on the reranker's own score:
# blended in, it hid papers on the subject whose titles are oblique.
MEANING_WEIGHT = 10.0
MEANING_NEUTRAL = 0.5
# A candidate with only a title to read. Often the best-known paper there is, so the cost is small.
NO_ABSTRACT = 0.5
# Trade newsletters and magazines reach OpenAlex typed "article". A venue named like one whose
# item has no abstract to speak of is ranked lower, like a report. A rough rule: it also catches
# the odd short piece in a journal with "Weekly" in its name, and misses a newsletter called
# anything else.
PERIODICAL = re.compile(r"\b(weekly|newsletter|magazine|news)\b", re.IGNORECASE)
SHORT_ABSTRACT_WORDS = 60

# Bounds on third-party text. An abstract goes to the page and, on /ask, into a prompt somebody
# pays for by the token.
MAX_TERMS = 12
MAX_TERM_CHARS = 40
MAX_TITLE_CHARS = 300
MAX_ABSTRACT_CHARS = 2500
MAX_AUTHORS = 10
MAX_AUTHOR_CHARS = 100
MAX_VENUE_CHARS = 120
MIN_ABSTRACT_WORDS = 8

# Recent searches, so that Search followed by Ask, or the same question from the next visitor,
# costs no request and no reranking. Small and short-lived: an entry is a few dozen abstracts.
CACHE_SECONDS = 600.0
CACHE_ENTRIES = 64
# How long a search waits for an identical one that is already under way before giving up
IN_FLIGHT_SECONDS = 20.0

UNAVAILABLE = (
    "The paper sources (OpenAlex and Semantic Scholar) couldn't be reached just now. "
    "Try again in a minute, or pick one of the collections, which don't need them."
)
OVER_LIMIT = (
    "The paper sources are over their request limit. "
    "Try again {when}, or pick one of the collections, which don't need them."
)
WENT_WRONG = (
    "Something went wrong while ranking the papers that were found. "
    "Try again, or pick one of the collections."
)
# What /search adds to an empty live result, and what the page shows for one
NO_CLOSE_MATCHES = (
    "No close matches. The sources had no paper that addresses this question closely enough to show. "
    "Try other words, a broader question, or looser filters."
)
# The other reasons a live search can come back empty. None of them means the sources were short of papers.
NO_WORDS = "Nothing to search for. The question has no words in it."
ABSTRACTS_ONLY = "No matches. All research looks through abstracts only, so no other section of a paper can match. Choose a topic to search inside papers."
NOT_FROM_THAT_SOURCE = "No close matches from that source. Try it without the source filter, or with other words."
# Semantic Scholar is the source that often doesn't answer (it refuses when busy, with a key too).
# Then a search for its papers alone has nothing to show, and "no close matches" would be untrue.
SOURCE_SILENT = "{name} didn't respond. Try again or use All sources."
SEMANTIC_SCHOLAR_SILENT = SOURCE_SILENT.format(name="Semantic Scholar")
SOURCE_NOT_ASKED = "{name} wasn't searched. Tick it under Also search, or use All sources."
# With papers to show, when a source that was asked for isn't among them
SOURCE_BUSY = "{missing} was busy, so these results are from {answered}. Try again in a few seconds."
SOURCE_MISSING = "{missing} didn't respond, so these results are from {answered}. Try again in a minute."


class LiveSearchError(Exception):
    """No source could be searched. The message is written for the person who asked."""


class SourceFailed(Exception):
    """One source didn't give a usable answer.

    `status` is the HTTP status when there was one, and `retry_after` the seconds a 429 asked for.
    """

    def __init__(self, reason: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(reason)
        self.status = status
        self.retry_after = retry_after


@dataclass
class Candidate:
    """A paper as a source returned it, with what the ranking and the merge need to know about it."""

    paper: Paper
    doi: str = ""
    place: int = 1  # its position in the results it came in, 1 first; the best of them once merged
    kind: str = ""  # OpenAlex's type: article, review, book-chapter, preprint...
    language: str = ""  # of the title and abstract, as OpenAlex reports it: "en", "de"...
    venue: str = ""  # the journal, conference or repository
    ids: frozenset = field(default_factory=frozenset)  # every DOI and OpenAlex id merged into this candidate


def now() -> float:
    """The clock the time limits, the pacing and the cache all read. Tests replace it."""
    return time.monotonic()


def wait(seconds: float) -> None:
    """The one pause there is: before the single retry OpenAlex invited. Tests replace it."""
    time.sleep(seconds)


def today() -> str:
    """The UTC date the daily OpenAlex count belongs to. Tests replace it."""
    return time.strftime("%Y-%m-%d", time.gmtime())


# --- What is sent ------------------------------------------------------------------------------

# Words that say nothing about the subject. OpenAlex requires every word of a search unless told
# otherwise, so "what role did the printing press play in..." only found papers whose text
# contains "role" and "play". The best-match search asks for any of the words instead, and leaves
# these out so that a paper isn't found for sharing only a "the" or a "much" with the question.
FUNCTION_WORDS = frozenset(
    """
    a about after all also am an and any are as at be because been before between both but by can could
    did do does doing during each for from had has have having how i if in into is its may me might more most
    much my no nor not of on once only or other our out over own s same shall she should so some such t than
    that the their them then there these they this those through to too under until up very vs versus was we
    were what when where which while whom why with within without would you your
    """.split()
)
# Filler in most questions and the subject of some: the Hall effect, impact factor, role play,
# free will, well-being, One Health, cause and effect. They are left out only when the question
# has enough other words to search for.
SOMETIMES_THE_SUBJECT = frozenset(
    """
    affect affects affected cause causes caused effect effects impact impacts influence influences influenced
    role roles play plays played evidence known happen happens happened really ever
    being it one us who will
    """.split()
)
ENOUGH_TERMS = 3
# Names a search can't be given as written: the symbols are query syntax, and are removed.
SPELLED_OUT = {"c++": "c cpp", "c#": "c csharp", "f#": "f fsharp"}

# The most-cited search requires every word it is given, so it isn't given the verbs, adverbs and
# comparisons a question is phrased with ("growing up", "later", "reduce"), nor more than the
# first EVERY_WORD_TERMS of the rest. Asked for every word of "does growing up in a high-poverty
# neighborhood reduce children's later earnings?" it returned three works.
PHRASING_WORDS = frozenset(
    """
    actually bad become becomes best better change changed changes compared current currently decline declines
    decrease decreased decreases differ different early earlier exist exists expected explain explains fall falls
    few get gets good grew grow growing grows help helped helps high higher improve improved improves increase
    increased increases large larger late later lead leads led less likely long low lower made make makes many
    mean means new often old predict predicted predicts prevent prevented prevents projected raise raised raises
    raising recent recently reduce reduced reduces reducing rise rises short small smaller still today use used
    uses using weaken weakens work worked works worse worst year years decade decades century
    """.split()
)
EVERY_WORD_TERMS = 6


def plain_words(question: str) -> list[str]:
    """The question as plain words, as typed, with nothing left that a search could read as syntax.

    Both searches have a query language, and the question is typed by a visitor. phrase() removes
    the characters that mean something in it (quotes, "|", "*", ":", parentheses and the rest).
    Hyphens become spaces (Semantic Scholar finds nothing for a hyphenated term, and a leading
    one can mean "without"), and so do the dots, commas and apostrophes phrase() keeps: "..." is
    not a question. A few names that are nothing without their symbols are spelled out first.
    """
    spelled = " ".join(SPELLED_OUT.get(word.strip("?!.,;:()").lower(), word) for word in question.split())
    return re.sub(r"[-.,']", " ", phrase(spelled)).split()


def plain_query(question: str) -> str:
    """plain_words in lower case, which turns OpenAlex's AND, OR and NOT into ordinary words."""
    return " ".join(plain_words(question)).lower()


def search_terms(question: str) -> list[str]:
    """The words of the question that say what it is about, each once, in lower case and in order. [] if there are none.

    Function words go. So do the words that are usually filler, unless fewer than ENOUGH_TERMS
    words would be left: then they are probably the subject ("what is the Hall effect?"). A word
    typed in capitals in a question that isn't all capitals is an abbreviation and always stays
    (WHO, US, IT). If nothing at all is left ("what is it?") the words themselves are used:
    better a poor search than none.
    """
    shouted = not any(letter.islower() for letter in question)
    words, subjects, possible = [], [], []
    for typed in plain_words(question):
        word = typed.lower()[:MAX_TERM_CHARS]
        abbreviation = not shouted and len(typed) > 1 and typed.isupper() and typed not in ("AND", "OR", "NOT")  # OpenAlex's operators
        words.append(word)
        if abbreviation or word not in FUNCTION_WORDS:
            possible.append(word)
            if abbreviation or word not in SOMETIMES_THE_SUBJECT:
                subjects.append(word)
    enough = len(set(subjects)) >= ENOUGH_TERMS
    return list(dict.fromkeys(subjects if enough else possible or words))[:MAX_TERMS]


def required_terms(terms: list[str]) -> list[str]:
    """The terms the most-cited search requires: the first few that aren't just how the question was phrased."""
    return ([term for term in terms if term not in PHRASING_WORDS] or terms)[:EVERY_WORD_TERMS]


def openalex_params(
    terms: list[str], min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None, every_word: bool = False
) -> dict:
    """A search of titles and abstracts: for any of the terms, best matches first, or for every one of required_terms, most cited first.

    The terms are plain words (search_terms). OpenAlex requires all the words it is given unless
    they are joined with OR, which is added here. They are the value of one parameter. `filter`
    and `sort` are built from fixed text and whole numbers only, never from what was typed.
    """
    filters = ["is_retracted:false"] + [f"type:!{kind}" for kind in OPENALEX_EXCLUDED_TYPES]
    if min_year is not None:
        filters.append(f"publication_year:>{int(min_year) - 1}")
    if max_year is not None:
        filters.append(f"publication_year:<{int(max_year) + 1}")
    if min_citations:
        filters.append(f"cited_by_count:>{int(min_citations) - 1}")
    params: dict = {
        "search.title_and_abstract": " ".join(required_terms(terms)) if every_word else " OR ".join(terms),
        "filter": ",".join(filters),
        "select": OPENALEX_SELECT,
        "per-page": OPENALEX_CITED_CANDIDATES if every_word else OPENALEX_CANDIDATES,
    }
    if every_word:
        params["sort"] = "cited_by_count:desc"
    if config.OPENALEX_API_KEY:
        params["api_key"] = config.OPENALEX_API_KEY
    return params


def semantic_scholar_params(terms: list[str], min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None) -> dict:
    params: dict = {"query": " ".join(terms), "fields": semantic_scholar.FIELDS, "limit": SEMANTIC_SCHOLAR_CANDIDATES}
    if min_year is not None or max_year is not None:
        first = "" if min_year is None else int(min_year)
        last = "" if max_year is None else int(max_year)
        params["year"] = f"{first}-{last}"
    if min_citations:
        params["minCitationCount"] = int(min_citations)
    return params


def arxiv_params(terms: list[str], min_year: int | None = None, max_year: int | None = None) -> dict:
    """What is sent to arXiv: any of the words, in the title or the abstract, best match first.

    Any subject arXiv holds, where the collector asks for four computer-science categories. The
    words are the question's content words, already stripped of query syntax, and go through the
    collector's phrase() as well, each between quotes. Asking for all of the words finds nothing
    for most questions; with any of them arXiv's own ordering puts the papers that have most
    of them first. The whole query is one URL parameter.
    """
    words = [word for word in (phrase(term) for term in terms) if word]
    query = " OR ".join(f'ti:"{word}" OR abs:"{word}"' for word in words)
    if min_year is not None or max_year is not None:
        first, last = int(min_year or 1900), int(max_year or 2200)
        query = f"({query}) AND submittedDate:[{first:04d}01010000 TO {last:04d}12312359]"
    return {"search_query": query, "start": 0, "max_results": ARXIV_CANDIDATES, "sortBy": "relevance", "sortOrder": "descending"}


# --- Fetching ----------------------------------------------------------------------------------


def seconds_asked_for(response) -> float | None:
    """The whole seconds a Retry-After header asks for, or None if it is missing or a date."""
    asked = str(response.headers.get("Retry-After", "")).strip()
    # isdigit() is also true of "²", which float() can't read
    return float(asked) if asked.isascii() and asked.isdecimal() else None


class Deadline:
    """Hangs up on a call that is still going when its time is up.

    A timeout in `requests` is for each wait for bytes, so a server that sends one byte of its
    status line every few seconds can hold a call for as long as it likes, and until the headers
    are in there is no response to close. This keeps the sockets a call opens and, when the time
    is up, shuts them, which ends whatever read is waiting on them.
    """

    def __init__(self, seconds: float):
        self._lock = threading.Lock()
        self._sockets: list = []
        self._over = False
        self._timer = threading.Timer(seconds, self.hang_up)
        self._timer.daemon = True
        self._timer.start()

    def note(self, sock) -> None:
        """A socket the call has just opened. One opened after the time is up is shut at once."""
        with self._lock:
            self._sockets.append(sock)
            if self._over:
                self._shut(sock)

    def hang_up(self) -> None:
        with self._lock:
            self._over = True
            for sock in self._sockets:
                self._shut(sock)

    def over(self) -> bool:
        with self._lock:
            return self._over

    def cancel(self) -> None:
        self._timer.cancel()

    @staticmethod
    def _shut(sock) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already closed


class _NotedSockets(requests.adapters.HTTPAdapter):
    """The ordinary adapter, except that every socket it opens is shown to a Deadline.

    urllib3 makes the socket in HTTPConnection._new_conn, before any TLS handshake, so a
    handshake that drips is covered too. That method is urllib3's own business: urllib3 is
    pinned, and the test with a server that drips its headers fails if an upgrade moves it.
    """

    def __init__(self, deadline: Deadline):
        self._deadline = deadline
        super().__init__()

    def init_poolmanager(self, *args, **kwargs) -> None:
        super().init_poolmanager(*args, **kwargs)
        deadline = self._deadline

        class Plain(urllib3.connection.HTTPConnection):
            def _new_conn(self):
                sock = super()._new_conn()
                deadline.note(sock)
                return sock

        class Secure(urllib3.connection.HTTPSConnection):
            def _new_conn(self):
                sock = super()._new_conn()
                deadline.note(sock)
                return sock

        class PlainPool(urllib3.HTTPConnectionPool):
            ConnectionCls = Plain

        class SecurePool(urllib3.HTTPSConnectionPool):
            ConnectionCls = Secure

        self.poolmanager.pool_classes_by_scheme = {"http": PlainPool, "https": SecurePool}


def http_get(url: str, deadline: Deadline, **how) -> requests.Response:
    """requests.get, with the sockets it opens shown to the deadline. The one place the network is touched; tests replace it."""
    with requests.Session() as session:
        session.mount("https://", _NotedSockets(deadline))
        session.mount("http://", _NotedSockets(deadline))
        return session.get(url, **how)


def get_body(url: str, params: dict, headers: dict | None, seconds: float) -> bytes:
    """One GET, no retries, no redirects, at most MAX_RESPONSE_BYTES read, and done within `seconds`.

    `requests` times each wait for bytes, not the whole call. So a Deadline hangs up after
    `seconds` wherever the call has got to, the status line and headers included, and the body is
    read as it arrives (read1 returns what one read of the socket gave, it doesn't wait to fill a
    buffer) with the clock checked after every read.

    Raises SourceFailed for a reply that can't be used, and whatever `requests` raises when no
    reply arrived at all.
    """
    give_up_at = now() + seconds
    deadline = Deadline(seconds)
    try:
        with http_get(
            url, deadline=deadline, params=params, headers=headers, timeout=(CONNECT_TIMEOUT, min(READ_TIMEOUT, seconds)), allow_redirects=False, stream=True
        ) as response:
            if response.status_code != 200:
                raise SourceFailed(f"HTTP {response.status_code}", response.status_code, seconds_asked_for(response))
            body = bytearray()
            while True:
                if now() > give_up_at:
                    raise SourceFailed("the response took too long to arrive")
                try:
                    chunk = response.raw.read1(READ_CHUNK, decode_content=True)
                except (urllib3.exceptions.HTTPError, OSError) as error:
                    # Reading past requests means its errors aren't translated; say no more than the kind
                    raise SourceFailed(f"the connection failed while the response was being read ({type(error).__name__})") from None
                if not chunk:
                    if deadline.over():
                        raise SourceFailed("the response took too long to arrive")  # hung up on: this is not its end
                    break
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise SourceFailed("the response was larger than any search result should be")
    finally:
        deadline.cancel()
    return bytes(body)


def get_json(url: str, params: dict, headers: dict | None, seconds: float) -> dict:
    """get_body, for a source that answers with a JSON object."""
    data = json.loads(get_body(url, params, headers, seconds))
    if not isinstance(data, dict):
        raise SourceFailed("the response wasn't a JSON object")
    return data


def results_in(data: dict, name: str) -> list:
    """The list of results in a reply. A reply without one is a failure, not "nothing found"."""
    found = data.get(name)
    if not isinstance(found, list):
        raise SourceFailed(f"the response had no list of {name}")
    return found


def text(value, limit: int) -> str:
    """A string from a source on one line, cut to `limit`, safe to encode. "" for anything else.

    JSON can carry half of a surrogate pair ("\\ud83d" alone). Python accepts it in a str and
    then fails when the response is encoded, so it is replaced here.
    """
    if not isinstance(value, str):
        return ""
    return cut(" ".join(value.encode("utf-8", "replace").decode("utf-8").split()), limit)


def cut(value: str, limit: int) -> str:
    """The text, ended at a word and marked with "…" if it was longer than `limit` characters."""
    if len(value) <= limit:
        return value
    return value[:limit].rsplit(" ", 1)[0].rstrip() + " …"


# Scripts written without spaces between words, where counting words says nothing about length
UNSPACED = re.compile(r"[฀-๿぀-ヿ㐀-鿿가-힯]")
# Text that is put where the abstract goes and isn't one. Narrower than papertrail/clean.py: that
# list was made for AI papers, and "embargo" is a subject in economics. A paper whose abstract
# is one of these is kept and treated as having a title only.
#
# What can open a text of any length and settles it: a statement that there is no abstract, a
# heading for a declaration, a copyright line, thanks and funding, a journal's front matter, a
# web page's furniture ("Previous articleNext article", "Open AccessCCS Chemistry"), a citation.
OPENS_A_NON_ABSTRACT = re.compile(
    r"""^\W*(?:
        (?:there\ is\ )?no\ abstract\b
      | (?:an?\ |the\ )?abstract\ (?:is\ |was\ )?(?:not|un)\ ?(?:available|provided|included|supplied)
      | not\ available\b | n/a\b
      | this\ (?:article|paper|item|record|document|publication|content)\ (?:has|contains|does\ not\ have|doesn't\ have|comes\ with)\ (?:no|an?)\ abstract
      | (?:conflicts?|declarations?|disclosures?)\ of\ (?:competing\ |conflicting\ |potential\ )?(?:interests?|conflicts?)(?:\ statement)?\s*(?:[:.]|none\b|the\ authors?\b|no(?:ne|thing)?\ (?:declared|to\ declare|reported))
      | competing\ (?:financial\ )?interests?\s*[:.]
      | (?:author\ )?disclosures?\s*[:.]
      | (?:the\ )?authors?\ (?:have|has|declares?|declared|reports?|reported|discloses?|disclosed)\b[^.]{0,80}\bno\b[^.]{0,60}\b(?:conflicts?|competing|disclosures?|financial\ (?:interests?|relationships?))
      | (?:©|\(c\)\s*(?:19|20)\d\d|copyright\s*(?:©|\(c\)|(?:19|20)\d\d|by\b))
      | all\ rights\ reserved
      | (?:funding|financial\ support|acknowledge?ments?|grant\ support)\s*[:.]
      | this\ (?:work|study|research|project|paper|survey|article|publication)\ (?:was|is|has\ been)\ (?:\w+\ ){0,2}(?:supported|funded|financed|sponsored)\b
      | supported\ (?:in\ part\ )?by\b
      | the\ authors?\ (?:would\ like\ to\ |gratefully\ |wish\ to\ )?(?:thank|acknowledge)\b
      | we\ (?:would\ like\ to\ |gratefully\ |wish\ to\ )?thank\b
      | table\ of\ contents\b | contents\s*[:.] | front\ ?matter\b | back\ ?matter\b | editorial\ board\b
      | issue\ information\b | masthead\b | cover\ (?:image|picture|art)\b | instructions\ (?:for|to)\ authors\b | aims\ (?:and|&)\ scope\b
      | this\ chapter\ contains\ sections?\ titled
      | previous\ article\s*(?:next\ article|free|open\ access) | (?:article\ )?(?:free|open|full)\ access(?=[a-z]|\s*article\b) | you\ have\ access
      | citation\s*: | in:\s | \((?:19|20)\d\d\)\.
      | this\ (?:article|paper|chapter)\ was\ (?:originally|first|previously)\ published\ in
    )""",
    re.IGNORECASE | re.VERBOSE,
)
# What gives a short text away wherever it stands. In a full abstract the same words are a
# closing line ("The authors declare no conflict of interest.") and the abstract is kept.
MARKS_A_SHORT_NON_ABSTRACT = re.compile(
    r"""(?:
        \bno\ (?:potential\ |known\ |relevant\ )?(?:conflicts?\ of\ interest|competing\ (?:financial\ )?interests?)
      | \b(?:declares?|declared?|reports?|reported|discloses?|disclosed)\ (?:that\ )?(?:they\ have\ |there\ (?:is|are)\ )?no\ (?:\w+\ ){0,2}(?:conflicts?|competing|disclosures?)
      | \ball\ rights\ reserved\b | ©\s*(?:19|20)\d\d
      | \b(?:work|study|research|project|survey|paper|article)\ (?:(?:was|is|were|has\ been)\ (?:\w+\ ){0,2}|(?:originally|partially|partly|jointly)\ )(?:supported|funded|financed)\ by\b
      | \bcorresponding\ author\ is\b | \[email(?:\ | )protected\]
      | \bversion\ of\ record\ is\ available\b
      | \b(?:vol\.?|volume)\ ?\d+,?\ (?:no\.?|issue)\ ?\d+ | \b\d+\s?\(\d+\)\s?:\s?\d+\s?[-–]\s?\d+ | \bpp?\.\s?\[?\d+\]?\s?[-–]\s?\d+
    )""",
    re.IGNORECASE | re.VERBOSE,
)
# Furniture of the page an "abstract" was scraped from, which gives it away at any length
PAGE_FURNITURE = re.compile(
    r"search for more articles by this author|add to favorites\s*download citation|more articles by this author|GBS_insertPreviewButtonPopup"
    r"|an abstract is not available for this content|a preview has been provided|as you have access to this content"
    r"|was exported from|this report was prepared as an account of",
    re.IGNORECASE,
)
SHORT_NON_ABSTRACT_WORDS = 60


def is_boilerplate(abstract: str) -> bool:
    """Whether a text in the abstract's place is something else: a declaration, a copyright line, thanks, front matter.

    OpenAlex takes abstracts from publishers' pages, and for some papers what was there was the
    conflict-of-interest statement or the page's own menus. Shown as an abstract it reads as
    one, and the reranker and the answering model would take it for what the paper says.
    """
    if OPENS_A_NON_ABSTRACT.search(abstract) or PAGE_FURNITURE.search(abstract):
        return True
    return len(abstract.split()) < SHORT_NON_ABSTRACT_WORDS and bool(MARKS_A_SHORT_NON_ABSTRACT.search(abstract))


def live_abstract(value) -> str:
    """A tidied abstract, or "" if the text isn't one. The candidate is kept either way.

    Shorter texts pass than in the curated collections (8 words, not 15), and a text in a script
    without spaces is measured in characters.
    """
    abstract = ABSTRACT_PREFIX.sub("", text(value, MAX_ABSTRACT_CHARS * 2))
    long_enough = len(abstract.split()) >= MIN_ABSTRACT_WORDS or (UNSPACED.search(abstract) and len(abstract) >= 4 * MIN_ABSTRACT_WORDS)
    if not long_enough or is_boilerplate(abstract) or CITATION.search(abstract):
        return ""
    return cut(abstract, MAX_ABSTRACT_CHARS)


def whole_number(value, lowest: int, highest: int) -> int | None:
    """The value if it is an integer in a believable range, else None."""
    if isinstance(value, int) and not isinstance(value, bool) and lowest <= value <= highest:
        return value
    return None


def tidy(paper: Paper) -> Paper | None:
    """A paper from a source with every field the right type and a bounded size; None if it has no title.

    The sources are trusted to be up, not to be right: a title that is a number, a year with four
    thousand digits or an author list a megabyte long would otherwise reach the reranker, the
    page and the prompt.
    """
    title = text(paper.title, MAX_TITLE_CHARS)
    if not title:
        return None
    authors = paper.authors if isinstance(paper.authors, list) else []
    return Paper(
        title=title,
        abstract=live_abstract(paper.abstract),
        authors=[name for name in (text(a, MAX_AUTHOR_CHARS) for a in authors[: MAX_AUTHORS * 3]) if name][:MAX_AUTHORS],
        year=whole_number(paper.year, 1000, 2200),
        source=paper.source,
        citation_count=whole_number(paper.citation_count, 0, 10**8),
        url=web_url(text(paper.url, 2000)),
    )


def bare_doi(doi) -> str:
    """A DOI without its resolver address and in lower case, so both sources' forms compare equal."""
    doi = text(doi, 300).lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        doi = doi.removeprefix(prefix)
    return doi


def openalex_link(work: dict, link: str) -> str:
    """The link for an OpenAlex work: its DOI, else a copy anyone can open, else what it had.

    Without a DOI the collector's link is the page OpenAlex found the work on, and for some that
    is a database that asks for a login (EBSCO). OpenAlex's open-access location, when it has
    one, is a page a visitor can read.
    """
    if bare_doi(work.get("doi")):
        return link
    location = work.get("best_oa_location")
    if not isinstance(location, dict):
        return link
    return web_url(text(location.get("landing_page_url"), 2000)) or web_url(text(location.get("pdf_url"), 2000)) or link


def openalex_candidate(work: dict) -> Candidate | None:
    paper = tidy(openalex.parse_work(work))
    if paper is None:
        return None
    paper = replace(paper, url=openalex_link(work, paper.url))
    location = work.get("primary_location")
    published_in = location.get("source") if isinstance(location, dict) else None
    venue = published_in.get("display_name") if isinstance(published_in, dict) else None
    doi = bare_doi(work.get("doi"))
    ids = frozenset({doi, text(work.get("id"), 100)} - {""})
    return Candidate(paper, doi, kind=text(work.get("type"), 40), language=text(work.get("language"), 12), venue=text(venue, MAX_VENUE_CHARS), ids=ids)


def semantic_scholar_candidate(item: dict) -> Candidate | None:
    paper = tidy(semantic_scholar.parse_item(item))
    if paper is None:
        return None
    doi = bare_doi((item.get("externalIds") or {}).get("DOI"))
    return Candidate(paper, doi, venue=text(item.get("venue"), MAX_VENUE_CHARS), ids=frozenset({doi} - {""}))


# Where an Atom entry says which paper it is: http://arxiv.org/abs/2101.00001v2, or the older
# http://arxiv.org/abs/hep-th/9901001v1. The version is not part of the paper's identity.
ARXIV_ENTRY_ID = re.compile(r"^https?://arxiv\.org/abs/([a-z\-]+(?:\.[a-z\-]+)?/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?$", re.IGNORECASE)
DECLARES_A_DOCUMENT_TYPE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
ATOM_FEED = "{http://www.w3.org/2005/Atom}feed"


def arxiv_entries(body: bytes) -> list[ET.Element]:
    """The entries of arXiv's Atom reply. Anything that isn't such a reply is a failure, not "nothing found".

    A reply that declares a document type is refused unread: that is where XML's entities are
    defined, which a parser can be made to expand without end, and arXiv's feed has none.
    ElementTree fetches nothing from outside the document either way.
    """
    if DECLARES_A_DOCUMENT_TYPE.search(body):
        raise SourceFailed("the response declared a document type")
    try:
        feed = ET.fromstring(body)
    except ET.ParseError:
        raise SourceFailed("the response wasn't XML") from None
    if feed.tag != ATOM_FEED:
        raise SourceFailed("the response wasn't an Atom feed")
    return feed.findall("atom:entry", arxiv_collector.NS)


def arxiv_candidate(entry: ET.Element) -> Candidate | None:
    """One entry as a candidate: a preprint, linked to its page on arXiv, under arXiv's own DOI.

    Every arXiv paper has the DOI 10.48550/arXiv.<id>, and OpenAlex lists its copy under the
    same one, so the two merge by DOI. A published version has another DOI and merges by title
    and author, and since arXiv's is a preprint DOI the published record is the one kept.
    An entry that is arXiv reporting an error has no paper id and is left out.
    """
    named = ARXIV_ENTRY_ID.match(arxiv_collector.clean(entry.findtext("atom:id", "", arxiv_collector.NS)))
    if named is None:
        return None
    number = named.group(1)
    paper = tidy(replace(arxiv_collector.parse_entry(entry), url=f"https://arxiv.org/abs/{number}"))
    if paper is None:
        return None
    doi = f"10.48550/arxiv.{number.lower()}"
    return Candidate(paper, doi, kind="preprint", venue="arXiv preprint", ids=frozenset({doi}))


def candidates_from(items: list, parse) -> list[Candidate]:
    """Parse each item a source returned, leaving out any that isn't shaped like a paper."""
    found: list[Candidate] = []
    for item in items:
        try:
            candidate = parse(item)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if candidate is not None:
            found.append(replace(candidate, place=len(found) + 1))
    return found


class Pacing:
    """Says when a source may be asked again. Shared by every request thread; never waits."""

    def __init__(self):
        self._lock = threading.Lock()
        self._free_at = 0.0

    def take_turn(self, gap: float) -> bool:
        """True if a request may go now; the next one may go `gap` seconds later."""
        with self._lock:
            if now() < self._free_at:
                return False
            self._free_at = now() + gap
            return True

    def rest(self, seconds: float) -> None:
        """No request for at least this long from now."""
        with self._lock:
            self._free_at = max(self._free_at, now() + seconds)

    def resting_for(self) -> float:
        """Seconds until a request may go; 0 if one may go now."""
        with self._lock:
            return max(self._free_at - now(), 0.0)

    def reset(self) -> None:
        with self._lock:
            self._free_at = 0.0

    def turn_or_why_not(self, gap: float) -> str | None:
        """None if a request may go now (and the turn is taken). Otherwise why it may not.

        "busy" when another request has just gone and the gap between two isn't over, which a
        few seconds cure; "silent" when the source is being left alone after failing, which
        takes about a minute.
        """
        with self._lock:
            waiting = self._free_at - now()
            if waiting <= 0:
                self._free_at = now() + gap
                return None
            return "busy" if waiting <= gap else "silent"


class DailyCount:
    """Counts requests in the current UTC day and refuses once the day's allowance is spent."""

    def __init__(self):
        self._lock = threading.Lock()
        self._day = ""
        self._made = 0

    def allowance(self) -> int:
        if config.OPENALEX_DAILY_CALLS > 0:
            return config.OPENALEX_DAILY_CALLS
        return OPENALEX_DAILY_CALLS_WITH_KEY if config.OPENALEX_API_KEY else OPENALEX_DAILY_CALLS_WITHOUT_KEY

    def spent(self) -> bool:
        with self._lock:
            return self._day == today() and self._made >= self.allowance()

    def count_one(self) -> bool:
        """Count a request about to be made. False, and nothing counted, if the day is spent."""
        with self._lock:
            if self._day != today():
                self._day, self._made = today(), 0
            if self._made >= self.allowance():
                return False
            self._made += 1
            return True

    def give_one_back(self) -> None:
        """Uncount a request that never got a reply."""
        with self._lock:
            self._made = max(self._made - 1, 0)

    def reset(self) -> None:
        with self._lock:
            self._day, self._made = "", 0


class InARow:
    """How many times running something has happened, for every request thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._count = 0

    def one_more(self) -> None:
        with self._lock:
            self._count += 1

    def none(self) -> None:
        with self._lock:
            self._count = 0

    def count(self) -> int:
        with self._lock:
            return self._count


_semantic_scholar = Pacing()
_arxiv = Pacing()
_openalex = Pacing()  # only ever rests: after a 429, for as long as OpenAlex asked
_openalex_most_cited = Pacing()  # the same, for the search that can be done without
_openalex_today = DailyCount()
_openalex_refusals = InARow()  # 429s that closed OpenAlex since it last answered


def fetch_openalex(
    terms: list[str], min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None, every_word: bool = False
) -> list[Candidate]:
    """One of the two OpenAlex searches, counted against the day's allowance.

    Every request that gets a reply is counted, the retry too. One that got none (no connection,
    or nothing came back in time) is given back: OpenAlex didn't count it either.

    A 429 to the best-match search closes OpenAlex to every search for as long as it asked, after
    one retry if it asked for two seconds or less. A 429 to the most-cited search, which the
    search can do without, only stops that one being asked for a while.
    """
    params = openalex_params(terms, min_year, max_year, min_citations, every_word)
    for attempt in (1, 2):
        if not _openalex_today.count_one():
            raise SourceFailed("this instance's OpenAlex allowance for today is spent", 429)
        try:
            data = get_json(OPENALEX_URL, params, None, OPENALEX_SECONDS)
            break
        except requests.RequestException:
            _openalex_today.give_one_back()
            raise
        except SourceFailed as failure:
            if failure.status != 429:
                raise
            asked = failure.retry_after
            closed_for = min(OPENALEX_CLOSED_SECONDS if asked is None else asked, OPENALEX_CLOSED_AT_MOST)
            if every_word:
                _openalex_most_cited.rest(closed_for)
                raise
            if attempt == 1 and asked is not None and asked <= OPENALEX_RETRY_WITHIN_SECONDS:
                wait(asked)
                continue
            _openalex.rest(closed_for)
            _openalex_refusals.one_more()
            raise
    if not every_word:
        _openalex_refusals.none()
    return candidates_from(results_in(data, "results"), openalex_candidate)


def fetch_semantic_scholar(terms: list[str], min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None) -> list[Candidate]:
    headers = {"x-api-key": config.SEMANTIC_SCHOLAR_API_KEY} if config.SEMANTIC_SCHOLAR_API_KEY else None
    params = semantic_scholar_params(terms, min_year, max_year, min_citations)
    try:
        data = get_json(SEMANTIC_SCHOLAR_URL, params, headers, SEMANTIC_SCHOLAR_SECONDS)
        found = results_in(data, "data")
    except Exception:
        # Refused, unreachable, slow or not making sense: whichever it is, give it a minute
        _semantic_scholar.rest(SEMANTIC_SCHOLAR_REST_SECONDS)
        raise
    finally:
        # The gap is measured from the end of a request too, as the collector measures it
        _semantic_scholar.rest(SEMANTIC_SCHOLAR_GAP_SECONDS)
    return candidates_from(found, semantic_scholar_candidate)


def fetch_arxiv(terms: list[str], min_year: int | None = None, max_year: int | None = None) -> list[Candidate]:
    try:
        entries = arxiv_entries(get_body(ARXIV_URL, arxiv_params(terms, min_year, max_year), None, ARXIV_SECONDS))
    except Exception:
        # Refused, unreachable, slow or not making sense: whichever it is, give it a minute
        _arxiv.rest(ARXIV_REST_SECONDS)
        raise
    finally:
        # Three seconds from the end of a request too, which is how arXiv counts
        _arxiv.rest(ARXIV_GAP_SECONDS)
    return candidates_from(entries, arxiv_candidate)


def allowed_extra_sources() -> tuple[str, ...]:
    """The extra sources this server lets a search ask: all of them unless config switches one off."""
    allowed = {"arxiv": config.LIVE_ARXIV, "semantic_scholar": config.LIVE_SEMANTIC_SCHOLAR}
    return tuple(name for name in EXTRA_SOURCES if allowed[name])


def extra_sources(arxiv: bool | None = None, semantic_scholar: bool | None = None) -> tuple[str, ...]:
    """The extra sources one search asks, in a fixed order: those it said yes to, of those allowed.

    None for a source means the search didn't say, and then ASKED_UNLESS_SAID decides.
    """
    said = {"arxiv": arxiv, "semantic_scholar": semantic_scholar}
    return tuple(name for name in allowed_extra_sources() if (name in ASKED_UNLESS_SAID if said[name] is None else said[name]))


def _outcome(name: str, call: Future | None, wait: float) -> tuple[list[Candidate] | None, Exception | None]:
    """What a source returned, or None and the reason when it didn't.

    Nothing a source does is allowed to stop the search: a refusal, a timeout, an answer that
    isn't JSON and a bug in the parsing all end here, as a line in the log with any key blanked.
    """
    if call is None:
        return None, None
    try:
        return call.result(timeout=max(wait, 0.0)), None
    except TimeoutError as error:
        log.warning("Live search: %s didn't answer in time.", name)
        return None, error
    except Exception as error:  # noqa: BLE001 - see the docstring
        log.warning("Live search: %s failed: %s: %s", name, type(error).__name__, without_secrets(error))
        return None, error


def over_limit(seconds: float | None = None) -> str:
    """The sentence for a visitor when OpenAlex won't take more requests, with when to come back.

    No `seconds` means this instance's own count for the day is spent: tomorrow. Otherwise it is
    how long OpenAlex is closed for, unless it has refused several times running, which is what
    its own daily budget being spent looks like: then a few seconds would be a false promise.
    """
    if seconds is None:
        return OVER_LIMIT.format(when="tomorrow")
    if _openalex_refusals.count() >= OPENALEX_REFUSALS_THAT_MEAN_THE_DAY:
        return OVER_LIMIT.format(when="later today or tomorrow")
    return OVER_LIMIT.format(when="in a minute" if seconds > 45 else f"in about {max(int(math.ceil(seconds / 5.0)) * 5, 5)} seconds")


def fetch_candidates(
    terms: list[str], min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None, also: tuple[str, ...] = ()
) -> tuple[list[Candidate], bool, dict[str, str]]:
    """Make the searches at once. Returns the candidates, OpenAlex's first; whether every search answered; and the extra sources that didn't, with why.

    OpenAlex's best-match search is the one that has to answer. Its most-cited search adds
    candidates when it answers too (it isn't asked for a while after a 429 of its own). `also`
    names the extra sources this search asked for (see extra_sources): each adds candidates
    when it is allowed a turn and replies within its few seconds; otherwise the search goes on
    without it, and it is in the last value as "busy" (its turn hadn't come round, or it is being
    left alone after a failure) or "silent" (asked, and no usable answer). If the best-match
    search fails, whatever the others found is used; if that is nothing, the search has failed.
    While OpenAlex has said to stay away, or today's allowance is spent, nothing is asked at all.

    "Every search answered" is what makes a result worth keeping: one made while a search that
    should have contributed was failing, slow or being left alone is the best that could be done
    just then, and asking again may do better.
    """
    if _openalex.resting_for() > 0:
        raise LiveSearchError(over_limit(_openalex.resting_for()))
    if _openalex_today.spent():
        raise LiveSearchError(over_limit())

    started = now()
    workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="live-search")
    try:
        primary = workers.submit(fetch_openalex, terms, min_year, max_year, min_citations)
        cited = None
        if _openalex_most_cited.resting_for() <= 0:
            cited = workers.submit(fetch_openalex, terms, min_year, max_year, min_citations, True)
        missing: dict[str, str] = {}
        bonus = None
        if "semantic_scholar" in also:
            not_now = _semantic_scholar.turn_or_why_not(SEMANTIC_SCHOLAR_GAP_SECONDS)
            if not_now:
                missing["semantic_scholar"] = not_now
            else:
                bonus = workers.submit(fetch_semantic_scholar, terms, min_year, max_year, min_citations)
        # arXiv counts no citations, so with a minimum set none of its papers could be shown: it isn't asked
        preprints = None
        if "arxiv" in also and not min_citations:
            not_now = _arxiv.turn_or_why_not(ARXIV_GAP_SECONDS)
            if not_now:
                missing["arxiv"] = not_now
            else:
                preprints = workers.submit(fetch_arxiv, terms, min_year, max_year)
        # Each wait is measured from the start: time spent waiting for one is time the other had too
        from_openalex, failure = _outcome("OpenAlex", primary, started + OPENALEX_SECONDS + 1.0 - now())
        most_cited, _ = _outcome("OpenAlex (most cited)", cited, started + OPENALEX_SECONDS + 1.0 - now())
        from_semantic_scholar, _ = _outcome("Semantic Scholar", bonus, started + SEMANTIC_SCHOLAR_SECONDS - now())
        from_arxiv, _ = _outcome("arXiv", preprints, started + ARXIV_SECONDS + 0.5 - now())
        if bonus is not None and not bonus.done():
            _semantic_scholar.rest(SEMANTIC_SCHOLAR_REST_SECONDS)
        if preprints is not None and not preprints.done():
            _arxiv.rest(ARXIV_REST_SECONDS)
    finally:
        # A call still running is left to reach its own time limit; nobody is waiting for it
        workers.shutdown(wait=False, cancel_futures=True)

    if from_openalex is None and not most_cited and not from_semantic_scholar and not from_arxiv:
        if getattr(failure, "status", None) != 429:
            raise LiveSearchError(UNAVAILABLE)
        raise LiveSearchError(over_limit() if _openalex_today.spent() else over_limit(_openalex.resting_for() or OPENALEX_CLOSED_SECONDS))
    if bonus is not None and from_semantic_scholar is None:
        missing["semantic_scholar"] = "silent"
    if preprints is not None and from_arxiv is None:
        missing["arxiv"] = "silent"
    whole = from_openalex is not None and most_cited is not None and not missing
    return (from_openalex or []) + (most_cited or []) + (from_arxiv or []) + (from_semantic_scholar or []), whole, missing


# --- Merging -----------------------------------------------------------------------------------

# DOI prefixes of preprint servers and of repositories anyone can deposit in: arXiv, bioRxiv and
# medRxiv, SSRN, PsyArXiv, ChemRxiv, Research Square, then SocArXiv, EarthArXiv, engrXiv, OSF (two),
# Preprints.org, Authorea, TechRxiv, Zenodo, figshare and ResearchGate. A DOI from one of these
# doesn't make a record the published paper.
PREPRINT_DOIS = (
    "10.48550/", "10.1101/", "10.2139/ssrn", "10.31234/", "10.26434/", "10.21203/",
    "10.31235/", "10.31223/", "10.31224/", "10.31219/", "10.17605/", "10.20944/", "10.22541/", "10.36227/", "10.5281/", "10.6084/", "10.13140/",
)  # fmt: skip


def title_key(title: str) -> str:
    """A title reduced to its letters and digits in any script, for telling two copies of a paper apart.

    papertrail/merge.py keeps only a-z and 0-9, which is right for the curated AI collections and
    makes every Russian or Chinese title the same empty string. This one never comes out empty
    for a title that has any text.
    """
    folded = unicodedata.normalize("NFKC", title).casefold()
    return " ".join(re.sub(r"[\W_]+", " ", folded).split()) or " ".join(folded.split())


def surnames(paper: Paper) -> set[str]:
    return {key.split()[-1] for key in (title_key(name) for name in paper.authors) if key}


def dois(candidate: Candidate) -> set[str]:
    return {known for known in candidate.ids if known.startswith("10.")}


def same_paper_by_title(kept: Candidate, other: Candidate) -> bool:
    """Whether two records with the same title but no DOI in common are one paper.

    A title is not an identity: "Introduction" names thousands of papers, and anyone can post a
    preprint under the title of a famous one. So the two must also share an author, and when both
    have a DOI of their own, one must be a preprint server's or the years must match (a preprint
    and its published version; the same paper in two sources).
    """
    if not surnames(kept.paper) & surnames(other.paper):
        return False
    if not dois(kept) or not dois(other):
        return True
    if is_preprint(kept) or is_preprint(other):
        return True
    return kept.paper.year is not None and kept.paper.year == other.paper.year


def is_preprint(candidate: Candidate) -> bool:
    """Whether every DOI the record has is a preprint server's. A record with no DOI isn't one."""
    return bool(dois(candidate)) and all(doi.startswith(PREPRINT_DOIS) for doi in dois(candidate))


def is_published(candidate: Candidate) -> bool:
    """Whether the record has a DOI that is not a preprint server's."""
    return bool(dois(candidate)) and not is_preprint(candidate)


def joined(kept: Candidate, other: Candidate) -> Candidate:
    """The record that stays when two share only a title: itself, labelled with the other's source.

    A title match is not proof that it is the same paper, so nothing of the other record's is
    taken: not its abstract, its authors, its citation count, its link or its ids. A paper
    OpenAlex has no abstract for is shown without one, however long an abstract a preprint under
    the same title offers.
    """
    sources = kept.paper.source.split(",")
    source = ",".join(sources + [s for s in other.paper.source.split(",") if s not in sources])
    return replace(kept, paper=replace(kept.paper, source=source), place=min(kept.place, other.place))


def merge_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """One candidate per paper. The first copy keeps its position, so OpenAlex's should come first.

    First, records with the same DOI or the same OpenAlex id (both OpenAlex searches often return
    the same work) are the same paper and are combined field by field the way papertrail/merge.py
    does it: the longer abstract, the higher citation count. Then, of the records that are left,
    two that only share a title become one when same_paper_by_title says so. The one that stays
    is the published paper if the other is its preprint, otherwise the first, and it takes nothing
    from the other but its source label and its place if that is better. A preprint cited more
    than its published paper is left beside it: see the comment below.

    The two steps are separate so that a title match can never open the way to a field-by-field
    merge: the record that went stays gone, and its ids match nothing afterwards.
    """
    same: list[Candidate] = []
    by_id: dict[str, int] = {}
    for candidate in candidates:
        at = next((by_id[known] for known in sorted(candidate.ids) if known in by_id), None)
        if at is None:
            at = len(same)
            same.append(candidate)
        else:
            kept = same[at]
            same[at] = Candidate(
                combine(kept.paper, candidate.paper), kept.doi or candidate.doi, min(kept.place, candidate.place),
                kept.kind or candidate.kind, kept.language or candidate.language, kept.venue or candidate.venue, kept.ids | candidate.ids,
            )  # fmt: skip
        for known in candidate.ids:
            by_id.setdefault(known, at)

    merged: list[Candidate] = []
    by_title: dict[str, list[int]] = {}
    for candidate in same:
        key = title_key(candidate.paper.title)
        at = next((i for i in by_title.get(key, []) if same_paper_by_title(merged[i], candidate)), None)
        if at is None:
            by_title.setdefault(key, []).append(len(merged))
            merged.append(candidate)
        elif is_preprint(merged[at]) == is_preprint(candidate) or not (is_published(merged[at]) or is_published(candidate)):
            merged[at] = joined(merged[at], candidate)  # not a preprint and its published paper: the first stays
        else:
            preprint, published = (merged[at], candidate) if is_preprint(merged[at]) else (candidate, merged[at])
            if (preprint.paper.citation_count or 0) > (published.paper.citation_count or 0):
                # A preprint cited more than the "published" record under its title. One of the
                # two may not be what it seems (a journal DOI can be bought, a count inflated),
                # and which can't be told from here, so neither is dropped.
                by_title[key].append(len(merged))
                merged.append(candidate)
            else:
                merged[at] = joined(published, preprint)  # the published paper, where the first of them stood
    return merged


def paper_id(candidate: Candidate) -> str:
    """An id for a result: from its DOI, else its OpenAlex id, else its title, first author and year.

    Not from the title alone: two papers can share one, and the similarity worked out for a
    result is kept under this id.
    """
    paper = candidate.paper
    known = candidate.doi or next(iter(sorted(candidate.ids)), "")
    identity = known or "|".join([title_key(paper.title), title_key(paper.authors[0]) if paper.authors else "", str(paper.year or "")])
    return hashlib.sha1(identity.encode()).hexdigest()


# --- Ranking -----------------------------------------------------------------------------------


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


def as_result(candidate: Candidate) -> dict:
    """A candidate in the shape papertrail.search.search() returns, plus its venue, type and language."""
    paper = candidate.paper
    return {
        "paper_id": paper_id(candidate),
        "title": paper.title,
        "abstract": paper.abstract,
        "matched_chunk": paper.abstract,
        "matched_section": "abstract",
        "authors": list(paper.authors),
        "year": paper.year,
        "source": paper.source,
        "citation_count": paper.citation_count,
        "url": paper.url,
        "venue": candidate.venue,
        "type": candidate.kind,
        "language": candidate.language,
    }


def shortlist(candidates: list[Candidate]) -> list[Candidate]:
    """At most RERANK_POOL candidates for the reranker: the ones their search placed highest.

    The searches fetch no more than that between them, so this only cuts when a source sends
    more than it was asked for. Then each contributes from the top of its own results. The order
    that comes out is the order that went in.
    """
    if len(candidates) <= RERANK_POOL:
        return candidates
    best = sorted(range(len(candidates)), key=lambda i: (candidates[i].place, i))[:RERANK_POOL]
    return [candidates[i] for i in sorted(best)]


def rerank_text(paper: Paper) -> str:
    """What the reranker reads: the title, then the start and the end of the abstract."""
    abstract = paper.abstract
    if len(abstract) > RERANK_HEAD_CHARS + RERANK_TAIL_CHARS:
        abstract = f"{abstract[:RERANK_HEAD_CHARS]} … {abstract[-RERANK_TAIL_CHARS:]}"
    return f"{paper.title}. {abstract}" if abstract else paper.title


def title_similarities(question: str, titles: list[str]) -> list[float]:
    """How close each title is in meaning to the question: the cosine of their embeddings, -1 to 1."""
    if not titles:
        return []
    asked, *vectors = embed([question, *titles])
    return [sum(a * b for a, b in zip(asked, vector)) for vector in vectors]


def citation_bonus(paper: Paper, this_year: int, relevance: float) -> float:
    """What being cited adds to a paper's score: more for more citations a year, and nothing unless it is relevant."""
    age = max(this_year - paper.year, 0) + 1 if paper.year is not None else 10
    earned = min(CITATION_WEIGHT * math.log1p((paper.citation_count or 0) / age), CITATION_MOST)
    if paper.year is not None and paper.year >= this_year - 1:
        earned = max(earned, NEW_PAPER_BONUS)
    counted = (relevance - CITATIONS_COUNT_FROM) / (CITATIONS_COUNT_IN_FULL - CITATIONS_COUNT_FROM)
    return earned * min(max(counted, 0.0), 1.0)


def ranked_lower(candidate: Candidate) -> bool:
    """Whether this is a kind of thing that is rarely what a reader wants: see DEMOTED_TYPES and PERIODICAL.

    A preprint that arXiv itself returned is not one of them. The reader ticked arXiv to get its
    preprints, and arXiv counts no citations, so ranked lower as well its papers stood twelfth at
    best for a question about their own subject, behind anything cited. (OpenAlex alone never
    labels a record as arXiv's, so a search without arXiv ranks as it did.)
    """
    if candidate.language not in ("", "en"):
        return True
    if candidate.kind in DEMOTED_TYPES and not (candidate.kind == "preprint" and "arxiv" in candidate.paper.source.split(",")):
        return True
    return bool(PERIODICAL.search(candidate.venue)) and len(candidate.paper.abstract.split()) < SHORT_ABSTRACT_WORDS


def word_stem(word: str) -> str:
    """A word without its plural s, which is as much as matching a question to a title needs."""
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def title_covers(terms: list[str], title: str) -> float:
    """The share of the question's subject words that the title names, from 0 to 1.

    A word counts when the title has it, give or take a plural, or has a word that starts with
    its first six letters (economy, economies, economic).
    """
    subject = [word_stem(term) for term in terms if term not in PHRASING_WORDS] or [word_stem(term) for term in terms]
    if not subject:
        return 0.0
    named = {word_stem(word) for word in title_key(title).split()}
    return sum(term in named or (len(term) >= 6 and any(word.startswith(term[:6]) for word in named)) for term in subject) / len(subject)


def worth_showing(candidate: Candidate, relevance: float, terms: list[str]) -> bool:
    """Whether a candidate is close enough to the question to be a result: see RELEVANCE_FLOOR and TITLE_ONLY_COVERS."""
    if relevance < RELEVANCE_FLOOR:
        return False
    return bool(candidate.paper.abstract) or title_covers(terms, candidate.paper.title) >= TITLE_ONLY_COVERS


def adjustment(candidate: Candidate, this_year: int, relevance: float) -> float:
    """What is added to a candidate's relevance score for everything that isn't its text."""
    return (
        citation_bonus(candidate.paper, this_year, relevance)
        - PLACE_WEIGHT * math.log(candidate.place)
        - (DEMOTION if ranked_lower(candidate) else 0.0)
        - (0.0 if candidate.paper.abstract else NO_ABSTRACT)
    )


def rank(
    question: str, candidates: list[Candidate], min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None, this_year: int | None = None
) -> list[dict]:
    """The candidates worth showing as search results, the one that best answers the question first.

    A candidate the reranker scores below RELEVANCE_FLOOR is not returned, however few are left:
    an empty list means "no close matches", which is a truer answer than five papers that share
    a word with the question.

    The ones that pass are put in order by the reranker's score moved up or down by how close
    the title is in meaning to the question (see MEANING_WEIGHT), plus the adjustment for
    citations, place and kind.

    The same candidates always come out in the same order, whatever order they arrived in: papers
    with the same score are put in order of title, then id.
    """
    usable = shortlist([c for c in candidates if passes(c.paper, min_year, max_year, min_citations)])
    if not usable:
        return []
    scores = rerank_scores(question, [rerank_text(c.paper) for c in usable])
    this_year = this_year or time.gmtime().tm_year  # given by the evaluation, whose stored candidates have a date
    terms = search_terms(question)
    shown = [(score, c) for score, c in zip(scores, usable) if worth_showing(c, score, terms)]
    close = title_similarities(question, [c.paper.title for _, c in shown])
    scored = []
    for (score, c), similarity in zip(shown, close):
        relevance = score + MEANING_WEIGHT * (similarity - MEANING_NEUTRAL)
        scored.append((relevance + adjustment(c, this_year, relevance), c))
    return [as_result(c) for _, c in sorted(scored, key=lambda pair: (-round(pair[0], 6), title_key(pair[1].paper.title), paper_id(pair[1])))]


# --- The cache ---------------------------------------------------------------------------------


@dataclass
class Kept:
    """One search's ranked pool, and the similarity of the papers of it that have been returned."""

    ranked: list[dict]
    similarity: dict[str, float] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)  # the extra sources asked for that didn't contribute: "busy" or "silent"
    whole: bool = True  # False: a search that should have contributed didn't, so this isn't kept or repeated


class RecentSearches:
    """The ranked pools of the last few searches, each kept for a few minutes.

    In memory and per process: on a deploy each function instance has its own, and it is gone
    when the instance is. When it is full, the search that was used longest ago goes first.
    """

    def __init__(self, entries: int = CACHE_ENTRIES, seconds: float = CACHE_SECONDS):
        self.entries = entries
        self.seconds = seconds
        self._lock = threading.Lock()
        self._kept: OrderedDict[tuple, tuple[float, Kept]] = OrderedDict()

    def get(self, key: tuple) -> Kept | None:
        with self._lock:
            kept = self._kept.get(key)
            if kept is None:
                return None
            if now() - kept[0] > self.seconds:
                del self._kept[key]
                return None
            self._kept.move_to_end(key)
            return kept[1]

    def put(self, key: tuple, kept: Kept) -> None:
        with self._lock:
            self._kept[key] = (now(), kept)
            self._kept.move_to_end(key)
            while len(self._kept) > self.entries:
                self._kept.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._kept.clear()

    def __len__(self) -> int:
        return len(self._kept)


recent = RecentSearches()
# The pool the search in this request was answered from, with its key. A pool that isn't whole
# is not in `recent`, and what is said about the reply (why it is empty, whether a shared cache
# may keep it) has to be about the pool that made it. Per request: FastAPI runs each in a
# context of its own.
_answered_from: ContextVar[tuple[tuple, "Kept"] | None] = ContextVar("live_search_answered_from", default=None)
# Searches being made right now, so that the same question arriving twice at once is fetched once
_in_flight: dict[tuple, Future] = {}
_in_flight_lock = threading.Lock()


def cache_key(question: str, min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None, also: tuple[str, ...] | None = None) -> tuple:
    """What decides the ranked pool: the words of the question, the filters sent upstream and the extra sources asked.

    Case, spacing and punctuation don't count: "Do statins work?" and "do statins work" are one
    search (the reranker ignores case too, and what is sent to the sources has no punctuation).
    The search terms are part of the key because capitals can change them: "IT" is kept as an
    abbreviation where "it" is dropped. A search that also asked arXiv has another pool than one
    that didn't. k, source and section are applied to the pool afterwards, so they aren't part
    of the key.
    """
    return (plain_query(question), tuple(search_terms(question)), min_year, max_year, min_citations or None, extra_sources() if also is None else tuple(also))


# The deploy loads its two models (90 MB each) the first time they are used, which on a new
# instance took the first search about 2.5 seconds longer than the next. The sources take a
# second or two to answer and need no CPU while they do, so the loading is started then.
_models_loading: threading.Thread | None = None
_models_lock = threading.Lock()


def load_models() -> None:
    """Load the reranker and the embedder now. Only the deploy's ONNX models: torch's load when first used."""
    if config.SEARCH_BACKEND != "onnx":
        return
    try:
        from papertrail.serving import models

        models.warm()
    except Exception as error:  # noqa: BLE001 - the search itself will say what is wrong, in its own words
        log.warning("Live search: the models couldn't be loaded ahead of time: %s", type(error).__name__)


def start_loading_models() -> None:
    """Start load_models in the background, once per process, and return at once."""
    global _models_loading
    with _models_lock:
        if _models_loading is None:
            _models_loading = threading.Thread(target=load_models, name="live-search-models", daemon=True)
            _models_loading.start()


def wait_for_models() -> None:
    """Let a load that was started finish, so that ranking doesn't start a second one beside it."""
    loading = _models_loading
    if loading is not None and loading.is_alive():
        loading.join(timeout=IN_FLIGHT_SECONDS)


def forget() -> None:
    """Empty the cache, the pacing and the day's count, for tests."""
    recent.clear()
    _answered_from.set(None)
    _semantic_scholar.reset()
    _arxiv.reset()
    _openalex.reset()
    _openalex_most_cited.reset()
    _openalex_refusals.none()
    _openalex_today.reset()
    with _in_flight_lock:
        _in_flight.clear()


def find_and_rank(question: str, terms: list[str], min_year: int | None, max_year: int | None, min_citations: int | None, also: tuple[str, ...] = ()) -> Kept:
    """Fetch, merge and rank. The pool says whether it is whole, which is whether it is worth keeping."""
    start_loading_models()
    candidates, whole, missing = fetch_candidates(terms, min_year, max_year, min_citations, also)
    wait_for_models()
    try:
        ranked = rank(question, merge_candidates(candidates), min_year, max_year, min_citations)
        return Kept(ranked, missing=missing, whole=whole)
    except Exception:
        # A bug, or text from a source that nothing above foresaw. The caller gets a sentence and
        # nothing is cached, so one bad reply can't break this question for ten minutes.
        log.exception("Live search: ranking failed")
        raise LiveSearchError(WENT_WRONG) from None


def ranked_pool(question: str, terms: list[str], min_year: int | None, max_year: int | None, min_citations: int | None, also: tuple[str, ...] = ()) -> Kept:
    """The ranked pool for a search: from the cache, from an identical search under way, or made now."""
    key = cache_key(question, min_year, max_year, min_citations, also)
    kept = _pool_for(key, question, terms, min_year, max_year, min_citations, also)
    _answered_from.set((key, kept))
    return kept


def _pool_for(key: tuple, question: str, terms: list[str], min_year: int | None, max_year: int | None, min_citations: int | None, also: tuple[str, ...]) -> Kept:
    with _in_flight_lock:
        kept = recent.get(key)
        if kept is not None:
            return kept
        under_way = _in_flight.get(key)
        if under_way is None:
            mine = _in_flight[key] = Future()
    if under_way is not None:
        try:
            return under_way.result(timeout=IN_FLIGHT_SECONDS)
        except TimeoutError:
            raise LiveSearchError(UNAVAILABLE) from None
    try:
        kept = find_and_rank(question, terms, min_year, max_year, min_citations, also)
        if kept.whole:  # one made while a source was failing isn't kept: asking again may do better
            recent.put(key, kept)
        mine.set_result(kept)
        return kept
    except BaseException as error:
        mine.set_exception(error)
        raise
    finally:
        with _in_flight_lock:
            _in_flight.pop(key, None)


def with_similarity(question: str, kept: Kept, papers: list[dict]) -> list[dict]:
    """Copies of the papers with the cosine similarity the curated search reports.

    Only the few papers being returned are embedded, once: embedding the whole pool would cost
    nearly as much as reranking it. The cached papers themselves are never changed; what was
    worked out is kept beside them.
    """
    missing = [p for p in papers if p["paper_id"] not in kept.similarity]
    if missing:
        asked, *vectors = embed([question] + [rerank_text(Paper(p["title"], p["abstract"])) for p in missing])
        for paper, vector in zip(missing, vectors):
            kept.similarity[paper["paper_id"]] = round(sum(a * b for a, b in zip(asked, vector)), 4)
    return [{**p, "authors": list(p["authors"]), "similarity": kept.similarity[p["paper_id"]]} for p in papers]


# --- The search --------------------------------------------------------------------------------


def searches_abstracts(section: str | None) -> bool:
    """Whether a section filter leaves anything for a live search to find: none, or the abstract."""
    return not section or not section.strip() or section.strip().lower() == "abstract"


def live_search(
    question: str,
    k: int = 5,
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    source: str | None = None,
    section: str | None = None,
    arxiv: bool | None = None,
    semantic_scholar: bool | None = None,
) -> list[dict]:
    """The papers that best answer the question, at most k, found on OpenAlex just now, and on arXiv and Semantic Scholar if asked.

    Returns what papertrail.search.search() returns, each paper with its venue, type and language
    as well. Fewer than k, or none, when the sources had nothing close. Raises LiveSearchError
    when no source could be searched.
    """
    if not searches_abstracts(section):
        return []  # only abstracts are fetched, so no other section can match
    terms = search_terms(question)
    if not terms:
        return []
    kept = ranked_pool(question, terms, min_year, max_year, min_citations, extra_sources(arxiv, semantic_scholar))
    wanted = (source or "").strip().lower()
    top = [paper for paper in kept.ranked if not wanted or wanted in paper["source"].split(",")][:k]
    return with_similarity(question, kept, top)


def named(sources) -> str:
    """Sources as a reader would list them: "arXiv", "arXiv and Semantic Scholar"."""
    names = [SOURCE_NAMES[name] for name in sources]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def nothing_found(
    question: str,
    source: str | None = None,
    section: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    arxiv: bool | None = None,
    semantic_scholar: bool | None = None,
) -> str:
    """The sentence that goes with an empty live result: why it is empty.

    "The sources had no paper close enough" is only true when a pool of papers was ranked and
    none passed. A question of punctuation, a section other than the abstract and a source
    filter each empty the list for a reason of their own. So does an extra source not having
    been asked, or not having answered, when its papers alone were wanted: the pool this
    request was answered from is looked at to see.
    """
    if not searches_abstracts(section):
        return ABSTRACTS_ONLY
    if not search_terms(question):
        return NO_WORDS
    wanted = (source or "").strip().lower()
    if not wanted:
        return NO_CLOSE_MATCHES
    also = extra_sources(arxiv, semantic_scholar)
    if wanted in EXTRA_SOURCES and wanted not in also:
        return SOURCE_NOT_ASKED.format(name=SOURCE_NAMES[wanted])
    kept = answered_from(question, min_year, max_year, min_citations, also)
    if kept is not None and wanted in kept.missing:
        return SOURCE_SILENT.format(name=SOURCE_NAMES[wanted])
    return NOT_FROM_THAT_SOURCE


def sources_missed(
    question: str,
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    arxiv: bool | None = None,
    semantic_scholar: bool | None = None,
) -> str:
    """A sentence for results that lack a source the search asked for, or "" when none is lacking.

    The visitor ticked arXiv and is looking at five papers: without this nothing says they are
    OpenAlex's alone, or that asking again in a few seconds would add arXiv's.
    """
    if not search_terms(question):
        return ""
    also = extra_sources(arxiv, semantic_scholar)
    kept = answered_from(question, min_year, max_year, min_citations, also)
    if kept is None or not kept.missing:
        return ""
    answered = ["openalex", *(name for name in also if name not in kept.missing)]
    sentence = SOURCE_BUSY if all(why == "busy" for why in kept.missing.values()) else SOURCE_MISSING
    return sentence.format(missing=named(name for name in EXTRA_SOURCES if name in kept.missing), answered=named(answered))


def answered_from(question: str, min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None, also: tuple[str, ...] | None = None) -> Kept | None:
    """The pool the search just made for this question was answered from, or None if none was made."""
    key = cache_key(question, min_year, max_year, min_citations, also)
    latest = _answered_from.get()
    return latest[1] if latest is not None and latest[0] == key else recent.get(key)


def settled(
    question: str,
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    section: str | None = None,
    arxiv: bool | None = None,
    semantic_scholar: bool | None = None,
) -> bool:
    """Whether the search just made for this question would give the same papers if made again.

    That is one whose every search answered (see fetch_candidates): only then may a cache, this
    module's or a shared one in front of the server, hand the reply to the next person who asks.
    A reply built while a source was failing never may, or "try again" would get the failure
    back. A question with nothing to search for, and a section a live search never has, are
    settled: they never change.
    """
    if not search_terms(question) or not searches_abstracts(section):
        return True
    kept = answered_from(question, min_year, max_year, min_citations, extra_sources(arxiv, semantic_scholar))
    return kept is not None and kept.whole


if __name__ == "__main__":
    extras = {name: True for name in EXTRA_SOURCES if f"--{name.replace('_', '-')}" in sys.argv[1:]}  # --arxiv, --semantic-scholar
    asked = " ".join(word for word in sys.argv[1:] if not word.startswith("--")) or "do statins prevent a first heart attack?"
    try:
        found = live_search(asked, **extras)
    except LiveSearchError as error:
        raise SystemExit(str(error)) from error
    if not found:
        print(nothing_found(asked, **extras))
    elif sources_missed(asked, **extras):
        print(sources_missed(asked, **extras))
    for i, paper in enumerate(found, 1):
        where = ", ".join(part for part in (paper["venue"], paper["type"], paper["source"]) if part)
        print(f"{i}. {paper['title']} ({paper['year']}, {paper['citation_count']} citations) [{where}]\n   {paper['url']}")
