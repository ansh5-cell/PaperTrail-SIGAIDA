# Deploying Paper Trail to Vercel: research and proposal

Written 2026-12-06 on branch `deploy/vercel` (cut from `main` at `1e81a22`). Nothing has been created,
linked, configured or deployed on Vercel. This file is the proposal that the build waits on.

The Vercel account is `aneesh223`, one team (`aneesh223s-projects`) on the **Hobby** plan, with two
unrelated projects. Every limit below is the Hobby one unless it says otherwise.

## 1. What Vercel offers today

Checked on 2026-12-06 against the live docs (page dates in brackets).

| Question | Answer | Source |
|---|---|---|
| Python runtime | Python 3.12 (default), 3.13, 3.14. Chosen with `requires-python` in `pyproject.toml`, `.python-version` or `Pipfile.lock`. Dependencies from `pyproject.toml` (with or without `uv.lock`), `requirements.txt` or a Pipfile. No tree-shaking: every reachable project file is bundled unless excluded with `excludeFiles`. | [Python runtime](https://vercel.com/docs/functions/runtimes/python) (2026-08-12) |
| FastAPI | Detected from the dependency list. Vercel loads a variable named `app` from `app.py`, `index.py`, `server.py`, `main.py`, `wsgi.py` or `asgi.py` (root, `src/` or `app/`), or from `[tool.vercel] entrypoint = "papertrail.api:app"` in `pyproject.toml`. The whole app becomes **one** function, and every request is routed to it. A build step can be declared in `[tool.vercel.scripts] build`. | [FastAPI on Vercel](https://vercel.com/docs/frameworks/backend/fastapi) (2026-11-14) |
| Function size | 500 MB uncompressed for Python (250 MB for Node). "Large functions" (public beta) raise this to 5 GB for Node, Bun and Python. New projects are eligible by default and no plan restriction is documented; a function is only put on the large path when it exceeds the standard limit. | [Functions limits](https://vercel.com/docs/functions/limitations) (2026-08-24) |
| Container images | Beta, "available on all plans". A root `Dockerfile` is built and run as a function: same limits and pricing as functions, scales to zero after 5 minutes without traffic in production (30 seconds in preview). Registry storage is $0.10 per GB; Hobby gets 10 repositories per project. | [Container runtime](https://vercel.com/docs/functions/runtimes/container) (2026-07-07), [registry limits](https://vercel.com/docs/container-registry/limits-and-pricing) |
| Max duration | Hobby: 300 s, default and maximum. Set per function in `vercel.json` under `functions`, keyed by the entrypoint file. Over the limit is a 504. | Functions limits |
| Memory and CPU | Hobby: 2 GB and 1 vCPU, fixed. It cannot be configured on Hobby, and with Fluid compute it is a dashboard setting, not a `vercel.json` one. | Functions limits |
| Included usage | Per month: 4 hours of active CPU, 360 GB-hours of provisioned memory, 1 million invocations. CPU is not counted while a request waits on a provider; memory is. Going over **pauses every deployment on the account**, and it does not resume by itself. | [Fluid compute pricing](https://vercel.com/docs/functions/usage-and-pricing) (2026-06-16) |
| Filesystem | Read-only apart from `/tmp`. Request and response bodies are capped at 4.5 MB. | Functions limits |
| Static files and headers | Files in `public/` are served from the CDN and never reach FastAPI, so FastAPI middleware does not run for them. A `StaticFiles` mount is also moved to the CDN, except when the app has top-level middleware (ours does), in which case it stays in the function. `headers` in `vercel.json` adds response headers to static files and to function responses alike. | FastAPI on Vercel, [vercel.json headers](https://vercel.com/docs/project-configuration/vercel-json#headers) |
| Environment variables | Set per environment (production, preview, development) in the dashboard or with `vercel env add`. "Secret" type values are write-only after saving. 64 KB in total per deployment. Vercel sets `VERCEL=1` itself. | [Environment variables](https://vercel.com/docs/environment-variables) |
| Firewall rate limits | "Available on all plans", but **Hobby gets one rate-limit rule per project**, inside a total of 3 custom rules. Keys: IP or JA4. Fixed window of 10 s to 10 min. 1,000,000 allowed requests included. Counters are per region. A blocked request is not billed. | [WAF rate limiting](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting) (2026-08-28), [Hobby plan](https://vercel.com/docs/plans/hobby) |
| CLI uploads | A CLI deploy on Hobby can upload at most 100 MB of source files. | [Limits](https://vercel.com/docs/limits) (2026-09-16) |
| Previews | Preview and deployment URLs are behind Vercel Authentication by default (Standard Protection). Smoke tests need `vercel curl` or a protection bypass. | [Deployment protection](https://vercel.com/docs/deployment-protection) |

Two of these change the plan as you gave it:

1. **Only one rate-limit rule on Hobby.** You asked for two (`POST /ask` and `/search`). See question 2.
2. **100 MB CLI upload limit.** The two models are 181 MB together, so they cannot be uploaded from the
   laptop. They have to be fetched during the build on Vercel (pinned and checksummed), or the app has
   to be small enough not to need them. This does not affect what runs at request time.

## 2. How big the app is

Measured by installing into an empty directory in a `python:3.12-slim` container for linux/amd64, the
platform Vercel builds for.

| What | Uncompressed size |
|---|---|
| `requirements.txt` as pinned, default PyPI wheels | 6,381 MB (torch 1,183, the NVIDIA CUDA libraries 3,055, triton 999). Over even the 5 GB large-function limit, so a deploy of `requirements.txt` as it stands cannot work at all |
| `requirements.txt` with the CPU-only torch wheel | 1,921 MB (torch 809, transformers 124, kubernetes 119, pymupdf 116, scipy 109, onnxruntime 78, sympy 74, chromadb's native library 57) |
| The two models as `safetensors` | 174 MB (87 MB each) |
| `data/chroma` as it is on the laptop | 23 MB (5 collections, one of them empty) |
| **Current stack, CPU torch, models and index baked in** | **about 2,120 MB: 4.2 times the 500 MB limit** |
| Slim set: fastapi, anthropic, openai, numpy, onnxruntime, tokenizers, python-dotenv, requests | 276 MB (onnxruntime 78, numpy 66, anthropic 36, openai 30, tokenizers 12, huggingface_hub and hf_xet 19, which tokenizers pulls in and the app never imports) |
| The same two models as ONNX files, published by the model authors in the same Hugging Face repositories | 181 MB (90.4 and 91.0) |
| The abstract index as a float32 matrix plus metadata JSON, all topics | 1.2 MB as built (the proposal estimated about 1 MB) |
| **Slim serving path, everything baked in** | **about 458 MB, or about 440 MB without the two unused packages** |

The local macOS venv is 1.7 GB, which understates the Linux install.

## 3. A prototype of the slim path, to see whether quality survives

Run in a scratch directory outside the repo; nothing was added to the project. It loads the two
published ONNX files with onnxruntime, tokenizes with `tokenizers`, mean-pools and normalizes exactly
as sentence-transformers does, takes the 190 stored vectors out of Chroma, and ranks by a numpy dot
product, then reranks 30 candidates and dedupes as `search()` does.

| Check | Result |
|---|---|
| Query embeddings, ONNX against torch, 20 eval questions | largest difference 1.9e-7, cosine at least 0.99999995 |
| Reranker scores, ONNX against torch | same to six decimal places, same order |
| Top-5 titles per question, with reranking | **identical for 20 of 20 questions** |
| Top-5 titles per question, without reranking | identical for 20 of 20 |
| Eval, with reranking (14 of 20 scorable) | local Hit@5 86%, Recall@5 79%, MRR 0.69; slim 86%, 79%, 0.69 |
| Eval, without reranking | local 57%, 54%, 0.40; slim 57%, 54%, 0.40 |
| Time to import and load both models | 0.2 s on the laptop (torch and sentence-transformers take several seconds) |
| One search on one thread (embed, then rerank 30) | 0.65 s on an M4 core. Vercel's vCPU is slower, so expect 1 to 3 s. The local stack takes 0.24 s using all cores. |
| Peak memory | 1.1 GB with batches of 32. The limit is 2 GB, so the build will use smaller batches and measure again. |
| Peak memory, as built | 516 MB for the whole app over 61 searches at k = 5, 10 and 20, reranking one text at a time on one thread. Batches of 8 reached 2.1 GB in the same run, so the batch size is what matters. |

The models are the same weights in another file format, so the query vectors match the vectors that
built the index. This prototype did not cover the filters; the build would test each filter against
Chroma on the same data.

## 4. Three designs

### (a) Ship the current stack as a large function

torch, sentence-transformers and Chroma unchanged, CPU-only torch, models and a prebuilt Chroma
directory fetched or copied during the build, Chroma copied to `/tmp` on cold start because it needs a
writable directory.

- Size: about 2.1 GB. Over the 500 MB limit, so it depends on the large functions **beta**.
- Cold start: unmeasured, and the main risk. Each new instance has to make 2 GB available, import
  torch and sentence-transformers, copy Chroma to `/tmp` and load two models, on one vCPU. I would
  expect 15 to 40 seconds, and instances are created whenever traffic arrives after a quiet spell.
- Memory: torch with both models loaded sits near 1 GB of the fixed 2 GB.
- Quality: identical by construction.
- Cost: slow cold starts burn the 4 CPU-hours a month faster.
- Burden: smallest code change. The build still has to fetch the models and the index from somewhere,
  because of the 100 MB upload limit; the index would need hosting (a release asset or Blob).
- A container image (`Dockerfile`) is the same design with the same limits and the same cold start,
  plus a registry to look after. It buys nothing here.

### (b) A slim serving path on the standard Python function (recommended)

Local development keeps torch and Chroma exactly as they are. A new export step turns the Chroma
index into a small artifact per topic (a float32 matrix and a metadata JSON). On Vercel, `search()`
uses a second backend: onnxruntime for the same two models, a numpy dot product, and the same filters,
candidate widening, reranking and dedupe. The backend is chosen by whether the artifact is there, and
the heavy imports become lazy, so the deploy installs only the slim set.

- Size: about 440 to 460 MB against 500 MB. That is a thin margin (8 to 12%). If a dependency update
  pushes it over, new projects fall through to the large-function path automatically, so going over is
  slower, not broken. I would trim what is safe and report the real number from the build.
- Cold start: expected 2 to 6 seconds (the bundle is still several hundred MB), to be measured.
- Quality: identical on the eval in the prototype. The gate is a per-question comparison in the repo.
- Cost: nothing beyond Hobby. About 1 to 3 CPU-seconds per search means roughly 5,000 to 14,000
  searches a month inside the allowance.
- Burden: one more code path to keep in step with the local one. A parity test that runs the same
  questions and filters through both backends keeps them honest. The index artifact is committed
  (about 1 MB), so a data refresh is: rebuild locally, export, commit, deploy.
- Models: fetched once during the Vercel build from Hugging Face at a pinned revision, verified by
  SHA-256, and bundled. Nothing is downloaded at request time. The build depends on Hugging Face
  being up; a running deployment does not.

### (c) Vercel for the page and a thin API, retrieval on a container host

`/` , `/ask`, `/health` and `/topics` on Vercel; `/search` proxied to the current stack running in a
container on Fly.io, Cloud Run or a Hugging Face Space.

- Size and cold start on Vercel: tiny and fast. The container host has its own cold start (free tiers
  sleep), which lands in the same place for the visitor.
- Quality: identical by construction.
- Cost: a second platform, usually a few dollars a month for an instance that stays warm.
- Burden: highest. Two deploys, two sets of secrets, a shared secret between them, and the Vercel
  Firewall no longer protects the retrieval host directly.

### Recommendation: (b)

It is the only design that fits the standard limit on Hobby without a beta feature or a second host,
it starts fastest, and the prototype shows no loss of quality. If you would rather not maintain a
second search backend, (a) is the fallback, and I would measure its cold start on a preview before
you commit to it.

## 5. Decisions that apply to any design

- Entry point: `pyproject.toml` with `[tool.vercel] entrypoint = "papertrail.api:app"` and
  `requires-python = ">=3.12"` (Vercel then uses 3.12, the tested floor).
- The page stays served by FastAPI at `/`, not from `public/`. That keeps the CSP hash computed from
  the file that is served and keeps every header in one place. `vercel.json` would repeat the four
  security headers for all paths, so responses that never reach the app (the firewall's 429, platform
  errors) carry them too, with a test that the two lists match.
- `maxDuration` is set in `vercel.json` on the entrypoint. Memory cannot be set on Hobby (2 GB, 1 vCPU).
- Region: the default, `iad1` (Washington, D.C.).

## 6. Questions

1. **Which design?** Recommendation: (b).
2. **Rate limiting. Hobby allows one rate-limit rule per project, not two.** Options:
   - (i) Spend the one rule on `POST /ask` at 5 per minute per IP, since that is what guards the
     passcode and the key. Leave `/search` to Vercel's automatic DDoS mitigation and to the Hobby
     allowance, which pauses the account when it runs out and bills nothing. **Recommended.**
   - (ii) As (i), and also turn on the Bot Protection managed ruleset in challenge mode. It is free
     and stops scripted floods of `/search`, but it also blocks `curl` and any other non-browser use
     of the API.
   - (iii) Upgrade the team to Pro ($20 a month) for 40 rules and set both as planned.
   - (iv) As (i), plus an in-app limiter for `/search` backed by Upstash Redis. More moving parts
     than this app needs yet.
3. **Retries on provider calls.** Both SDKs retry a failed or timed-out call twice by default, so a
   120-second timeout can take 360 seconds, past Hobby's 300-second ceiling. Recommendation:
   `timeout=120` with `max_retries=0` on both clients, so 120 seconds is a real bound, and
   `maxDuration` 180. The alternative is one retry and `maxDuration` 300 (worst case about 245
   seconds). Neither changes the Claude request body.
4. **Which collections to ship?** On the laptop: LLMs & RAG (190 papers), Graph Neural Networks (59),
   Retrieval Dense Passage (29), AI Agents & Reasoning (17 papers; its local index is full text, 512
   chunks, built before the section names were made canonical), and the empty leftover
   `papers_nonexistent_thing`. Recommendation: ship the four real ones as abstracts only, as you
   decided, and leave the empty one out of the artifact. On the deploy, AI Agents & Reasoning would
   then search abstracts where the laptop searches full text.
5. **For (b): may the Vercel build download the two ONNX models from Hugging Face**, pinned to a
   revision and checked by SHA-256? The alternative is committing 181 MB of model files to git, which
   I do not recommend.
6. **For (b): may I commit the index artifact** (about 1 MB of vectors, titles, abstracts, authors and
   URLs for the shipped collections)? `data/` stays ignored.
7. **Project name.** `papertrail`, in `aneesh223s-projects`, unless you want another.
