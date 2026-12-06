# Deploying Paper Trail to Vercel

The operator's guide. `README.md` says what the app does, `SECURITY_AUDIT.md` ("Deploying to Vercel")
says why the access rules and the rate limit are what they are, and `docs/deploy-proposal.md` has the
measurements behind the design. Vercel's limits below were read from its documentation on 2026-12-06;
check them again before relying on a number.

## What runs where

| | On your machine | On Vercel |
|---|---|---|
| App | `uvicorn papertrail.api:app` | The same FastAPI app as one Vercel Function (`pyproject.toml`: `[tool.vercel] entrypoint`) |
| Search | torch, sentence-transformers, Chroma in `data/chroma` | onnxruntime, numpy, and the exported index in `serving/index/` |
| Installed from | `requirements.txt` | `pyproject.toml` (eight pinned packages, no torch, no Chroma, no PDF parser) |
| Models | Downloaded by sentence-transformers on first use | Two ONNX files fetched during the build, pinned to a commit and checked by SHA-256 (`papertrail/serving/fetch_models.py`) |
| Collecting papers, building an index | Yes | No. The deploy only reads. |

The deploy serves four collections, abstracts only: LLMs & RAG (190 papers), Graph Neural Networks (59),
Retrieval Dense Passage (29) and AI Agents & Reasoning (17). On the laptop the AI Agents index holds full
text (512 chunks); the deploy searches the abstracts of the same 17 papers, so a question answered deep in
a paper can rank differently there. The other topic buttons show as empty until their indexes are built.

## First-time setup

You need the Vercel CLI (`npm i -g vercel`, version 68 or later) and to be signed in (`vercel login`).

1. **Fetch the models and check the deploy's search locally** (optional, but it is the quickest way to
   find a problem):

   ```bash
   python -m papertrail.serving.fetch_models        # 181 MB into serving/models/, which git ignores
   PAPERTRAIL_BACKEND=onnx uvicorn papertrail.api:app
   pytest                                           # includes the parity tests once the models are there
   ```

2. **Create and link the project.** From the repository root:

   ```bash
   vercel link --project papertrail --scope aneesh223s-projects
   ```

   This writes `.vercel/`, which git ignores. Don't connect the GitHub repository in the dashboard:
   deploys are made from the laptop with the CLI (see "How to deploy"). The CLI also writes a
   `.env.local` holding a short-lived Vercel token and adds `.env*` to `.gitignore`; the app uses
   neither, so delete the file and undo that edit (`git checkout .gitignore`).

3. **Set the environment variables** (next section).

4. **Add the firewall rule** (section after that). Do it before the first production deploy.

5. **Deploy.** A project's very first `vercel deploy` goes to production and gets the public address,
   even without `--prod`. Only later ones are previews. So have the variables and the firewall rule in
   place before the first deploy, and test it straight away.

## Environment variables

Secrets live in Vercel only. Nothing here goes in the repository, `vercel.json` or `pyproject.toml`.

| Variable | Value | Why |
|---|---|---|
| `OPENAI_API_KEY` | A key from an OpenAI project that has a monthly budget | The key `/ask` uses after the owner passcode has been checked. Visitors with their own key never touch it. |
| `OWNER_PASSCODE` | `python -c "import secrets; print(secrets.token_urlsafe(32))"` | Unlocks the server's key. Leave it unset and only visitors' own keys work. The app warns at startup if it is shorter than 16 characters. |
| `OWNER_PROVIDER` | `openai` | Which provider the passcode unlocks. |
| `PAPERTRAIL_ENV` | `production` | Turns the local-development fallback off. The app treats a missing value as production too, and anything running on Vercel, so this is a second lock, not the only one. |
| `OPENAI_MODEL` | Unset | Only to override the default model in `papertrail/config.py`. |

