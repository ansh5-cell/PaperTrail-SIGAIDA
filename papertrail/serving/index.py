"""Read the exported index and answer queries the way a Chroma collection does.

serving/index/ holds, for each topic collection, `<name>.npy` (one unit-length float32 vector
per chunk) and `<name>.json` (ids, documents and metadata in the same order), plus manifest.json.
python -m papertrail.serving.export writes them from the Chroma database.

ArtifactCollection has the two methods papertrail/search.py uses on a Chroma collection, count()
and query(), and returns the same shapes, so search() cannot tell the two apart.
"""

import json
from functools import lru_cache
from pathlib import Path

import numpy as np

from papertrail import config

MANIFEST = "manifest.json"


class IndexMismatch(RuntimeError):
    """The exported index was built with a different embedding model than the one that would embed the question."""


def _matches(metadata: dict, where: dict) -> bool:
    """Whether one chunk's metadata passes a Chroma `where` filter.

    Covers what build_where_filter produces: $and, and a single field with $gte, $lte, $eq or
    $in. As in Chroma, a chunk without the field never passes: nothing says it qualifies.
    Anything else is an error, not a silent "no match", so a new filter can't be half-supported.
    """
    if len(where) != 1:
        raise ValueError(f"Unsupported filter: {where!r}")
    (field, condition), = where.items()
    if field == "$and":
        return all(_matches(metadata, clause) for clause in condition)
    if field.startswith("$") or not isinstance(condition, dict) or len(condition) != 1:
        raise ValueError(f"Unsupported filter: {where!r}")
    (operator, wanted), = condition.items()
    if field not in metadata:
        return False
    value = metadata[field]
    if operator == "$gte":
        return value >= wanted
    if operator == "$lte":
        return value <= wanted
    if operator == "$eq":
        return value == wanted
    if operator == "$in":
        return value in wanted
    raise ValueError(f"Unsupported filter: {where!r}")


class ArtifactCollection:
    """One topic's chunks, searched by a dot product over every vector.

    The vectors are unit length, so the dot product is the cosine similarity, and looking at all
    of them is exact. A few hundred to a few thousand chunks take well under a millisecond.
    """

    def __init__(self, name: str, vectors: np.ndarray, ids: list[str], documents: list[str], metadatas: list[dict]):
        if not (len(vectors) == len(ids) == len(documents) == len(metadatas)):
            raise ValueError(f"The exported index for {name!r} is inconsistent: its files have different lengths.")
        self.name = name
        self._vectors = np.ascontiguousarray(vectors, dtype=np.float32)
        self._ids = ids
        self._documents = documents
        self._metadatas = metadatas

    def count(self) -> int:
        return len(self._ids)

    def sections(self) -> list[str]:
        """The sections that have a chunk here. An export of abstracts has the one."""
        return sorted({metadata.get("section", "abstract") for metadata in self._metadatas})

    def query(self, query_embeddings, n_results: int, where: dict | None = None) -> dict:
        """The closest `n_results` chunks to the first query vector, in Chroma's result shape.

        "distances" are cosine distances (1 - similarity), closest first, as Chroma returns for
        a collection built with the cosine space.
        """
        rows = np.arange(len(self._ids))
        if where:
            rows = np.array([i for i in rows if _matches(self._metadatas[i], where)], dtype=np.int64)
        if not len(rows) or n_results < 1:
            return {"ids": [[]], "metadatas": [[]], "documents": [[]], "distances": [[]]}
        question = np.asarray(query_embeddings[0], dtype=np.float32)
        similarity = self._vectors[rows] @ question
        best = np.argsort(-similarity, kind="stable")[:n_results]
        chosen = rows[best]
        return {
            "ids": [[self._ids[i] for i in chosen]],
            # Copies: search() only reads them, but a caller that changed one would change the index
            "metadatas": [[dict(self._metadatas[i]) for i in chosen]],
            "documents": [[self._documents[i] for i in chosen]],
            "distances": [[float(1.0 - similarity[i]) for i in best]],
        }


def index_dir() -> Path:
    return config.SERVING_INDEX_DIR


@lru_cache(maxsize=1)
def manifest() -> dict:
    """What was exported: the embedding model and each collection's size. {} if nothing was."""
    path = index_dir() / MANIFEST
    if not path.is_file():
        return {}
    found = json.loads(path.read_text(encoding="utf-8"))
    if found.get("embedding_model") != config.EMBEDDING_MODEL:
        # A question embedded by one model can't be compared with papers embedded by another
        raise IndexMismatch(
            f"The exported index was built with {found.get('embedding_model')!r}, but questions are embedded "
            f"with {config.EMBEDDING_MODEL!r}. Rebuild the index and export it again."
        )
    return found


def counts() -> dict[str, int]:
    """Chunk count for every exported collection."""
    return {name: entry["chunks"] for name, entry in manifest().get("collections", {}).items()}


@lru_cache(maxsize=None)
def collection(name: str) -> ArtifactCollection | None:
    """The exported collection, or None if it wasn't exported.

    Only names listed in the manifest are opened, so a topic name from a URL never becomes a
    file path. A deploy's files don't change, so each collection is read once per instance.
    """
    if name not in manifest().get("collections", {}):
        return None
    folder = index_dir()
    data = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
    vectors = np.load(folder / f"{name}.npy", allow_pickle=False)
    return ArtifactCollection(name, vectors, data["ids"], data["documents"], data["metadatas"])


def forget() -> None:
    """Drop what was read, for tests that point the index somewhere else."""
    manifest.cache_clear()
    collection.cache_clear()
