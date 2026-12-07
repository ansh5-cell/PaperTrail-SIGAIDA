"""The labelled evaluation of the live search, run on a few made-up questions and stored candidates.

Nothing here asks OpenAlex: the candidates are written to a temporary folder in the form
`--fetch` stores them, and the reranker is a fake.
"""

import json
import re

import pytest

from papertrail import evaluate_live, live


def stored_work(title: str, year: int = 2015, cites: int = 100) -> dict:
    return {
        "id": f"https://openalex.org/W{abs(hash(title))}", "title": title, "publication_year": year, "cited_by_count": cites, "doi": None,
        "type": "article", "language": "en", "authorships": [{"author": {"display_name": "Ada Author"}}],
        "abstract": f"This study is about {title}. We measured it carefully in a large sample and report what we found in detail here.",
        "primary_location": {"landing_page_url": "https://journal.example/x", "source": {"display_name": "Journal of Examples"}},
    }  # fmt: skip


QUESTIONS = [
    {"field": "ecology", "question": "Did wolves change Yellowstone?", "landmarks": ["Trophic cascades in Yellowstone", "A landmark nobody returned"]},
    {"field": "law", "held_out": True, "question": "Do judges rule differently before lunch?", "landmarks": ["Extraneous factors in judicial decisions"]},
    {"field": "no literature", "held_out": True, "expect_empty": True, "question": "Do beekeepers yodel?", "landmarks": []},
    {"field": "physics", "held_out": True, "question": "A question not fetched yet", "landmarks": ["Some paper"]},
]


@pytest.fixture
def stored(tmp_path, monkeypatch):
    """Three of the four questions with stored candidates, and a reranker that likes titles with "cascades" or "judicial"."""
    questions = tmp_path / "live_questions.json"
    questions.write_text(json.dumps(QUESTIONS))
    monkeypatch.setattr(evaluate_live, "QUESTIONS_FILE", questions)
    monkeypatch.setattr(evaluate_live, "POOLS_DIR", tmp_path / "pools")
    monkeypatch.setattr(evaluate_live, "REPORT_FILE", tmp_path / "LIVE_RESULTS.md")
    (tmp_path / "pools").mkdir()
    pools = [
        {"best_match": [stored_work("Elk and aspen"), stored_work("Trophic cascades in Yellowstone: the first 15 years after wolf reintroduction")], "most_cited": [stored_work("Wolves of the world")]},
        {"best_match": [stored_work(f"Court paper {n}") for n in range(6)], "most_cited": [stored_work("Extraneous factors in judicial decisions")]},
        {"best_match": [stored_work("Honey bees"), stored_work("Yodelling in the Alps")], "most_cited": []},
    ]
    for number, pool in enumerate(pools):
        terms = live.search_terms(QUESTIONS[number]["question"])
        pool = {"question": QUESTIONS[number]["question"], "terms": terms, "required": live.required_terms(terms), "fetched": "2024-03-09", **pool}
        evaluate_live.pool_file(number).write_text(json.dumps(pool))

    def scores(question, texts):
        if "beekeepers" in question:
            return [-9.0] * len(texts)  # nothing is close
        return [9.0 if "cascades" in text else 4.0 if "judicial" in text else 5.0 - 0.1 * i for i, text in enumerate(texts)]

    monkeypatch.setattr(live, "rerank_scores", scores)
    monkeypatch.setattr(live, "title_similarities", lambda question, titles: [live.MEANING_NEUTRAL] * len(titles))
    return tmp_path


def test_the_evaluation_scores_the_tuning_set_and_the_held_out_set_apart(stored):
    summary, rows = evaluate_live.evaluate()

    assert [row["question"] for row in rows] == [q["question"] for q in QUESTIONS[:3]]
    assert summary["not_fetched"] == ["A question not fetched yet"] and summary["earlier_query"] == 0
    tuned, held_out = summary["tuned"], summary["held_out"]
    assert (tuned["questions"], tuned["landmarks"], tuned["landmarks_in_pool"], tuned["landmarks_in_top"], tuned["mrr"]) == (1, 2, 1, 1, 1.0)
    # The landmark is among the candidates and ranked seventh of seven: found by the query, not shown in the top five
    assert (held_out["questions"], held_out["landmarks_in_pool"], held_out["questions_with_one_in_pool"], held_out["landmarks_in_top"]) == (1, 1, 1, 0)
    assert held_out["mrr"] == pytest.approx(1 / 7) and rows[1]["first_rank"] == 7
    assert (held_out["should_be_empty"], held_out["came_back_empty"]) == (1, 1) and rows[2]["shown"] == 0


