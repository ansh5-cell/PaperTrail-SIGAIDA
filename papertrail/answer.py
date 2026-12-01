"""Answer a question with Claude, using the most related papers as sources (RAG).

Try it with:  python -m papertrail.answer "how do you reduce hallucination in RAG?"
Needs Claude credentials: ANTHROPIC_API_KEY in .env, or a sign-in from `ant auth login`.
"""

import logging
import re
import sys
from functools import lru_cache

import anthropic

from papertrail.config import ANTHROPIC_API_KEY, CLAUDE_MODEL
from papertrail.search import search

SYSTEM_PROMPT = """You answer research questions using only the numbered papers provided.
Cite papers inline with their number in square brackets, like [1] or [2][4], right after the claim they support.
If the papers don't contain enough information to answer, say so plainly instead of filling the gap from memory.
Keep the answer concise: a few short paragraphs at most."""

log = logging.getLogger(__name__)

# [3] or [1, 3]: what the system prompt asks for, plus the comma form Claude sometimes writes
CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


class AnswerError(Exception):
    """Raised when Claude can't produce an answer (bad key, refusal, network trouble)."""


NO_CREDENTIALS = (
    "No Claude credentials found. Run `ant auth login`, or add ANTHROPIC_API_KEY to your .env file "
    "(see .env.example)."
)


NO_PAPERS = (
    "No papers matched this question with these filters, so there is nothing to answer from. "
    "Try a broader question, loosen the filters, or pick another collection."
)


@lru_cache(maxsize=1)
def _client() -> anthropic.Anthropic:
    # With no key, the SDK finds credentials itself: ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile.
    # Passing an empty string would block that, so pass None.
    return anthropic.Anthropic(api_key=ANTHROPIC_API_KEY or None)


def format_papers(papers: list[dict]) -> str:
    blocks = []
    for i, paper in enumerate(papers, 1):
        authors = ", ".join(paper["authors"][:5]) + (" et al." if len(paper["authors"]) > 5 else "")
        section = paper.get("matched_section", "abstract")
        matched_chunk = paper.get("matched_chunk", "")

        entry = f"[{i}] {paper['title']} ({paper['year']})\nAuthors: {authors}\nAbstract: {paper['abstract']}"
        if matched_chunk and section != "abstract" and matched_chunk != paper["abstract"]:
            entry += f"\nRelevant Excerpt ({section}): {matched_chunk}"
        blocks.append(entry)
    return "\n\n".join(blocks)


def cited_numbers(text: str, paper_count: int) -> list[int]:
    """Which of the numbered papers the answer cites, in order of first mention.

    A number outside 1..paper_count is a slip by the model, not a source, so it is left out. Every
    number returned is safe to use as a position in the papers list.
    """
    cited: list[int] = []
    for group in CITATION.findall(text):
        for number in map(int, group.split(",")):
            if 1 <= number <= paper_count and number not in cited:
                cited.append(number)
    return cited


def answer(
    question: str,
    k: int = 5,
    topic: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    min_citations: int | None = None,
    source: str | None = None,
    section: str | None = None,
) -> dict:
    # Only pass filter kwargs if set so existing test mocks of search(question, k) still work seamlessly
    filter_kwargs = {
        key: val
        for key, val in {
            "topic": topic,
            "min_year": min_year,
            "max_year": max_year,
            "min_citations": min_citations,
            "source": source,
            "section": section,
        }.items()
        if val is not None
    }
    papers = search(question, k, **filter_kwargs)
    if not papers:
        # Nothing to answer from. Calling Claude anyway would be paid for and could only produce
        # an answer from the model's memory, which is what this service exists to avoid.
        return {"question": question, "answer": NO_PAPERS, "papers": [], "cited": [], "model": None}
    prompt = f"Papers:\n\n{format_papers(papers)}\n\nQuestion: {question}"

    try:
        response = _client().beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            output_config={"effort": "medium"},
            # If the model declines for policy reasons, let the API retry on its default fallback model
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        )
    except TypeError as error:
        # The SDK raises TypeError when it finds no credentials at all. Anything else is a real bug.
        if "Could not resolve authentication method" not in str(error):
            raise
        raise AnswerError(NO_CREDENTIALS) from error
    except anthropic.AuthenticationError as error:
        raise AnswerError(
            "Claude rejected the credentials. Check ANTHROPIC_API_KEY in .env, or run `ant auth login` again."
        ) from error
    except anthropic.RateLimitError as error:
        raise AnswerError("Claude rate limit hit. Wait a minute and try again.") from error
    except anthropic.APIStatusError as error:
        # The API's own message can describe the account (billing, limits, model access). It goes
        # to the server log; the caller, who may be anyone on the internet, gets a fixed sentence.
        log.warning(
            "Claude API error %s (request %s): %s",
            error.status_code,
            getattr(error, "request_id", None),
            error.message,
        )
        if error.status_code >= 500:
            raise AnswerError("Claude is having trouble right now. Try again in a minute.") from error
        raise AnswerError("Claude couldn't answer this request.") from error
    except anthropic.APIConnectionError as error:
        raise AnswerError("Couldn't reach the Claude API. Check your internet connection.") from error

    if response.stop_reason == "refusal":
        raise AnswerError("Claude declined to answer this question.")

    text = "".join(block.text for block in response.content if block.type == "text")
    return {
        "question": question,
        "answer": text,
        "papers": papers,
        "cited": cited_numbers(text, len(papers)),
        "model": response.model,
    }


def main(argv: list[str]) -> None:
    question = " ".join(argv) or "how do you reduce hallucination in RAG?"
    try:
        result = answer(question)
    except AnswerError as error:
        # A missing key is the most common first-run problem; show the message, not a traceback
        print(error, file=sys.stderr)
        raise SystemExit(1) from error
    print(result["answer"], "\n\nSources (* = cited in the answer):")
    for i, paper in enumerate(result["papers"], 1):
        mark = "*" if i in result["cited"] else " "
        print(f"{mark}[{i}] {paper['title']} ({paper['year']}) {paper['url']}")


if __name__ == "__main__":
    main(sys.argv[1:])
