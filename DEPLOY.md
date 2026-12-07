# Deploying Paper Trail to Vercel

The operator's guide. `README.md` says what the app does, `SECURITY_AUDIT.md` ("Deploying to Vercel")
says why the access rules and the rate limit are what they are, and `docs/deploy-proposal.md` has the
measurements behind the design. Vercel's limits below were read from its documentation on 2026-12-06;
check them again before relying on a number.

## What runs where

| | On your machine | On Vercel |
|---|---|---|
| App | `uvicorn papertrail.api:app` | The same FastAPI app as one Vercel Function (`pyproject.toml`: `[tool.vercel] entrypoint`) |
| Search of a collection | torch, sentence-transformers, Chroma in `data/chroma` | onnxruntime, numpy, and the exported index in `serving/index/` |
| Search of all research | Calls OpenAlex (and arXiv or Semantic Scholar when a visitor ticks them), reranks with torch | The same calls, reranked with onnxruntime. Nothing new is installed or bundled. |
| Installed from | `requirements.txt` | `pyproject.toml` (nine pinned packages, no torch, no Chroma, no PDF parser) |
| Models | Downloaded by sentence-transformers on first use | Two ONNX files fetched during the build, pinned to a commit and checked by SHA-256 (`papertrail/serving/fetch_models.py`) |
| Collecting papers, building an index | Yes | No. The deploy only reads. |

