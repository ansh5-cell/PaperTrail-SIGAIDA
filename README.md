# Paper Trail

APIs that let an LLM look up real research papers instead of relying only on what it already knows.

Paper Trail finds research papers for a question in any field and ranks them by how well they answer it,
not by shared keywords. The best few are handed to Claude or OpenAI, which answers using those papers and
cites them. This is retrieval-augmented generation (RAG).

There are two places it can look:

- **All research** (the default). The question is sent to OpenAlex when it is asked, and the papers that
  come back are ranked here. Medicine, physics, history, economics: whatever OpenAlex indexes. Abstracts
  only. arXiv and Semantic Scholar are searched as well when their boxes under "Also search" are
  ticked (`arxiv=1`, `semantic_scholar=1`); neither is asked otherwise.
- **A curated collection.** Papers collected ahead of time on one topic and indexed locally, optionally
  with their full text. The repository ships with a few on AI (LLMs & RAG, AI Agents & Reasoning and
  others), and you can build your own.

**Live demo:** https://papertrail-ivory-beta.vercel.app. Anyone can search. Ask needs your own Claude or
OpenAI key, which stays in your browser tab, or the owner's passcode. (The demo was deployed before the
live search was built and searches the curated collections only until it is deployed again.)

## How it works

### All research: looked up live

```
                           ┌─► OpenAlex: any of the words, best match first (40) ───┐
question ─► content words ─┼─► OpenAlex: all of the words, most cited first (20) ───┼─► merge ─► rerank all ─► top 5
                           ├─► arXiv (20, only if ticked) ──────────────────────────┤                          │
                           └─► Semantic Scholar (15, only if ticked) ───────────────┘                          │
                                                                    /search and /ask, as below ◄───────────────┘
```

1. **Ask the sources.** The question is reduced to the words that say what it is about: lower case, the
   sources' search syntax stripped, and words like "what" and "the" left out. Words that are usually
   filler ("role", "effect", "will") are left out too, unless fewer than three other words would remain:
   "What is the Hall effect?" is searched as "hall effect". A word typed in capitals (WHO, US) is kept.
   OpenAlex is searched twice in titles and abstracts, at the same time: for any of the words, best
   match first, and for all of the first six that aren't just phrasing ("growing", "later", "reduce"),
   most cited first. The first finds the paper whose title is the question; the second
   finds the papers a field builds on, which a best-match search ranks below newer ones.
   Two more sources are asked only when the search says so (the page's "Also search" boxes, or
   `arxiv=1` and `semantic_scholar=1`), at the same time as OpenAlex:
   - **arXiv** is asked for any of the words in titles and abstracts, in every subject it holds, best
     match first, 20 papers. arXiv asks for at most one request every three seconds, so each running
     instance sends it one at a time: a search that arrives sooner goes on without it and says "arXiv
     was busy, so these results are from OpenAlex. Try again in a few seconds." It gets six seconds, and
     is left alone for a minute after a refusal, an error or a timeout. arXiv counts no citations, so it
     isn't asked when a minimum number of citations is set.
   - **Semantic Scholar** gets three seconds and one request every 1.1 seconds. On the deploy it refused
     every request, key or no key, so ticking it mostly gets "Semantic Scholar didn't respond, so these
     results are from OpenAlex. Try again in a minute."

   If either is slow, busy or refuses, the search goes on without it and a `note` says whose papers
   these are. `LIVE_ARXIV=0` or `LIVE_SEMANTIC_SCHOLAR=0` takes a source away: its box isn't shown and
   its parameter is refused. Theses, editorials, errata, datasets and retracted works are
   left out at the source. Books, chapters, preprints and reports are kept.
2. **Merge.** A paper found more than once becomes one result. Two records with the same DOI are the same
   paper. Two that only share a title are merged when they also share an author and either one of them
   has no DOI, one is a preprint, or the years match. The published copy is the one kept, and it takes
   nothing from the other but a source label: not its abstract, authors or citation count. So a paper
   posted under a famous title can't change the famous paper's result. Year and citation filters are
   sent to the sources and checked again on what they return.
3. **Rank.** Every candidate (up to 40 and 20 from the two searches, about 50 once merged) is read
   by the cross-encoder that reranks the collections: the question next to each title and the start and
   end of its abstract. That model reads words, and put a cancer-nanoparticle paper first for "how do
   vaccines train the immune system?". So its score is moved by how close the title is in meaning to
   the question, measured with the embedding model the collections use: ten points for each 1.0 of
   cosine similarity above or below 0.5, which is two or three points between a title on the subject
   and one that only shares words. To that score is added a little for citations per year and taken away a little
   for being far down the source's own results, for being a preprint, a report or a newsletter item, for
   not being in English (the model was trained on English) and for having no abstract. Without the
   citations, fifteen papers that are all on the subject come out in an order that is chance. The
   citation bonus is a tie-break and is kept one: it is capped at 3 points, it counts in full only for
   a paper the cross-encoder scores 4.5 or more and not at all at 2.5 or less, and a paper from this
   year or last is given half the cap, since it has had no time to be cited. Two papers with the same
   score are put in order of title, so the same candidates always come out in the same order.
