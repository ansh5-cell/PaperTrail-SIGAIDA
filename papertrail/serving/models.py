"""The two search models on onnxruntime, with no torch and no sentence-transformers.

The ONNX files are the model authors' own exports of the same weights, from the same Hugging
Face repositories and revisions (fetch_models.py pins them). What sentence-transformers does
around the network is repeated here:

- Embedding (all-MiniLM-L6-v2): truncate to 256 tokens, average the token vectors that aren't
  padding, scale to unit length.
- Reranking (ms-marco-MiniLM-L-6-v2): the question and the text as one pair, truncated to 512
  tokens, longest side first. The single output is the score.

tests/test_serving_parity.py compares both with the torch versions.
"""

from functools import lru_cache
from pathlib import Path

import numpy as np

from papertrail import config

EMBED_MAX_TOKENS = 256  # sentence_bert_config.json of all-MiniLM-L6-v2
RERANK_MAX_TOKENS = 512  # the tokenizer's model_max_length, which CrossEncoder uses
# One text at a time. Padding makes a batch as wide as its longest text, and onnxruntime's
# working memory grows with batch size times width: reranking 60 abstracts peaked at 370 MB
# this way, 960 MB in batches of 8 and 2.5 GB in batches of 32, against a 2 GB function. It is
# also the fastest on one thread, because nothing is spent on padding.
BATCH_SIZE = 1
# The function has one virtual CPU. More threads than that only take turns.
THREADS = 1


class ModelsMissing(RuntimeError):
    """The ONNX files aren't there. The message says how to get them."""


def _load(folder: Path, max_tokens: int):
    # Imported here so that a laptop running the torch path needs neither package loaded
    import onnxruntime
    from tokenizers import Tokenizer

    model, tokenizer_file = folder / "model.onnx", folder / "tokenizer.json"
    if not model.is_file() or not tokenizer_file.is_file():
        raise ModelsMissing(f"No model in {folder}. Run: python -m papertrail.serving.fetch_models")
    tokenizer = Tokenizer.from_file(str(tokenizer_file))
    tokenizer.enable_truncation(max_length=max_tokens)
    tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = THREADS
    options.inter_op_num_threads = THREADS
    session = onnxruntime.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
    return tokenizer, session


@lru_cache(maxsize=1)
def _embedder():
    return _load(config.SERVING_MODELS_DIR / "embed", EMBED_MAX_TOKENS)


@lru_cache(maxsize=1)
def _reranker():
    return _load(config.SERVING_MODELS_DIR / "rerank", RERANK_MAX_TOKENS)


def _run(session, encodings) -> tuple[np.ndarray, np.ndarray]:
    """The model's first output for a batch, and the batch's padding mask."""
    arrays = {
        "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
        "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
        "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
    }
    return session.run(None, {i.name: arrays[i.name] for i in session.get_inputs()})[0], arrays["attention_mask"]


def embed(texts: list[str]) -> list[list[float]]:
    """Unit-length vectors, the same as papertrail.embeddings.embed gives with torch."""
    tokenizer, session = _embedder()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        tokens, mask = _run(session, tokenizer.encode_batch(texts[start : start + BATCH_SIZE]))
        mask = mask[..., None].astype(np.float32)
        mean = (tokens * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        mean /= np.clip(np.linalg.norm(mean, axis=1, keepdims=True), 1e-12, None)
        vectors.extend(mean.tolist())
    return vectors


def rerank_scores(question: str, texts: list[str]) -> list[float]:
    """Relevance score for each text (higher = more relevant); only the order is meaningful."""
    if not texts:
        return []
    tokenizer, session = _reranker()
    scores: list[float] = []
    for start in range(0, len(texts), BATCH_SIZE):
        pairs = [(question, text) for text in texts[start : start + BATCH_SIZE]]
        logits, _ = _run(session, tokenizer.encode_batch(pairs))
        scores.extend(float(score) for score in logits.reshape(-1))
    return scores


def warm() -> None:
    """Load both models now, so the first search doesn't pay for it."""
    _embedder()
    _reranker()
