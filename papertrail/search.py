"""Find the papers most related to a question.

Two stages: cosine similarity picks the top candidates, then a cross-encoder reranks them. The
candidates come from Chroma on a laptop and from the exported index on a deploy
(papertrail/serving/); everything after that is the same code.
Supports multi-topic collections, full-text chunk deduplication, and metadata filters.
"""

import sys
from functools import lru_cache
from itertools import permutations
from urllib.parse import urlsplit

from papertrail import config
from papertrail.config import (
    BUILDING_NAME,
    CHROMA_DIR,
    COLLECTION_NAME,
    MAX_CANDIDATES,
    RERANK_CANDIDATES,
    TOPICS,
    topic_to_collection,
)
from papertrail.embeddings import embed
from papertrail.merge import SOURCE_FILES
from papertrail.rerank import rerank_scores

KNOWN_SOURCES = [filename.removesuffix(".jsonl") for filename in SOURCE_FILES]


def _collection(collection_name: str = COLLECTION_NAME):
    """Open the collection by name on every search; None if it hasn't been built.

    A cached handle points at one collection id, and rebuilding the index deletes that id, so a
    running API would answer every search with an error until restarted. Looking the name up again
    costs about 2 ms.

    This only reads. Creating a missing collection here would let any ?topic= value in a URL leave
    an empty collection on disk, which /topics would then list forever.
    """
    if config.SEARCH_BACKEND == "onnx":
        # The deploy: the exported index, read once. It answers count() and query() as Chroma does.
        from papertrail.serving import index as serving_index

        return serving_index.collection(collection_name)

    # Imported here, not at the top: a deploy on the serving path has no Chroma installed
    import chromadb
    from chromadb.errors import NotFoundError

    try:
        return chromadb.PersistentClient(path=str(CHROMA_DIR)).get_collection(collection_name)
    except NotFoundError:
        return None


def _collection_counts() -> dict[str, int]:
    """Chunk count for every collection that exists, by collection name."""
    if config.SEARCH_BACKEND == "onnx":
        from papertrail.serving import index as serving_index

        return serving_index.counts()

    import chromadb

    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    return {c.name: c.count() for c in client.list_collections()}


def index_size() -> int:
    """How many chunks the default collection holds; 0 if it hasn't been built."""
    collection = _collection()
    return collection.count() if collection is not None else 0


@lru_cache(maxsize=64)
def _sections(collection_name: str, count: int, backend: str) -> tuple[str, ...]:
    """The sections that have a chunk in a collection: "abstract", and "results" and the rest where papers were read in full.

    The page offers only these in its section filter. The deploy's export holds abstracts only,
    and filtering it to "results" found nothing, which read as "no such papers". Kept per
    collection and size, so a rebuilt index is looked at again and nothing else is.
    """
    col = _collection(collection_name)
    if col is None or not count:
        return ()
    if hasattr(col, "sections"):
        return tuple(col.sections())
    metadatas = col.get(include=["metadatas"])["metadatas"] or []
    return tuple(sorted({metadata.get("section", "abstract") for metadata in metadatas}))


def list_topics() -> list[dict]:
    """Return available topics, how many vectors exist in each collection, and which sections they come from."""
    existing = _collection_counts()
    topics_out = []
    seen_collections = set()

    def entry(label: str, cname: str, count: int) -> dict:
        return {"topic": label, "collection": cname, "count": count, "sections": list(_sections(cname, count, config.SEARCH_BACKEND))}

    for label in TOPICS:
        cname = topic_to_collection(label)
        seen_collections.add(cname)
        topics_out.append(entry(label, cname, existing.get(cname, 0)))

    for cname, count in existing.items():
        if cname not in seen_collections and cname != BUILDING_NAME:  # skip an index mid-build
            label = cname.removeprefix("papers_").replace("_", " ").title()
            topics_out.append(entry(label, cname, count))
    return topics_out


def web_url(url: str | None) -> str:
    """The URL if it is an http(s) link, otherwise "".

    Paper URLs come from the upstream sources and end up as links in the page. A "javascript:" or
    "data:" URL there would run script when clicked, so nothing but web links leaves the search.
    """
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return url if parts.scheme in ("http", "https") and parts.netloc else ""


def source_values(source: str) -> list[str]:
    """Every stored "source" value that includes this source.

    A paper found by several collectors is stored once with a combined value such as
    "arxiv,openalex". Chroma metadata filters can't match part of a string, so an exact match on
    "arxiv" hid every merged paper. Matching against the possible combinations needs no re-index.
    """
    if source not in KNOWN_SOURCES:
        return [source]
    return [
        ",".join(combo)
        for size in range(1, len(KNOWN_SOURCES) + 1)
        for combo in permutations(KNOWN_SOURCES, size)
        if source in combo
    ]


