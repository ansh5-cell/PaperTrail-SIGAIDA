# All research: looking papers up live

Written 2026-12-06 on branch `feat/all-research` (cut from `main` at `a5c5887`), before the code.
The measurements at the end were added once it ran.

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
             papers ──> drop no-abstract ──> merge duplicates (DOI, then title)
                    ──> year / citation filters again ──> cross-encoder rerank ──> cache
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
| Second source | Semantic Scholar, in parallel, given 4 seconds | Different ranking, so it adds candidates. It is rate limited hard without a key, so it can only ever be a bonus. |
| When Semantic Scholar fails | Carry on with OpenAlex alone, say nothing | A slower or thinner result beats an error. |
| When OpenAlex fails | Use Semantic Scholar's papers if there are any; don't cache | Still an answer, but not one worth remembering for ten minutes. |
| When both fail | `LiveSearchError` → HTTP 502 with a sentence. A 429 from OpenAlex gets its own sentence. | The page shows `detail` as it is. No upstream text is passed on. |
| Semantic Scholar pacing | One request per 1.1 s per process. A search that arrives sooner skips Semantic Scholar instead of waiting. After a 429, skip it for 60 s. | The key allows one a second. Queueing searches behind each other would make every one slow. |
| Retries | None | `get_with_retry` waits 5 s and more. A person is waiting. |
| The query sent upstream | `phrase()` from the collectors, then hyphens to spaces, lower-cased, cut to 300 characters | Removes quotes, `|`, `*`, `:`, parentheses and the rest. Lower case turns `AND`/`OR`/`NOT` into ordinary words. Semantic Scholar finds nothing for hyphenated terms. |
| Where the query goes | Always the value of one URL parameter, encoded by `requests` | The host and path are constants. The query never enters OpenAlex's `filter`. |
| Filters | Years and citations are sent upstream and checked again here. Source and section are checked here. `source=arxiv` is refused with a 422. | Upstream filters make the pool relevant; checking again means a wrong upstream answer can't leak through. There is no live arXiv. |
| Ranking | Cross-encoder over the whole pool. Cosine similarity is computed only for the k papers returned. | Embedding 40 abstracts to pre-filter costs nearly as much as reranking them. The response keeps its `similarity` field for about six embeddings. |
| Pool size | OpenAlex 30, Semantic Scholar 15 (see measurements) | CPU on the deploy is the scarce thing, and it grows with the pool. |
| Text limits | Title 300 characters, abstract 2,500, 10 authors, response body 2 MB | Upstream text is untrusted and goes to the reranker, the page and, on `/ask`, a paid prompt. |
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
- **Evaluation.** There is no labelled set for live search; quality was judged by hand on ten
  questions. `eval/questions.json` only measures the curated index.
- **Two identical searches at the same moment** both fetch. Whichever finishes last fills the cache.

## Measurements

To be filled in from the live checks.
