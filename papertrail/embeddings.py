"""Turns text into vectors with the pretrained all-MiniLM-L6-v2 model.

Two ways to run the same model: sentence-transformers on torch (the laptop), or the ONNX export
on onnxruntime (the deploy, papertrail/serving/models.py). config.SEARCH_BACKEND chooses. Both
give the same vectors to about seven decimal places, which tests/test_serving_parity.py checks.
"""

from functools import lru_cache

from papertrail import config
from papertrail.config import EMBEDDING_MODEL


@lru_cache(maxsize=1)
def get_model():
    # Imported here, not at the top: a deploy on the serving path has no torch installed
    from sentence_transformers import SentenceTransformer

    # Downloads the model (~90 MB) the first time, then loads it from the local cache
    return SentenceTransformer(EMBEDDING_MODEL)


def embed(texts: list[str]) -> list[list[float]]:
    if config.SEARCH_BACKEND == "onnx":
        from papertrail.serving import models

        return models.embed(texts)
    vectors = get_model().encode(texts, normalize_embeddings=True)
    return vectors.tolist()