def test_a_question_that_should_come_back_empty_and_does_not_is_counted_as_a_miss(stored, monkeypatch):
    monkeypatch.setattr(live, "rerank_scores", lambda question, texts: [5.0] * len(texts))
    summary, rows = evaluate_live.evaluate()
    assert (summary["held_out"]["should_be_empty"], summary["held_out"]["came_back_empty"]) == (1, 0)
    assert "2 papers shown where none should be" in evaluate_live.report(summary, rows)


def test_candidates_are_ranked_as_of_the_year_they_were_fetched(stored, monkeypatch):
    """Citations a year are counted to a year. Counted to today, the same stored candidates would rank differently next year."""
    years = []
    real = live.rank
    monkeypatch.setattr(live, "rank", lambda question, pool, **how: years.append(how.get("this_year")) or real(question, pool, **how))
    evaluate_live.evaluate()
    assert years == [2024, 2024, 2024]


def test_candidates_fetched_with_an_earlier_query_are_counted_and_said_to_be(stored):
    earlier = json.loads(evaluate_live.pool_file(0).read_text())
    earlier["terms"] = ["wolves", "change", "yellowstone", "extra"]
    del earlier["required"]
    evaluate_live.pool_file(0).write_text(json.dumps(earlier))

    summary, rows = evaluate_live.evaluate()

    assert summary["earlier_query"] == 1
    assert "The candidates for 1 of the 3 scored questions were fetched before the words searched for last changed." in evaluate_live.report(summary, rows)


def test_no_more_stored_candidates_are_used_than_the_live_search_asks_for(stored, monkeypatch):
    monkeypatch.setattr(live, "OPENALEX_CANDIDATES", 2)
    monkeypatch.setattr(live, "OPENALEX_CITED_CANDIDATES", 0)
    titles = [c.paper.title for c in evaluate_live.candidates_from_stored(evaluate_live.stored_pool(1))]
    assert titles == ["Court paper 0", "Court paper 1"]


def test_the_report_is_printed_and_written_only_when_asked(stored, capsys):
    evaluate_live.main([])
    printed = capsys.readouterr().out
    assert not evaluate_live.REPORT_FILE.exists()
    assert "## The questions the search was tuned on" in printed and "| In the top 5 | 1 of 1 | 1 of 2 |" in printed
    assert "Questions nobody has written about that came back empty, as they should: 1 of 1" in printed
    assert "Not yet fetched, so not scored: 1 questions." in printed
    assert "law; held out; 1 of 1 landmarks among the candidates; first landmark at 7; 7 papers above the relevance floor." in printed
    assert "no literature; held out; nobody has written about this; nothing shown, as it should be." in printed

    evaluate_live.main(["--write"])
    assert evaluate_live.REPORT_FILE.read_text() + "\n" == capsys.readouterr().out


def test_fetching_the_missing_questions_asks_only_for_those_and_stores_what_the_search_reads(stored, monkeypatch):
    asked = []

    def get_json(url, params, headers, seconds):
        asked.append(params)
        work = {**stored_work("Some paper"), "abstract_inverted_index": {"Short": [0], "abstract": [1]}, "referenced_works": ["a lot more"]}
        return {"results": [work, "not a work"]}

    monkeypatch.setattr(live, "get_json", get_json)
    monkeypatch.setattr(evaluate_live.time, "sleep", lambda seconds: None)

    evaluate_live.fetch_pools(only_missing=True)

    assert len(asked) == 2 and "sort" in asked[1] and "sort" not in asked[0]  # the one question without candidates, both searches
    fetched = evaluate_live.stored_pool(3)
    assert fetched["terms"] == ["question", "fetched", "yet"] and fetched["required"] == ["question", "fetched", "yet"]
    assert fetched["best_match"][0]["abstract"] == "Short abstract" and "referenced_works" not in fetched["best_match"][0]
    assert evaluate_live.asked_as_now(fetched) and [c.paper.title for c in evaluate_live.candidates_from_stored(fetched)] == ["Some paper", "Some paper"]


