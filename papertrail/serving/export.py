"""Write the index a deploy serves from: serving/index/, exported from the Chroma database.

Run it on the laptop after building or rebuilding the index:

    python -m papertrail.pipeline --max 300      # or any other build
    python -m papertrail.serving.export
    git add serving/index && git commit           # then deploy: see DEPLOY.md

Only abstract chunks are exported. A collection built with --full-text keeps its full text on
the laptop; the deploy searches that collection's abstracts. Empty collections are left out.

The vectors are copied from Chroma, not computed again, so they are exactly the ones the local
search uses, made by the embedding model named in the manifest.
"""

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np

from papertrail import config
from papertrail.serving.index import MANIFEST

SECTION = "abstract"


def export(chroma_dir: Path | None = None, out_dir: Path | None = None) -> dict:
    """Export every non-empty collection's abstract chunks. Returns the manifest written."""
    import chromadb  # the laptop's stack; a deploy never runs this

    chroma_dir = chroma_dir or config.CHROMA_DIR
    out_dir = out_dir or config.SERVING_INDEX_DIR
    if not chroma_dir.is_dir():
        raise SystemExit(f"No index at {chroma_dir}. Build one first: python -m papertrail.pipeline")
    client = chromadb.PersistentClient(path=str(chroma_dir))

    exported: dict[str, dict] = {}
    files: dict[str, tuple[np.ndarray, dict]] = {}
    for listed in sorted(client.list_collections(), key=lambda c: c.name):
        if listed.name == config.BUILDING_NAME:
            continue
        found = client.get_collection(listed.name).get(
            where={"section": {"$eq": SECTION}}, include=["embeddings", "documents", "metadatas"]
        )
        if not found["ids"]:
            print(f"Skipped {listed.name}: no {SECTION} chunks")
            continue
        # Sorted by id so that exporting the same index twice gives the same files
        order = sorted(range(len(found["ids"])), key=lambda i: found["ids"][i])
        vectors = np.asarray(found["embeddings"], dtype=np.float32)[order]
        lengths = np.linalg.norm(vectors, axis=1)
        if not np.allclose(lengths, 1.0, atol=1e-3):
            raise SystemExit(f"{listed.name}: the stored vectors aren't unit length, so a dot product isn't cosine similarity.")
        files[listed.name] = (
            vectors,
            {
                "ids": [found["ids"][i] for i in order],
                "documents": [found["documents"][i] for i in order],
                "metadatas": [found["metadatas"][i] for i in order],
            },
        )
        exported[listed.name] = {"chunks": len(order), "dimensions": int(vectors.shape[1])}
        print(f"Exported {listed.name}: {len(order)} chunks")

    if not exported:
        raise SystemExit("Nothing to export: every collection is empty.")

    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in list(out_dir.glob("*.npy")) + list(out_dir.glob("*.json")):
        stale.unlink()  # a collection that no longer exists must not stay on the deploy
    for name, (vectors, data) in files.items():
        np.save(out_dir / f"{name}.npy", vectors, allow_pickle=False)
        (out_dir / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    written = {
        "embedding_model": config.EMBEDDING_MODEL,
        "rerank_model": config.RERANK_MODEL,
        "section": SECTION,
        "exported": date.today().isoformat(),
        "collections": exported,
    }
    (out_dir / MANIFEST).write_text(json.dumps(written, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_dir} ({sum(c['chunks'] for c in exported.values())} chunks in {len(exported)} collections)")
    return written


if __name__ == "__main__":
    argparse.ArgumentParser(description="Export the Chroma index to serving/index/ for the deploy.").parse_args()
    export()
