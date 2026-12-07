# All research: looking papers up live

Written 2026-12-06 on branch `feat/all-research` (cut from `main` at `a5c5887`), before the code.
The measurements at the end were added once it ran, and three decisions changed with them: the
ranking blends in the source's order, the reranker reads the first 1,200 characters, and Semantic
Scholar gets 3 seconds, not 4.

Four reviews of the first build followed, and "After the review" records what they changed. A second
round of the same four reviews followed that, and "After the second review" at the end records what it
changed. Up to "After the review" the document describes the first build; rows, bullets and choices
marked † were replaced later.

## Intent

Paper Trail answers from about 295 AI abstracts that were collected ahead of time. That makes it a
demo of an idea, not a tool: someone studying statins, dark matter, the Black Death or minimum wages
finds nothing. Collecting ahead of time can't cover every field, so the search has to look papers up
when the question is asked.

## Goals

1. A new default scope, "All research", that finds papers on any subject at question time.
2. `/search` and `/ask` return the same shape for it as for a curated collection, so the page, the
   prompt and the citation logic need no special cases.
3. The curated collections stay selectable and behave exactly as before. Their eval scores
   (Hit@5 86%, Recall@5 79%, MRR 0.69) must not move. Those are for the collection on this laptop,
   where 14 of the 20 test questions can be scored. The README's table (95%, 78%, 0.77) is from a
   run with a fuller collection where all 20 could be.
4. A slow or failing source degrades the result; it doesn't break the search. When nothing can be
   fetched the caller gets a sentence, not a traceback.
5. No new dependency, and nothing that grows the 361 MB Vercel bundle.
6. Fully tested offline.

## Non-goals

- Full text. Live results are abstracts only; PDF sections stay a feature of the curated collections.
- Storing what was fetched. Nothing is written to disk or added to an index.
- Live arXiv. Its API asks for three seconds between requests, which no shared server can honour.
- A rate limit of our own on `/search`. The deploy has one firewall rule and it is on `/ask`
  (see "What's left").
- Changing the answer providers or the prompt. `tests/claude_request_golden.json` stays as it is.

## Approaches considered

**A. Collect much more ahead of time.** Keep the design, grow the index to millions of papers.
Rejected: the committed index and the function bundle are bounded (500 MB), a general index would be
gigabytes, and it would still be out of date and still miss fields.

**B. Hand the question to an upstream search and show its order.** One call to OpenAlex, return its
top five. Cheapest, no model. Rejected: the upstream searches are keyword searches. For a question
written as a sentence they return papers that share words with it, and the well-cited ones first.
The reranker is what makes the top five answer the question, and it is already in the bundle.

**C. Fetch a pool of candidates live, rank them with the models we already ship.** Chosen. The
upstream search does recall over hundreds of millions of works, the cross-encoder does precision
over a few dozen abstracts. It costs one or two outbound calls and about as much CPU as a curated
search does today.

**D. An upstream semantic search** (Semantic Scholar's recommendations, OpenAlex's vector search).
Rejected for now: they need keys or are rate limited more tightly, and C gets the same effect with
what is already here. Worth another look if C's recall disappoints.

## Design

```
question ──> plain_query() ──┬─> OpenAlex  /works?search=…        (primary, must answer)
                             └─> Semantic Scholar /paper/search   (bonus, short timeout)
             papers ──> merge duplicates (DOI, then title) ──> drop no-abstract
                    ──> year / citation filters again ──> rerank, fuse with source order ──> cache
             cache ──> source / section filter ──> top k ──> cosine similarity for those k
```

New modules:

- `papertrail/live.py`: the two fetchers, the merge, the ranking, the cache and
  `live_search()`. It reuses `collectors/openalex.parse_work`, `collectors/semantic_scholar.parse_item`,
  `merge.combine`, `merge.normalize_title`, `clean.clean_abstract`, `search.web_url`,
  `rerank.rerank_scores` and `embeddings.embed`.
- `papertrail/retrieve.py`: one `search()` that sends "All research" (or no topic) to
  `live_search()` and every other topic to the index search in `papertrail/search.py`, unchanged.
  `api.py` and `answer.py` import `search` from here.

`papertrail.search.search()` itself is not touched, so `python -m papertrail.evaluate`, the parity
tests and the CLI keep searching the index.

## Decisions

| Decision | Choice | Why |
|---|---|---|
| The scope's name | Topic `All research`. A request with no topic means the same. | The page and API already pick a scope with `topic`. Making it the default is the point of the change. |
| `/topics` | Lists `All research` first with `"live": true` and no count | The page builds its picker from this list, and an API caller can discover the scope. |
| Primary source † | OpenAlex `search=` with `has_abstract:true` | Every field, about a second, abstracts included. |
| Second source | Semantic Scholar, in parallel, given 3 seconds | Different ranking, so it adds candidates. It is rate limited hard without a key, so it can only ever be a bonus. |
| When Semantic Scholar fails | Carry on with OpenAlex alone, say nothing | A slower or thinner result beats an error. |
| When OpenAlex fails | Use Semantic Scholar's papers if there are any; don't cache | Still an answer, but not one worth remembering for ten minutes. |
| When both fail † | `LiveSearchError` → HTTP 502 with a sentence. A 429 from OpenAlex gets its own sentence. | The page shows `detail` as it is. No upstream text is passed on. |
| Semantic Scholar pacing | One request per 1.1 s per process. A search that arrives sooner skips Semantic Scholar instead of waiting. After a 429 or a timeout, skip it for 60 s. | The key allows one a second. Queueing searches behind each other would make every one slow. |
| Retries † | None | `get_with_retry` waits 5 s and more. A person is waiting. |
| The query sent upstream † | `phrase()` from the collectors, then hyphens to spaces, lower-cased, cut to 300 characters | Removes quotes, `|`, `*`, `:`, parentheses and the rest. Lower case turns `AND`/`OR`/`NOT` into ordinary words. Semantic Scholar finds nothing for hyphenated terms. |
| Where the query goes | Always the value of one URL parameter, encoded by `requests` | The host and path are constants. The query never enters OpenAlex's `filter`. |
| Filters | Years and citations are sent upstream and checked again here. Source and section are checked here. `source=arxiv` is refused with a 422. | Upstream filters make the pool relevant; checking again means a wrong upstream answer can't leak through. There is no live arXiv. |
| Ranking † | Cross-encoder over the whole pool, reading each title and the first 1,200 characters of its abstract. Its order is fused with the source's own (reciprocal rank fusion, the source at half weight). Cosine similarity is computed only for the k papers returned. | Embedding 40 abstracts to pre-filter costs nearly as much as reranking them. The source's order knows which papers a field treats as central, which the reranker can't see. The response keeps its `similarity` field for about six embeddings. |
| Pool size † | OpenAlex 30, Semantic Scholar 15 (see measurements) | CPU on the deploy is the scarce thing, and it grows with the pool. |
| Text limits | Title 300 characters, abstract 2,500, 10 authors, response body 4 MB | Upstream text is untrusted and goes to the reranker, the page and, on `/ask`, a paid prompt. |
| Cache | In process: 64 entries, 10 minutes, keyed on the lower-cased question and the year and citation filters. It holds the ranked pool. | Search-then-ask and a change of k, source or section reuse it: no fetch, no rerank. |
| Redirects | Not followed | The calls can only reach the two hosts named in the code. |
| Keys | `OPENALEX_API_KEY` as a URL parameter, `SEMANTIC_SCHOLAR_API_KEY` as a header, both optional. Errors are logged through `without_secrets()`. | Same as the collectors. |

