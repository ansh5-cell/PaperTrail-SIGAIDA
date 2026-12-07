"""Shared settings for Paper Trail."""

import os
import re
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CHROMA_DIR = DATA_DIR / "chroma"
PDF_CACHE_DIR = DATA_DIR / "pdfs"

EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
RERANK_CANDIDATES = 30  # how many embedding-search results the reranker re-orders
# Upper limit when search widens the query because full-text chunks of a few papers crowd out the rest
MAX_CANDIDATES = 240
COLLECTION_NAME = "papers"
BUILDING_NAME = "papertrail_building"  # a new index lives under this name until it is complete

# The serving path (papertrail/serving/): what a deploy searches with instead of torch and Chroma.
# The exported index is small and committed; the ONNX models are fetched, not committed.
SERVING_DIR = ROOT / "serving"
SERVING_INDEX_DIR = SERVING_DIR / "index"
SERVING_MODELS_DIR = SERVING_DIR / "models"
SEARCH_BACKENDS = ("chroma", "onnx")


def search_backend(environ=os.environ) -> str:
    """Which search stack runs: "chroma" (torch + Chroma, the laptop) or "onnx" (the serving path).

    Vercel always gets the serving path: nothing else is installed there. Set
    PAPERTRAIL_BACKEND=onnx to run it on a laptop. An unknown value is an error at startup,
    not a silent fall back to a stack that may not be installed.
    """
    chosen = environ.get("PAPERTRAIL_BACKEND", "").strip().lower()
    if not chosen:
        return "onnx" if environ.get("VERCEL") else "chroma"
    if chosen not in SEARCH_BACKENDS:
        raise ValueError(f"PAPERTRAIL_BACKEND must be one of {', '.join(SEARCH_BACKENDS)}, not {chosen!r}.")
    return chosen


CLAUDE_MODEL = "claude-opus-5-5"

load_dotenv(ROOT / ".env")

# --- /ask credentials -------------------------------------------------------------------------
# The server's own keys. In production they are only ever used after the owner passcode has been
# checked (see papertrail/access.py). A visitor's own key never touches these settings.
# Claude: https://console.anthropic.com   OpenAI: https://platform.openai.com/api-keys
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()

# The OpenAI model is a setting because OpenAI renames its line-up often. The default is the
# mid-priced general model on https://developers.openai.com/api/docs/models (checked 2026-12-06).
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "").strip() or "gpt-6.2-sol"

# How long one provider call may take, and how often it is tried. Both SDKs default to ten
# minutes and two retries, which is longer than a serverless function lives and lets a few slow
# answers hold every worker. One try makes the timeout a real bound: the function's maxDuration
# in vercel.json (180 s) is this plus room for a cold start and the search.
PROVIDER_TIMEOUT_SECONDS = 120.0
PROVIDER_MAX_RETRIES = 0

# The owner's passcode unlocks the server's key for OWNER_PROVIDER. Empty means the passcode
# path is off: no passcode, including an empty one, unlocks anything.
OWNER_PASSCODE = os.getenv("OWNER_PASSCODE", "").strip()
OWNER_PROVIDER = os.getenv("OWNER_PROVIDER", "").strip().lower() or "openai"

# The production switch. Everything is production unless PAPERTRAIL_ENV says this is a developer's
# own machine. In production /ask never uses the server's key without the passcode, whatever
# else is or isn't configured.
# Only the values below mean "local". An unset or empty variable is production, so a deploy that
# forgets it is locked, and so is a typo ("locl"). Vercel sets VERCEL=1 on every deployment,
# which is production whatever PAPERTRAIL_ENV says.
LOCAL_ENVIRONMENTS = {"local", "dev", "development"}


def is_production(environ=os.environ) -> bool:
    return environ.get("PAPERTRAIL_ENV", "").strip().lower() not in LOCAL_ENVIRONMENTS or bool(environ.get("VERCEL"))


PRODUCTION = is_production()
SEARCH_BACKEND = search_backend()

