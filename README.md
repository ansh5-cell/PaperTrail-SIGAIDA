# Paper Trail

APIs that let an LLM look up real research papers instead of relying only on what it already knows.

Paper Trail collects papers (titles, abstracts, authors, and more) from free research APIs, combines them into
one table, and makes them searchable by **meaning** rather than exact keywords. When someone asks a question,
the most related papers are handed to Claude, which answers using those papers and cites them. This is
retrieval-augmented generation (RAG).

The starting topic is **LLMs and RAG**. You can change it in `papertrail/config.py`.

## How it works

```
arXiv ────────────┐
Semantic Scholar ─┼─► collect ─► clean + merge ─► embed (MiniLM) ─► Chroma vector DB
OpenAlex ─────────┘                                                      │
                                                                         ▼
question ─► embed question ─► top 30 by cosine similarity ─► rerank ─► top 5 papers
                                                                         │
                                                      /search ◄──────────┤
                                                                         ▼
                                                      /ask ◄── Claude answers with [n] citations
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
5. **Answer.** The top papers and the question go to Claude, which answers using only those papers.

## Data sources

| Source | Fields used | Notes |
|---|---|---|
| [arXiv API](https://info.arxiv.org/help/api/) | title, summary, authors, published date, categories, PDF link | No citation counts. Limited to cs.CL, cs.AI, cs.LG, and cs.IR. |
| [Semantic Scholar API](https://api.semanticscholar.org/api-docs/graph) | title, abstract, year, authors, venue, citationCount | The free tier is often rate-limited, so a key is recommended. |
| [OpenAlex](https://docs.openalex.org/) | title, publication_year, authorships, cited_by_count, doi | Abstracts are rebuilt from OpenAlex's word-position index. |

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

Then open `.env` and add your keys:

- `ANTHROPIC_API_KEY`: needed for `/ask`, unless you sign in with the `ant` CLI instead (below). Get one at
  [console.anthropic.com](https://console.anthropic.com).
- `SEMANTIC_SCHOLAR_API_KEY` and `OPENALEX_API_KEY`: optional, for higher rate limits.

On your own machine you can skip the Claude key: install the CLI (`brew install anthropics/tap/ant`) and
run `ant auth login`, and `/ask` uses that sign-in when `ANTHROPIC_API_KEY` is empty. A key, if set, wins.
A deployed server can't use a personal sign-in, so it needs `ANTHROPIC_API_KEY`.

Search works with no keys at all. With no Claude key and no sign-in, `/ask` returns a 502 that says how to
add credentials. Without `SEMANTIC_SCHOLAR_API_KEY`, add `--skip semantic_scholar` to the pipeline command below,
because the shared keyless tier is often rate-limited.

`.env` is in `.gitignore`, so your keys never get committed.

## Usage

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
python -m papertrail.search "how do you reduce hallucination in RAG?"
python -m papertrail.answer "how do you reduce hallucination in RAG?"
```

**Run the API and web page:**

```bash
uvicorn papertrail.api:app --reload
```

Then open:

- http://127.0.0.1:8000 for the web page
- http://127.0.0.1:8000/docs for interactive API docs

## API

| Endpoint | What it returns |
|---|---|
| `GET /search?q=...&k=5` | The `k` most related papers (1–20). `q` can be up to 500 characters. Each has title, abstract, authors, year, source, citation count, URL, similarity score, and the section and text that matched. |
| `GET /ask?q=...&k=5` | Claude's answer with inline `[n]` citations, the `k` papers it was given (1–10), and `cited`: the numbers of the papers the answer actually cites. When no papers match, it says so without calling Claude (`model` is `null`). Returns 502 with a readable message if Claude can't answer (for example, a missing key). |
| `GET /topics` | The topic collections and how many chunks each one holds (0 means not built yet). |
| `GET /health` | 200 with the number of indexed chunks, or 503 if the index is empty. It doesn't load a model or call Claude. |

`/search` and `/ask` both accept these optional filters:

| Parameter | Effect |
|---|---|
| `topic` | Which collection to search: a name from `GET /topics`. Defaults to LLMs & RAG. A preset that hasn't been built returns no papers; any other name is a 422. |
| `min_year`, `max_year` | Publication year range (1900–2100). |
| `min_citations` | Minimum citation count. arXiv provides no counts, so any value above 0 hides papers that were only found on arXiv. |
| `source` | `arxiv`, `semantic_scholar`, or `openalex`. A paper found by several sources matches each of them. |
| `section` | The section that matched: `abstract`, `introduction`, `methodology`, `experiments`, `results`, `limitations`, `conclusion`, and others. Everything except `abstract` needs an index built with `--full-text`. |

Example:

```bash
curl "http://127.0.0.1:8000/search?q=graph%20retrieval&k=3"
curl "http://127.0.0.1:8000/search?q=graph%20retrieval&source=openalex&min_year=2023&min_citations=10"
```

## Project layout

```
papertrail/
  collectors/      arxiv.py, semantic_scholar.py, openalex.py, common.py (retries, saving)
  config.py        models, topics, paths, and API keys read from .env
  schema.py        the shared Paper format
  clean.py         remove fake abstracts and recover real ones from arXiv
  merge.py         combine sources and remove duplicates
  embeddings.py    all-MiniLM-L6-v2 wrapper
  pdf_parser.py    download arXiv PDFs and split them into section chunks (--full-text)
  index.py         build the Chroma vector database
  search.py        cosine-similarity search, then reranking
  rerank.py        cross-encoder reranker
  answer.py        RAG answers with Claude
  api.py           FastAPI app (/, /topics, /search, /ask, /health)
  pipeline.py      run everything in one command
  evaluate.py      measure search quality on test questions
  static/          the web page
eval/             test questions and the latest results report
tests/             pytest suite (run with: pytest)
data/              collected papers and the vector DB (generated, not committed)
```

## Tests

```bash
pytest
```

The tests use fakes for the external APIs and Claude, so they run offline without any keys.

## Verify the live demo

1. Set `SEMANTIC_SCHOLAR_API_KEY` and `ANTHROPIC_API_KEY` in your local `.env`. In a fresh checkout,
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

3. Search for a topic covered by the abstracts, then ask a specific question the returned papers can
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
- [x] `/ask` endpoint with Claude and citations
- [x] Web page
- [x] Clean fake abstracts and recover real ones from arXiv
- [x] Evaluate retrieval quality on a set of test questions
- [ ] Collect Semantic Scholar data (waiting on an API key)
- [ ] Test `/ask` against the live Claude API
- [x] Improve search quality with a reranker (Hit@5 65% → 95%)