## Security notes

- Outbound calls go to `https://api.openalex.org/works` and
  `https://api.semanticscholar.org/graph/v1/paper/search`, nothing else, with a connect and a read
  timeout, a total time limit, no redirects and a cap on the bytes read.
- Abstracts and titles are third-party text. They reach the model only through `paper_text()` and
  the `<paper>` blocks in `papertrail/answer.py`, and the page only through `escapeHtml()`. URLs
  pass `web_url()`; the page checks again.
- The request bounds on `q`, `k` and the filters are unchanged.
- `/search` now makes outbound calls and spends CPU on text a visitor chose. It has no rate limit of
  its own on the deploy.

## What's left

- **A rate limit on `/search`.** Hobby allows one firewall rule and `/ask` has it. A script can run
  down the OpenAlex budget and the CPU allowance.
- **An OpenAlex key on the deploy.** Without one, requests share a small daily budget with every
  other caller on the same IP address, and Vercel's addresses are shared.
- **A shared cache.** The cache is per function instance, so it helps one visitor's
  search-then-ask more than it helps the crowd.
- † **Evaluation.** There is no labelled set for live search; quality was judged by hand on ten
  questions (and two more through the running app), and the weight given to the source's order was
  chosen the same way. `eval/questions.json` only measures the curated index.
- † **Two identical searches at the same moment** both fetch. Whichever finishes last fills the cache.

## Measurements

Taken 2026-12-06 on the laptop (Apple silicon), against the real APIs, with no API keys set. Ten
questions from ten fields, each searched once per backend, plus two more through the running app.

### What the sources did

- **OpenAlex** answered every request in 0.6 to 1.2 seconds. A reply for 30 works was 326 KB once
  decompressed. Without a key its headers showed a budget of $0.10 a day per IP address at $0.001 a
  search, so about 100 searches; its notice says a free key gets $1 a day.
- **Semantic Scholar** answered 429 to every request made without a key, in about 0.2 seconds. So
  every result below is from OpenAlex alone, and the merge of the two sources has only been
  exercised by the tests.

### Pool size and what the reranker reads

Fifty candidates were fetched once per question and ranked offline at several sizes (onnxruntime, one
thread, which is what the deploy runs).

| OpenAlex candidates | Rerank CPU per search | Top five compared with 50 candidates (reranker order only) |
|---|---|---|
| 20 | 0.20 to 0.63 s | Same first result on 9 of 10; 3 to 5 of the five shared |
| 30 | 0.38 to 0.89 s | Same first result on 9 of 10; 3 to 5 of the five shared |
| 50 | 0.66 to 1.42 s | |

† Thirty was chosen: it costs what a search of a collection costs, and the papers that 50 added were
mostly ones the source itself ranked low.

Cutting the text the reranker reads, at 30 candidates with the final ranking:

| Abstract characters read | Mean rerank CPU | Top five |
|---|---|---|
| 2,500 (all of it) | 0.62 s | |
| 1,200 | 0.45 s | Same five papers on 7 of 10 questions, four of the five on the other 3 |
| 800 | 0.33 s | Same five on 6 of 10 |

† 1,200 was chosen.

### Why the source's order is blended in

With the reranker's order alone, the top five often held a paper that repeats the question in its
title and that nobody cites, ahead of the reviews: "The effectiveness of mindfulness meditation on
reducing test-taking anxiety" (1994, 0 citations) first for the anxiety question, with the Cochrane
review sixth and a 2018 meta-analysis nowhere. Giving OpenAlex's order equal weight let its
keyword matches in ("Use of statins in the secondary prevention..." for a question about people
without heart disease). Half weight kept the reranker's best picks and brought the central papers
back. This was judged by eye on ten questions. It is the least certain decision here, and a labelled
test set would settle it.

### The ten questions, as built

Both backends returned the same five papers in the same order for every question, with the same
similarity scores. Times are for the onnxruntime backend; the torch backend was faster (0.85 s
mean, most of it the wait for OpenAlex).

| Field | Question | Top five, judged by hand | Cold | Cached | CPU |
|---|---|---|---|---|---|
| Medicine | Do statins reduce the risk of a first heart attack in people without heart disease? | 3 of 5 on the question (two primary-prevention reviews first and second); one on safety, one on secondary prevention | 1.60 s | under 0.1 ms | 0.66 s |
| Physics | What is the evidence for dark matter from galaxy rotation curves? | 5 of 5 on topic; two are obscure (0 and 2 citations) | 1.14 s | under 0.1 ms | 0.51 s |
| History | What caused the collapse of Bronze Age civilizations in the eastern Mediterranean? | 4 of 5; two are a book review and a graphic history of the same book, one is about iron technology | 1.21 s | under 0.1 ms | 0.56 s |
| Economics | Does raising the minimum wage reduce employment? | 5 of 5 | 1.29 s | under 0.1 ms | 0.43 s |
| Ecology | How did the reintroduction of wolves affect elk and vegetation in Yellowstone? | 4 of 5; the fifth is about carcasses and soil microbes | 1.19 s | under 0.1 ms | 0.59 s |
| AI | How do you reduce hallucination in retrieval-augmented generation? | 4 of 5; the fifth (RAGAs) is about evaluation | 1.06 s | under 0.1 ms | 0.56 s |
| Psychology | Does mindfulness meditation reduce symptoms of anxiety? | 4 of 5, but the first is an uncited 1994 study; the Cochrane review is third | 1.23 s | under 0.1 ms | 0.64 s |
| Materials | Why do perovskite solar cells degrade in humid conditions? | 5 of 5 on degradation, only 1 or 2 about humidity itself | 1.08 s | under 0.1 ms | 0.64 s |
| Genetics | How does CRISPR-Cas9 cause off-target mutations? | 5 of 5 | 1.20 s | under 0.1 ms | 0.62 s |
| Education | Does class size affect student achievement in primary school? | 4 of 5; first is the protocol of the systematic review that is fourth, one is about school size | 1.64 s | under 0.1 ms | 0.51 s |

Mean: 1.27 s cold, 0.57 s of CPU, of which 0.46 s is the reranker.

Two more, through the running app (`/search` over HTTP, torch backend):

