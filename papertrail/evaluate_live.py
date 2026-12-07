"""Measure the live search ("All research") on questions whose best-known papers are named.

Run it with:  python -m papertrail.evaluate_live
It prints a report. `--write` also puts it in eval/LIVE_RESULTS.md.

papertrail.evaluate can't do this: it scores a collection, and the live search has none. Each
question in eval/live_questions.json comes from a different field and lists one to three landmark
papers, the ones somebody who knows the field would expect to be shown. Two things are counted:

- in the pool:  the landmark was among the candidates OpenAlex returned. If it wasn't, no ranking
                could have shown it; this measures the query.
- in the top 5: the landmark was among the five papers a visitor sees. This measures the ranking.

A question marked "expect_empty" is one nobody has written about. It has no landmarks, and passes
when the search shows nothing for it.

The first twelve questions are the ones the search was tuned on, so their numbers flatter it. The
ones marked "held_out" were written afterwards and nothing may be tuned on them; they are
reported separately.

So that a run costs no requests and gives the same answer twice, what OpenAlex returned for each
question is kept in eval/live_pools/ and the run reads that, ranking as of the year it was
fetched. A question with no stored candidates is listed as not yet fetched and not scored.
`--fetch-missing` asks OpenAlex for those (two requests a question, a few seconds apart);
`--fetch` asks for every question again and replaces the files. Semantic Scholar is left out: it
is a bonus the live search can't count on.

The landmarks are famous papers, so this rewards a ranking for liking citations. It can't tell
when that has gone too far; reading the top five for each question in the report can.
"""

import argparse
import json
import time
from datetime import date

from papertrail import live
from papertrail.collectors.openalex import rebuild_abstract
from papertrail.config import ROOT

QUESTIONS_FILE = ROOT / "eval" / "live_questions.json"
POOLS_DIR = ROOT / "eval" / "live_pools"
REPORT_FILE = ROOT / "eval" / "LIVE_RESULTS.md"
SECONDS_BETWEEN_REQUESTS = 3.5
TOP = 5


def load_questions() -> list[dict]:
    with QUESTIONS_FILE.open() as f:
        return json.load(f)


def pool_file(number: int):
    return POOLS_DIR / f"{number:02d}.json"


def slim(work: dict) -> dict:
    """A work with only what the live search reads, and its abstract as text: a fifth of the size."""
    location = work.get("primary_location") or {}
    return {
        "id": work.get("id"),
        "title": work.get("title"),
        "publication_year": work.get("publication_year"),
        "cited_by_count": work.get("cited_by_count"),
        "doi": work.get("doi"),
        "type": work.get("type"),
        "language": work.get("language"),
        "authorships": [{"author": {"display_name": (a.get("author") or {}).get("display_name")}} for a in work.get("authorships") or []][:10],
        "abstract": rebuild_abstract(work.get("abstract_inverted_index")),
        "primary_location": {
            "landing_page_url": location.get("landing_page_url"),
            "source": {"display_name": (location.get("source") or {}).get("display_name")},
        },
    }


def as_sent(work: dict) -> dict:
    """A stored work in the form OpenAlex sends it: the abstract as words and their positions."""
    index: dict[str, list[int]] = {}
    for position, word in enumerate((work.get("abstract") or "").split()):
        index.setdefault(word, []).append(position)
    return {**work, "abstract_inverted_index": index or None}


def fetch_pools(only_missing: bool = False) -> None:
    """Ask OpenAlex for the questions' candidates, exactly as the live search asks, and store them."""
    POOLS_DIR.mkdir(parents=True, exist_ok=True)
    for number, item in enumerate(load_questions()):
        if only_missing and pool_file(number).exists():
            continue
        terms = live.search_terms(item["question"])
        stored = {"question": item["question"], "terms": terms, "required": live.required_terms(terms), "fetched": date.today().isoformat()}
        for name, every_word in (("best_match", False), ("most_cited", True)):
            data = live.get_json(live.OPENALEX_URL, live.openalex_params(terms, every_word=every_word), None, 20.0)
            stored[name] = [slim(work) for work in live.results_in(data, "results") if isinstance(work, dict)]
            time.sleep(SECONDS_BETWEEN_REQUESTS)
        with pool_file(number).open("w") as f:
            json.dump(stored, f, ensure_ascii=False, indent=0)
        print(f"{number + 1}. {len(stored['best_match'])} + {len(stored['most_cited'])} works for: {item['question']}")