4. **Leave out what isn't close.** A candidate the cross-encoder scores under 2.5 is not shown, and one
   with no abstract must also name at least half of the question's subject words in its title. So a
   live search can return fewer papers than asked for, or none. An empty result says "No close matches"
   (a `note` in the `/search` reply), which is truer than five papers that share a word with the
   question. The note says so when the list is empty for another reason: a question with no words in it,
   a section other than the abstract, a source filter, or a ticked source not having answered when
   only its papers were asked for ("arXiv didn't respond. Try again or use All sources.").
5. **Remember.** The ranked pool of a search is kept in memory for ten minutes, so searching and then
   asking the same thing, or changing how many papers to show, fetches and ranks nothing again.
   Capitals, spacing and the punctuation at the end don't make it a different search. On Vercel each
   instance has its own memory, so `/search` also lets Vercel's CDN keep a reply for a day
   (`Cache-Control: s-maxage=86400, stale-while-revalidate=86400`) when it is one that would come out
   the same again: a collection search, or a live one in which every search that was made answered.
   A reply made while a source was failing, slow or being left alone is kept by neither, so asking
   again asks again.

The same question gives the same papers. OpenAlex returned the same works in the same order for the
same request each time it was tried (four times over three minutes, and again seventy minutes later),
and the ranking has no chance in it. That was not so while Semantic Scholar was always asked: it
answered only some of the time, and when it did it added up to 15 candidates and could change the
abstract or the citation count of a paper OpenAlex also found. That is why arXiv and Semantic Scholar
are a choice: with a box ticked, a search made while that source was busy has other papers than one it
answered, and says so. The questions are best asked in English: the
ranking model was trained on English, and the one held-out question asked in Spanish found nothing
useful.

Some of what OpenAlex holds as an abstract isn't one: a conflict-of-interest statement, a copyright
line, thanks to a funder, a table of contents, the menus of the publisher's page. Those are recognised
and the paper is treated as having a title only (24 of the 1,887 abstracts stored for the evaluation).