- "How does sleep deprivation affect memory consolidation?" with `min_year=2015`, `max_year=2020`,
  `min_citations=100`: 5 of 5 on topic, all inside the filters.
- "What are the long-term effects of the Black Death on European wages?": 2 of 5 on the question, the
  other three about the Black Death but not wages. 4.2 s cold, which included loading the models; 1.7 ms
  for the repeat.

### What this says about the deploy

A search of a collection takes 0.51 s of CPU on the laptop with onnxruntime and 2.3 to 3.4 s on
Vercel. A live search takes 0.57 s on the laptop, so about 2.5 to 4 s of CPU is expected there, plus
the wait for OpenAlex. That is an estimate, not a measurement: nothing was deployed.

### What the checks did not cover

- Semantic Scholar answering. No key was set, so the live merge, its extra candidates and its effect
  on CPU (up to 15 more abstracts, about half as much again) are untested against the real service.
- Vercel: latency, CPU, and whether its shared addresses are already over OpenAlex's keyless budget.
- `/ask` against a real provider with live papers. The offline tests cover the request.

## After the review

Four reviews read the first build: security, correctness and tests, search quality, and the page and
docs. The search-quality review's verdict was that it was not good enough for a researcher (3.2 out of
5 over ten questions). What follows is what changed and the numbers behind it. All of it was measured on
2026-12-06 on the laptop with no API key set, inside a budget of 40 requests to OpenAlex (38 were used).

### A labelled set

`eval/live_questions.json` has twelve questions from twelve fields, each naming one to three landmark
papers: the ones somebody who knows the field would expect to see. `python -m papertrail.evaluate_live`
counts landmarks among the candidates (the query's job) and in the top five (the ranking's job). What
OpenAlex returned for each question is stored in `eval/live_pools/`, so tuning cost no requests after
the first fetch and a run repeats exactly. Semantic Scholar is left out of it.

| | First build | Now |
|---|---|---|
| Questions with a landmark among the candidates | 4 of 12 | 7 of 12 |
| Landmarks among the candidates | 5 of 23 | 13 of 23 |
| Questions with a landmark in the top 5 | 3 of 12 | 7 of 12 |
| Landmarks in the top 5 | 4 of 23 | 9 of 23 |
| Mean reciprocal rank of the first landmark | 0.17 | 0.35 |

The numbers are the same on torch and on onnxruntime. "First build" is the 30 candidates per question
that the first build fetched and the top five it returned, scored the same way.

The measure has a bias, and it matters for reading the tuning below: landmarks are famous, so any
ranking that likes citations more scores better. It can't say when citations count for too much.
That was judged by reading the top fives (`eval/LIVE_RESULTS.md`).

### The pool

The first build sent the whole question to OpenAlex's `search`, which requires every word and also
searches full text, with `has_abstract:true`. Two things followed. "What role did the printing press
play in..." only found works containing "role" and "play". And a field's best-known paper was often
missing because OpenAlex has no abstract for it (most of Elsevier's: the CRASH-2 trial in The Lancet,
Johnson and Newport 1989).

Now the question is reduced to its content words (a stopword list that includes question scaffolding
such as "role", "effect" and "cause"), at most twelve, and OpenAlex is searched twice in titles and
abstracts, with no `has_abstract` filter:

| Search | Landmarks among its candidates (of 23) |
|---|---|
| Any of the words, best match first, 50 works | 10 |
| The same, 100 works | 11 |
| All of the words, most cited first, 25 works | 9 |
| Both (50 + 25) | 13 |

One hundred candidates added one landmark, at position 73. The second search was first tried on the
five questions where the first had found none, and found the landmark for one of them (both gut
microbiome papers, third and fourth). It also returns a strong pool where there is no single landmark
in it (the CRISPR and Yellowstone questions), and it is what put the CRASH-2 trial itself first for the
tranexamic acid question. For a question with many content words it returns little or nothing, which
costs nothing but the request.

The cost is real: two OpenAlex requests a question, so a free key's 1,000 a day is about 500 questions,
not 1,000. That was accepted because the candidates were where the first build lost most: no ranking
can show a paper that was never fetched.

One thing got worse. The first build's all-words full-text search happened to find both landmarks for
the neighbourhood-poverty question (Chetty and others); neither search finds them now, because the
question's words ("growing", "later", "earnings") are not the papers' words. Five of the twelve
questions still have no landmark among the candidates. A third search, or an upstream semantic search
(approach D), is the next thing to try; it was not tried here because the request budget was spent.

The user's words are still only ever the value of one parameter. The `OR` between them is put there by
the code, after the words have been lower-cased and stripped of everything but letters and digits.

Works that aren't papers are left out by a fixed filter (dissertation, paratext, editorial, erratum,
retraction, peer-review, dataset, software, supplementary-materials, study-registration, standard;
`is_retracted:false`). Books and chapters stay: of the history question's 50 best matches, 32 were
books or chapters.

### The ranking

The reranker scores each candidate, and to that is added

    + 1.0 × ln(1 + citations per year)
    − 0.25 × ln(place in the search that found it)
    − 1.5 if it is a preprint, report, letter, book review and the like, or not in English
    − 0.5 if it has no abstract

and candidates the reranker scores under −3 are not shown at all. Reciprocal rank fusion with the
source's order is gone: it only knows positions, and what the review found was the reranker giving
fifteen on-subject papers the same score to within two points, so that a paper cited five times
came first for the critical-period question and DeKeyser 2000 (1,842 citations) twenty-second.

How the citation weight moved the labelled set, other terms as above, the 30 best-placed candidates
reranked:

| Citation weight | Questions with a landmark in the top 5 | Landmarks in the top 5 |
|---|---|---|
| 0 | 5 | 5 |
| 0.5 | 5 | 5 |
| 1.0 | 7 | 9 |
| 1.6 | 7 | 11 |
| 2.0 | 7 | 12 |

It keeps rising, which is the bias described above and not a reason to keep going. At 1.0 a paper
cited 10 times a year gains 2.4 and one cited 200 times a year 5.3, against reranker scores of 3 to 10
for real matches, so a paper has to be about the question before citations can lift it; at 2.0 the
most cited paper in the pool wins nearly regardless. 1.0 was chosen by reading the top fives.

The other terms, each changed alone: reranking 40 candidates, or all of them, in place of 30 scored
one question and one landmark lower (6 and 8), so the extra CPU buys nothing. A no-abstract penalty of
1.5 gave 5 and 7; of 0, 7 and 10; 0.5 was kept so that between two equal candidates the one a reader
can check comes first. The weight on the source's order gave 6 and 8 at 0, and 7 and 8 at 0.5. The
demotion for type and language was not tuned; it is the size of the spread the reranker gives
on-subject papers. The floor makes no difference to these numbers, as it shouldn't: it is there for
the questions that have no landmark.