def stored_pool(number: int) -> dict | None:
    """What was stored for a question, or None if it hasn't been fetched."""
    if not pool_file(number).exists():
        return None
    with pool_file(number).open() as f:
        return json.load(f)


def candidates_from_stored(stored: dict) -> list[live.Candidate]:
    """The stored candidates for a question, in the order the live search would hold them."""
    found: list[live.Candidate] = []
    # No more of each list than the live search asks for now, if more was stored
    for name, asked_for in (("best_match", live.OPENALEX_CANDIDATES), ("most_cited", live.OPENALEX_CITED_CANDIDATES)):
        found += live.candidates_from([as_sent(work) for work in stored[name][:asked_for]], live.openalex_candidate)
    return found


def asked_as_now(stored: dict) -> bool:
    """Whether the stored candidates answer the queries the live search would send today.

    The words searched for have changed since some were fetched. Candidates fetched with an
    earlier query still measure the ranking; they no longer measure the query.
    """
    terms = live.search_terms(stored["question"])
    return stored["terms"] == terms and stored.get("required", stored["terms"]) == live.required_terms(terms)


def main_title(key: str, title: str) -> str:
    """The title key of what comes before the first colon: the title without its subtitle."""
    return live.title_key(title.split(":")[0]) if ":" in title else key


def is_landmark(title: str, landmark: str) -> bool:
    """Whether a title a source returned is the landmark: the same title, give or take a subtitle.

    Sources add subtitles ("...: a randomised, placebo-controlled trial") and drop them, so one
    may be the other's title before the colon, and a landmark listed with its subtitle may have
    more of the subtitle at the source. Comparing how the titles begin took
    "...Intergenerational Mobility II: County-Level Estimates" for part I, and would take
    "Nations and Nationalism since 1780" for "Nations and Nationalism".
    """
    found, wanted = live.title_key(title), live.title_key(landmark)
    if found == wanted or found == main_title(wanted, landmark) or main_title(found, title) == wanted:
        return True
    return ":" in landmark and found.startswith(wanted + " ")


def score_question(item: dict, pool_titles: list[str], ranked_titles: list[str]) -> dict:
    landmarks = item.get("landmarks", [])
    first = next((i + 1 for i, title in enumerate(ranked_titles) if any(is_landmark(title, wanted) for wanted in landmarks)), None)
    return {
        "question": item["question"],
        "field": item["field"],
        "held_out": bool(item.get("held_out")),
        "expect_empty": bool(item.get("expect_empty")),
        "landmarks": len(landmarks),
        "in_pool": sum(any(is_landmark(title, wanted) for title in pool_titles) for wanted in landmarks),
        "in_top": sum(any(is_landmark(title, wanted) for title in ranked_titles[:TOP]) for wanted in landmarks),
        "first_rank": first,
        "shown": len(ranked_titles),
        "top": ranked_titles[:TOP],
    }


def summarise(rows: list[dict]) -> dict:
    """The counts for one set of scored questions: those with landmarks, and those that should come back empty."""
    labelled = [row for row in rows if not row["expect_empty"]]
    empty = [row for row in rows if row["expect_empty"]]
    return {
        "questions": len(labelled),
        "landmarks": sum(row["landmarks"] for row in labelled),
        "questions_with_one_in_pool": sum(row["in_pool"] > 0 for row in labelled),
        "questions_with_one_in_top": sum(row["in_top"] > 0 for row in labelled),
        "landmarks_in_pool": sum(row["in_pool"] for row in labelled),
        "landmarks_in_top": sum(row["in_top"] for row in labelled),
        "mrr": sum(1 / row["first_rank"] for row in labelled if row["first_rank"]) / len(labelled) if labelled else 0.0,
        "should_be_empty": len(empty),
        "came_back_empty": sum(row["shown"] == 0 for row in empty),
    }