# Optional keys, used by the collectors and by the live search. Everything works without them,
# just with stricter rate limits: without a key OpenAlex shares a small daily budget between every
# caller on the same IP address.
# Stripped, like the provider keys: a key pasted with a newline after it is otherwise sent as it is
# and refused, which looks like the key being wrong.
SEMANTIC_SCHOLAR_API_KEY = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip()
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()


def whole_number_setting(name: str) -> int:
    """A setting that is a count. 0 when it is unset or isn't a positive whole number."""
    value = os.getenv(name, "").strip()
    # isdigit() is also true of "²", which int() can't read: a typo would stop the app at import
    return int(value) if value.isascii() and value.isdecimal() else 0


def allowed_unless_off(name: str, environ=os.environ) -> bool:
    """Whether a setting that is a permission holds: yes, unless it is set to 0, false, no or off."""
    return environ.get(name, "").strip().lower() not in ("0", "false", "no", "off")


# Whether a live search may also ask arXiv and Semantic Scholar when a visitor ticks them (the
# page's "Also search" boxes; arxiv=1 and semantic_scholar=1 on /search and /ask). Both are
# allowed unless set to 0. Nothing asks either one unless a search says so: left alone, a live
# search asks OpenAlex only, which gives the same papers each time. Set one to 0 and its box is
# not shown and the parameter is refused. On the deploy Semantic Scholar refused every request
# the logs show (HTTP 429, eight of eight, with a key), so its box mostly buys a wait and a note.
# The collectors (python -m papertrail.pipeline) use both regardless.
LIVE_ARXIV = allowed_unless_off("LIVE_ARXIV")
LIVE_SEMANTIC_SCHOLAR = allowed_unless_off("LIVE_SEMANTIC_SCHOLAR")

# The most OpenAlex requests one running instance makes in a day for the live search. 0 leaves it
# to papertrail/live.py, which picks a number a little under what OpenAlex allows.
OPENALEX_DAILY_CALLS = whole_number_setting("OPENALEX_DAILY_CALLS")

# The scope a search has when it names no topic: papers on any subject, looked up when the question
# is asked (papertrail/live.py). Every other topic is a collection built ahead of time.
ALL_RESEARCH_TOPIC = "All research"

# The first curated collection: LLMs & RAG. Each collector turns these into its own query syntax.
DEFAULT_TOPIC = "LLMs & RAG"
TOPIC_TERMS = [
    "retrieval augmented generation",
    "large language model",
    "LLM hallucination",
]

TOPICS: dict[str, list[str]] = {
    DEFAULT_TOPIC: TOPIC_TERMS,
    "Computer Vision & Multimodal": [
        "vision language model",
        "multimodal representation learning",
        "image segmentation diffusion",
    ],
    "Robotics & Embodied AI": [
        "robot manipulation reinforcement learning",
        "sim-to-real transfer robotics",
        "embodied AI planning",
    ],
    "AI Agents & Reasoning": [
        "autonomous LLM agents",
        "chain of thought reasoning",
        "tool use function calling LLM",
    ],
}

# Full-text PDF parsing & chunking settings
CHUNK_SIZE = 1200
CHUNK_OVERLAP = 200
MAX_PDF_PAGES = 25


def topic_to_collection(topic: str | None) -> str:
    """Map a topic name to a ChromaDB collection name (defaults to 'papers').

    A name with no letters or digits ("???") has no collection of its own. It used to come out as
    "papers", the default collection, so a search for it returned the default topic's papers and a
    pipeline run for it would have overwritten the default index. Now it is an error. So is
    "All research", the name of the live scope.
    """
    if not topic or topic.strip().lower() in {"default", DEFAULT_TOPIC.lower(), COLLECTION_NAME}:
        return COLLECTION_NAME
    if topic.strip().lower() == ALL_RESEARCH_TOPIC.lower():
        # Otherwise a pipeline run for it would build "papers_all_research", and /topics would
        # list a second "All research" beside the live one
        raise ValueError(f"{ALL_RESEARCH_TOPIC!r} is looked up live and has no collection. Pick another name.")
    slug = re.sub(r"[^a-z0-9]+", "_", topic.strip().lower()).strip("_")
    if not slug:
        raise ValueError(f"Topic {topic!r} needs at least one letter or digit.")
    return f"papers_{slug}"[:63].rstrip("_")