Not set, on purpose: `ANTHROPIC_API_KEY` (visitors can still use Claude with their own key),
`SEMANTIC_SCHOLAR_API_KEY`, `OPENALEX_API_KEY` (the deploy collects nothing), `ANTHROPIC_LOG` and
`OPENAI_LOG` (debug logging would put visitors' questions in the logs). Vercel sets `VERCEL=1` itself;
that is what switches the app to the onnxruntime search.

Add each one as a secret, so it can't be read back from the dashboard or the CLI. The command asks for the
value without showing it:

```bash
vercel env add OPENAI_API_KEY --environment production --sensitive
vercel env add OWNER_PASSCODE --environment production --sensitive
vercel env add OWNER_PROVIDER --environment production --value openai
vercel env add PAPERTRAIL_ENV --environment production,preview --value production
```

Previews: with only `PAPERTRAIL_ENV` set for preview, a preview deployment searches and accepts visitors'
keys but has no passcode and no server key, so nothing on it can spend your money. To test the passcode on
a preview, add `OPENAI_API_KEY`, `OWNER_PASSCODE` and `OWNER_PROVIDER` to the preview environment as well,
and keep Vercel Authentication on for previews (it is on by default).

Environment variables are read when a deployment is built, so changing one needs a new deploy.

## The firewall rule

Hobby allows one rate-limit rule per project. It goes on `POST /ask`: 5 requests a minute from one IP
address, and a 429 after that.

```bash
vercel firewall rules add "Rate limit POST /ask" \
  --condition '{"type":"path","op":"eq","value":"/ask"}' \
  --condition '{"type":"method","op":"eq","value":"POST"}' \
  --action rate_limit --rate-limit-window 60 --rate-limit-requests 5 --rate-limit-keys ip \
  --description "5 requests a minute per IP on POST /ask"
vercel firewall diff        # read what is staged
vercel firewall publish     # nothing is live until this
vercel firewall status
```

Or in the dashboard: the project, Firewall, Configure, New Rule, the same two conditions, action Rate
Limit, fixed window 60 seconds, 5 requests, key IP, then Review Changes and Publish.

What it does and doesn't do:

- It is what stands between a stranger and the passcode, and it stops the server being used to try stolen
  keys against the providers. Check it after every change: six quick `POST /ask` calls, the sixth a 429.
- Counters are kept per Vercel region, so a caller spread across regions gets 5 a minute in each.
- **`/search` has no per-IP limit.** Vercel's automatic DDoS mitigation is on and catches floods. A steady
  stream of ordinary-looking requests passes it. See "Limits and costs".

## How to deploy

Deploys go from the laptop. The CLI uploads the working directory, filtered by `.vercelignore`, which
leaves out everything at the top level except `papertrail/`, `serving/`, `pyproject.toml` and
`vercel.json`. So `.env`, `data/` and the tests never leave the machine, and **what is deployed is what is
on disk, committed or not**. Commit first, so a deployment can be traced to a commit.

```bash
pytest                      # all green, parity tests included
vercel deploy               # a preview; prints its URL
vercel deploy --prod        # production
```

The build installs the packages in `pyproject.toml`, then runs `python -m papertrail.serving.fetch_models`,
which downloads the two ONNX models from Hugging Face and stops the build if a file's size or SHA-256 is
not the pinned one. If Hugging Face is down the build fails and the previous deployment keeps serving.

Checking a preview (it is behind Vercel Authentication, so use `vercel curl`, which signs in for you):

```bash
vercel curl /health --deployment <url>                     # {"status":"ok"}
vercel curl /topics --deployment <url>
vercel curl "/search?q=evaluating+RAG&k=5" --deployment <url>
vercel curl /ask --deployment <url> -- --request POST --header 'content-type: application/json' \
  --data '{"q":"What is RAG?"}'                            # 401: no credentials
```

Then open the page in a browser with the console open: there should be no Content-Security-Policy errors.
`/docs` should be a 404.

To go back: `vercel rollback` (on Hobby, to the production deployment just before this one).

## Refreshing the data

The index on the deploy is a file in the repository. It changes only when you rebuild it and deploy.

```bash
python -m papertrail.pipeline --max 300             # collect, merge, index (add --topic "..." for a topic)
python -m papertrail.evaluate                       # the local scores
python -m papertrail.serving.export                 # data/chroma -> serving/index/ (abstracts only)
PAPERTRAIL_BACKEND=onnx python -m papertrail.evaluate   # the same scores, on the deploy's search
git checkout eval/RESULTS.md                        # unless you mean to commit the new report
pytest                                              # the parity tests compare the export with data/chroma
git add serving/index && git commit -m "Refresh the search index"
vercel deploy --prod
```

`export` rewrites every file in `serving/index/` and removes collections that are gone, so the folder
always matches the laptop's index. An empty collection is not exported. The export is 1.2 MB for 295
abstracts (about 4 KB each, most of it the abstract's text); the CLI's upload limit on Hobby is 100 MB.

If the embedding model ever changes, rebuild the index with it, pin the matching ONNX export in
`fetch_models.py`, and export again. The manifest records the model, and the deploy refuses an index made
with another one.

### A scheduled refresh (proposed, not set up)

A GitHub Actions workflow could run the pipeline weekly, export, run the eval on both paths, and open a
pull request with the new `serving/index/` if the scores did not drop. It would not deploy: the Vercel
project is not connected to the repository, and deploying from Actions would mean storing a Vercel token
in the repository's secrets. Things to settle before creating it: the repository belongs to another
GitHub account, so the workflow and its secrets live there; the collectors work without keys but are
rate-limited, and a run takes several minutes of downloading models and papers; and a refresh changes
search results, so someone should read the eval before merging. Until then the commands above, run by hand,
are the whole process.

## Function settings

| Setting | Value | Where | Why |
|---|---|---|---|
| Maximum duration | 180 s | `vercel.json` | A provider call gives up at 120 s and is tried once (`papertrail/config.py`), search takes a second or two, so 180 s leaves room without letting a stuck request run to Hobby's 300 s ceiling. The page gives up at 170 s and says so. |
| Memory and CPU | 2 GB, 1 vCPU | Fixed on Hobby | The app peaks near 520 MB on the laptop with both models loaded and 61 searches run. Reranking goes one text at a time on one thread to keep it there: batches of 8 reached 2.1 GB. |
| Python | 3.12 or later | `pyproject.toml` (`requires-python = ">=3.12"`); Vercel's default is 3.12 | 3.12 is the oldest version the tests cover. The build log says which one was used. |
| Bundle | 361 MB at the first build (2026-12-06), against a 500 MB limit | | 181 MB of that is the two models. See below. |

**The bundle has about 140 MB of margin.** Above a "standard size" Vercel does not ship the packages
inside the function: the build log says `Bundle size (361.39 MB) exceeds the standard size; optimizing
dependencies`, the uploaded function is 221 MB (the models, the app and `uv`), and the packages are
installed when an instance starts. Upgrade `pyproject.toml` pins one at a time and read the sizes in the
build log (`vercel inspect <deployment> --logs`; add `--build-env VERCEL_ANALYZE_BUILD_OUTPUT=1` to the
deploy for the per-folder list). If a build is refused for size, the options are
to drop a package, or to opt in to Vercel's larger functions (beta, up to 5 GB:
`VERCEL_SUPPORT_LARGE_FUNCTIONS=1` as a project environment variable).

Only the packages named in `pyproject.toml` are pinned. Their own dependencies are resolved at build
time, so two builds a month apart can differ. A `uv.lock` would fix that.

## Limits and costs to watch

Hobby is free and has hard stops instead of bills.

| Limit (Hobby, per month) | Roughly what it means here |
|---|---|
| 4 hours of active CPU | A search takes 2.3 to 3.4 seconds on the deploy, nearly all of it CPU, so about 4,000 to 6,000 searches. `/ask` adds a search plus a little CPU while it waits for the provider. |
| 360 GB-hours of provisioned memory | 180 hours of an instance being alive at 2 GB. A slow `/ask` holds an instance for up to 3 minutes. |
| 1 million function invocations | Every request counts, the page and `/topics` included. |
| 100 GB of data transfer | Not a concern at this size. |

**Going over any of them pauses every deployment on the account, not only this one.** Your two other
projects go down with it, and stay down until you contact Vercel's support or move to Pro
([Fluid compute pricing](https://vercel.com/docs/functions/usage-and-pricing)).
Nothing in the app or the firewall stops `/search` from being called in a loop, so:

- Look at the Usage page in the first days and after sharing the link anywhere public. Set a usage
  notification in the team's settings if the dashboard offers one.
- If `/search` is being hammered: turn on Attack Mode (`vercel firewall attack-mode`, or the dashboard)
  while it lasts; or change the one rule to cover `/search` too; or turn on Bot Protection, which also
  blocks `curl`; or move to Pro, where usage is billed instead of pausing.
- OpenAI spend is separate: the server's key spends only after a correct passcode, at most 5 requests a
  minute per IP. Give the key's OpenAI project a monthly budget.

Other things that behave differently from the laptop:

- **Cold starts.** A new instance installs its packages, imports the app and loads two 90 MB models
  before it answers. The first search on a fresh deployment took 4.9 seconds, against 2.3 to 3.4 once
  warm (0.5 on the laptop).
- **Logs.** Request logs are in the Vercel dashboard and are kept for a short time on Hobby. The app logs
  no keys and no passcode.
- **Hobby is for personal, non-commercial use.**
