"""Re-order search candidates with a cross-encoder, which reads the question and each paper together.

The embedding search compares two separately-made vectors, which is fast but rough. A cross-encoder
looks at the question and the paper side by side, so it's slower but much more accurate. We use it
only on the top candidates from the embedding search.

On a deploy the same model runs on onnxruntime (papertrail/serving/models.py); config.SEARCH_BACKEND chooses.
"""

from functools import lru_cache

from papertrail import config
from papertrail.config import RERANK_MODEL


@lru_cache(maxsize=1)
def get_reranker():
    # Imported here, not at the top: a deploy on the serving path has no torch installed
    from sentence_transformers import CrossEncoder

    # Downloads the model (~90 MB) the first time, then loads it from the local cache
    return CrossEncoder(RERANK_MODEL)


def rerank_scores(question: str, texts: list[str]) -> list[float]:
    """Relevance score for each text (higher = more relevant); only the order is meaningful."""
    if not texts:
        return []
    if config.SEARCH_BACKEND == "onnx":
        from papertrail.serving import models

        return models.rerank_scores(question, texts)
    return [float(s) for s in get_reranker().predict([(question, text) for text in texts])]
