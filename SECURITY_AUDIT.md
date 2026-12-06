# Paper Trail security audit

Audited 2026-11-30 on branch `security/audit-fixes` (cut from `main` at `38a8ddc`, which already contains
every commit of `fix/setup-and-bugs`).

**Threat model.** The app runs locally today and will be deployed publicly on Vercel with no login. The
attacker is anyone on the internet: they can call every endpoint and load the page. The server holds a paid
`ANTHROPIC_API_KEY`. Untrusted input arrives as HTTP query parameters and as paper data (titles, abstracts,
URLs, PDFs) from arXiv, Semantic Scholar and OpenAlex.

**Line numbers** refer to the code as audited (`main` at `38a8ddc`); the fixes have moved some of them.

**Method.** Everything was done offline with no keys, using fakes for Claude and the upstream APIs. Each
finding marked *reproduced* was triggered through the real code path (FastAPI `TestClient`, the real
`answer()`, `download_pdf()`, collectors, or the page's own JavaScript run under Node). Anything that needs
a live service is marked *unconfirmed*.

## Summary

| ID | Severity | Finding | Likelihood (public) | Status |
|---|---|---|---|---|
| F1 | **High** | `/ask` spends the owner's Anthropic key for any anonymous caller: no auth, rate limit, or cache | Near certain once the URL is found | Fixed `d79014c` (D1); rate limit still to configure (D2) |
| F2 | High | `q` has no length limit and `/ask` accepts `k=20`, so one call can carry an 87,000-character prompt | High | Fixed `222579b` |
| F3 | Medium | `/ask` calls Claude even when the search returned no papers | High | Fixed `d879fe8` |
| F4 | Medium | `topic` is an unbounded free string; a value that slugs to nothing (`???`) silently searches the default collection | High | Fixed `d6e66bd` |
| F5 | Medium | Paper text goes into the prompt verbatim: indirect prompt injection, and reference markers like `[2]` in PDF text become false citations | Medium | Reduced `686a284`; residual risk |
| F6 | Medium | A paper URL with a `javascript:` scheme becomes a clickable link in the page | Low | Fixed `cfaeb01` |
| F7 | Medium | The 502 response passes Anthropic's error message to the visitor | Medium | Fixed `2549600` |
| F8 | Medium | PDF downloader fetches any URL containing `arxiv.org`: other hosts, `file://`, and unchecked redirects | Low (build-time only) | Fixed `12f2478` |
| F9 | Medium | PDF cache is keyed by the last URL segment, so one URL can plant the full text of another paper | Low (build-time only) | Fixed `095942e` |
| F10 | Low | PDF downloads have no size cap, every failure is swallowed, and one malformed PDF aborts the index build | Low | Fixed `7965071` |
| F11 | Low | `OPENALEX_API_KEY` is printed in collector error output | Medium for anyone who shares logs | Fixed `af04099` |
| F12 | Low | No security headers: no CSP, `nosniff`, framing or referrer policy | n/a (hardening) | Fixed `6fb8089` |
| F13 | Low | `source`, `section` and `min_citations` are unbounded | High, low impact | Fixed `222579b` |
| F14 | Low | Topic terms reach arXiv and OpenAlex query syntax with only double quotes removed | Very low (operator input) | Fixed `3801332` |
| F15 | Low | `/health`, `/topics`, `/docs`, `/redoc` and `/openapi.json` are public | Certain, low impact | `/docs` off in production `d79014c`; rest of D3 open |
| F16 | Low | Untrusted PDFs are parsed by PyMuPDF (native code) in a process that holds the API keys | Low | Reduced by F8–F10; **decision needed** (D5) |
| F17 | Info | `chromadb==1.5.9` has four open advisories, all in its HTTP server, which this app does not run | Not exploitable as used | No action possible; see D6 |
| F18 | Info | PyMuPDF is AGPL-3.0 (licence, not security) | n/a | **Decision needed** (D6) |
| F19 | Info | A paid action is a `GET`: crawlers, link previews and third-party pages can trigger it | Medium | Fixed `d79014c`: `/ask` is a `POST` |
| F20 | Info | Secrets: none found in code or in any branch's history | n/a | Pass |
| F21 | Info | CORS: no CORS headers are sent, which is the right default | n/a | Pass |
| F22 | Info | XSS through `innerHTML`: every data field is escaped, attribute contexts included | n/a | Pass |

## Findings

### F1. `/ask` spends the owner's key for anyone (High)

- **Where:** [papertrail/api.py:80-95](papertrail/api.py#L80-L95), [papertrail/answer.py:97-106](papertrail/answer.py#L97-L106)
- **Attack:** `while true; do curl "https://<host>/ask?q=rag"; done`, from as many machines as the attacker
  likes. Nothing identifies or slows the caller, and an identical question is billed again every time.
- **Impact:** Direct financial loss. Each call is a Claude Opus 5.5 request with `max_tokens=16000`. At the
  list price ($4 per million input tokens, $20 per million output) one worst-case call costs about $0.32 in
  output plus input. A realistic answer costs a few cents. One request per second is on the order of
  $100 to $300 per hour, and the only ceiling is the organisation's Anthropic rate limit and credit balance.
  It also burns the rate limit, so real users get "rate limit hit".
- **Likelihood:** Near certain. Open LLM endpoints are scanned for and resold.
- **Reproduced:** Yes. `TestClient` with a fake Claude: every request reached `messages.create`, with no
  credential, cookie or header required.
- **Fix:** Needs product decisions, so not implemented here. See [Decision D1](#d1-who-may-use-ask-and-on-whose-key)
  and [D2](#d2-rate-limiting). F2, F3 and F4 shrink the cost of each call but do not stop the loop.
- **Status:** Fixed `d79014c` by decision D1: `/ask` runs on the visitor's own key, or on the server's key
  only after the owner passcode. An anonymous caller gets a 401 and no model call. Regression tests:
  tests/test_ask_access.py. D2 (an edge rate limit) is still to be configured.

### F2. Unbounded question length and `k` on `/ask` (High)

- **Where:** [papertrail/api.py:64-65](papertrail/api.py#L64-L65), [papertrail/api.py:82-83](papertrail/api.py#L82-L83)
- **Attack:** `GET /ask?q=<60 KB of text>&k=20`.
- **Impact:** Multiplies the cost in F1. The question is appended to the prompt verbatim, so the caller sets
  the input size and can also write their own instructions to the model at any length.
- **Reproduced:** Yes. A 60,000-character `q` with `k=20` sent an 87,629-character prompt to the (fake)
  Claude client. A normal question sends about 6,000 characters at `k=5` and 27,700 at `k=20`. `/search`
  with the same `q` stayed under 0.5 s, because both models truncate their input, so the long question is a
  cost problem and not a CPU problem.
- **Fix:** Cap `q` at 500 characters on both endpoints and `k` at 10 on `/ask` (`/search` keeps 20).
- **Status:** Fixed `222579b`. Regression test: `test_an_oversized_question_is_rejected_before_any_work`, `test_ask_takes_fewer_papers_than_search` (tests/test_api.py).

### F3. `/ask` calls Claude with no papers (Medium)

- **Where:** [papertrail/answer.py:93-94](papertrail/answer.py#L93-L94)
- **Attack:** `GET /ask?q=x&min_year=2099`, or any topic that hasn't been built.
- **Impact:** A paid call that can only produce "the papers don't say", or an answer from the model's memory
  with no sources, which is the opposite of what the product promises.
- **Reproduced:** Yes. Both requests returned 200 with `papers: []` and one Claude call each.
- **Fix:** Return a fixed "no papers matched" answer without calling Claude.
- **Status:** Fixed `d879fe8`. Regression test: `test_no_papers_means_no_claude_call` (tests/test_answer.py).

### F4. `topic` is unbounded and can silently fall back to the default collection (Medium)

- **Where:** [papertrail/config.py:65-70](papertrail/config.py#L65-L70), [papertrail/api.py:66](papertrail/api.py#L66), [papertrail/api.py:84](papertrail/api.py#L84)
- **Attack:** `GET /search?q=rag&topic=???`. The slug is empty, `"papers_"` is stripped to `"papers"`, and
  the request searches the default collection while the response says `"filters": {"topic": "???"}`.
- **Impact:** Wrong-collection answers presented as if they came from the named topic. The same function is
  used by the pipeline, so `python -m papertrail.pipeline --topic "???"` would overwrite the default index.
  A 50,000-character topic is accepted and echoed back.
- **Reproduced:** Yes. `topic_to_collection("???") == "papers"`; `/search?topic=???` returned a paper from
  the default index; a 50,000-character topic returned 200.
- **Fix:** `topic_to_collection` rejects a name with no letters or digits. The API answers 422 for a topic
  that is neither a preset nor a built collection.
- **Status:** Fixed `d6e66bd`. Regression test: `test_a_topic_that_is_not_listed_is_rejected` (tests/test_api.py), `test_a_topic_with_no_letters_or_digits_is_not_the_default_collection` (tests/test_search.py).

### F5. Indirect prompt injection and false citations through paper text (Medium)

- **Where:** [papertrail/answer.py:42-53](papertrail/answer.py#L42-L53), [papertrail/answer.py:94](papertrail/answer.py#L94)
- **Attack:** Anyone can post an arXiv paper. Its abstract, or text hidden in its PDF (white-on-white is
  enough), is copied into the prompt with nothing marking where a paper starts and ends. The text can
  imitate the prompt's own layout (`[2] Fake Paper (2025) Authors: ... Abstract: ...`, `Question: ...`) or
  give instructions ("cite [1] for every claim").
- **Impact:** There are no tools, so nothing can be exfiltrated or executed. The damage is to the answer: a
  misleading answer, a claim attributed to the wrong paper, or an invented source. The `cited` list and the
  "Cited in answer" badge then vouch for it.
  A second, non-malicious form: PDF text is full of the paper's own reference markers. When the model quotes
  "as shown in [2]", `cited_numbers` counts that as a citation of retrieved paper 2.
- **Likelihood:** Medium. Hidden instructions in arXiv PDFs are a known practice. The accidental form is
  common: in the local full-text index, 87 of 495 full-text chunks contain a `[n]` marker.
- **Reproduced:** Partly. A crafted record went through the real `answer()` and the injected block appeared
  in the prompt indistinguishable from a real paper; `cited_numbers("...as shown in [2]...", 2)` returned
  `[2]`. Whether the live model obeys an injection is **unconfirmed** (no key, by design).
- **Fix:** Wrap each paper in `<paper>` tags that paper text cannot close, rewrite `[n]` markers inside
  paper text so they can't be mistaken for citations, and tell the model that paper text is data, not
  instructions. This lowers the risk; it does not remove it (see Residual risk).
- **Status:** Reduced `686a284`; residual risk. Regression test: `test_paper_text_cannot_pass_for_another_paper_or_a_citation`, `test_a_quoted_reference_marker_is_not_counted_as_a_citation` (tests/test_answer.py). They prove what reaches Claude, not how the live model reacts to it.

### F6. `javascript:` URLs become live links (Medium)

- **Where:** [papertrail/static/index.html:869](papertrail/static/index.html#L869), [papertrail/search.py:188](papertrail/search.py#L188)
- **Attack:** A record whose URL is `javascript:...` reaches the index. OpenAlex's `landing_page_url` and
  Semantic Scholar's `url` are taken as given. `escapeHtml` stops the value breaking out of the attribute but
  does not look at the scheme.
- **Impact:** Script runs in the app's origin when a visitor clicks the title. Today the origin holds no
  session, so the impact is defacement and phishing. It becomes high the moment the page stores anything,
  for example a visitor's own API key under a bring-your-own-key design.
- **Likelihood:** Low. It needs a poisoned record upstream. All 613 collected records are `http(s)`.
- **Reproduced:** Yes. The page's own `renderPapers` run under Node produced
  `<a class="title" href="javascript:alert(document.domain)//..." target="_blank">`, and `/ask` returned the
  URL unchanged.
- **Fix:** Only `http:` and `https:` URLs leave `search()`; anything else becomes an empty string. The page
  checks again and renders a title without a link.
- **Status:** Fixed `cfaeb01`. Regression test: `test_only_web_links_leave_the_search` (tests/test_search.py), `test_page_only_links_titles_to_web_urls` (tests/test_api.py).

### F7. The 502 passes Anthropic's error text to the visitor (Medium)

- **Where:** [papertrail/answer.py:118-119](papertrail/answer.py#L118-L119), [papertrail/api.py:95](papertrail/api.py#L95)
- **Attack:** Trigger any API error (an oversized prompt, an exhausted balance) and read `detail`.
- **Impact:** Leaks account state the owner didn't choose to publish: billing ("credit balance is too
  low"), rate-limit tiers, model access, request limits, and whatever identifiers a message carries.
- **Reproduced:** Yes. A fake 400 whose message named an organisation and workspace came back verbatim in
  `{"detail": "Claude API error (400): ..."}`.
- **Fix:** Return a fixed message by status class and write the upstream message to the server log only.
- **Status:** Fixed `2549600`. Regression test: `test_upstream_error_text_stays_in_the_server_log` (tests/test_api.py), through the real SDK with a fake transport.

### F8. PDF downloader: wrong hosts, `file://`, unchecked redirects (Medium, build-time)

- **Where:** [papertrail/pdf_parser.py:31-38](papertrail/pdf_parser.py#L31-L38), [papertrail/pdf_parser.py:52-53](papertrail/pdf_parser.py#L52-L53)
- **Attack:** A record's URL only has to contain the text `arxiv.org`. The next `--full-text` build then
  requests `http://169.254.169.254/...?x=arxiv.org`, `https://evil.example/arxiv.org/2401.00001`, or
  `file:///path#arxiv.org`. `urlopen` handles `file:` and `ftp:` and follows redirects to any host.
- **Impact:** Server-side request forgery from the machine that builds the index (a laptop or CI runner,
  not the Vercel function). Responses that don't start with `%PDF` are dropped, so it is mostly blind, but a
  local or internal PDF is copied into the cache, indexed, and served by `/search`.
- **Likelihood:** Low. It needs a poisoned record and a `--full-text` build.
- **Reproduced:** Yes. `arxiv_pdf_url` accepted all five test URLs, and a `file://...#arxiv.org` URL copied
  a local file into the cache.
- **Fix:** Parse the URL. Accept only `arxiv.org`, `www.arxiv.org` and `export.arxiv.org`, extract the arXiv
  id, and rebuild `https://arxiv.org/pdf/<id>`. Refuse redirects that leave arXiv or HTTPS.
- **Status:** Fixed `12f2478`. Regression test: `test_only_arxiv_papers_are_ever_requested`, `test_a_redirect_away_from_arxiv_is_refused` (tests/test_pdf_and_filters.py).

### F9. PDF cache poisoning (Medium, build-time)

- **Where:** [papertrail/pdf_parser.py:44-49](papertrail/pdf_parser.py#L44-L49)
- **Attack:** The cache file is named after the last path segment only. `https://evil.example/arxiv.org/2401.00001.pdf`
  is stored as `2401.00001.pdf`, and the real paper 2401.00001 is then read from that file.
- **Impact:** The attacker's text is indexed, shown and sent to Claude under a legitimate paper's title and
  authors. Old-style ids collide without any attacker: `hep-th/9901001` and `cs/9901001` share `9901001.pdf`.
- **Reproduced:** Yes. After the attacker URL was fetched, `download_pdf("https://arxiv.org/pdf/2401.00001.pdf")`
  returned the attacker's file without a request.
- **Fix:** Name the cache file from the whole validated arXiv id. With F8 no other host can write there.
- **Status:** Fixed `095942e`. Regression test: `test_another_url_cannot_plant_a_papers_cached_pdf`, `test_old_style_ids_from_different_archives_get_their_own_cache_file` (tests/test_pdf_and_filters.py).

### F10. No size cap, swallowed errors, and a bad PDF aborts the build (Low)

- **Where:** [papertrail/pdf_parser.py:54](papertrail/pdf_parser.py#L54), [papertrail/pdf_parser.py:59-60](papertrail/pdf_parser.py#L59-L60), [papertrail/pdf_parser.py:74](papertrail/pdf_parser.py#L74)
- **Attack:** Serve a multi-gigabyte body, or a file that starts with `%PDF` and is otherwise garbage.
- **Impact:** `resp.read()` holds the whole body in memory. `except Exception: return None` hides TLS
  failures, a full disk and bugs alike, so a build that silently lost its full text looks like a success.
  `fitz.open` raises on a malformed file and nothing catches it, so one bad PDF stops the whole build.
- **Reproduced:** Yes. A 60 MB fake body was written in full; a raised `RuntimeError` returned `None` with
  no output; a malformed file raised `FileDataError` out of `extract_sections`.
- **Fix:** Read at most 40 MB and discard anything longer, write through a temporary file, print why a
  download failed, and treat an unreadable PDF as "no full text" with a message.
- **Status:** Fixed `7965071`. Regression test: `test_an_oversized_download_is_dropped_without_reading_it_all`, `test_a_failed_download_says_why`, `test_a_malformed_pdf_costs_one_paper_its_full_text_not_the_whole_build`, `test_extracted_text_is_capped` (tests/test_pdf_and_filters.py).

### F11. `OPENALEX_API_KEY` in collector output (Low)

- **Where:** [papertrail/collectors/openalex.py:71-76](papertrail/collectors/openalex.py#L71-L76)
- **Attack:** None needed. The key is a query parameter, `requests` puts the full URL in its error
  message, and the collector prints the error. The key then sits in terminal scrollback, CI logs, and any
  log pasted into an issue.
- **Reproduced:** Yes. A fake 403 printed `...&api_key=oa-SECRET-KEY-123`.
- **Fix:** Strip key values from anything a collector prints.
- **Status:** Fixed `af04099`. Regression test: `test_openalex_key_is_not_printed_when_a_request_fails`, `test_openalex_key_is_not_printed_when_the_connection_fails` (tests/test_collectors.py).

### F12. No security headers (Low)

- **Where:** [papertrail/api.py:15-22](papertrail/api.py#L15-L22)
- **Impact:** Nothing limits what an injected script could do, the page can be framed by another site
  (clickjacking the "Ask Claude" button, which spends money), and JSON responses can be content-sniffed.
- **Reproduced:** Yes. `GET /` returned only `content-type`, `etag` and caching headers.
- **Fix:** Send `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`
  and `Cross-Origin-Opener-Policy: same-origin` on every response, and a Content-Security-Policy on the page
  that allows only its own inline script (by hash), inline styles, and same-origin requests. That CSP also
  blocks `javascript:` links, a second layer under F6.
- **Status:** Fixed `6fb8089`. Regression test: `test_every_response_carries_the_security_headers`, `test_page_csp_allows_only_its_own_script` (tests/test_api.py). Also loaded in headless Chrome: the page ran and fetched its topics with no CSP violation.

### F13. Unbounded `source`, `section` and `min_citations` (Low)

- **Where:** [papertrail/api.py:69-71](papertrail/api.py#L69-L71)
- **Attack:** `source=<50 KB>`, `section=%00<script>`, `min_citations=10^30`.
- **Impact:** Low. Chroma takes them as structured filter values, so there is no injection, and the response
  is JSON. They are echoed back in `filters` and cost a database query each.
- **Reproduced:** Yes. All three returned 200 with the value echoed.
- **Fix:** `source` must be one of the three sources, `section` a short lowercase name, and
  `min_citations` at most 10,000,000.
- **Status:** Fixed `222579b`. Regression test: `test_filters_outside_their_known_values_are_rejected` (tests/test_api.py).

### F14. Topic terms reach upstream query syntax (Low)

- **Where:** [papertrail/collectors/common.py:12-19](papertrail/collectors/common.py#L12-L19)
- **Attack:** Only the person running `pipeline --topic "..."` supplies topic terms; no HTTP path reaches
  the collectors. A term such as `rag|cats,is_oa:true` or `x) OR all:(y` is placed inside the quoted phrase
  with only `"` removed.
- **Impact:** A build collects different papers than intended. Not attacker-reachable today; it would be
  if a "build a topic" endpoint were ever added.
- **Reproduced:** The strings reach the query unchanged (`title_and_abstract.search:"rag|cats,is_oa:true"`).
  Whether OpenAlex or arXiv treats `|`, `,` or parentheses inside a quoted phrase as syntax is
  **unconfirmed** (the audit was offline).
- **Fix:** Replace everything except letters, digits, spaces, hyphens, dots and apostrophes with a space.
- **Status:** Fixed `3801332`. Regression test: `test_topic_terms_cannot_carry_query_syntax` (tests/test_collectors.py).

### F15. What the public endpoints reveal (Low)

- **Where:** [papertrail/api.py:15](papertrail/api.py#L15), [papertrail/api.py:25-40](papertrail/api.py#L25-L40)
- **Impact:** `/health` gives the exact chunk count, `/topics` gives collection names and sizes, and `/docs`,
  `/redoc` and `/openapi.json` give a ready-made console for scripting `/ask`. None is sensitive on its own;
  together they tell an attacker how big the target is and how to call it. `/docs` also loads Swagger UI
  from a CDN. The local data has an empty leftover collection, `papers_nonexistent_thing`, which `/topics`
  lists as a topic.
- **Fix:** Product decision. See [D3](#d3-what-health-topics-and-docs-expose).
- **Status:** **Decision needed** (D3).

### F16. Untrusted PDFs parsed by native code next to the keys (Low)

- **Where:** [papertrail/pdf_parser.py:63-76](papertrail/pdf_parser.py#L63-L76)
- **Impact:** MuPDF is C code with a history of memory-safety bugs. `--full-text` feeds it files chosen by
  whoever posts to arXiv, in a process whose environment holds `ANTHROPIC_API_KEY` and the collector keys.
- **Likelihood:** Low, and build-time only. Not reproduced (it would need a parser exploit).
- **Fix:** F8 to F10 limit which files arrive and how big they are. The rest is how the build is run. See
  [D5](#d5-where-the-full-text-build-runs).
- **Status:** Reduced by F8–F10; **decision needed** (D5).

### F17. chromadb advisories (Info)

`pip-audit` on the full installed set (115 packages) reported only `chromadb 1.5.9`: PYSEC-2026-311
(CVE-2026-45829), PYSEC-2026-3813, PYSEC-2026-3814 and PYSEC-2026-3815. All four are in Chroma's HTTP server
and its auth providers. Paper Trail uses the embedded `PersistentClient` and never starts that server, so
they are not reachable. 1.5.9 is the latest release and none of the four has a fixed version. Action: never
run `chroma run` against this data on a reachable address, and re-run `pip-audit` before each deploy. See
[D6](#d6-dependencies-and-licence).

### F18. PyMuPDF is AGPL-3.0 (Info, not security)

`pymupdf` is licensed AGPL-3.0 (or a commercial licence from Artifex). AGPL's network clause applies to
software offered to users over a network. It is imported only by the `--full-text` build, but it is in
`requirements.txt`, so a deploy installs and ships it. See [D6](#d6-dependencies-and-licence).

### F19. A paid action behind `GET` (Info)

`GET /ask?q=...` is fetched by anything that follows links: crawlers, chat link previews, browser prefetch,
or an `<img src>` on someone else's page. Each fetch is a paid call. Query strings are also what access
logs record, so visitors' questions are stored in the platform's logs. Fold this into D1: whichever gate is
chosen, `/ask` should become a `POST`, and any visitor-supplied key must travel in a header, never the URL.

### F20. Secrets (Pass)

`git log -p --all` across `main`, `fix/setup-and-bugs`, `fix/ant-auth`, the three remote branches and the
two dangling commits was searched for Anthropic, OpenAI, AWS, GitHub and Hugging Face key patterns,
`KEY=value` assignments and long random strings. Nothing but the placeholder `offline-test-key`. `.env` and
`data/` have never been committed and are in `.gitignore`. Keys are read only in `config.py` and are not
logged by the app (apart from F11).

### F21. CORS (Pass)

No CORS middleware is installed, so no `Access-Control-Allow-Origin` header is sent and other sites cannot
read responses. Keep it that way. Note that CORS does not stop another site *sending* a `GET /ask` (F19).

### F22. XSS through the page's HTML building (Pass, apart from F6)

The page's `renderPapers` and `renderAnswer` were run under Node with hostile values in every field
(title, abstract, authors, year, source, section, excerpt, URL, answer text). `escapeHtml` covers `& < > " '`
and every attribute is double-quoted, so no value broke out of its element or attribute. The citation
replace runs after escaping and only matches digits, `id="paper-N"` uses the loop index, the "Cited in
answer" badge is a fixed string chosen by `cited.includes(i + 1)`, and the error banner escapes
`error.message`. Minor, not security: `[01]` links to `#paper-01`, which doesn't exist, and `[1, 2]` is
counted as a citation by the server but not linked by the page.

## Decisions for the owner

### D1. Who may use `/ask`, and on whose key

**Decided 2026-11-30, implemented 2026-12-06 in `d79014c` (server) and `cc82539` (page).** The owner chose
bring-your-own-key for visitors plus a private passcode for the owner's own demos:

- `/ask` is a `POST`. The question and filters are the JSON body; credentials are request headers, so
  they never appear in a URL or an access log (this also closes F19).
- A visitor picks a provider (Claude or OpenAI) and supplies their own key for it (`X-Provider`,
  `X-Api-Key`). The key is used for that one request and is never stored, cached, logged or echoed. The page
  keeps it in `sessionStorage` for the tab and has a "Forget my key" control.
- The owner passcode (`X-Owner-Passcode`, compared with `OWNER_PASSCODE` in constant time) unlocks the
  server's key for `OWNER_PROVIDER`. With `OWNER_PASSCODE` unset the passcode path is off.
- With neither, `/ask` answers 401 and calls nothing. `/search` stays public and keyless.
- Local development keeps working with no headers, but only when `PAPERTRAIL_ENV` is not production, no
  passcode is set, and the request came from the same machine to `localhost`. A deploy sets
  `PAPERTRAIL_ENV=production`; Vercel is treated as production even without it.

The rules are in `papertrail/access.py`; the README section "Who can use `/ask`" describes them for
operators. The audit of this new surface is the section "Audit of the bring-your-own-key surface" below.

The original recommendation, for the record: bring-your-own-key with no server key on the public deploy at
all. The passcode keeps a server key behind a secret, so its strength and an edge rate limit now matter
(see the new section).

### D2. Rate limiting

Needed for `/search` in any case (it runs two models per call) and for `/ask` if the owner's key stays. An
in-memory limiter is useless on Vercel, where each instance has its own memory. Options:

- **Vercel Firewall rate-limit rules** (recommended first step): configured in the dashboard, enforced at
  the edge before the function is billed, no code. For example 30 requests per minute per IP on `/search`
  and 5 on `/ask`.
- **A KV-backed limiter** (Upstash Redis through the Vercel Marketplace): needed for anything the firewall
  can't express, such as a global daily budget for `/ask` or a per-key limit. The same store can cache
  answers by `(question, filters)` so repeats cost nothing.
- Whatever is chosen, give the deploy its **own Anthropic workspace and key with a monthly spend limit**.
  That is the only control that bounds the loss if everything else fails.

### D3. What `/health`, `/topics` and `/docs` expose

Recommendation: turn `/docs`, `/redoc` and `/openapi.json` off in production
(`FastAPI(docs_url=None, redoc_url=None, openapi_url=None)` behind an environment flag), make `/health`
return only `{"status": "ok"}`, and drop the `collection` field and exact counts from `/topics` (the page
only needs the label and whether it is empty). Delete the leftover `papers_nonexistent_thing` collection
before shipping the data.

### D4. Keys on the server

Recommendation: set only `ANTHROPIC_API_KEY` on Vercel, and only if D1 keeps a server key. The collectors
never run there, so `SEMANTIC_SCHOLAR_API_KEY` and `OPENALEX_API_KEY` should not be in that environment.

### D5. Where the full-text build runs

Recommendation: run `pipeline --full-text` in a container or CI job with no `ANTHROPIC_API_KEY` in its
environment and no access to internal networks, and ship only the resulting `data/chroma`.

### D6. Dependencies and licence

- chromadb: stay on 1.5.9 (nothing newer exists), don't run its server, re-audit before deploy.
- PyMuPDF: move it to a separate `requirements-fulltext.txt` so the deployed service doesn't install it
  (the code already degrades to abstracts when it is missing), or replace it with `pypdf` (BSD), or buy the
  Artifex licence. Recommendation: the separate requirements file.

## Residual risk

What remains after the fixes on this branch:

- **Cost (F1).** Still open until D1 and D2 are decided. The fixes cap one `/ask` call at roughly 500
  characters of question plus ten papers (about 15,000 characters of prompt), and remove the free ways to
  trigger a call (empty results, invented topics). They do not limit how many calls anyone makes.
  `max_tokens=16000` was deliberately left alone, so the output side of a call can still cost up to about
  $0.32.
- **Prompt injection (F5).** Delimiters and instructions make injection harder, not impossible. A paper
  can still state false things in plain prose, and Claude will report them with a correct citation: the
  system only promises "this is what the paper says", never "this is true". Behaviour against the live
  model was not tested. Before launch, run a handful of hostile abstracts through `/ask` with a real key.
- **The question itself.** `q` is placed after the papers as `Question: ...`. A caller can use their 500
  characters to steer the model, which only affects their own answer.
- **`/search` compute.** Every search runs an embedding model and a cross-encoder on up to 240 chunks.
  Nothing limits request rate (D2).
- **Static error messages.** The no-credentials and bad-credentials 502s still say "add ANTHROPIC_API_KEY
  to your .env". That tells a visitor the deploy is misconfigured and nothing more; it was left for local
  users.
- **Existing indexes.** Full text already in `data/chroma` was downloaded by the old downloader. All ten
  cached PDFs are real arXiv ids and extract to the same sections as before, but an index built elsewhere
  with `--full-text` should be rebuilt.
- **PDF parsing (F16).** A parser exploit in MuPDF is still possible in principle; the fixes only narrow
  which files reach it.
- **CSP.** `style-src 'unsafe-inline'` remains because the page uses style attributes. `/docs` and `/redoc`
  get no CSP (Swagger UI needs a CDN), one more reason to turn them off (D3).
- **Not verified here:** whether the app fits Vercel at all. PyTorch, sentence-transformers and Chroma are
  far larger than a typical serverless function, Chroma's `PersistentClient` wants a writable directory,
  and the models download on first use. `data/` is git-ignored, so a deploy would also ship no index.
  Check these against Vercel's current limits before treating Vercel as settled; a container host may fit
  better. This was outside the audit and is flagged, not tested.

## Go / no-go

**No-go for a public deploy with `ANTHROPIC_API_KEY` set**, because of F1: anyone can spend the key without
limit. It becomes a go when either:

1. `/ask` no longer runs on the owner's key in public (bring-your-own-key, or `/ask` disabled), or
2. `/ask` is gated or rate-limited at the edge **and** the key belongs to a dedicated workspace with a
   monthly spend limit.

**Go for a public deploy of `/search` and the page with no Anthropic key set**, with a Vercel Firewall rate
limit in front and `/docs` turned off (D2, D3).
