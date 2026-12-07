"""One search for both scopes: papers looked up live, or a collection built ahead of time.

"All research" (and a search that names no topic) goes to papertrail/live.py, which asks OpenAlex
(and Semantic Scholar, when that is switched on). Any other topic is a curated collection and goes to papertrail/search.py,
exactly as before. Both return the same list of papers, so /search, /ask and the page don't need
to know which one answered.

papertrail.search.search() is still the index search and nothing else. The evaluation and the
command line call it directly, so their results don't depend on the network.
"""

from papertrail import config
from papertrail import search as index
from papertrail.config import ALL_RESEARCH_TOPIC
from papertrail.live import NO_CLOSE_MATCHES, LiveSearchError, live_search, nothing_found, settled

__all__ = ["NO_CLOSE_MATCHES", "LiveSearchError", "is_live", "live_sources", "live_topic", "nothing_found", "search", "worth_repeating"]


def live_sources() -> list[str]:
    """The sources a live search asks, so the ones a source filter can match there."""
    return ["openalex", "semantic_scholar"] if config.LIVE_SEMANTIC_SCHOLAR else ["openalex"]


def live_topic() -> dict:
    """How /topics describes the live scope. It has no collection and nothing to count."""
    return {"topic": ALL_RESEARCH_TOPIC, "collection": None, "count": None, "live": True, "sources": live_sources()}


def is_live(topic: str | None) -> bool:
    """Whether this topic means "look it up now". No topic at all does: it is the default."""
    return not topic or not topic.strip() or topic.strip().lower() == ALL_RESEARCH_TOPIC.lower()


def search(question: str, k: int = 5, topic: str | None = None, **filters) -> list[dict]:
    """The k papers for a question, from the scope the topic names. `filters` as in search.search()."""
    if is_live(topic):
        return live_search(question, k, **filters)
    return index.search(question, k, topic=topic, **filters)


def worth_repeating(
    question: str, topic: str | None = None, min_year: int | None = None, max_year: int | None = None, min_citations: int | None = None, section: str | None = None
) -> bool:
    """Whether the search just made would give the same papers if made again.

    A collection always does: it is a file. A live search does when every source it asked
    answered (see live.settled). One made while a source was failing is the best that could be
    done just then, and nobody should be handed it again from a cache when asking again would
    do better.
    """
    return not is_live(topic) or settled(question, min_year, max_year, min_citations, section)