The default scope, "All research", is looked up live and needs no data on the deploy (see "Live search on
the deploy"). Beside it the deploy serves four collections, abstracts only: LLMs & RAG (190 papers), Graph Neural Networks (59),
Retrieval Dense Passage (29) and AI Agents & Reasoning (17). On the laptop the AI Agents index holds full
text (512 chunks); the deploy searches the abstracts of the same 17 papers, so a question answered deep in
a paper can rank differently there. The other topics in the picker show as empty until their indexes are built.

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
| `OPENALEX_API_KEY` | A free key from openalex.org/settings/api | **Set this before deploying the live search, for production and for preview.** Without it OpenAlex counts requests per IP address, about 100 requests a day, and a Vercel function shares its addresses with other people's functions. A key has its own 1,000 a day. A live search makes two requests, so that is about 500 new questions a day. |
| `OPENALEX_DAILY_CALLS` | Optional, a whole number | The most OpenAlex requests one running instance makes in a UTC day before it stops asking and says so. Default 900 with a key (about 450 questions) and 90 without (about 45). Only requests that got a reply are counted, a retry included. Each instance counts for itself, so this stops a runaway instance, not the whole deploy; OpenAlex's own 429 is the limit for that. |
| `SEMANTIC_SCHOLAR_API_KEY` | Optional | Only used by the live search when a visitor ticks Semantic Scholar. With it, one request a second is allowed, and each function instance keeps to that on its own. |
| `LIVE_ARXIV` | Leave unset, or `0` | Whether a visitor may add arXiv to a live search ("Also search" on the page, `arxiv=1`). Allowed unless set to `0`, `false`, `no` or `off`; then the box isn't shown and `arxiv=1` is a 422 with a sentence. No search asks arXiv unless it says so. |
| `LIVE_SEMANTIC_SCHOLAR` | Leave unset, or `0` | The same for Semantic Scholar (`semantic_scholar=1`). **Its meaning changed on 2026-12-07:** it used to switch Semantic Scholar on for every search, and now only permits the box. Unset means permitted. On the preview Semantic Scholar answered 429 to eight requests of eight with the key set, so a visitor who ticks it mostly gets OpenAlex's papers and a note saying Semantic Scholar didn't respond; set `0` to take the box away. |

Not set, on purpose: `ANTHROPIC_API_KEY` (visitors can still use Claude with their own key),
`ANTHROPIC_LOG` and `OPENAI_LOG` (debug logging would put visitors' questions in the logs). Vercel sets `VERCEL=1` itself;
that is what switches the app to the onnxruntime search.

Add each one as a secret, so it can't be read back from the dashboard or the CLI. The command asks for the
value without showing it:

```bash
vercel env add OPENAI_API_KEY --environment production --sensitive
vercel env add OWNER_PASSCODE --environment production --sensitive
vercel env add OWNER_PROVIDER --environment production --value openai
vercel env add PAPERTRAIL_ENV --environment production,preview --value production
vercel env add OPENALEX_API_KEY --environment production,preview --sensitive
vercel env add SEMANTIC_SCHOLAR_API_KEY --environment production,preview --sensitive   # optional
```

Previews: with `PAPERTRAIL_ENV` and the two source keys set for preview, a preview deployment searches
(all research included, on the key's own budget and not a shared address's) and accepts visitors'
keys but has no passcode and no provider key, so nothing on it can spend your money. To test the passcode on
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
  stream of ordinary-looking requests passes it. With the live search each new question also spends one
  OpenAlex request from the key's daily budget. See "Limits and costs".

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
vercel curl "/search?q=evaluating+RAG&k=5&topic=LLMs+%26+RAG" --deployment <url>   # a collection: no network needed
vercel curl "/search?q=do+statins+prevent+a+first+heart+attack" --deployment <url>  # all research: OpenAlex results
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

## Live search on the deploy

"All research" is the default scope, so most searches on the deploy will be live ones. What that means
for the function:

- **Outbound calls.** Each new question makes two HTTPS requests to `api.openalex.org` (best match, and
  most cited). A search that asks for them (`arxiv=1`, `semantic_scholar=1`) also makes one to
  `export.arxiv.org` and one to `api.semanticscholar.org`, each only if that source is due a turn.
  Nothing else
  is contacted and redirects are not followed. The only retry is one, when OpenAlex answers 429 to the
  best-match request and asks for a wait of two seconds or less. OpenAlex is given 8 seconds for a
  whole call, arXiv 6 and Semantic Scholar 3, however slowly the bytes arrive, status line and headers
  included: when the time is up the connection is shut. A Vercel function can make outbound requests with no
  configuration. The time spent waiting for them is not billed as CPU, but it does count as memory time.
- **CPU per search.** The replies are parsed (about 700 KB of JSON), every candidate is read by the
  reranker (up to 75, about 55 as a rule), each cut to its title and about 800 characters of abstract,
  and five are embedded for the similarity score. On the laptop with onnxruntime on one thread,
  merging, ranking and embedding took 0.56 seconds of CPU on average over the twelve stored questions
  and 0.79 at most, against 0.51 for a search of a collection; parsing the replies adds to that. When
  30 candidates were read at 1,200 characters it was 0.45 on average, and that was estimated at 3 to
  4.5 seconds on the deploy. A collection search takes 2.3 to 3.4 seconds there, so expect **about 3.5
  to 5.5 seconds of CPU for a live search**, plus about a second of waiting for OpenAlex. That was the
  estimate from the laptop ratio. On the preview (2026-12-07, `vercel logs`, about twenty searches) a
  new search on a warm instance took 1.9 to 4.1 seconds in all, a few 5.9 to 6.4, so the estimate was
  on the high side. CPU time per search still has to be read from the Usage page.
- **Two caches.** Each instance remembers 64 searches for ten minutes (about 10 MB at most): a repeat
  there costs no request and no reranking and took 5 to 17 ms on the preview. But instances come and go.
  Seven different ones served the preview within eleven minutes of one person testing, each with its
  own memory, which is why a repeated search was sometimes slow and sometimes came back in another
  order. So `/search` also answers with `Cache-Control: public, max-age=0, s-maxage=86400,
  stale-while-revalidate=86400`, which lets Vercel's CDN keep the reply for a day and answer a repeat
  of the same URL without starting the function, and for a day after that hand over the old reply at
  once while a new one is made behind it. (It was ten minutes at first; the second browser test
  still saw the same question come back different within the hour.) It is sent only for a reply that
  would be the same if made again: a collection search, or a live one in which every search that was
  made answered. **A reply built while a source was failing is cached nowhere**, not by the CDN and
  not in the instance's memory: a 502, a result made while OpenAlex's most-cited search was failing
  or being left alone after a 429, and one made without a source the search asked for (arXiv busy,
  Semantic Scholar refusing). So
  "try again" asks again. Everything from `/ask` is `no-store`. The CDN's key is the whole URL: `q`,
  `k`, `topic`, the five filters and `arxiv` and `semantic_scholar` are all in it and nothing else decides a reply, so no parameter
  that changes the result is left out. It also means "Statins?" and "statins" are two entries there
  and one in the instance's memory. A new deployment starts with an empty cache, and a reply the CDN
  serves doesn't appear in the function's logs. **On the next preview, search twice and look for
  `x-vercel-cache: HIT` on the second reply**; nothing was deployed from here to see it.
- **The same question gives the same papers.** OpenAlex was asked the same thing four times over three
  minutes for three questions, and again seventy minutes after an earlier fetch: the same works in the
  same order with the same citation counts every time. What varied on the preview was Semantic
  Scholar, now off, and which instance's memory a repeat happened to reach.
- **Vercel's Runtime Cache was looked at and not used.** It would be a cache all instances share,
  under the app's own key. It is available on Hobby (1 million reads and 200,000 writes a month, 2 MB an
  item, one cache for all the team's projects), and there is a Python client (`vercel-cache`). Not
  adopted because: the client reports telemetry to `telemetry.vercel.com` unless turned off, a host
  outside the two this app is allowed to call; its timeout is a fixed 30 seconds, on the path of every
  search; pools would have to be turned into JSON and back; and none of it could be tried without a
  deploy. The CDN header needs no package and covers the repeat a visitor actually makes. If the CDN
  turns out not to be enough, this is the next thing to try.
- **Keys.** `OPENALEX_API_KEY` goes in the URL of the request to OpenAlex (that is how OpenAlex takes
  it) and `SEMANTIC_SCHOLAR_API_KEY` in a header. Neither is logged or returned: a failed call is
  logged through `without_secrets()`, and the visitor gets a fixed sentence.
- **When the sources are down or over budget.** `/search` and `/ask` answer 502 with a sentence that
  suggests the collections, which keep working because they need no network. After a 429 from OpenAlex
  to its best-match request the instance asks nothing for as long as OpenAlex said (30 seconds if it
  didn't say, a minute at most) and searches in that time fail at once with "try again in about N
  seconds". After three such refusals in a row with no answer between them, which is what OpenAlex's
  own daily budget being spent looks like, the sentence says "later today or tomorrow". When an
  instance has spent its own count for the day (`OPENALEX_DAILY_CALLS`) it says "tomorrow". A 429 to
  the most-cited request alone closes nothing: that request is left out for the same length of time
  and searches go on without it. A search in which OpenAlex failed and Semantic Scholar answered
  returns Semantic Scholar's papers, with no error.
- **Fewer than five results is normal.** A live search shows only papers close to the question, and
  says "No close matches" when there are none.
- **Semantic Scholar's limit is per key, not per instance.** Each instance keeps one request every 1.1
  seconds. Two instances serving at once can send two in a second; Semantic Scholar answers the second
  with a 429, that instance leaves it alone for a minute, and the search uses OpenAlex alone.
- **Semantic Scholar is asked only when ticked, and why.** On the preview, with the key set, all eight
  requests the logs show were answered 429, on seven instances in eleven minutes. From the laptop it
  answered about 8 of 23. So no search asks it unless the visitor ticks it under "Also search"
  (`semantic_scholar=1`). Unticked, the page doesn't offer it as a source under All research, and
  `source=semantic_scholar` there is a 422 that says what to add. Ticked, a search still works when it
  doesn't answer: the papers are OpenAlex's and a note above them says "Semantic Scholar didn't
  respond, so these results are from OpenAlex. Try again in a minute."; choosing it as the source
  then finds nothing and says "Semantic Scholar didn't respond. Try again or use All sources." Neither
  reply is cached anywhere.
- **arXiv's limit is one request every three seconds, and each instance keeps it for itself.** A
  search with arXiv ticked that arrives within three seconds of another on the same instance goes
  without arXiv, says "arXiv was busy, so these results are from OpenAlex. Try again in a few
  seconds.", and is cached nowhere. Two instances serving at once can each send one, which is more
  than arXiv asks for; if arXiv answers 429 or 503, or takes over six seconds, that instance leaves
  it alone for a minute. A busy deploy with many visitors ticking arXiv will show the busy note
  often: `LIVE_ARXIV=0` takes the box away.
- **arXiv's reply is XML.** It is read with the standard library's ElementTree, which fetches nothing
  from outside the document, after the same 4 MB cap as the other sources; a reply that declares a
  document type (where entities are defined) is refused unread, and anything that isn't an Atom feed
  counts as arXiv not answering.
- **Visitors' questions leave the server.** A live search sends the question's words to OpenAlex, and
  to arXiv and Semantic Scholar when the visitor ticks them. They see Vercel's address, not the
  visitor's.

To check it after a deploy: search for something outside AI with the picker on "All research" and look
for results with an OpenAlex label; then pick "LLMs & RAG" and check that still answers.

## Function settings

| Setting | Value | Where | Why |
|---|---|---|---|
| Maximum duration | 180 s | `vercel.json` | A provider call gives up at 120 s and is tried once (`papertrail/config.py`), a search takes a few seconds (a live one at most about 9 s of waiting for its sources before it ranks), so 180 s leaves room without letting a stuck request run to Hobby's 300 s ceiling. The page gives up at 170 s and says so. |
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
| 4 hours of active CPU | A search of a collection takes 2.3 to 3.4 seconds on the deploy, nearly all of it CPU, so about 4,000 to 6,000 searches. A live search was estimated at 3.5 to 5.5 seconds of CPU, so roughly 2,600 to 4,100; on the preview a whole live search took 1.9 to 4.1 seconds including the wait for OpenAlex, so the real number is probably better, but CPU time itself has not been read from the Usage page. A repeat within ten minutes costs almost nothing on the same instance and nothing at all when the CDN answers it. `/ask` adds a search (free if it was just made) plus a little CPU while it waits for the provider. |
| OpenAlex: 1,000 requests a day with a free key (not a Vercel limit) | Every new live question is two, so about 500 questions. Each instance stops itself at 900 requests (about 450 questions); past the 1,000 OpenAlex answers 429 until the next day. A search that is refused returns Semantic Scholar's papers if it answered; otherwise, and for every search arriving while OpenAlex is being left alone, the reply is "over their request limit". The sentence says "try again in about 30 seconds" for the first two refusals and "later today or tomorrow" from the third in a row. The collections still work. A 429 can also be a short burst limit (too many requests in a second), which passes in seconds: the sentence the visitor gets says how long to wait. Without a key the budget is about 100 a day shared with whoever else is on the same address. Figures read from OpenAlex's response headers on 2026-12-06. |
| 360 GB-hours of provisioned memory | 180 hours of an instance being alive at 2 GB. A slow `/ask` holds an instance for up to 3 minutes. |
| 1 million function invocations | Every request counts, the page and `/topics` included. |
| 100 GB of data transfer | Not a concern at this size. |

**Going over any of them pauses every deployment on the account, not only this one.** Your two other
projects go down with it, and stay down until you contact Vercel's support or move to Pro
([Fluid compute pricing](https://vercel.com/docs/functions/usage-and-pricing)).
Nothing in the app or the firewall stops `/search` from being called in a loop, and with the live search
a loop of made-up questions also runs down the day's OpenAlex budget, so:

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
  warm (0.5 on the laptop). A live search adds its wait for OpenAlex on top. The page says it is still
  working after 8 seconds and gives up after 60.

  Measured on the preview on 2026-12-07 (`vercel logs`, which on Hobby reach back 30 minutes): starting
  an instance took 5.1 to 8.7 seconds, of which 1.1 to 2.4 was installing 38 packages (onnxruntime and
  numpy are the big ones; they are installed at start because the bundle is over the size that can
  carry them). The first live search on that instance then took 4.4 to 6.5 seconds, because it also
  loads the models. Together that is the 13 to 14 seconds a visitor saw. Memory peaked at 770 to 830 MB
  of 2,048. And a new instance is common: one sometimes started 30 to 50 seconds after the last
  request. What was done: the models now start loading while the search waits for OpenAlex, which
  should take one to two seconds off a first search (not measured on Vercel), and a repeat the CDN
  answers needs no instance at all. What was not: getting the packages into the bundle so nothing is
  installed at start, which means making the bundle smaller, and reading fewer candidates, which
  changes the ranking.
- **A protected preview refuses Ask.** With Vercel Authentication on, a preview answers `POST /ask`
  itself with a 401 before the app sees it, because the page sends that request without cookies
  (`credentials: "omit"`, on purpose: the request carries a key) and so without the sign-in cookie.
  `/search` is sent with cookies and works. For that 401 the page now says "This address is protected
  by its host, which refused the request before it reached Paper Trail. If it is a preview link, use
  the public address." A public production address is not affected.
- **Logs.** Request logs are in the Vercel dashboard and are kept for a short time on Hobby. The app logs
  no keys and no passcode.
- **Hobby is for personal, non-commercial use.**