**The floor.** For "Does chewing gum improve performance in competitive chess?" the first build's best
candidate scored −10 and it showed five papers anyway. Real matches score +3 to +10. A floor of 0 was
tried first and was too strict: for the neighbourhood question it left two papers, and it removed
"The Printing Press as an Agent of Change" (1,718 citations, −0.1) from the printing question. Useful
papers were found down to about −2, so the floor is −3. Under it a search returns fewer than k papers,
or none, and then `/search` adds a `note` and the page says "No close matches".

With the new candidates the chewing-gum question is no longer the example of this it was: the pool now
holds "Chewing Gum and Concentration Performance" and a study of chewing gum and an intelligence test,
which score above the floor and are shown. That is a better answer than nothing. A question with
truly nothing behind it ("Do left-handed octopuses prefer listening to jazz over opera?") gets 49
candidates, none above the floor, and "No close matches".

The floor was later moved to 2.5: see "After the browser test" at the end.

**What the reranker reads.** The title, then the first 600 and the last 600 characters of the
abstract, since a structured abstract ends with its conclusion.

**Other languages.** The cross-encoder was trained on English. Works in other languages are kept,
labelled and demoted, not filtered: for a question typed in Russian ("Влияние санкций на экономику
России") 62 of 68 candidates were Russian, the top five were on the subject, and four of them were
Russian. Titles in any script are compared properly now; the collectors' title key keeps only a-z
and 0-9, which made every Cyrillic or Chinese title the same empty string.

### Merging

Review found that a record sharing only a title with a famous paper was merged into it, longer
abstract and all. Same DOI or same OpenAlex id still means the same paper. A shared title now needs a
shared author surname as well, and either a missing DOI on one side, a preprint server's DOI
(arXiv, bioRxiv and medRxiv, SSRN, PsyArXiv, ChemRxiv, Research Square) or the same year; and then the
second record only fills what the first has empty.

### Failures

| Found | Now |
|---|---|
| The whole-reply time limit didn't hold on a real socket: `iter_content` waits for 64 KB, and 27 s was observed | Read with urllib3's `read1()`, clock checked after every read. Tested against a server on localhost. urllib3 is pinned, since its method is called directly. |
| OpenAlex failing with nothing from Semantic Scholar gave an empty 200 | 502 |
| A 200 with no list of results counted as "nothing found", and was cached | A failed source |
| Half a surrogate pair in a title gave a 500, from the cache too | Replaced when the text is tidied |
| Any error while ranking was a 500 | 502 with a sentence, not cached |
| Semantic Scholar rested 60 s after a 429 only | After any failure |
| `...` and `,,,` were sent as questions | No request |
| A 429 from OpenAlex was just a failure | Retried once if it asks for 2 s or less; otherwise nothing is asked for as long as it said (30 s if it didn't, 60 s at most) and searches fail at once saying when to return |
| Nothing bounded an instance's OpenAlex use | A per-instance count per UTC day, 900 with a key and 90 without (`OPENALEX_DAILY_CALLS`), failing closed |
| Two identical searches at once both fetched | The second waits for the first |
| The similarity score was written into cached results | Kept beside them |

### What it costs now

Three live searches on onnxruntime, one thread, no keys: 1.1, 1.8 and 1.9 s cold, with 0.39, 0.59 and
0.98 s of CPU (the last a question and abstracts in Russian, which make more tokens). Merging, ranking
30 candidates and embedding five took 0.45 s of CPU on average over the twelve stored questions, 0.66
at most; the rest is parsing about 900 KB of JSON from the two OpenAlex replies. By the ratio used
above that is about 3 to 4.5 s of CPU on Vercel, still an estimate. A repeat is served from memory in
well under a millisecond.

### Still not covered

- Five of twelve questions with no landmark among the candidates.
- † Whether 1.0 is the right citation weight. Twelve questions with famous landmarks can't say; a set
  with relevance judgments for every paper in the top five could.
- Semantic Scholar's contribution. Without a key it answered once in all the searches made here.
- A question in a language other than English is ranked by a model that wasn't trained on it.
- Vercel: nothing was deployed, so the CPU figure, and whether its addresses are already over
  OpenAlex's keyless budget, are still unknown.

## After the second review

The same four reviews read the reworked search. This section records what they found and what changed.
No OpenAlex requests were available (no key, and the keyless allowance for the day was spent), so
everything here was measured offline from `eval/live_pools/` and with mocks. One thing follows from
that and should be read first: **the changes to the words searched for have not been tried against
OpenAlex.** They are tested for what they send, not for what comes back.

### Merging

Two ways were found to get a planted record's text shown under a real paper's title after all.

- A record merged by title had its ids recorded as the kept paper's. Both OpenAlex searches return the
  same works, so the planted record's second appearance matched by id and was combined field by field:
  the real title and link with the planted abstract and 150,000 citations.
- A title merge filled whatever the kept record had empty, so a real paper with no abstract in OpenAlex
  took the planted one.

Merging is now two passes. The first combines records with the same DOI or OpenAlex id, as before. The
second joins records that share a title (and an author, and the rest of the rule above), and the record
that goes leaves a source label and a better place behind and nothing else. A paper with no abstract is
shown without one.

Which of the two stays: the published paper when the other is its preprint, whichever came first;
otherwise the first. "Preprint" is decided by the DOI prefix, and the list now includes the repositories
anyone can deposit in (Zenodo, figshare, OSF, ResearchGate). One guard: if the preprint is cited more
than the "published" record, both are kept as separate results. Either a journal DOI was bought for a
copy of a famous preprint, or the preprint's count is inflated, and the code can't tell which.

A result's id is a hash of its DOI, or its OpenAlex id, or failing both its title, first author and
year. It was a hash of the title, so two papers called "Introduction" shared an id and one was shown
with the other's similarity score.

### Failures and limits

| Found | Now |
|---|---|
| The time limit began once the headers were in. A server dripping its status line held a call for 81.7 s on a 2 s limit. | A timer starts before the call connects and shuts the call's sockets when the time is up. The sockets are noted as urllib3 creates them. Tested against a server on localhost that drips its status line, and one that drips headers. |
| A request that never got a reply was counted against the day's allowance, and the retry wasn't | Only requests that got a reply are counted, the retry included |
| A 429 to the optional most-cited request closed OpenAlex to every visitor | It rests only that request, and it is never retried |
| `/search` said "the sources had no paper close enough" for `???`, for `section=methodology` and for a source filter | Each has its own sentence |
| "Try again in about 30 seconds" all day once OpenAlex's own daily budget was spent | "Later today or tomorrow" after three refusals in a row |
| A `Retry-After` or `OPENALEX_DAILY_CALLS` of `²` raised (`"²".isdigit()` is true) | Read as not a number |

### The words searched for

The stopword list removed subjects: "What is the Hall effect?" was searched as `hall`, "impact factor"
as `factor`, "role play in therapy" as `therapy`, "C++ vs C#" as `c vs`.

- Function words always go. The words that are usually filler (effect, impact, role, play, cause,
  evidence, will, who, us, it, one, being) go only when at least three other words remain.
- A word typed in capitals, in a question that isn't all capitals, is an abbreviation and stays: WHO, US,
  IT. `AND`, `OR` and `NOT` are excepted.
- `C++`, `C#` and `F#` are spelled out (`c cpp`, `c csharp`, `f fsharp`) before the symbols are removed.

| Question | Searched as |
|---|---|
| What is the Hall effect? | hall, effect |
| impact factor | impact, factor |
| the placebo effect | placebo, effect |
| role play in therapy | role, play, therapy |
| Does free will exist? | free, will, exist |
| cause and effect | cause, effect |
| well-being at work | well, being, work |
| WHO guidelines on IT in the US | who, guidelines, it, us |
| C++ vs C# | c, cpp, csharp |
| What effect does class size have on achievement? | class, size, achievement |

The most-cited search requires every word it is given. Given "growing", "later" and "reduce" as well as
the subject, it returned three works for the neighbourhood-poverty question. It now gets the first six
terms that aren't on a list of about a hundred verbs, adverbs and comparisons a question is phrased
with. For that question: `poverty neighborhood children earnings`.

### How many candidates are read

Fifty and 25 were fetched and the 30 placed highest were read, so a paper that answered the AMOC
question sat unread at place 35 and one for the neighbourhood question at 44. Two ways to close the
gap were measured on the stored candidates (onnxruntime, one thread, twelve questions):

| Fetched (best match + most cited) | Read | Abstract characters read | Mean rerank CPU | Max |
|---|---|---|---|---|
| 50 + 25 | 30 | 1,200 | 0.39 s | 0.59 s |
| 50 + 25 | all (68 on average) | 1,200 | 0.88 s | 1.31 s |
| 50 + 25 | all | 700 | 0.61 s | 0.90 s |
| 40 + 20 | all (55 on average) | 1,200 | 0.70 s | 1.03 s |
| 40 + 20 | all | 800 | 0.50 s | 0.69 s |

The last row was chosen: nothing fetched goes unread, for about a quarter more CPU than before. With
merging and the similarity score a search costs 0.56 s of CPU on average and 0.79 at most (it was 0.45
and 0.66), which by the same ratio is about 3.5 to 5.5 s on Vercel, still an estimate. The price is
that the paper at place 44 is no longer fetched at all, and that the reranker sees 800 characters of
an abstract, 500 from the start and 300 from the end, not 1,200. Between the first row and the last the rank of the first
landmark moved both ways (one question three places better, four one to four places worse) and the
counts in the top five did not. Seven questions can't say more than that. Semantic Scholar's 15 are read too when it answers, so the
most read is 75.

### Citations

The review read the top fives and found the citation bonus deciding them: the WOMAN trial (post-partum
haemorrhage, 1,867 citations) first for a question about trauma, a tool paper fourth for a question
about a mechanism, and papers the reranker scored −1.3 and −2.2 in the first five for the
neighbourhood question. The bonus could reach 5.7, where two on-subject papers are about 2 apart.

    bonus = min(ln(1 + citations per year), 3) × how relevant

where "how relevant" is 0 at a reranker score of 0 or less, 1 at 2 or more, and in proportion between.
A paper from this year or last gets 1.5 if it has earned less: a 2026 paper as relevant as the first
result had come tenth, behind older papers with their citations added. These are the values the review
suggested. They were not tuned on the twelve questions, and the twelve are the wrong instrument for it:

| | After the first review | Now | Now, with the cap at 4 | Now, with no cap |
|---|---|---|---|---|
| Questions with a landmark in the top 5 | 7 | 5 | 5 | 5 |
| Landmarks in the top 5 | 9 | 5 | 6 | 6 |
| Mean reciprocal rank of the first landmark | 0.35 | 0.29 | 0.39 | 0.40 |

The measure falls because it counts famous papers, and the change stops fame outranking relevance.
For the tranexamic acid question the first five are now all about tranexamic acid in bleeding trauma
patients; the WOMAN trial is seventh and the CRASH-2 report itself (no abstract in OpenAlex) eleventh,
where it had been fifth. Whether that is better for a reader is a judgment the landmark count can't
make. Graded relevance labels for the top five could.

A venue named like a newsletter or magazine ("Weekly", "Newsletter", "Magazine", "News") whose item has
under 60 words of abstract is ranked lower, like a report: an "Alcoholism & Drug Abuse Weekly" item
typed `article` had come fourth. The rule is rough and says so in the code.

### `/ask`

A paper with no abstract went into the prompt as "Abstract:" followed by nothing, and could be cited.
For a live search `/ask` now takes five more papers than asked for and answers from those with an
abstract while there are enough, in ranked order; one with only a title is written as "No abstract
available. Only the title is known." The request to the model is otherwise unchanged.

### The evaluation

- Twenty held-out questions were added and marked: recent papers (2022 to 2023), niche subjects, law,
  the humanities, an Indian subject, one asked in Spanish, and three nobody has written about, which
  pass when nothing is shown. They were fetched on 2026-12-07 with the current query (`--fetch-missing`,
  with a key) and scored: 8 of 17 show a landmark in the top five, 12 of 25 landmarks are among the
  candidates, MRR 0.38, and 1 of the 3 no-literature questions came back empty. Strong on medicine,
  the sciences, AI and recent work; weak on law, the humanities and the Spanish question. Nothing may
  be tuned on them.
- The twelve are reported as the tuning set, apart from the held-out set.
- A title is a landmark when it is the same title give or take a subtitle. Comparing the first fifty
  characters matched "…Mobility II" to part I.
- Candidates are ranked as of the year they were fetched, so a run next year gives the same answer.
- The stored candidates for 7 of the 12 questions were fetched with queries the search no longer
  sends. The report says so. They still measure the ranking.
- The report is printed. `--write` puts it in `eval/LIVE_RESULTS.md`, regenerated after the second
  round of fixes.

### Still not covered

- The new words searched for, and the shorter most-cited query, against the real OpenAlex.
- Five of twelve questions with no landmark among the candidates (as fetched with the earlier query).
- Whether 3 is the right cap. See the table above.
- Semantic Scholar's contribution, and Vercel, as before.

During this round about 32 requests reached OpenAlex by mistake, when a review script that replaced
`requests.get` was run after the call had moved to `live.http_get`. Six were answered and the rest
refused. Nothing was measured from them.

## After the browser test

The owner tested the preview of this branch in a real browser on 2026-12-07. This section is what was
found to be the cause of each thing reported, and what was done.

### Made-up questions got papers

"Do left-handed cats prefer jazz?" came back with "Cats prefer species-appropriate music" and "Jazz
cats". The reranker gives a paper that shares two of a question's words a score of about 2, well above
the floor of −3, and the citation bonus, which began at 0, lifted the much-cited ones further.

The held-out twenty had been looked at once and were not to be tuned on, so seventeen new questions
were added to `eval/live_questions.json` as a third set, `floor_tuning`: eight made up ("Do penguins
prefer watching romantic comedies?") and nine real ones chosen because a word in them belongs to
another subject too (Python, mercury, transformers, apple, depression, cells). Their candidates were
fetched once and stored like the others.

- **The floor is 2.5.** Papers on a question score 3.5 to 10 on these sets; papers that share words
  score up to about 2.
- **Citations count from 2.5 and in full from 4.5** (they were 0 and 2), so a paper just over the floor
  is not carried up the list by its citation count.
- **A paper with only a title must name half the question's subject words in it.** A title gives the
  reranker a dozen words, and it scored "Husbands, lovers and penguins: ... romantic comedy" 4.7.
  Words are compared by stem, so "economies" covers "economy".

| | before | after |
|---|---|---|
| Made-up questions that come back empty (of 8) | 1 | 7 |
| Papers shown for the made-up questions | 37 | 1 |
| Word-trap questions answered (of 9) | 9 | 9 |
| Tuned twelve: questions / landmarks in the top five, MRR | 5 / 5, 0.29 | 5 / 5, 0.29 |
| Held-out: questions with a landmark in the top five (of 17) | 8 | 8 |
| Held-out: landmarks in the top five (of 25) | 8 | 8 |
| Held-out: mean reciprocal rank | 0.383 | 0.382 |
| Held-out: made-up questions that come back empty (of 3) | 1 | 3 |

The held-out numbers were computed once, after the constants were fixed. The paper still shown for a
made-up question is "Influence of Employees' Perceptions of Colour Preferences on Productivity", for a
question about the colour of staplers. The report also counts top-five results that match a pattern of
off-subject words written with each word-trap question; it found 0 before and after and tells little.
Read the titles in the report instead.

The price is that fewer papers are shown. On the held-out set one question went from 18 to 5 and one
from 25 to 2. The neighbourhood-poverty question of the tuned twelve shows nothing on its stored
candidates, which were fetched with the earlier query; fetched today it shows two, the Moving to
Opportunity paper first. A book a field starts from, whose abstract is about something else, was shown
at −2 and no longer is.

### Results that changed between identical searches

Three causes, all confirmed in the preview's logs.

1. **Instances.** Seven instances served one tester in eleven minutes. The cache is in each one's
   memory, so a repeat often reached an instance that had not seen the question and fetched again.
2. **Semantic Scholar.** It answered 429 to all eight requests in the logs. When it does answer, it
   adds up to 15 candidates and its abstract or citation count can replace OpenAlex's for a shared
   paper, so the list differs from one fetch to the next. This was kept: its candidates are worth
   having when they come. A result is not made to wait for it.
3. **Ties.** Equal scores were ordered by where the candidates happened to be in the pool.

What was done: the cache key is the question in lower case without its spacing or closing
punctuation, plus the words searched for (capitals can change those: "IT" is kept as an abbreviation),
plus the filters. Scores are rounded to six places and ties are broken by title and then id. And a
`/search` reply that would be the same if made again is marked cacheable by Vercel's CDN for ten
minutes, which is the one cache every instance shares without a new dependency. Vercel's Runtime
Cache was the alternative; `DEPLOY.md` says why it was not used.

### "No close matches from that source" for Semantic Scholar

The source filter is applied to the pool that was fetched, and the pool had nothing from Semantic
Scholar because it had refused the request. The filter and the cache key were right. The pool now
remembers whether Semantic Scholar answered, and when it didn't the note is "Semantic Scholar didn't
respond. Try again or use All sources." That reply is not cacheable.

### Thirteen seconds

A cold start (5.1 to 8.7 s, of which 1.1 to 2.4 installing packages) followed by the first search of
an instance (4.4 to 6.5 s, which loads both models). A warm search took 1.9 to 4.1 s and a cached one
5 to 17 ms. The models now begin loading on a thread while the sources are asked. `DEPLOY.md` has the
measurements and what was left alone.

### "Error 401" from Ask

The preview is behind Vercel Authentication. The page sends `/ask` without cookies, so Vercel refused
it before the app saw it, with a JSON body that has no `detail`, and the page fell back to "Error
401". The page now checks for a key or passcode before sending, keeps the results on screen, and has a
sentence for a refusal by the host and for any status it doesn't know.

### The page

Search is the first button and the one Enter presses. Changing a filter or the topic clears the results and says to search again, so nothing on screen is from other settings. The
"Matched section" menu holds only what can match: `/topics` now lists each collection's sections, and
a live search offers the abstract alone. Before, the others were disabled, which a script setting the
menu's value could get past. The filters are closed to begin with and say how many are set.

### Still not covered

- The CDN header, the model warm-up and everything else in this section on Vercel: nothing was
  deployed here. (The owner deployed it; the next section is what the retest of that found.)
- `eval/LIVE_RESULTS.md` has not been regenerated with the third set. `python -m
  papertrail.evaluate_live --write` does it.
- The questions rerun from the browser test were reworded from its description, not copied.
- Whether a review is a review: the label is OpenAlex's.

## After the second browser test

The retest of the deployed preview passed Enter, the no-key message, the empty states, the topic hint
and the phone layout, and found five things.

### Semantic Scholar is off unless switched on

It refused eight requests of eight on the deploy with the key set. Each search waited up to three
seconds for it, and on the rare occasion it answered it added candidates and changed results. A
source that answers one time in many makes the same question give different answers, which is worse
than not having it. `LIVE_SEMANTIC_SCHOLAR` (1, true, yes, on) turns it back on; unset, the live
search asks OpenAlex alone, `/topics` lists `["openalex"]` as the live sources, the page offers no
Semantic Scholar filter under All research, and `source=semantic_scholar` there is a 422. The
collectors are not affected. All the pacing and failure handling is still there for when it is on.

### No reply shaped by a failure is kept

"Semantic Scholar didn't respond. Try again" was sent with `no-store`, but the pool behind it was in
the instance's memory for ten minutes, so trying again on that instance got the sentence again. The
rule was "keep a pool OpenAlex's main search contributed to". It is now "keep a pool every search
that was made contributed to": the best-match search, the most-cited search (a failure, or its being
left alone after a 429, makes the pool not whole) and Semantic Scholar when it is on (a failure, a
timeout, or its turn not having come round). A pool that isn't whole is returned and forgotten. The
same flag decides the `Cache-Control` header, read from the pool the request was answered from and
not from the cache, since such a pool is no longer in it. A 502 says `no-store` itself.

The cost, with Semantic Scholar on: almost nothing is cached, because it almost never answers. That
is the honest consequence of asking a source that fails, and one more reason it is off.

### A day in the CDN

Ten minutes was too short to notice. `s-maxage=86400, stale-while-revalidate=86400`: a day fresh, and
a second day in which the old reply is handed over at once while the function makes a new one. What
changes in a day is a citation count. The key is the URL, which holds `q`, `k`, `topic` and the five
filters; nothing outside the URL decides a reply.

Whether OpenAlex itself is stable was checked: three questions, both searches, four times over three
minutes, and two questions again seventy minutes after their stored fetch. Every time the same works
in the same order with the same citation counts. The instability on the preview was Semantic Scholar
and instances, not OpenAlex.

### Meaning, not shared words

The three questions: intermittent fasting, "how do vaccines train the immune system?", lock-free
queues and the ABA problem. The last two were added to the word-trap set and fetched.

What was found, reading the scores:

- **The cross-encoder rewards shared words.** It gave "Nanoparticulate Delivery of Cancer Cell
  Membrane Elicits Multiantigenic Antitumor Immunity" 5.6 for the vaccines question, and the citation
  bonus (521 citations) added 3, which put it first.
- **The pool is the larger problem for that question.** "vaccines train immune system" as keywords
  returns the "trained immunity" literature: 28 of the 56 candidates have "trained" in the title. The general papers on how
  vaccination produces immunity aren't among them. Nothing done to the ranking can show them.
- **Truncation is not the cause.** Scoring the whole abstract instead of 500 + 300 characters moved
  scores by less than a point and made the labelled questions slightly worse (4 questions and 5
  landmarks in the top five, against 5 and 6).
- **Title-only papers are under-scored.** "Queues, memory management, and the ABA problem" scores
  −1.1 with no abstract and is not shown.

What was tried, on the tuned twelve and the word-trap set (stored pools, scores computed once):

| | Tuned: landmarks in top 5, MRR | Made-up empty (of 8) | Nanoparticle paper | "Preventing the ABA Problem…" |
|---|---|---|---|---|
| As it was | 5, 0.29 | 7 | 1st | 3rd |
| + title similarity ×10, floor on the reranker alone (**kept**) | 6, 0.33 | 7 | 14th | 3rd |
| + title-and-abstract similarity ×10, same floor | 6, 0.39 | 7 | 9th | 6th |
| Similarity blended into the floor too (0.65 neutral) | 6, 0.39 | 8 | 10th | not shown |
| Whole abstract to the reranker | 5, 0.30 | 7 | 13th | 3rd |
| Citation cap 2 instead of 3 | 6, 0.32 | 7 | 14th | 2nd |
| Citations counting from 3.5, in full from 6.5 | 6, 0.33 | 7 | 14th | 5th |
| Title-only papers shown at title similarity 0.7 or more | 6, 0.33 | 7 | 14th | 3rd (and the other ABA paper 7th) |

(The rows after the second each add one thing to the second.)

Kept: `relevance = reranker score + 10 × (title similarity − 0.5)`, where the similarity is the cosine
of the question's and the title's embeddings from the MiniLM model already in the bundle. The citation
bonus is gated on that relevance; the floor is still on the reranker's score. Titles only, and only
of the candidates that passed the floor: on a laptop 0.1 s for 60 titles where the reranking takes
0.5, and embedding abstracts too takes 0.45. The abstract version scored better on the tuned twelve
(which are tuned on), worse on the ABA paper, and would nearly double the ranking's CPU on a
function where that is the scarce thing.

Not kept: blending into the floor (it removed the paper that answers the lock-free question), the
citation changes (no gain), the whole abstract (worse), the title-only rescue (one more relevant paper
at 7th for 16 more title-only papers shown across the set; not worth a second rule).

Top five before and after, stored pools:

| Question | Before | After |
|---|---|---|
| Intermittent fasting | Health, Aging and Disease; Health-Promoting Effects and the Mechanism; cognitive health and Alzheimer's; body composition and clinical health markers; Cardiovascular Disorders | the same first two; Metabolic Effects of IF; body composition…; Health Benefits of IF |
| Vaccines | **Nanoparticulate Delivery of Cancer Cell Membrane…**; Trained innate immunity as underlying mechanism…; Trained immunity induction by vaccines adjuvants; Induction of Trained Immunity by Recombinant Vaccines; Trained immunity-based vaccines for infections and allergic diseases | Trained immunity induction by vaccines adjuvants; Trained immunity-based vaccines for infections…; Induction of Trained Immunity by Recombinant Vaccines; Cancer Vaccines: Finding the Best Way to Train the Immune System; Trained innate immunity as underlying mechanism… |
| Lock-free, ABA | Trace-based Derivation of a Lock-Free Queue Algorithm; No Cords Attached…; Understanding and Effectively Preventing the ABA Problem…; A Memory Efficient Lock-Free Circular Queue; Lock-free Fill-in Queue | unchanged |

So: the paper about something else no longer leads the vaccines question, and its results are still
"trained immunity" because the candidates are. The fasting results were on the subject before and
after with this wording (the tester's wording isn't known). The lock-free order is unchanged: the
two papers above the ABA paper are about lock-free queues and the reranker prefers them by two
points. This is a partial fix. What would fix the vaccines question is a different way of getting
candidates (a semantic search at the source, or rewriting the question with a model), which is a
bigger change than this round.

Held-out, run after the constants were fixed: with the ranking change alone, unchanged (8 of 17
questions, 8 of 25 landmarks, 0.38; it was seen at that point because the report prints all three
sets). With the abstract check below as well: 7, 7 and 0.35.

### Text that isn't an abstract

A conflict-of-interest statement was shown as an abstract. Reading the 1,887 abstracts in the stored
pools found the kinds: declarations of interest, thanks and funding, "No abstract available" in
several wordings, tables of contents ("This chapter contains sections titled: …"), citations of the
paper itself, and whole publisher pages starting with their menus ("Previous articleNext article",
"Open AccessCCS Chemistry", "You have access"). Three patterns in `live.py`: what settles it at the
start of a text of any length, what gives away a short text (under 60 words) wherever it stands, and
page furniture at any length. A full abstract that ends with a declaration or a copyright line is
kept. 24 of the 1,887 are dropped, all of them one of the kinds above. The paper is kept and treated
as having a title only, as asked.

That has a price, and the held-out set showed it: "Property Rules, Liability Rules, and
Inalienability: One View of the Cathedral" has its table of contents as its abstract in OpenAlex.
With that text the reranker placed it second for its question. On its title alone it scores under
the floor and isn't shown. Nothing was adjusted for it, since it is a held-out question. An option
for later: let the reranker read such text while the page and the answering model don't see it.

### The page

- The "settings changed" notice was replaced by nothing at the second change: it was shown only when
  results were on screen, and after the first change they weren't. It now stays while it is up.
  Every filter, the reset button, a chip's ×, and the topic were checked, alone and in pairs.
- A chip said "Source semantic_scholar" and "Section abstract". It now says what the list says:
  "Source: Semantic Scholar", "Section: Abstract".

### Still not covered

- All of this on Vercel: the day-long CDN cache (look for `x-vercel-cache: HIT`), the time saved by
  not waiting for Semantic Scholar, the CPU of embedding titles.
- The vaccines question, as above.
- The tester's exact wording of the fasting question.
- The first starter question on the page (statins and a first heart attack) shows news items with no
  abstract first. It did before this round too; its pool for that wording is thin.
- A reviewed list of false positives for the abstract patterns beyond the stored pools.

## arXiv and Semantic Scholar as a choice

2026-12-07, the same day. The owner wanted the page to say truthfully that papers are looked up on
arXiv, OpenAlex and Semantic Scholar. The round before had taken Semantic Scholar out of every search
because it made results change, and arXiv had been left out from the start because of its three
seconds between requests. Both are now offered and neither is a default.

### What a visitor sees

Under All research, "Also search" with two boxes, arXiv and Semantic Scholar, both unticked, each
saying it may add a few seconds. What is ticked is kept in `sessionStorage` (`papertrail.also`) and
sent as `arxiv=1` and `semantic_scholar=1`. The boxes are hidden for a collection, and a box the
server doesn't allow isn't shown (`/topics` lists the allowed ones as `optional_sources`). The source
filter offers arXiv or Semantic Scholar only while its box is ticked, and unticking takes a filter for
it away. Ticking or unticking clears results found the other way, like any other setting.

### The switches

`LIVE_ARXIV` and `LIVE_SEMANTIC_SCHOLAR` are permissions, allowed unless set to `0`.
`LIVE_SEMANTIC_SCHOLAR` meant "ask it in every search" for half a day; nothing but this branch ever
read it, so its meaning was changed instead of adding a third name. A request that asks for a
forbidden source gets a 422 with a sentence. So does `source=arxiv` without `arxiv=1`: it could only
find nothing, and the sentence says what to add. A collection ignores both parameters.

### The arXiv request

`https://export.arxiv.org/api/query` with `search_query` = `ti:"word" OR abs:"word"` for each of the
question's content words joined by `OR`, `max_results=20`, `sortBy=relevance`. Any subject, where the
collector asks for four computer-science categories. Asking for all of the words (`AND`) found nothing
for an ordinary question; with `OR`, arXiv's relevance order puts the papers with most of the words
first, and the reranker does the rest. A year filter becomes a `submittedDate` range. With a minimum
number of citations set arXiv isn't asked at all: it counts none, so none of its papers could pass.

Each entry becomes a candidate with source `arxiv`, type `preprint`, venue "arXiv preprint", a link to
`https://arxiv.org/abs/<id>` and the DOI `10.48550/arxiv.<id>` with the version left off. That DOI is
the one OpenAlex lists its copy under, so the existing merge makes the two one result with OpenAlex's
citation count; a published version (another DOI) merges by title and author, and the published record
is kept because arXiv's DOI is a preprint server's. No merge rule changed.

The reply is Atom. It is parsed with ElementTree after the 4 MB cap, and refused unread if it declares
a document type (see A3 in `SECURITY_AUDIT.md`).

### Pacing, and saying what is missing

One arXiv request every three seconds per instance, counted from the start and the end of the last;
60 seconds' rest after a refusal, an error or a timeout; six seconds for a call. It runs beside the
OpenAlex searches. A search never waits for arXiv's turn. It goes without and the reply carries a note:

- not its turn (another search went less than three seconds ago): "arXiv was busy, so these results
  are from OpenAlex. Try again in a few seconds."
- asked and failed, or resting after a failure: "arXiv didn't respond, so these results are from
  OpenAlex. Try again in a minute."

The same two sentences name Semantic Scholar, or both. The page shows the note above the papers.
`fetch_candidates` now returns which asked-for sources are missing and why, in place of the one
"Semantic Scholar answered" flag.

### Caching

The cache key has the asked-for sources in it, and so does the URL the CDN keys on. The rule from the
round before holds: a pool is kept only when every search made for it answered, so a reply with a
"busy" or "didn't respond" note is `no-store` and kept nowhere, and trying again asks again.

### Ranking arXiv's papers

Nothing in the ranking is new except one exemption. Preprints are ranked 1.5 lower (`DEMOTION`), and
arXiv gives no citation count, so an arXiv-only paper had both against it. Measured on five live
questions with arXiv ticked, before the exemption: for "How does the AdS/CFT correspondence relate
gravity to conformal field theory?" no arXiv-only paper stood higher than 12th; with it, one is 5th. For "How do
diffusion models generate images?" the exemption brought "Cascaded Diffusion Models for High Fidelity
Image Generation" (1,644 citations; OpenAlex's record of it is typed `preprint`) from below the top
five to 3rd. So a record of type `preprint` that arXiv returned for this search is not ranked lower.
OpenAlex alone never labels a record as arXiv's, so a search without arXiv ranks exactly as before,
and the curated and live evaluations are unchanged.

| Question (arXiv ticked) | Fetch | arXiv's papers in the top 5 | What they were |
|---|---|---|---|
| How does the AdS/CFT correspondence relate gravity to conformal field theory? | 1.05 s | 1st, 2nd, 5th | two joined with OpenAlex's record, one arXiv-only (a 2026 preprint) |
| What bounds are known on gaps between consecutive primes? | 0.49 s | 3rd, 4th | both joined with OpenAlex's record |
| How do diffusion models generate images? | 1.50 s | 2nd to 5th | all joined with OpenAlex's record |
| Does cognitive behavioural therapy help with insomnia in older adults? | 1.09 s | none | all 20 arXiv candidates fell below the floor; the top 5 is the same as without arXiv |
| What caused the collapse of the Bronze Age civilisations? | 0.81 s | none | the same |

Fetch times are for the three requests side by side, from a laptop with no OpenAlex key; ranking the
pool took 0.2 to 0.3 seconds more with the models loaded. Each pool was 80 candidates before merging
(40 + 20 from OpenAlex, 20 from arXiv) and 68 to 80 after. The reranker still reads at most 75
(`RERANK_POOL`): past that the candidates each search placed lowest are left out, a few from the end
of each list. With both boxes ticked up to 95 can arrive, and the same rule applies. A search with
arXiv ticked therefore gives the reranker up to a quarter more to read than one without (about 55),
which on Vercel is CPU: not measured there.

Semantic Scholar, ticked once from the local page: HTTP 429, and the note "Semantic Scholar didn't
respond, so these results are from OpenAlex. Try again in a minute."

### Still not covered

- arXiv from Vercel: its response time from there, and how often several instances together draw a
  429. The busy note will be common if many visitors tick arXiv at once.
- `/ask` doesn't pass the note on: an answer written while arXiv was busy doesn't say so.
- The live evaluation (`evaluate_live`) measures the default, OpenAlex alone. Nothing measures
  recall with arXiv ticked beyond the five questions above.
- An arXiv-only paper a year or two old has no citation count and gets the new-paper bonus; an older
  one gets nothing for citations. That is right for "unknown", and it means an old, important paper
  that only arXiv returned ranks on its text alone.
