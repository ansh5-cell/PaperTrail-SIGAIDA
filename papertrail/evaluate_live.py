"""Measure the live search ("All research") on questions whose best-known papers are named.

Run it with:  python -m papertrail.evaluate_live
Writes a report to eval/LIVE_RESULTS.md.

papertrail.evaluate can't do this: it scores a collection, and the live search has none. Each
question in eval/live_questions.json comes from a different field and lists one to three landmark
papers, the ones somebody who knows the field would expect to be shown. Two things are counted:

- in the pool:  the landmark was among the candidates OpenAlex returned. If it wasn't, no ranking
                could have shown it; this measures the query.
- in the top 5: the landmark was among the five papers a visitor sees. This measures the ranking.

So that a run costs no requests and gives the same answer twice, what OpenAlex returned for each
question is kept in eval/live_pools/ and the run reads that. `--fetch` asks OpenAlex again (two
requests a question, a few seconds apart) and replaces the files. Semantic Scholar is left out:
it is a bonus the live search can't count on.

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


def fetch_pools() -> None:
    """Ask OpenAlex for every question's candidates, exactly as the live search asks, and store them."""
    POOLS_DIR.mkdir(parents=True, exist_ok=True)
    for number, item in enumerate(load_questions()):
        terms = live.search_terms(item["question"])
        stored = {"question": item["question"], "terms": terms, "fetched": date.today().isoformat()}
        for name, every_word in (("best_match", False), ("most_cited", True)):
            data = live.get_json(live.OPENALEX_URL, live.openalex_params(terms, every_word=every_word), None, 20.0)
            stored[name] = [slim(work) for work in live.results_in(data, "results") if isinstance(work, dict)]
            time.sleep(SECONDS_BETWEEN_REQUESTS)
        with pool_file(number).open("w") as f:
            json.dump(stored, f, ensure_ascii=False, indent=0)
        print(f"{number + 1}. {len(stored['best_match'])} + {len(stored['most_cited'])} works for: {item['question']}")


def candidates_for(number: int) -> list[live.Candidate]:
    """The stored candidates for a question, in the order the live search would hold them."""
    with pool_file(number).open() as f:
        stored = json.load(f)
    found: list[live.Candidate] = []
    # No more of each list than the live search asks for now, if more was stored
    for name, asked_for in (("best_match", live.OPENALEX_CANDIDATES), ("most_cited", live.OPENALEX_CITED_CANDIDATES)):
        found += live.candidates_from([as_sent(work) for work in stored[name][:asked_for]], live.openalex_candidate)
    return found


def is_landmark(title: str, landmark: str) -> bool:
    """Whether a title a source returned is the landmark: one begins with the other.

    Sources add subtitles ("...: a randomised, placebo-controlled trial") and drop them.
    """
    found, wanted = live.title_key(title), live.title_key(landmark)
    return found.startswith(wanted[:50]) or (len(found) > 20 and wanted.startswith(found))


def score_question(item: dict, pool_titles: list[str], ranked_titles: list[str]) -> dict:
    landmarks = item["landmarks"]
    first = next((i + 1 for i, title in enumerate(ranked_titles) if any(is_landmark(title, wanted) for wanted in landmarks)), None)
    return {
        "question": item["question"],
        "field": item["field"],
        "landmarks": len(landmarks),
        "in_pool": sum(any(is_landmark(title, wanted) for title in pool_titles) for wanted in landmarks),
        "in_top": sum(any(is_landmark(title, wanted) for title in ranked_titles[:TOP]) for wanted in landmarks),
        "first_rank": first,
        "shown": len(ranked_titles),
        "top": ranked_titles[:TOP],
    }


def evaluate() -> tuple[dict, list[dict]]:
    rows = []
    for number, item in enumerate(load_questions()):
        pool = live.merge_candidates(candidates_for(number))
        ranked = live.rank(item["question"], pool)
        rows.append(score_question(item, [c.paper.title for c in pool], [paper["title"] for paper in ranked]))
    landmarks = sum(row["landmarks"] for row in rows)
    summary = {
        "questions": len(rows),
        "landmarks": landmarks,
        "questions_with_one_in_pool": sum(row["in_pool"] > 0 for row in rows),
        "questions_with_one_in_top": sum(row["in_top"] > 0 for row in rows),
        "landmarks_in_pool": sum(row["in_pool"] for row in rows),
        "landmarks_in_top": sum(row["in_top"] for row in rows),
        "mrr": sum(1 / row["first_rank"] for row in rows if row["first_rank"]) / len(rows),
    }
    return summary, rows


def write_report(summary: dict, rows: list[dict]) -> str:
    lines = [
        "# Live search evaluation",
        "",
        f"{summary['questions']} questions from different fields, {summary['landmarks']} landmark papers, "
        f"from the candidates stored in eval/live_pools/. Regenerate with `python -m papertrail.evaluate_live`.",
        "",
        "| | Questions with a landmark | Landmarks |",
        "|---|---|---|",
        f"| Among the candidates | {summary['questions_with_one_in_pool']} of {summary['questions']} | {summary['landmarks_in_pool']} of {summary['landmarks']} |",
        f"| In the top {TOP} | {summary['questions_with_one_in_top']} of {summary['questions']} | {summary['landmarks_in_top']} of {summary['landmarks']} |",
        "",
        f"Mean reciprocal rank of the first landmark: {summary['mrr']:.2f}",
        "",
    ]
    for row in rows:
        rank = f"first landmark at {row['first_rank']}" if row["first_rank"] else "no landmark shown"
        lines += [f"## {row['question']}", "", f"{row['field']}; {row['in_pool']} of {row['landmarks']} landmarks among the candidates; {rank}; {row['shown']} papers above the relevance floor.", ""]
        lines += [f"{i}. {title}" for i, title in enumerate(row["top"], 1)] + [""]
    report = "\n".join(lines)
    REPORT_FILE.write_text(report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Measure the live search on labelled questions.")
    parser.add_argument("--fetch", action="store_true", help="ask OpenAlex again and replace eval/live_pools/ (two requests a question)")
    args = parser.parse_args()
    if args.fetch:
        fetch_pools()
    print(write_report(*evaluate()))