@pytest.mark.parametrize(
    ("returned", "landmark", "same"),
    [
        ("Trophic cascades in Yellowstone: The first 15 years after wolf reintroduction", "Trophic Cascades in Yellowstone: the first 15 years after wolf reintroduction", True),
        # A subtitle added by the source, or dropped by it
        ("Effects of tranexamic acid on death in trauma patients (CRASH-2): a randomised, placebo-controlled trial", "Effects of tranexamic acid on death in trauma patients (CRASH-2)", True),
        ("Imagined Communities", "Imagined Communities: Reflections on the Origin and Spread of Nationalism", True),
        ("Nations and Nationalism: New Perspectives on the Past", "Nations and Nationalism", True),
        ("Nations and Nationalism since 1780", "Nations and Nationalism", False),  # another book
        # The landmark was listed with half its subtitle
        ("Critical period effects in second language learning: The influence of maturational state on the acquisition of English", "Critical period effects in second language learning: The influence of maturational state", True),
        # Part II is not part I, though the first fifty characters are the same
        ("The Impacts of Neighborhoods on Intergenerational Mobility II: County-Level Estimates", "The Impacts of Neighborhoods on Intergenerational Mobility I: Childhood Exposure Effects", False),
        ("The Impacts of Neighborhoods on Intergenerational Mobility II", "The Impacts of Neighborhoods on Intergenerational Mobility I", False),
        ("Nations", "Nations and Nationalism", False),
        ("Trophic cascades in Yellowstone National Park", "Trophic cascades in Yellowstone: The first 15 years after wolf reintroduction", False),
    ],
)
def test_a_returned_title_is_the_landmark_when_it_is_the_same_title_give_or_take_a_subtitle(returned, landmark, same):
    assert evaluate_live.is_landmark(returned, landmark) is same


def test_the_committed_questions_are_well_formed_and_the_held_out_ones_are_marked():
    questions = json.loads((evaluate_live.ROOT / "eval" / "live_questions.json").read_text())
    assert all(isinstance(q["question"], str) and isinstance(q["field"], str) and isinstance(q["landmarks"], list) for q in questions)
    assert not any(q.get("held_out") for q in questions[:12])  # the twelve the search was tuned on come first: the stored candidates are numbered by position
    held_out = questions[12:32]
    assert all(q.get("held_out") for q in held_out)
    assert all(bool(q.get("expect_empty")) == (not q["landmarks"]) for q in questions[:32])
    assert 2 <= sum(bool(q.get("expect_empty")) for q in held_out) <= 3
    assert len({q["question"] for q in questions}) == len(questions)
    # After them, the questions the relevance floor was set on: made up, or with a word that belongs to two subjects
    floor = questions[32:]
    assert floor and all(q.get("floor_tuning") and not q.get("held_out") and not q["landmarks"] for q in floor)
    assert not any(q.get("floor_tuning") for q in questions[:32])
    traps = [q for q in floor if not q.get("expect_empty")]
    assert traps and all(re.compile(q["on_subject"]) and re.compile(q["trap"]) for q in traps)


def test_the_questions_the_floor_was_set_on_are_counted_on_their_own(stored, monkeypatch):
    questions = [
        *QUESTIONS[:3],
        {"field": "no literature", "floor_tuning": True, "expect_empty": True, "question": "Do beekeepers yodel at lunch?", "landmarks": []},
        {"field": "word trap", "floor_tuning": True, "question": "Is intermittent fasting healthy?", "landmarks": [], "on_subject": "fasting", "trap": "exercise"},
    ]
    evaluate_live.QUESTIONS_FILE.write_text(json.dumps(questions))
    pools = {
        3: [stored_work("Honey bees")],
        4: [stored_work("Intermittent fasting and health"), {**stored_work("Intermittent exercise in older adults"), "abstract": "We compared interval exercise with fasting in a large sample of older adults and report what we found."}, stored_work("Intermittent hypoxia")],
    }
    for number, works in pools.items():
        terms = live.search_terms(questions[number]["question"])
        pool = {"question": questions[number]["question"], "terms": terms, "required": live.required_terms(terms), "fetched": "2024-03-09", "best_match": works, "most_cited": []}
        evaluate_live.pool_file(number).write_text(json.dumps(pool))

    summary, rows = evaluate_live.evaluate()

    assert summary["floor"] == {
        "made_up": 1, "made_up_empty": 1, "made_up_papers_shown": 0,
        "word_traps": 1, "word_traps_answered": 1, "top_results": 3, "top_results_off_subject": 2,  # the trap in a title without the subject, and a paper with neither
    }  # fmt: skip
    assert summary["tuned"]["questions"] == 1 and summary["held_out"]["should_be_empty"] == 1  # the other two sets are as they were
    text = evaluate_live.report(summary, rows)
    assert "Made-up questions that came back empty, as they should: 1 of 1 (0 papers shown between them)" in text
    assert "Of their top 5 results, off the subject by the questions' own patterns: 2 of 3" in text
    assert "word trap; the floor was set on this; 3 papers above the relevance floor; 2 of the top 3 off the subject." in text
    assert "no literature; the floor was set on this; nobody has written about this; nothing shown, as it should be." in text
