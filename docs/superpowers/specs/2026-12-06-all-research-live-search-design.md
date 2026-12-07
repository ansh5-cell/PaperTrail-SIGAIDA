# All research: looking papers up live

Written 2026-12-06 on branch `feat/all-research` (cut from `main` at `a5c5887`), before the code.
The measurements at the end were added once it ran, and three decisions changed with them: the
ranking blends in the source's order, the reranker reads the first 1,200 characters, and Semantic
Scholar gets 3 seconds, not 4.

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
   (Hit@5 86%, Recall@5 79%, MRR 0.69) must not move.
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
| Primary source | OpenAlex `search=` with `has_abstract:true` | Every field, about half a second, abstracts included. |
| Second source | Semantic Scholar, in parallel, given 3 seconds | Different ranking, so it adds candidates. It is rate limited hard without a key, so it can only ever be a bonus. |
| When Semantic Scholar fails | Carry on with OpenAlex alone, say nothing | A slower or thinner result beats an error. |
| When OpenAlex fails | Use Semantic Scholar's papers if there are any; don't cache | Still an answer, but not one worth remembering for ten minutes. |
| When both fail | `LiveSearchError` → HTTP 502 with a sentence. A 429 from OpenAlex gets its own sentence. | The page shows `detail` as it is. No upstream text is passed on. |
| Semantic Scholar pacing | One request per 1.1 s per process. A search that arrives sooner skips Semantic Scholar instead of waiting. After a 429 or a timeout, skip it for 60 s. | The key allows one a second. Queueing searches behind each other would make every one slow. |
| Retries | None | `get_with_retry` waits 5 s and more. A person is waiting. |
| The query sent upstream | `phrase()` from the collectors, then hyphens to spaces, lower-cased, cut to 300 characters | Removes quotes, `|`, `*`, `:`, parentheses and the rest. Lower case turns `AND`/`OR`/`NOT` into ordinary words. Semantic Scholar finds nothing for hyphenated terms. |
| Where the query goes | Always the value of one URL parameter, encoded by `requests` | The host and path are constants. The query never enters OpenAlex's `filter`. |
| Filters | Years and citations are sent upstream and checked again here. Source and section are checked here. `source=arxiv` is refused with a 422. | Upstream filters make the pool relevant; checking again means a wrong upstream answer can't leak through. There is no live arXiv. |
| Ranking | Cross-encoder over the whole pool, reading each title and the first 1,200 characters of its abstract. Its order is fused with the source's own (reciprocal rank fusion, the source at half weight). Cosine similarity is computed only for the k papers returned. | Embedding 40 abstracts to pre-filter costs nearly as much as reranking them. The source's order knows which papers a field treats as central, which the reranker can't see. The response keeps its `similarity` field for about six embeddings. |
| Pool size | OpenAlex 30, Semantic Scholar 15 (see measurements) | CPU on the deploy is the scarce thing, and it grows with the pool. |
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
- **Evaluation.** There is no labelled set for live search; quality was judged by hand on twelve
  questions, and the weight given to the source's order was chosen the same way. `eval/questions.json` only measures the curated index.
- **Two identical searches at the same moment** both fetch. Whichever finishes last fills the cache.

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

Thirty was chosen: it costs what a search of a collection costs, and the papers that 50 added were
mostly ones the source itself ranked low.

Cutting the text the reranker reads, at 30 candidates with the final ranking:

| Abstract characters read | Mean rerank CPU | Top five |
|---|---|---|
| 2,500 (all of it) | 0.62 s | |
| 1,200 | 0.45 s | Same five papers on 7 of 10 questions, four of the five on the other 3 |
| 800 | 0.33 s | Same five on 6 of 10 |

1,200 was chosen.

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