def evaluate() -> tuple[dict, list[dict]]:
    """Score every question that has stored candidates. Returns the summaries and a row per question.

    The summaries are for the tuning set ("tuned") and the held-out set ("held_out"), with the
    questions not yet fetched and the number of pools fetched with an earlier query beside them.
    """
    rows, not_fetched, earlier_query = [], [], 0
    for number, item in enumerate(load_questions()):
        stored = stored_pool(number)
        if stored is None:
            not_fetched.append(item["question"])
            continue
        earlier_query += not asked_as_now(stored)
        pool = live.merge_candidates(candidates_from_stored(stored))
        # As of the year the candidates were fetched: citations a year are counted to then
        ranked = live.rank(item["question"], pool, this_year=int(stored["fetched"][:4]))
        rows.append(score_question(item, [c.paper.title for c in pool], [paper["title"] for paper in ranked]))
    summary = {
        "tuned": summarise([row for row in rows if not row["held_out"]]),
        "held_out": summarise([row for row in rows if row["held_out"]]),
        "not_fetched": not_fetched,
        "earlier_query": earlier_query,
    }
    return summary, rows


def table(counts: dict) -> list[str]:
    lines = [
        "| | Questions with a landmark | Landmarks |",
        "|---|---|---|",
        f"| Among the candidates | {counts['questions_with_one_in_pool']} of {counts['questions']} | {counts['landmarks_in_pool']} of {counts['landmarks']} |",
        f"| In the top {TOP} | {counts['questions_with_one_in_top']} of {counts['questions']} | {counts['landmarks_in_top']} of {counts['landmarks']} |",
        "",
        f"Mean reciprocal rank of the first landmark: {counts['mrr']:.2f}",
        "",
    ]
    if counts["should_be_empty"]:
        lines += [f"Questions nobody has written about that came back empty, as they should: {counts['came_back_empty']} of {counts['should_be_empty']}", ""]
    return lines


def report(summary: dict, rows: list[dict]) -> str:
    tuned, held_out = summary["tuned"], summary["held_out"]
    lines = [
        "# Live search evaluation",
        "",
        "From the candidates stored in eval/live_pools/. Regenerate with `python -m papertrail.evaluate_live --write`.",
        "",
        "## The questions the search was tuned on",
        "",
        f"{tuned['questions']} questions from different fields, {tuned['landmarks']} landmark papers. The ranking was adjusted while looking at these, so they flatter it.",
        "",
        *table(tuned),
        "## Held-out questions",
        "",
    ]
    if held_out["questions"] or held_out["should_be_empty"]:
        lines += [f"{held_out['questions']} questions with {held_out['landmarks']} landmark papers, written after the tuning and never tuned on.", "", *table(held_out)]
    if summary["not_fetched"]:
        lines += [f"Not yet fetched, so not scored: {len(summary['not_fetched'])} questions. `python -m papertrail.evaluate_live --fetch-missing` asks OpenAlex for them, two requests a question.", ""]
    if summary["earlier_query"]:
        lines += [
            f"The candidates for {summary['earlier_query']} of the {len(rows)} scored questions were fetched before the words searched for last changed. "
            "They still measure the ranking. \"Among the candidates\" for them describes the earlier query.",
            "",
        ]
    for row in rows:
        if row["expect_empty"]:
            outcome = "nothing shown, as it should be" if not row["shown"] else f"{row['shown']} papers shown where none should be"
            lines += [f"## {row['question']}", "", f"{row['field']}; held out; nobody has written about this; {outcome}.", ""]
        else:
            rank = f"first landmark at {row['first_rank']}" if row["first_rank"] else "no landmark shown"
            held = "held out; " if row["held_out"] else ""
            lines += [f"## {row['question']}", "", f"{row['field']}; {held}{row['in_pool']} of {row['landmarks']} landmarks among the candidates; {rank}; {row['shown']} papers above the relevance floor.", ""]
        lines += [f"{i}. {title}" for i, title in enumerate(row["top"], 1)] + ([""] if row["top"] else [])
    return "\n".join(lines)


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Measure the live search on labelled questions.")
    parser.add_argument("--fetch", action="store_true", help="ask OpenAlex again and replace eval/live_pools/ (two requests a question)")
    parser.add_argument("--fetch-missing", action="store_true", help="ask OpenAlex only for the questions with no stored candidates")
    parser.add_argument("--write", action="store_true", help="also write the report to eval/LIVE_RESULTS.md")
    args = parser.parse_args(arguments)
    if args.fetch or args.fetch_missing:
        fetch_pools(only_missing=not args.fetch)
    text = report(*evaluate())
    print(text)
    if args.write:
        REPORT_FILE.write_text(text)


if __name__ == "__main__":
    main()