Each result says where it was published and what kind of work it is. A paper OpenAlex has no abstract for
(many of Elsevier's, so most of The Lancet) is still shown, ranked on its title, and says so. `/ask`
answers from the papers that have an abstract while there are enough of them, since an answer can't be
written from a title.

A live search takes between one and two seconds on a laptop: about a second waiting for OpenAlex and
0.4 to 0.8 seconds of ranking (measured without an OpenAlex or Semantic Scholar key, because none was
set then). On the Vercel preview a new search took 1.9 to 4.1 seconds on a warm instance, 4.4 to 6.5
as the first search of a new instance, and 13 to 14 when the instance had to start first; a repeat on
the same instance took 5 to 17 milliseconds (see [`DEPLOY.md`](DEPLOY.md)). If no source can be
reached, `/search` and `/ask` answer 502 with a sentence that says so.

Nothing fetched while serving is saved. Quality is measured on twelve labelled questions from twelve
fields, each naming the one to three papers somebody in the field would expect to see
(`python -m papertrail.evaluate_live`, from candidates stored in `eval/live_pools/`, so it makes no
request):

| | First build (one all-words search, 30 candidates) | After the first review | Now |
|---|---|---|---|
| Questions with a landmark paper among the candidates | 4 of 12 | 7 of 12 | 7 of 12 |
| Questions with a landmark paper in the top 5 | 3 of 12 | 7 of 12 | 5 of 12 |
| Landmark papers in the top 5 | 4 of 23 | 9 of 23 | 5 of 23 |
| Mean reciprocal rank of the first landmark | 0.17 | 0.35 | 0.29 |

The last column is lower on purpose. The landmarks are famous papers, so this measure rewards a ranking
for liking citations and can't say when they count for too much. A second review read the top fives and
found that they did: a much-cited trial of something else came first for a question it didn't answer.
The citation bonus was capped, and the landmarks that only citations had lifted into the top five
moved down, in two questions to places 11 and 12, behind papers that are closer to the question. With the cap at 4 in
place of 3 the same run gives 5, 6 and 0.39.

Three more things to know when reading it. These twelve are the questions the ranking was adjusted on,
so they flatter it. Their stored candidates were fetched before the words searched for were last
changed, so "among the candidates" describes the earlier query. And twenty held-out questions (recent
papers, niche subjects, law, the humanities, one asked in Spanish, three nobody has written about) are
in `eval/live_questions.json`, fetched on 2026-12-07 with the current query and scored apart. On the
seventeen with landmarks, 8 show one in the top five (12 of 25 landmarks are among the candidates, mean
reciprocal rank 0.38). Medicine, the sciences, AI and recent work do well; law, the humanities and the
question asked in Spanish mostly don't. One of the three questions nobody has written about came back
empty as it should; the other two showed 2 and 12 papers.

A test of the preview in a browser then found made-up questions answered with papers that shared a
word with them ("Jazz cats" for left-handed cats and jazz). Seventeen new questions were written to set
the floor on, eight made up and nine real ones with a word that belongs to another subject too, and
the floor was moved from −3 to 2.5 while looking at those and not at the held-out twenty. On their
stored candidates the made-up questions went from 1 of 8 empty (37 papers shown) to 7 of 8 (1 paper),
and all nine real ones are still answered. The twelve tuned questions score as in the table above.
The held-out set was then run once: the same 8 of 17
questions with a landmark in the top five, mean reciprocal rank 0.38, and all three of its made-up
questions now empty. What it cost: fewer papers are shown for most questions (5 where there were 18,
for one), and a paper on the subject that the reranker doubts is no longer shown.

A second browser test found three questions still ranked by shared words (intermittent fasting, "how
do vaccines train the immune system?", lock-free queues and the ABA problem). The last two were added
to the word-trap set, and the title's closeness in meaning was added to the ranking while looking at
that set. On the twelve tuned questions landmarks in the top five went from 5 to 6 and mean reciprocal
rank from 0.29 to 0.33; the made-up questions stayed at 7 of 8 empty and the word traps at 11 of 11
answered. It is a partial fix. The nanoparticle paper that led the vaccines question is now 14th, but
the five shown are all about "trained immunity", because that is what a keyword search for "train"
and "immune" returns: the papers on how vaccination works in general are not among the candidates,
and no ranking can show what wasn't fetched. The held-out set, run at the end, lost one: 7 of 17
questions and 7 of 25 landmarks in the top five, mean reciprocal rank 0.35. The ranking change left
it at 8, 8 and 0.38. The new check for text that isn't an abstract cost the one: OpenAlex's "abstract"
for "Property Rules, Liability Rules, and Inalienability" is its table of contents, the paper is now
ranked on its title alone, and that scores under the floor. Five of the twelve questions show no landmark at all, because OpenAlex's
keyword search doesn't return it for those words. `eval/LIVE_RESULTS.md` holds the current report
(`--write` regenerates it).
`docs/superpowers/specs/2026-12-06-all-research-live-search-design.md` has the reasoning. The
numbers under "Measure search quality" below are for the curated LLMs & RAG collection only.

### A curated collection: collected ahead of time

```
arXiv ────────────┐
Semantic Scholar ─┼─► collect ─► clean + merge ─► embed (MiniLM) ─► Chroma vector DB
OpenAlex ─────────┘                                                      │
                                                                         ▼
question ─► embed question ─► top 30 by cosine similarity ─► rerank ─► top 5 papers
                                                                         │
                                                      /search ◄──────────┤
                                                                         ▼
                                                      /ask ◄── Claude or OpenAI answers with [n] citations
```

1. **Collect.** Each collector pulls papers for the topic terms and converts them into one shared format:
   title, abstract, authors, year, source, citation count, and link.
2. **Clean and merge.** Papers from all sources go into one table. Duplicates are matched by normalized title,
   keeping the most complete value for each field (for example, the arXiv PDF link and the OpenAlex citation
   count). Fake abstracts (citation text or repository boilerplate that some sources return) are removed, and
   the real abstract is looked up on arXiv by title when possible. Papers with no usable abstract are dropped.
3. **Index.** Each paper's title and abstract are turned into a vector with the pretrained
   [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) model and stored in a local
   [Chroma](https://www.trychroma.com/) vector database.
4. **Search.** A question is embedded the same way, and the 30 closest papers by cosine similarity become
   candidates. A cross-encoder reranker
   ([ms-marco-MiniLM-L-6-v2](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L-6-v2)) then reads the
   question next to each candidate and re-orders them. This is slower than comparing vectors, but much more
   accurate.
5. **Answer.** The top papers and the question go to Claude or OpenAI, which answers using only those papers.

## Data sources

| Source | Fields used | Notes |
|---|---|---|
| [arXiv API](https://info.arxiv.org/help/api/) | title, summary, authors, published date, categories, PDF link | No citation counts. Limited to cs.CL, cs.AI, cs.LG, and cs.IR. |
| [Semantic Scholar API](https://api.semanticscholar.org/api-docs/graph) | title, abstract, year, authors, venue, citationCount | The free tier is often rate-limited, so a key is recommended. A key allows one request a second, and the collector keeps every request 1.1 s apart. Semantic Scholar still answers 429 now and then when it is busy; the collector retries with growing waits. |
| [OpenAlex](https://docs.openalex.org/) | title, publication_year, authorships, cited_by_count, doi | Abstracts are rebuilt from OpenAlex's word-position index. |

The live search uses OpenAlex, and arXiv and Semantic Scholar when a visitor ticks them. arXiv's API
asks for three seconds between requests, which a server shared by several visitors can only keep to by
leaving arXiv out of the searches that arrive in between; that is why it is a choice and not the default.
OpenAlex and Semantic Scholar work without a key, with limits; arXiv takes no key.
On 2026-12-06 OpenAlex gave callers without a key about 100 requests a day, shared by everyone on the same
IP address, and 1,000 a day to a free key. A live search makes two, so that is about 50 questions a day
without a key and 500 with one; repeats within ten minutes cost nothing. The app also counts its own
OpenAlex requests and stops a little under the allowance, at 90 or 900, so about 45 or 450 questions
(`OPENALEX_DAILY_CALLS` overrides the number).
Semantic Scholar answered 429 to nearly every request made without a key that day, and on the Vercel
preview to every request made with one. So the live search leaves it out unless its box is ticked.
The collectors still use it.

A paper arXiv returns is listed under arXiv's own DOI (`10.48550/arXiv.<id>`, the version left off),
which is the DOI OpenAlex has for its copy, so the two become one result with OpenAlex's citation
count. A published version is kept over arXiv's preprint of it. Other preprints are ranked a little
lower than articles; one arXiv itself returned is not, because the visitor asked for arXiv's papers and
arXiv has no citation counts to rank them by. In five live questions with arXiv ticked (2026-12-07), a
physics, a mathematics and a machine-learning question each had two to four papers arXiv returned in
the top five (mostly OpenAlex's records of the same papers), and a medicine and a history question
had none: arXiv's candidates for those were below the relevance floor, so ticking it changed nothing.

## Setup

Use Python 3.12 or newer. The pinned versions in `requirements.txt` were installed and tested on
Python 3.12.1 and 3.14.2 (macOS); older versions are untested. The install is large (PyTorch), and the first search or index build
downloads two small models (about 90 MB each) from Hugging Face, so the first run needs a network connection.

```bash
git clone https://github.com/ansh5-cell/PaperTrail-SIGAIDA.git
cd PaperTrail-SIGAIDA
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Then open `.env` and add your keys. `.env.example` lists every variable with a comment.

- `ANTHROPIC_API_KEY`: for answers from Claude, unless you sign in with the `ant` CLI instead (below). Get
  one at [console.anthropic.com](https://console.anthropic.com).
- `OPENAI_API_KEY`: for answers from OpenAI. Get one at
  [platform.openai.com/api-keys](https://platform.openai.com/api-keys).
- `SEMANTIC_SCHOLAR_API_KEY` and `OPENALEX_API_KEY`: optional, for higher rate limits, both when collecting
  and for the live search. See "Data sources" for what you get without them.

On your own machine you can skip the Claude key: install the CLI (`brew install anthropics/tap/ant`) and
run `ant auth login`, and `/ask` uses that sign-in when `ANTHROPIC_API_KEY` is empty. A key, if set, wins.

Search works with no keys at all. Without `SEMANTIC_SCHOLAR_API_KEY`, add `--skip semantic_scholar` to the
pipeline command below, because the shared keyless tier is often rate-limited.

`.env` is in `.gitignore`, so your keys never get committed.

## Usage

Searching all research needs no setup: start the API (below) and ask. The steps here build and measure a
curated collection.

**Build the database** (collect, merge, and index in one go):

```bash
python -m papertrail.pipeline --max 300
```

Useful options:

- `--skip semantic_scholar` skips a source.
- `--no-collect` rebuilds from data you've already collected.
- `--no-backfill` skips the arXiv abstract lookups (works offline).
- `--topic "AI Agents & Reasoning"` builds a separate collection for another topic. Use a preset name from
  `TOPICS` in `papertrail/config.py`, or any phrase of your own (it is searched as an exact phrase, so keep
  it short). Each topic gets its own files in `data/` and its own entry in the page's collection menu.
- `--full-text` also downloads each arXiv paper's PDF and indexes it in section-labelled chunks
  (introduction, methodology, results, and so on). This is much slower: try it with `--max 10` first.

Rebuilding while the API is running is safe. The new index is built next to the old one and swapped in when
it is complete, and the next search uses it.

Each step can also run on its own:

```bash
python -m papertrail.collectors.arxiv --max 300
python -m papertrail.collectors.openalex --max 300
python -m papertrail.collectors.semantic_scholar --max 300
python -m papertrail.merge
python -m papertrail.index
```

**Measure search quality:**

```bash
python -m papertrail.evaluate
```

This runs the test questions in `eval/questions.json`, each listing the papers a good search should find, and
writes [`eval/RESULTS.md`](eval/RESULTS.md). Add `--no-rerank` to compare against embedding search alone.

| Search | Hit@5 | Recall@5 | MRR |
|---|---|---|---|
| Embeddings only (all-MiniLM-L6-v2) | 65% | 59% | 0.39 |
| Keyword only (BM25) | 70% | 57% | 0.50 |
| Hybrid (embeddings + BM25) | 85% | 67% | 0.62 |
| **Embeddings + reranker (current)** | **95%** | **78%** | **0.77** |

Reranking costs about 0.3 seconds per search on a laptop CPU, compared with about 0.03 seconds without it.

These numbers come from a run where all 20 test questions could be scored. A question is skipped when none
of its expected papers were collected, so a smaller or different collection scores fewer questions (14 of
20 for `--max 100` without Semantic Scholar) and its numbers can't be compared with this table. The summary
line and `eval/RESULTS.md` say how many questions were scored.

**Try it from the command line:**

```bash
python -m papertrail.live "do statins prevent a first heart attack?"             # all research, live
python -m papertrail.search "how do you reduce hallucination in RAG?"            # the LLMs & RAG collection
python -m papertrail.answer "do statins prevent a first heart attack?"           # an answer from live papers
python -m papertrail.answer --topic "LLMs & RAG" "how do you reduce hallucination in RAG?"
python -m papertrail.answer --provider openai "does raising the minimum wage reduce employment?"
```

`answer` uses the keys in your `.env` (Claude unless you pass `--provider openai`).

**Run the API and web page:**

```bash
uvicorn papertrail.api:app --reload
```

Then open:

- http://127.0.0.1:8000 for the web page
- http://127.0.0.1:8000/docs for interactive API docs (only with `PAPERTRAIL_ENV=local` in `.env`)

## Who can use `/ask`, and with whose key

Search is public and needs no key. Answers cost money, so `/ask` only runs with one of these, checked in
this order:

1. **Your own key.** In the page, choose Claude or OpenAI, click "Add a key" and paste a key for that
   provider. The page keeps it in the browser tab (`sessionStorage`, never `localStorage`) and sends it with
   each question in a request header. The server uses it for that one request and does not store, cache or
   log it. "Forget my key" removes it; so does closing the tab. A key that doesn't look like one for the
   chosen provider is refused before anything is sent to a provider.
2. **The owner passcode.** If the server has `OWNER_PASSCODE` set, entering that passcode unlocks the
   server's own key for the provider named by `OWNER_PROVIDER` (default `openai`). This is for the owner's
   live demos. With `OWNER_PASSCODE` empty, the passcode is off and no value unlocks anything.
3. **Local development.** With no key and no passcode, `/ask` uses the server's own credentials (the keys
   in `.env`, or an `ant auth login` sign-in) only when all of these hold: `.env` says
   `PAPERTRAIL_ENV=local`, `OWNER_PASSCODE` is empty, and the request came from this machine to
   `localhost` or `127.0.0.1`. `.env.example` already has that line, so `uvicorn` on your laptop works
   with no headers once you have copied it. Without the line the server behaves as a public deploy:
   `/ask` answers 401 without a key or passcode, and `/docs` is off.

Anything else gets a 401 that says how to add a key, and no search or model call is made. If a request
carries both a key and a passcode, the key is used and the passcode is ignored, so sending your own key can
never spend the owner's.

### Deploying publicly

Set these on the deploy:

| Variable | Value |
|---|---|
| `PAPERTRAIL_ENV` | `production`. Only `local`, `dev` or `development` turn the local-development fallback on. Every other value counts as production, including an empty or missing variable, and so does running on Vercel (`VERCEL=1`), so a typo or a forgotten variable fails closed. |
| `OWNER_PASSCODE` | A long random string, for example from `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Leave it unset to allow visitor keys only. |
| `OWNER_PROVIDER` | `openai` or `anthropic`: the provider the passcode unlocks. |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | Only the key for `OWNER_PROVIDER`, and only if you set a passcode. Without a passcode the server needs no key at all. |
| `OPENAI_MODEL` | Optional. The OpenAI model that answers (default `gpt-6.2-sol`). |
| `OPENALEX_API_KEY` | Set this before deploying the live search. Without it every visitor shares about 50 questions a day, and on Vercel shares them with whoever else calls OpenAlex from the same addresses. A key is free. |
| `SEMANTIC_SCHOLAR_API_KEY` | Optional. Used by the collectors, and by the live search when a visitor ticks Semantic Scholar. Without it Semantic Scholar refuses nearly every request. |
| `LIVE_ARXIV` | Optional. Whether a visitor may add arXiv to a live search (the "Also search" box, `arxiv=1`). Allowed unless set to `0` (or `false`, `no`, `off`); then the box isn't shown and `arxiv=1` is a 422. Nothing asks arXiv unless a search says so. |
| `LIVE_SEMANTIC_SCHOLAR` | Optional. The same for Semantic Scholar (`semantic_scholar=1`). Allowed unless set to `0`. On Vercel it answered 429 to 8 requests of 8, so its box mostly gets a note saying it didn't respond. Before 2026-12-07 this variable switched Semantic Scholar on for every search; now it only permits the box, and a search asks OpenAlex alone unless it says otherwise. |
| `OPENALEX_DAILY_CALLS` | Optional. The most OpenAlex requests one running instance makes in a day (default 900 with a key, 90 without). |

At startup in production the server logs a warning if the passcode is shorter than 16 characters, if
`OWNER_PROVIDER` has no key, or if a key is set that nothing can use. Don't turn on the SDKs' debug logging
(`ANTHROPIC_LOG`, `OPENAI_LOG`) there: keys are still removed from the log, but visitors' questions are not.

Nothing in the app limits how often the passcode can be guessed, so put a rate limit on `POST /ask` at the
edge and use a passcode long enough that guessing is hopeless. Give the server's key its own project or
workspace with a monthly spend limit. In production the interactive API docs (`/docs`, `/redoc`,
`/openapi.json`) are off and `/health` says only `ok`. `SECURITY_AUDIT.md` has the full list.

[`DEPLOY.md`](DEPLOY.md) is the step-by-step guide for Vercel: first-time setup, the firewall rule, how to
refresh the data, and the limits to watch.

### How the deploy searches

torch, sentence-transformers and Chroma come to about 2 GB installed on Linux, and a Vercel function may
hold 500 MB. So the deploy runs the same search another way (`papertrail/serving/`):

| | On your machine | On the deploy |
|---|---|---|
| Models | all-MiniLM-L6-v2 and ms-marco-MiniLM-L-6-v2 on torch | The same two models as ONNX files, on onnxruntime |
| Index | Chroma database in `data/chroma` | `serving/index/`: a matrix of vectors and a JSON file per collection, exported from Chroma and committed |
| Candidates | Chroma's nearest-neighbour search | A dot product against every vector |
| Filters, reranking, dedupe, response | `papertrail/search.py` | The same code |

The query vectors match to seven decimal places, and the eval gives the same top five for every question
and the same scores both ways. `tests/test_serving_parity.py` runs the eval questions and every filter
through both. One difference is real: Chroma's nearest-neighbour search is approximate and now and then
(up to about 3 searches in 100, and not the same ones each run) leaves out a neighbour that an exact search
finds. The deploy's search is exact, so on those searches it can return a closer paper than the laptop
does. The test tells the two cases apart and fails on anything else.

The live search runs on the same two models either way: it fetches its candidates from OpenAlex
instead of an index. The twelve labelled questions score the same on torch and on
onnxruntime, and one test runs both on canned replies.

Only abstracts are exported, so a collection built with `--full-text` is searched by abstract on the
deploy. Reranking runs one text at a time on one thread there, which keeps the function near 500 MB of
its 2 GB.

To run the deploy's search on your machine:

```bash
python -m papertrail.serving.fetch_models   # the two ONNX files, 181 MB, checked by SHA-256
python -m papertrail.serving.export         # serving/index/ from data/chroma
PAPERTRAIL_BACKEND=onnx uvicorn papertrail.api:app
PAPERTRAIL_BACKEND=onnx python -m papertrail.evaluate
```

## API

| Endpoint | What it returns |
|---|---|
| `GET /search?q=...&k=5` | The `k` most related papers (1–20). `q` can be up to 500 characters. Each has title, abstract, authors, year, source, citation count, URL, similarity score, and the section and text that matched. With no `topic` the papers are looked up live; the shape is the same, plus `venue`, `type` and `language`. A live search returns only papers close to the question, so there can be fewer than `k`, or none, and then the reply has a `note` saying why ("No close matches", usually). With papers, a `note` means a source that was asked for (`arxiv=1`, `semantic_scholar=1`) didn't contribute: "arXiv was busy, so these results are from OpenAlex. Try again in a few seconds." It answers 502 with a sentence in `detail` when no source that was asked could be reached, or OpenAlex is over its limit. |
| `POST /ask` | A cited answer. The JSON body holds `q`, `k` (1–10, default 5) and the filters below. Credentials are request headers (next table). Returns `answer` with inline `[n]` citations, the `papers` it was given, `cited` (the numbers of the papers the answer actually cites), `model`, and `provider`. When no papers match, it says so without calling a model (`model` and `provider` are `null`). |
| `GET /topics` | What can be searched. First `All research`, marked `"live": true` with no count and the `sources` it asks (`openalex`, and `semantic_scholar` when that is switched on); then the collections, how many chunks each one holds (0 means not built yet) and the `sections` those chunks come from, which is what the page offers under "Matched section". |
| `GET /health` | 200 with the number of indexed chunks in the default collection (LLMs & RAG), or 503 if that index is empty. In production the 200 is only `{"status": "ok"}`. It doesn't load a model or call a provider or a paper source, so it says nothing about the live search, which works with no index at all. |

`/ask` is a `POST` so that the question, the key and the passcode never appear in a URL, the browser
history or an access log. Its headers:

| Header | Meaning |
|---|---|
| `X-Provider` | `anthropic` or `openai`. Required with `X-Api-Key`. |
| `X-Api-Key` | Your own key for that provider. |
| `X-Owner-Passcode` | The owner passcode, instead of a key. `X-Provider` is ignored here: the passcode unlocks `OWNER_PROVIDER`. |

| Status from `/ask` | Meaning |
|---|---|
| 400 | Unknown provider, a key that doesn't look like one for that provider, or a credential header sent twice. Nothing was sent to a provider. |
| 401 | No key and no passcode. |
| 403 | Wrong passcode (or the passcode is off). |
| 413 | The body is larger than 16 KB. |
| 422 | A problem with the question or a filter, including a blank question or an unknown field. The response names the field; it never repeats what was sent. |
| 502 | The provider couldn't answer: it rejected the key, hit a rate limit, was unreachable, or declined. Or, for all research, no paper source could be reached, and no model was called. The message is one of a few fixed sentences; the provider's or source's own error text goes to the server log only, with keys removed. |
| 503 | The passcode was right but the server has no key for `OWNER_PROVIDER`. |

`/search` and `/ask` both accept these optional filters:

| Parameter | Effect |
|---|---|
| `topic` | Where to search: a name from `GET /topics`. Left out, or `All research`, it is the live search. Any other listed name is a collection (`LLMs & RAG` is the one the eval measures). A preset that hasn't been built returns no papers; a name that isn't listed is a 422. |
| `min_year`, `max_year` | Publication year range (1900–2100). A paper with no year never passes. |
| `min_citations` | Minimum citation count. arXiv provides no counts, so any value above 0 hides papers that were only found on arXiv. |
| `source` | `arxiv`, `semantic_scholar`, or `openalex`. A paper found by several sources matches each of them. Under All research, `arxiv` and `semantic_scholar` need that source to be searched (`arxiv=1`, `semantic_scholar=1`); without it the request is a 422 that says what to add. |
| `arxiv`, `semantic_scholar` | All research only: also search that source (`1` or `true`). Left out or `0`, it isn't asked, and a live search asks OpenAlex alone. On `/ask` they are booleans in the body. A reply is cached, here and by a CDN, only when every source asked for answered, and a search with a source and one without are cached apart. A 422 with a sentence if the server has that source switched off (`LIVE_ARXIV=0`, `LIVE_SEMANTIC_SCHOLAR=0`). A collection ignores both. `GET /topics` lists the ones allowed as `optional_sources` of All research. |
| `section` | The section that matched: `abstract`, `introduction`, `methodology`, `experiments`, `results`, `limitations`, `conclusion`, and others. Everything except `abstract` needs a collection built with `--full-text`; a live search only has abstracts. |

Example:

```bash
# All research, looked up live
curl "http://127.0.0.1:8000/search?q=does%20class%20size%20affect%20student%20achievement&k=3"
curl "http://127.0.0.1:8000/search?q=sleep%20deprivation%20and%20memory&min_year=2015&min_citations=100"
# A curated collection
curl "http://127.0.0.1:8000/search?q=graph%20retrieval&topic=LLMs%20%26%20RAG&source=openalex&min_year=2023"

# Ask with your own key (read from a variable, so it doesn't end up in your shell history)
curl -X POST http://127.0.0.1:8000/ask \
  -H "Content-Type: application/json" -H "X-Provider: openai" -H "X-Api-Key: $OPENAI_API_KEY" \
  -d '{"q": "how do you reduce hallucination in RAG?", "k": 5, "min_year": 2023}'

# On your own machine, with keys in .env and no passcode set, no headers are needed
curl -X POST http://127.0.0.1:8000/ask -H "Content-Type: application/json" -d '{"q": "what is graph RAG?"}'
```

## Project layout

```
papertrail/
  collectors/      arxiv.py, semantic_scholar.py, openalex.py, common.py (retries, saving)
  config.py        models, topics, paths, and the keys and switches read from .env
  schema.py        the shared Paper format
  clean.py         remove fake abstracts and recover real ones from arXiv
  merge.py         combine sources and remove duplicates
  embeddings.py    all-MiniLM-L6-v2 wrapper
  pdf_parser.py    download arXiv PDFs and split them into section chunks (--full-text)
  index.py         build the Chroma vector database
  search.py        search a curated collection: cosine similarity, then reranking
  live.py          search all research: OpenAlex (arXiv and Semantic Scholar if ticked), merged, reranked, cached
  retrieve.py      sends a search to live.py or search.py, by topic
  rerank.py        cross-encoder reranker
  answer.py        RAG answers: the prompt, citations, and the shape of the result
  providers/       one module per answer provider: anthropic.py (Claude), openai.py, base.py (shared)
  access.py        who may use /ask: visitor key, owner passcode, or local development
  logsafe.py       removes keys from every log line, including the SDKs' debug output
  serving/         the deploy's search: ONNX models and an exported index, no torch or Chroma
  api.py           FastAPI app (/, /topics, /search, /ask, /health)
  pipeline.py      run everything in one command
  evaluate.py      measure search quality on test questions
  evaluate_live.py measure the live search on labelled questions, from stored candidates
  static/          the web page
eval/             test questions and the latest results report
tests/             pytest suite (run with: pytest)
data/              collected papers and the vector DB (generated, not committed)
serving/index/     the index the deploy serves, exported from the vector DB (committed)
serving/models/    the ONNX models (fetched, not committed)
pyproject.toml, vercel.json, .vercelignore   what Vercel installs, runs and uploads
DEPLOY.md          how to deploy to Vercel
```

## Tests

```bash
pytest
```

The tests use fakes for the external APIs, Claude and OpenAI, so they run offline without any keys, and they
ignore whatever is in your `.env`. A test that reaches the real `requests.get` fails (`tests/conftest.py`),
so the live search is only ever tested against canned replies (`tests/test_live.py`); three of its tests
start a server on this machine to check the time limit against a real socket. The tests that run the page's script need Node; without it they are
skipped.

`tests/test_serving_parity.py` compares the deploy's search with the local one using the real models. It
needs the ONNX files (`python -m papertrail.serving.fetch_models`), the torch models in the Hugging Face
cache, and a local index that matches `serving/index/`; without them those tests are skipped. Run them
before a deploy.

To add another answer provider (Gemini, say), write one module in `papertrail/providers/` with the same
five names as the existing two and list it in `papertrail/providers/__init__.py`.

## Verify the live demo

1. Set `SEMANTIC_SCHOLAR_API_KEY` and `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` in your local `.env`. In a fresh checkout,
   collect a small batch first.

   ```bash
   python -m papertrail.collectors.semantic_scholar --max 30
   ```

   Check that `data/semantic_scholar.jsonl` contains records with titles, abstracts, and paper links.
   If the collector reports HTTP 429 or saves no papers, resolve that before proceeding.

2. Build the index from the collected papers and start the app.

   ```bash
   python -X utf8 -m papertrail.pipeline --no-collect --no-backfill
   uvicorn papertrail.api:app
   ```

3. In the page, pick the collection you built (the picker starts on "All research", which needs no
   collection). Search for a topic covered by the abstracts, then ask a specific question the returned papers can
   answer. Check that each citation opens the corresponding source card and that its abstract supports the
   claim. Ask a second question whose answer is absent from the retrieved abstracts, such as the name of
   a paper's internal code-review tool. Check that the answer says the sources lack that detail.

The offline tests cover the collector and the `/ask` request and response path with simulated provider
replies. The live steps check provider access and the quality of actual answers.

## Status

- [x] arXiv, OpenAlex, and Semantic Scholar collectors
- [x] Merge and dedupe into one table
- [x] Embeddings and Chroma vector database
- [x] `/search` endpoint
- [x] `/ask` endpoint with Claude or OpenAI and citations
- [x] Bring-your-own-key and an owner passcode for `/ask`
- [x] Web page
- [x] Deployed to Vercel (2026-12-06; see [`DEPLOY.md`](DEPLOY.md))
- [x] Clean fake abstracts and recover real ones from arXiv
- [x] Evaluate retrieval quality on a set of test questions
- [ ] Collect Semantic Scholar data (the key arrived on 2026-12-06; the collection hasn't been run yet)
- [x] Test `/ask` against the live OpenAI API (2026-12-06, including two hostile abstracts)
- [ ] Test `/ask` against the live Claude API (the account had no credit on 2026-12-06)
- [x] Improve search quality with a reranker (Hit@5 65% → 95%)
- [x] Search all research live, on any subject (OpenAlex; arXiv and Semantic Scholar when ticked)
- [ ] Deploy the live search (it needs `OPENALEX_API_KEY` set on Vercel first; see [`DEPLOY.md`](DEPLOY.md))
- [x] A labelled test set for the live search (`python -m papertrail.evaluate_live`, twelve questions)
- [x] Fetch and score the twenty held-out questions (2026-12-07: 8 of 17 with a landmark in the top five)
- [x] Show nothing for a made-up question (floor set on seventeen new questions; 7 of 8 made-up ones come back empty)
- [ ] Check on Vercel that a repeated `/search` is served by the CDN (`x-vercel-cache: HIT`)
- [x] Rank by the meaning of the title as well as the words (the nanoparticle paper no longer leads the vaccines question)
- [ ] Find papers that answer a question put in other words than theirs (the vaccines question still gets "trained immunity": the keyword search returns nothing else)
- [ ] Find the landmark papers OpenAlex's keyword search misses (5 of the 12 questions)