def build_where_filter(
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    source: str | None = None,
    section: str | None = None,
) -> dict | None:
    """Translate optional query parameters into a ChromaDB `where` filter dict.

    A paper with no stored year or citation count can't pass a year or citation filter, because
    nothing says it qualifies. arXiv gives no citation counts, so a citation minimum hides every
    arXiv-only paper. A minimum of 0 asks for nothing, so it adds no filter.
    """
    clauses: list[dict] = []
    if min_year is not None:
        clauses.append({"year": {"$gte": int(min_year)}})
    if max_year is not None:
        clauses.append({"year": {"$lte": int(max_year)}})
    if min_citations:
        clauses.append({"citation_count": {"$gte": int(min_citations)}})
    if source:
        clauses.append({"source": {"$in": source_values(source.strip().lower())}})
    if section:
        clauses.append({"section": {"$eq": section.strip().lower()}})

    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


def rerank_text(candidate: dict) -> str:
    """Text the reranker reads. Abstracts get no section label: it lowered ranking quality on the eval."""
    if candidate["matched_section"] == "abstract":
        return f"{candidate['title']}. {candidate['matched_chunk']}"
    return f"{candidate['title']} [{candidate['matched_section']}]. {candidate['matched_chunk']}"


def search(
    question: str,
    k: int = 5,
    rerank: bool = True,
    topic: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    source: str | None = None,
    section: str | None = None,
) -> list[dict]:
    try:
        collection_name = topic_to_collection(topic)
    except ValueError:  # a topic name that can't belong to any collection
        return []
    col = _collection(collection_name)
    if col is None:
        return []

    base_candidates = max(k, RERANK_CANDIDATES) if rerank else k
    if hasattr(col, "count"):
        total = col.count()
        if total == 0:
            return []
        n_candidates = min(max(base_candidates, k * 3), total)
    else:
        total = n_candidates = base_candidates

    where = build_where_filter(
        min_year=min_year,
        max_year=max_year,
        min_citations=min_citations,
        source=source,
        section=section,
    )

    query_kwargs: dict = {
        "query_embeddings": embed([question]),
        "n_results": n_candidates,
    }
    if where:
        query_kwargs["where"] = where

    # With full-text chunks the closest candidates can all belong to a few papers. Widen the query
    # until it covers k different papers, the index runs out, or the cap is reached.
    while True:
        results = col.query(**query_kwargs)
        metadatas = results["metadatas"][0] if results["metadatas"] else []
        n_asked = query_kwargs["n_results"]
        papers_covered = len({m.get("paper_id") or m["title"] for m in metadatas})
        if papers_covered >= k or len(metadatas) < n_asked or n_asked >= min(total, MAX_CANDIDATES):
            break
        query_kwargs["n_results"] = min(n_asked * 2, total, MAX_CANDIDATES)
    if not metadatas:
        return []

    candidates = []
    for metadata, doc_text, distance in zip(
        results["metadatas"][0], results["documents"][0], results["distances"][0]
    ):
        abstract = metadata.get("abstract") or doc_text
        candidates.append(
            {
                "paper_id": metadata.get("paper_id") or metadata["title"],
                "title": metadata["title"],
                "abstract": abstract,
                "matched_chunk": doc_text,
                "matched_section": metadata.get("section", "abstract"),
                "authors": metadata["authors"].split("; ") if metadata["authors"] else [],
                "year": metadata.get("year"),
                "source": metadata["source"],
                "citation_count": metadata.get("citation_count"),
                "url": web_url(metadata["url"]),
                "similarity": round(1 - distance, 4),
            }
        )

    if rerank and len(candidates) > 1:
        scores = rerank_scores(
            question,
            [rerank_text(p) for p in candidates],
        )
        candidates = [p for _, p in sorted(zip(scores, candidates), key=lambda pair: -pair[0])]

    unique_papers: list[dict] = []
    seen_ids: set[str] = set()
    for item in candidates:
        pid = item["paper_id"]
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        unique_papers.append(item)
        if len(unique_papers) >= k:
            break

    return unique_papers


if __name__ == "__main__":
    question = " ".join(sys.argv[1:]) or "how do you reduce hallucination in RAG?"
    for i, paper in enumerate(search(question), 1):
        print(
            f"{i}. [{paper['similarity']:.3f}] {paper['title']} ({paper['year']}) "
            f"[{paper['matched_section']}]\n   {paper['url']}"
        )