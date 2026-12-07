# Implementation notes for version 1

Companion to `BUILD_PLAN.md`. It records the scope of this build, the data contract between the Python job and the page, the gates, the reuse audit, and every decision that fills a gap in the plan. Prose here follows the plan's rule: no contractions.

## Scope of this build

In scope, built and checked locally on branch `feat/news-site-v1`:

- Phase 1 (fetchers), Phase 2 (dedup and storage), Phase 3 (Claude filter and summary), Phase 4 (page), Phase 4b tier 1 (word search), Phase 5 (workflow file).
- Phase 6 step 3: the Haiku 5.5 and Sonnet 5.5 comparison on the newest 100 real items (the first production request), written to `docs/MODEL_COMPARISON.md`. The choice of model is Jin's. A comparison on one day of production items can be repeated after launch with `python -m news.compare_models --since-hours 24`.
- A local deployment for review: `python -m news.serve` builds `_site/` and serves it on localhost.

Out of scope (needs GitHub admin rights, a push, or 24 hours of scheduled runs):

- Phase 0 settings (Pages source, Actions write permission), the first deploy, and the Phase 5 and Phase 6 checks that need runs inside GitHub Actions.
- Phase 4b tier 2 (meaning search). The plan's default is to launch without it.
- Lean Zulip live access (no bot credentials). The fetcher exists, is disabled, and is tested on a synthetic fixture shaped like the Zulip API docs.
- X, LinkedIn, Threads and Reddit, as the plan says.

The plan asks for a commit at the end of each phase. The implement workflow leaves all changes uncommitted for review instead; commits happen after Jin approves.

## Repository layout as built

```
.github/workflows/update.yml   hourly schedule, run, commit to the data branch when data changed, deploy Pages
.github/scripts/data_branch.sh check out the data branch as a worktree; commit and push to it (decision D30)
config/sources.yaml            sources, keywords, Claude settings (Jin edits this)
config/search_synonyms.yaml    synonym groups for search (Jin edits this)
news/                          Python package
  config.py   net.py    util.py   keywords.py
  sources/    arxiv.py  arxiv_rss.py  feed.py  github_releases.py  hackernews.py  hf_papers.py  zulip.py
  fetch.py    dedup.py  store.py  claude.py  feed_xml.py  run.py  serve.py  compare_models.py
schema/news.schema.json        item schema, checked before every write
data/                          news.json, seen.json, meta.json, search.json, feed.xml, archive/YYYY-MM.json
                               git-ignored on main; the workflow keeps these on the data branch (D30)
                               http_cache.json is never committed (see decision D3)
site/                          index.html style.css app.js search.js search-core.js search-worker.js logo.svg logo-footer.svg
site/vendor/minisearch.js      MiniSearch 7.2.0 UMD build, copied in
site/fonts/                    Manrope and Poppins woff2, self-hosted (decision D2)
tests/                         pytest on saved fixtures; node tests for search
```

## Data contract (Python job writes, page reads)

The Pages artifact is `site/`, plus `news.json`, `hidden.json`, `meta.json` and `search.json` copied to `_site/data/`, plus `feed.xml` copied to `_site/feed.xml`. In the workflow these come from the `data` branch (D30). The page fetches relative URLs `data/news.json`, `data/meta.json`, `data/search.json`, and `data/hidden.json` only when the reader asks to see filtered-out items.

### Item (news.json, archive files)

```json
{
  "id": "arxiv:2611.01234",
  "type": "paper",
  "source": "arXiv",
  "source_id": "arxiv-api",
  "title": "...",
  "url": "https://arxiv.org/abs/2611.01234",
  "authors": ["..."],
  "published": "2026-11-22T01:00:00Z",
  "fetched": "2026-11-22T03:17:00Z",
  "source_text": "first 600 characters (300 for social posts)",
  "summary": null,
  "score": null,
  "relevant": null
}
```

- `type` is one of `paper`, `lean`, `news`, `blog`, `social`.
- `summary` (at most 160 characters), `score` (1 to 5) and `relevant` (true or false) are null until Claude has judged the item.
- Additions to the plan's schema: `source_id` (the key in `config/sources.yaml`, so an item can be traced to its source entry) and `relevant` (Phase 3 says every item gets it).
- `hidden: true` (optional) marks an item Claude judged off topic from a source that is not trusted (D33).
- `group` (optional, in news.json only) is the id of the lead of the item's group of related items; items with the same `group` show as one entry (D47). It is worked out on every run, never stored in the archive.

### news.json

`{"version": 1, "updated": "<ISO time>", "items": [Item, ...]}`, newest `published` first, hidden items left out. It holds the newest 300 entries: a group of related items counts as one entry, placed by its newest item, and brings all its items (D47).

### hidden.json

The same shape as news.json, holding the newest 300 hidden items (D33).

### archive/YYYY-MM.json

`{"version": 1, "month": "2026-11", "items": [Item, ...]}`, by month of `published`, never trimmed.

### search.json

```json
{
  "version": 1,
  "fields": ["id", "type", "source", "title", "url", "published", "text", "authors", "source_id", "group"],
  "rows": [["arxiv:2611.01234", "paper", "arXiv", "...", "https://...", "2026-11-22T01:00:00Z", "first 300 characters of summary or source_text", "Author One, Author Two", "arxiv-api", ""]],
  "synonyms": [["atp", "automated theorem proving"], ["coq", "rocq"]]
}
```

Rows are arrays to keep the file small. Hidden items are left out. `authors` is added to the plan's list because the plan boosts authors in search; `source_id` is added for the source filter (D29). `group` is the lead's id for an item in a group of related items, otherwise empty (D47).

### meta.json

```json
{
  "version": 1,
  "last_run": "2026-11-23T03:17:00Z",
  "duration_seconds": 12.3,
  "counts": {"items_in_news": 120, "items_in_hidden": 40, "new_kept": 4, "new_rejected": 30, "new_hidden": 2, "archive_total": 800},
  "sources": [
    {"id": "xena", "name": "Xena (Kevin Buzzard)", "type": "blog", "enabled": true,
     "status": "ok | not_modified | skipped | error", "http_status": 200,
     "fetched": 10, "new": 1, "kept": 1, "error": null, "last_fetch": "<ISO time>"}
  ],
  "errors": [{"source": "xena", "error": "..."}],
  "claude": {"enabled": false, "model": null, "route": null, "input_tokens": 0, "output_tokens": 0, "items_sent": 0, "refusals": []}
}
```

`counts.items_in_news` counts items, not entries: since D47 it can pass 300, because news.json holds 300 entries and a group of related items brings all its items.

## Pipeline behaviour

1. Load `config/sources.yaml`. A source runs when it is enabled and due (`every: 1h | 6h | daily`; `daily` means once per US Eastern calendar day). Due times and the HTTP validators live in `data/http_cache.json`.
2. Each fetcher uses a 20 second timeout, two retries, `If-None-Match` and `If-Modified-Since`, and the User-Agent `baif-news-bot/1.0 (+https://github.com/Beneficial-AI-Foundation/ai-formalization-news)`. A 304 means no new items.
3. Dedup: normalise the URL (lower-case host, drop `utm_*` and fragments, arXiv to `abs/<id>` without version), build `id` (`arxiv:<id>` for arXiv, `zulip:<host>/<message id>` for a Zulip message (D46), otherwise `u:` plus the first 16 hex digits of the SHA-1 of the normalised URL). Drop an item whose id is in `seen.json` or whose normalised title matches a kept item from the last 7 days.
4. Keyword filter for sources with `filter: keywords`: case-insensitive whole-phrase match on title and text, spaces or hyphens between words optional ("Lean 4" matches "Lean4"), plural endings allowed, "isation" treated as "ization".
5. Claude step when `USE_CLAUDE` is on and a key exists (decision D6 for ordering). Items judged off topic are hidden, unless their source is trusted (D28, D33). Items that could not be judged (API error, more than 100 waiting) are kept with null fields and retried on later runs while they are less than 3 days old.
6. Every item that reaches a final decision (kept, or rejected by keyword or Claude) is added to `seen.json`. Hacker News stories under 5 points are not marked seen, so they can qualify later (the fetcher looks back 48 hours each run).
7. Group related items (D47), then write news.json, hidden.json, archive files, search.json, meta.json and `feed.xml` (Atom, newest 50 entries; a group of related items is one entry) into the data directory after schema validation. A failing source records an error and the others still save.

## Stop conditions

Done when every gate below passes or its failure is recorded, the local site runs, and the model comparison is written down with a recommendation.

## Gates

| Gate | Command or check |
| --- | --- |
| Offline tests | `.venv/bin/pytest -q` with network blocked (fixtures only) |
| Search tests | `node --test 'tests/js/*.test.mjs'` (isabell, formalisation, lean4, synonyms, type filter, any-word fallback); Node 23 does not accept a directory |
| Dry run | `python -m news.fetch --dry-run` prints at least one item per enabled source, or the failure is recorded |
| Idempotence | two `python -m news.run` in a row; the second adds zero items |
| Broken fixture | test: one source returns garbage, it reports an error, the others save |
| Claude | with a key: every new item gets `relevant`, `type`, summary of at most 160 characters, unless Claude refuses it (then it is recorded and kept with the source text only); tokens logged |
| Page | 400 px and 1440 px screenshots; focus visible; text contrast at least 4.5:1; no request to another origin |
| Search scale | 20,000 generated items: an item older than the newest 300 is found; search file under 4 MB gzipped; results under 200 ms with 4x CPU slowdown in headless Chrome |
| Workflow | YAML parses; steps reviewed by hand (no Actions run possible before a push) |

## Reuse audit

The repository was empty apart from a README, so there is no in-project analog for anything. Library choices:

| Need | Choice | Classification |
| --- | --- | --- |
| RSS and Atom parsing, including arXiv API Atom | `feedparser` | REUSE-AS-IS |
| HTTP with timeout and retries | `requests` with `urllib3.Retry` | REUSE-AS-IS |
| YAML config | `PyYAML` | REUSE-AS-IS |
| Schema check | `jsonschema` | REUSE-AS-IS |
| Claude structured output | `anthropic` SDK `messages.parse` with a Pydantic model | REUSE-AS-IS |
| Browser search | MiniSearch 7.2.0, vendored | REUSE-AS-IS |
| Atom feed writer | small writer on `xml.etree.ElementTree` | JUSTIFY-FORK: one function; a dependency such as `feedgen` adds lxml for 40 lines of output |
| Local server | `http.server` from the standard library | REUSE-AS-IS |

## Decisions that fill gaps in the plan

- **D1. Phase 0 placeholder.** Not built separately; `update.yml` is a superset of the minimal deploy workflow.
- **D2. Fonts.** The plan says to load Manrope and Poppins from Google Fonts, but Phase 4b requires that the network panel shows no request to another site. Both hold only if the fonts are self-hosted, so the woff2 files (SIL Open Font License) are copied into `site/fonts/`.
- **D3. HTTP cache persistence.** `http_cache.json` (validators and last fetch times) changes on most runs. Committing it would make a commit every hour even when nothing is new, which breaks "a run with nothing new makes no commit". It is git-ignored and carried between runs with `actions/cache`, keyed to the branch and to the hash of `seen.json` on the data branch, and saved only after the data commit is pushed. So validators are never reused with data they do not belong to: if a push fails, the next run fetches the same items again. If the cache is lost, the next run refetches everything and dedup drops the repeats.
- **D4. What counts as a data change.** The workflow commits when any data file other than `meta.json` changed (including `feed.xml` and new archive files). `meta.json` is committed only together with such a change, and is always deployed.
- **D5. Type from Claude.** Claude's `type` replaces the source's type, except that social posts stay `social`, so the Social button always holds every post.
- **D6. Keyword filter before Claude.** Sources marked `filter: keywords` pass the keyword filter first, then Claude judges what remains. This keeps high-volume feeds (Simon Willison, Tao) cheap. Claude cannot rescue an item the keywords missed.
- **D7. Source settings not fixed by the plan.** Hugging Face Daily Papers uses `filter: keywords` (it is a broad AI feed of about 20 papers a day). Import AI was first enabled with `filter: none` (a recommended addition) and switched off on 23 Nov 2026 by Jin's decision, because the Claude step drops every issue as general AI news. arXiv RSS (cs.LO and cs.PL) uses `filter: keywords`; the arXiv API query already filters by abstract. Agda and Rocq GitHub releases start disabled, as "the rest" in the plan.
- **D8. Default keywords.** The plan's list plus "theorem proving", which the plan's own arXiv query uses and which "theorem prover" does not match.
- **D9. Match meaning switch.** Tier 2 is not built, so the switch is not shown. The markup for it is kept in a comment in `index.html`.
- **D10. Sonnet refusal fallback.** When the model setting is a Sonnet 5.5 or Opus 5.5 model, the request adds the server-side refusal fallback (`fallbacks: "default"`). Haiku 5.5 has none, so the plan's one-at-a-time retry applies.
- **D11. Licence.** MIT, as in most BAIF tool repositories; confirmed by Jin on 23 Nov 2026.
- **D12. Intake limits.** Some feeds return their whole history (the Archive of Formal Proofs feed has 1,060 entries). Each fetch keeps only items published in the last 30 days (`max_age_days`, a per-source setting). There is no count cap: a cap applied before dedup would hide the same overflow items on every later run.
- **D13. arXiv API timeout.** 60 seconds for the arXiv API source (one call timed out at 30 seconds while building); every other source keeps the plan's 20 seconds.
- **D14. arXiv RSS announcements.** Only `new` and `cross` items are kept; `replace` items are revisions of older papers.
- **D15. Fixtures.** The live arXiv RSS feed was empty at the weekend, so `tests/fixtures/arxiv-rss.xml` is built in the feed's item format from five real papers; the real empty response is kept as `arxiv-rss-weekend.xml`. `lean-zulip.json` is synthetic. See `tests/fixtures/README.md`.
- **D16. Page details beyond the sketch.** Typo tolerance only for words of 5 or more letters (so "lean" does not find "mean"); numbers match exactly; a short stop-word list; at most 500 search results returned, 50 shown at a time; a skip link, a "Clear search" button and a visible "Subscribe (RSS)" link to the Atom feed (relabelled from "Subscribe (Atom)" at Jin's request, because "RSS" is the better-known name); side-column headings are `h2` for heading order; a same-origin Content-Security-Policy. Social posts without a Claude summary show only their title (the opening words of the post), because the text under it would repeat it.
- **D17. Review notes.** `notes/` (where the review tooling saves critiques) is git-ignored.
- **D18. Claude call.** The plan names `client.messages.parse` with a Pydantic model. In the SDK that method validates the reply text inside the call, so a refusal written in prose or a reply cut off at `max_tokens` raises before `stop_reason` can be checked. The job therefore calls `messages.create` with the same JSON schema in `output_config.format`, checks `stop_reason`, and then validates the text with the Pydantic model. A judgement counts only if its id was in the request that returned it.
- **D19. Time budgets.** HTTP retries back off 1 s and 2 s and ignore `Retry-After`. No new source starts after 150 s, and Hacker News stops its keyword searches at the same point. Claude calls time out after 120 s with one retry, and no new call starts after 120 s. Anything skipped waits for the next run. The workflow timeout is 15 minutes, up from the plan's 10, so these limits always leave time to save and deploy.
- **D20. Workflow checkout and push.** The job checks out the head of `main`, not the triggering commit, so a run that waited in the concurrency queue deploys the newest code, and fetches the `data` branch fresh, so it starts from the data the previous run pushed. A rejected push is retried up to three times, each time after replaying the data commit on top of the branch (an edit by hand during the run is kept); a conflict or a failed push fails the job loudly.
- **D21. Title duplicates and Claude.** A title is recorded for dedup only when its item is finally kept. With Claude on, a new item whose title matches an item still waiting for Claude is held in `seen.json` (`alts`) instead of being dropped. If Claude rejects the first copy, the held copy is released for judging; if Claude keeps it, the held copy is discarded as a duplicate.
- **D22. Refusals.** An item Claude refuses to judge is recorded in `seen.json` (`refused`) and never sent again. It stays on the page with its source text (the keyword filter only).
- **D23. Daily sources.** `every: daily` means the first run at or after 01:00 US Eastern, an hour after arXiv's midnight update, to avoid racing it.
- **D24. Malformed items.** Links are normalised and each item is checked against the schema inside its source's guarded stage. A malformed item is skipped and counted in that source's `warning` in `meta.json`; it never stops the run.
- **D25. Zulip links.** URL normalisation keeps `#narrow/...` fragments on `*.zulipchat.com`, because Zulip addresses messages in the fragment.
- **D26. Site builder.** `python -m news.serve` refuses to replace the repository, `site/`, `data/`, anything that contains them or sits inside them, symbolic links, and any non-empty directory without its build marker.
- **D27. Decisions recorded on 23 Nov 2026.** Model: Claude Haiku 5.5 at effort `low`. The repository was made public. The locally generated data is not committed; the first workflow run builds it (on the `data` branch, D30).
- **D28. Trusted sources.** A per-source `trusted: true` (Jin's decision, 23 Nov 2026, after the model comparison) marks sources that are on topic by design: Xena, the Lean community blog, Lean 4 releases, the Archive of Formal Proofs, Lean FRO on Bluesky, Rocq Discourse, and Lean Zulip when switched on. Claude still judges their items in the same request (summary, type, score), but an item judged not relevant is kept with `relevant: false` instead of being dropped. Hashtag feeds, broad blogs and the arXiv query stay untrusted.
- **D29. Filter by source** (asked by Jin on 23 Nov 2026, beyond the plan). Each source in the Sources column is a button showing its type and the number of its items in the latest news. Choosing one shows only that source's items, highlights it and greys out the others; choosing it again, or "Show all sources" in the bar above the list, clears it. The source name on each item does the same, which matters on phones, where the column sits below the list. The filter combines with the type buttons and with search (search rows carry `source_id`), and lives in the URL (`?source=afp`, with `type` and `q` when set), so a filtered view can be shared. One source at a time.
- **D30. Data on its own branch** (Jin's decision, 23 Nov 2026). The plan has the job commit `data/` to `main`, but `main` requires a reviewed pull request, so the bot's hourly push would be rejected. The job now takes its code from `main` and keeps the generated files on a `data` branch with its own history, checked out as a git worktree in `data-branch/`; `data/` is git-ignored on `main`. The feed moved from `site/feed.xml` to `feed.xml` in the data directory, so all generated output is in one place; the site builder copies it to `_site/feed.xml`, so its address is unchanged. The first run starts the branch (with a short README and a `.gitignore` for `http_cache.json`). Fetches and pushes run from the main checkout, where `actions/checkout` keeps the credentials. The job runs only on `main`, since the data branch and the site are shared. `tests/test_data_branch.py` runs the script against a local bare repository: first run, a run with nothing new, a meta-only change, an edit by hand during a run, and a conflicting edit. Side benefit: the up to 720 data commits a month stay out of `main`'s history.
- **D31. OpenRouter route** (Jin's decision, 23 Nov 2026, while the Anthropic account has no credit). The Claude step can reach the same model through OpenRouter's Anthropic-format endpoint (`https://openrouter.ai/api`) with the same SDK, prompt, schema and effort, so no second code path is needed. The route is chosen by which secret exists: `ANTHROPIC_API_KEY` first, then `OPENROUTER_API_KEY`; an empty value counts as unset, since GitHub passes a missing secret as an empty string. The OpenRouter key goes to the SDK as `auth_token`, which stops the SDK from reading `ANTHROPIC_API_KEY`. Model names stay Anthropic's in config and are translated (`claude-haiku-5-5` to `anthropic/claude-haiku-5.5`). The Sonnet and Opus server-side fallback beta is not sent to OpenRouter. `meta.json` records `claude.route`. Live checks on 23 Nov 2026: three items judged through the route with an empty `ANTHROPIC_API_KEY`, and a probe whose schema used a made-up key name came back in that shape, so OpenRouter applies `output_config.format`.
- **D32. Secrets in the `github-pages` environment** (23 Nov 2026). The organization gives every member write access to its repositories, and a repository secret reaches any workflow run from any branch of the repository, so anyone who can push a branch could read it. The `github-pages` environment only admits `main` (its deployment branch policy), and the job already runs in it, so the API keys and the Zulip credentials go there as environment secrets: reading them needs code on `main`, which needs a reviewed pull request. The workflow reads them under the same names, so no code change was needed. Repository secrets with the same names still work.
- **D33. Hide instead of delete, and keep borderline items** (Jin's decision, 23 Nov 2026, after the first Claude run). The first run through OpenRouter judged 100 arXiv papers and deleted 37. Some of them looked on topic by title (autoformalization, mechanised definitions, dependent type theory). Re-judging the same 37 showed that Haiku is inconsistent on borderline items. The same prompt kept 12 of them an hour later. The new prompt kept "Datatypes In, Zippers Out!" in one batch and dropped it in another. Two changes:
  - **Hide instead of delete.** An item judged off topic from a source that is not trusted stays in the archive with `relevant: false` and `hidden: true`. It is left out of news.json, search.json and the feed, and listed in `hidden.json` (newest 300). A switch below the list ("Show N items filtered out as off topic") loads hidden.json and mixes those items into the list, dimmed and tagged "Filtered out". Search still covers only the items on the page. A wrong call can be undone by clearing the item's judgement in its archive file, and the next run judges it again. Hidden items are not judged again on their own and do not count as kept in the per-source counts. A held title duplicate (D21) is still released for its own judgement.
  - **Keep borderline items.** The prompt now counts mechanised proofs in any field, the type theory, logic and semantics under proof assistants, and autoformalization into any formal language. It also says: "When you are unsure, or the text is too short to tell, and the item could plausibly be about one of these topics, mark it relevant with score 2."

  Measured on Haiku 5.5 through OpenRouter:
  - On the 37 deleted papers, the new prompt keeps 21, against 12 for the old prompt run again. The clearly off-topic papers (turbofans, ridge regression, Latin rectangles) stay out.
  - On the 100-item comparison set it keeps 84, against 83 for the old prompt and 86 for Sonnet. Agreement with Sonnet is 94, against 95.
  - The cost is unchanged.
- **D34. Deploy retries** (Jin's decision, 24 Nov 2026). In the first day, 4 of about 22 runs failed at the Pages deploy step, all on GitHub's side. Three failed with "Fetching artifact metadata failed" right after a successful upload, and one with "Deployment failed, try again later". The next run always deployed. `actions/deploy-pages` does not retry these. The workflow now allows the first deploy to fail, waits 2 minutes and tries again, then waits 5 minutes and makes a last try; only that last failure fails the run. Three attempts over about 7 minutes cover a glitch as long as the worst one seen (about 10 minutes from the first failure to a working deploy); a longer outage is left to the next hourly run. The job's time limit went from 15 to 25 minutes to fit the waits. The data is committed before the deploy, so a failed deploy only leaves the page an hour behind.
- **D35. More proof assistants** (asked by Jin's colleagues on 24 Nov 2026, who saw mostly Lean on the page). Of the 166 items then on the page, 72 mentioned Lean or Mathlib, 18 Isabelle, 18 Rocq or Coq, 6 HOL and 1 Agda. Lean had five dedicated sources, Isabelle two, Rocq one and the others none. Added, each feed checked first:
  - Mathstodon #itp, #agda, #rocq and #isabelle (untrusted, so Claude hides off-topic posts).
  - The Rocq changelog, which lists official releases only (trusted).
  - Agda releases (trusted), with a new `stable_only` option for `github_releases` that skips release candidates and the daily nightly build.
  - Agda, HOL4, HOL Light, Metamath and Mizar in the keyword list and the arXiv query.

  Left out:
  - HOL4, Dafny, Verus and F* releases on GitHub (weekly, daily or nightly build tags).
  - The Dafny blog (no post since December 2025).
  - Proof Assistants Stack Exchange (blocks automated access).
  - Isabelle, which has no news feed (its community is on Zulip).
  - Rocq releases on GitHub, which also lists release candidates and alphas, so it stays off in favour of the changelog.
- **D36. Forsyte and Sigil Logic** (Jin's decision, 24 Nov 2026). From a colleague's list of about 45 conferences, workshops, journals, teams and initiatives, only these two have an active, on-topic feed:
  - **Forsyte**, the TU Wien formal methods group: about 26 posts a year, group news and seminar talks.
  - **Sigil Logic**, a company working on formal methods for AI and hardware: about one post a month since March 2026.

  The conference and workshop sites publish no feeds, the journals' feeds are general or blocked, and the Rust Foundation and DARPA feeds are active but rarely on topic. Both sources run without the keyword filter, because talk titles rarely contain the keywords, and stay untrusted, so Claude judges each post.

  Forsyte's feed also lists 159 static pages dated 1 Jan 0001, which the 30-day window always drops. They showed that `iso()` wrote that year as "1-01-01", because `strftime` does not pad years below 1000. It now pads the year to four digits.
- **D37. AI lab proof repositories, lab blogs and broader keywords** (Jin's decision, 24 Nov 2026). On 23 Nov 2026, Anthropic posted a claimed proof of VP ≠ VNP, with a Lean formalization, in its GitHub repository `anthropics/formal-math`. Within hours it reached Hacker News (299 points), the Lean Zulip and news sites, but none of our sources saw it. It was not on arXiv, and neither the Hacker News title ("VP ≠ VNP over Every Field") nor its link contained a keyword. We had also missed the same repository's Exponential Time Hypothesis result (27 Oct) and DeepMind's AlphaProof Code post (10 Nov), which speaks of "proofs in Lean". Added:
  - The commit feeds of `anthropics/formal-math` and `openai/math` (untrusted, hourly). A new `exclude_titles` option for `feed` sources skips merge commits, which repeat the commit before them, and dependency bumps; Claude hides the other housekeeping commits.
  - The Google DeepMind blog and OpenAI news, keyword-filtered. Each kept one post in the last 60 days. Anthropic's site has no feed. General model releases stay out: they are AI news, not formalization news.
  - Nine keywords: formal math, formal mathematics, formal proof, Lean proof, Lean formalization, proofs in Lean, formalized in Lean, machine-checked and AlphaProof. "formal math" also matches links such as `github.com/anthropics/formal-math/...`. It can match ordinary prose ("no formal math education"), which Claude then hides.

  Known limits: a commit item links to the commit, not to the project folder; one story can appear several times (a commit and two Hacker News posts). Planned next: new Lean repositories in AI lab GitHub organizations, Hacker News stories with 200 points or more, and busy topics on the public Lean Zulip channels.
- **D38. Lean Zulip switched on** (Jin's decision, 24 Nov 2026). Jin created a Zulip bot, "BAIF news reader"; its address and key are `github-pages` environment secrets. The Lean Zulip has web-public access: 84 of the 121 channels the bot can see, including every channel used here, can be read without an account. So we did not ask the community first; the old note asking for its agreement was written before we knew. The old `announce` channel is now "General announcements", so the source as configured would have failed. The VP ≠ VNP story had a `#general` topic 19 minutes after the Hacker News post. Two sources:
  - `lean-zulip` (trusted): every new topic in "General announcements" and "Project announcements" (about one every two or three days).
  - `lean-zulip-discussions` (untrusted): new topics in `general`, "AI authored projects", "Autoformalization" and "Machine Learning for Theorem Proving" that reach 10 messages from 5 people within 48 hours. Over 10 to 24 Nov 2026 this kept 16 topics, about one a day. They included "VNP != VP in Lean", the Lean FRO and Mathlib Initiative message and "Navier-Stokes lost in translation", but also seven Riemann Hypothesis threads and "I received a potential phishing mail", which Claude hides. A topic below the thresholds is not marked seen, like a Hacker News story below its points.

  The fetcher reads each channel's newest messages (1,000, or 100 for the announcement channels), so an old topic with a new reply looks new. For each topic that qualifies it asks for the topic's real first message (one small request) and skips the topic if that is older than the lookback; the lookback for announcements is 30 days, the same as every source's age window, which keeps the checks to about a dozen a run. A run makes about 30 requests in about 13 seconds. A failing channel (for example a renamed one) becomes a warning, and the source fails only if every channel does. Zulip mentions (`@**Name**`) are reduced to the name. The fixtures are synthetic, so the repository stores no one's messages.
- **D39. New Lean repositories of AI labs** (Jin's decision, 24 Nov 2026). Many labs publish each result as its own GitHub repository: AxiomMath opened repositories for Faltings' theorem, the Weil conjectures, the classification of finite simple groups and the Stacks Project in one month, and Google DeepMind one for "Verifying Signal's security at the machine-code level". A new source kind, `github_repos`, runs GitHub's repository search for Lean repositories of 12 organizations (those with at least one Lean repository on 24 Nov 2026), two queries an hour because a query may hold at most 256 characters. One item per repository: the description, or the first prose paragraph of its README when it has none (at most 5 lookups a run, only for repositories inside the age window). About 16 repositories a month; untrusted, so Claude hides tooling.

  GitHub does not say when a repository became public, and labs often build one in private and open it on the day of the announcement, so its creation date can be weeks early. The search covers repositories created in the last 120 days. Before `watch_start` (the day the source was switched on) a repository is dated by its creation, so the first run adds those of the last 30 days at their own dates. After it, a repository found within 2 days of its creation is dated by its creation, and one found later is dated by the run that finds it, within the hour of its appearance. This needs no stored state: the HTTP cache that holds per-source state can be evicted, so it is not relied on. Limits: a repository created more than 120 days before it becomes public is missed, and one created in private before `watch_start` and opened later keeps its creation date.
- **D40. Big Hacker News stories, judged before they are stored** (Jin's decision, 24 Nov 2026). The keyword search misses stories whose title and link hold no keyword. A new source, `hackernews-top`, lists every story with 200 points or more in the last 48 hours (one Algolia query; about 22 stories a day) and has no keyword filter. It is marked `needs_claude`, a new option, and is a deliberate exception to D33 (hide, do not delete):
  - Claude judges each story before anything is stored. On topic, it is stored like any item. Off topic, it is dropped and marked seen: about 20 general stories a day would otherwise bury the few items in the hidden list that a reader might want back. Not judged (an API error, or the run's 100-item limit), it is not marked seen and is sent again on the next run, within the 48 hours. Refused, it is dropped.
  - Without Claude the source's stories wait, unseen, instead of showing with no judgement.
  - Stored items come first in Claude's queue; screened stories fill what is left of the 100 items.

  Measured with Haiku 5.5 and the site's prompt on the 157 stories with 200 points in the week to 24 Nov 2026 (two runs). Claude judged 8 to 10 relevant, most of them on the Riemann Hypothesis proofs (for example "Lean verification of the Riemann Hypothesis", "Masullo on the Riemann Hypothesis"), and "Frostbite: A new CPU architecture discovered, designed and verified by AI". The keyword search had caught only one of them. But Claude judged "VP ≠ VNP over Every Field" off topic: it sees an item's title, source and text, not its link, and the text was only "Discussed on Hacker News: 304 points…". Every Hacker News item's text now starts with its link ("Link: https://github.com/anthropics/formal-math/..."); with it, Claude kept the story (score 4). Scores varied between the two runs (three stories moved between 3 and 2), so the source keeps every story judged relevant instead of requiring a score of 3. The parser now also applies the 48-hour window that the search uses, so a saved reply cannot bring back old stories.
- **D41. OpenRouter as a backup for Anthropic** (Jin's decision, 24 Nov 2026). Jin's Anthropic key worked again on 24 Nov 2026, and Jin asked whether the site would fall back to OpenRouter if the Anthropic credit ran out again. It would not: the route was chosen once per run (D31), and a failed request left its items unjudged. Now, on the Anthropic route with `OPENROUTER_API_KEY` also set, a request that fails with any API error (no credit, a revoked key, rate limits after the SDK's own retries, an outage) is sent again through OpenRouter, under OpenRouter's name for the same model, and the rest of the run stays on OpenRouter, so a dead balance costs one failed request per run, not one per chunk. The next run tries Anthropic first again. `meta.json` records `claude.fallback: true` and `claude.route: openrouter`, and keeps the Anthropic error in `errors`, so the cause stays visible. A failure on the OpenRouter route has no further backup. Keeping `OPENROUTER_API_KEY` as the backup means it should be a capped, site-only key.
- **D42. An Events button; no job posts, funding calls or exercises** (Jin's decision, 24 Nov 2026). Jin wanted conferences and calls for papers easy to find, but not a dated events box: a box needs either a list someone keeps by hand, a community deadline list that lacks ITP, CPP, AITP and Lean Together, or dates pulled out by Claude, which could be wrong. Instead:
  - Claude's types gain `event` (a call for papers, talks, participation or problems; a conference, workshop, school, course, seminar series or competition), with an Events button between News and Blogs. Posts from Bluesky and Mastodon keep the Social type, as before.
  - Claude's types also gain `opportunity` (a job or position, a scholarship or fellowship, a grant or funding call). Such items are hidden from every source, trusted or not, and keep their earlier type, since the page has no such type; from a `needs_claude` source they are dropped. The prompt no longer counts jobs as relevant by rule.
  - The Mathstodon exercise series "Lean 4 challenge N" and its Spanish twin "Reto N de Lean 4" are skipped by `exclude_titles`, which now also matches the text of social posts, since they have no title.

  Measured with Haiku 5.5 on the 150 most recent judged items, against their stored verdicts from the old prompt: the same relevance for 140 (in line with the run-to-run agreement seen before), 7 now relevant, 3 now off topic. "ITP 2027: Call for Papers" and "VerifyThis 2027: Call for Problems" were typed `event`, the two PhD positions from Rocq Discourse `opportunity`, and nothing else `opportunity`. Items judged before this change keep their old types; new items get the new ones.

  Fix the same day: applying the new prompt to every item on the page showed that Claude also typed six busy Lean Zulip threads `event` ("RH: why clean up the proof", "Message by the Lean FRO and the Mathlib Initiative" and others). `event` now means "the announcement of a specific, dated event or call", and the prompt says that a discussion thread, question, reaction or opinion is not an event, even when it mentions one; a forum discussion is typed `lean` when it is about Lean, Mathlib or the Lean community, otherwise `news`. On the same 40 items, none of the six threads stayed `event` (four `lean`, one `news`, one `social`), while the seven calls, schools, courses and seminars from Rocq Discourse stayed `event` and the four job posts stayed `opportunity`. The existing items were then updated once on the `data` branch with these verdicts: event announcements retyped, job and funding posts hidden, the Lean 4 exercise posts deleted.
- **D43. "Proof assistants" instead of "Lean and Mathlib"** (Jin's decision, 7 Dec 2026). The page now covers Isabelle, Rocq, Agda and HOL as well (D35), but its subtitle, description, feed subtitle and README named only Lean and Mathlib, and Lean news had its own button while Rocq or Agda releases fell under News. The four texts now read "New papers, proof assistant updates (Lean, Isabelle, Rocq and more), and writing on AI for formal verification", and the button and item tag read "Proof assistants" and "Proof assistant".
  - The type keeps its name `lean` in the data, the schema and links (`#lean`), so no stored item changes. Claude sees it as `proof_assistant`, defined as news from or about the community of any proof assistant (releases; libraries, packages, tools and projects built for or with one; formalization projects and milestones; community posts and announcements), and the job stores the answer as `lean`. The Rocq changelog and Agda releases sources now default to `lean` too (used without Claude, and in the source list).
  - A first wording ("news about a proof assistant or its community: releases, libraries, and project or community announcements") was too narrow: on 60 items from the proof-assistant sources, Claude moved 13 Lean community items to `news` (Lean Finder v2, Freek's list now 100/100, the Lean blog's Riemann Hypothesis post) and kept only official releases. With the wording above, on the same 60 items, 21 of the stored `lean` items stayed, six Rocq and Agda items moved in (Agda v2.9.0, Rocq-web with Rocq 9.2, the rocq-segmap release, the Federer formalization in Rocq), and three borderline Lean items moved out (for example the Verso security fix). Items judged before this change keep their stored types.
- **D44. Zulip's bot notices are not topics** (Jin's decision, 7 Dec 2026). When a moderator moves a topic to another channel, Zulip's Notification Bot leaves "This topic was moved to #**…** by …" as the only message in the old topic. The announcements source took it for a new topic, and being trusted, showed it even though Claude judged it empty: "Formal Papers" (6 Dec 2026), moved from Project announcements to AI authored projects. The Zulip source now ignores messages from Zulip's system bots (Notification Bot and Welcome Bot, by name or by their `notification-bot@` and `welcome-bot@` addresses): they start no topic and do not count toward a discussion's messages or people. If the real first message of a topic is a bot notice, the first message from a person counts instead. Live, this removed two notices from the announcements (the other was "Finite-time blow-up in compressible Navier–Stokes (Lean)", which would have repeated a topic already stored) and nothing from the discussions. The one notice already stored was deleted from the archive by hand.
- **D45. A changelog and tagged releases** (issue #23, its v0.1 part; Jin chose the footer line, the reminder and the numbering, 7 Dec 2026). `CHANGELOG.md` follows Keep a Changelog, with an Unreleased section that each pull request adds a line to; the README and a new pull request template ask for it. Releases mark milestones: v0.1.0 (the site as it runs now), v0.2.0 (lab news, grouping and ranking: #21, #20, #19) and v1.0.0 (the Lean backend: #18, with #22). Jin chose three-part Semantic Versioning numbers over the issue's "v0.1", so a fix release such as v0.1.1 stays possible.
  - The footer has a line of its own under the copyright row: "Version 0.1.0", linking to the latest release (`/releases/latest`), and "Source code on GitHub", linking to the repository. A first draft linked to the version's own release page, but that page does not exist between merging a release and tagging it, and the deploy can fall in between; `/releases/latest` never fails (with no release yet, GitHub redirects it to the list of releases) and at worst opens the previous release for those minutes. Both reviewers raised this.
  - The version is written in three places: the newest heading in `CHANGELOG.md`, the footer, and `pyproject.toml` (which said 1.0.0 and now says 0.1.0). A test checks that they agree, instead of the build writing the version into the page, so the built site stays a plain copy of `site/`.
  - `news/changelog.py` refuses a changelog the release steps could misread: every level-two heading outside a code block must be the single `## [Unreleased]`, first, or `## [X.Y.Z] - YYYY-MM-DD` with a real date, versions strictly decreasing and dates not increasing. The tests also check that every `[#N]` link has a definition and every definition is used.
  - `python -m news.changelog VERSION` prints a version's section for `gh release create --notes-file`, with `[#N]` written as `#N`, which GitHub links by itself in a release (reference definitions do not travel with a copied section). It fails, printing nothing on stdout, for a malformed changelog or a missing or empty section. The README's release steps tag the release pull request's merge commit, not whatever `main` is by then, and stop if the notes fail.
  - "Version 1" in the build plan and earlier in these notes means the first build, not v1.0.0.
- **D46. A Zulip topic is known by its first message** (Jin's decision, 7 Dec 2026). The Lean Zulip discussion "PaperLib: 8000 math/CS papers formalized by Google" was renamed "PaperLib: 24000 …" and appeared twice on the page (5 and 6 Dec 2026): an item's id was a hash of its link, and a Zulip link holds the topic's name and channel. A Zulip message's id survives a rename or a move, so a Zulip item's id is now `zulip:<host>/<id of its first message>`, as arXiv links already map to `arxiv:<id>`. A renamed topic is skipped, so the page keeps the name it had when it was collected; a topic moved between two channels the job reads is skipped too.
  - Items already handled keep their old ids, and two checks stop them coming back under the new ones. Each run marks seen the new id of every stored item fetched in the last 90 days whose id has changed (no source returns older items), which also covers a stored topic renamed later. And a fetched item counts as seen if its old link id is in `seen.json`, which covers Zulip messages marked seen without being stored, such as a Zulip copy of a story another source had kept: without it, the Zulip announcement of the "Agentic Proof Engineering" course, a copy of the Rocq Discourse post, came back once the 7-day same-title window had passed. Both checks do nothing once the old ids have expired from `seen.json` (90 days).
  - Run without Claude on the live data before merging: the first check marked 47 stored Zulip items, and the run added one Zulip item, a topic first posted after the last hourly run. The existing duplicate was removed from the archive by hand.
- **D47. Related items show as one entry** (issue #20, step 1; Jin's decisions, 7 Dec 2026). On 5 and 6 Dec 2026, 42 repositories named `google-deepmind/formal-papers-*` (one per year or decade) took 14% of the 300 items on the page, and a Mathstodon post and a Lean Zulip thread about the same release came on top. Issue #20 asks for repeats to show as one entry that opens to list each source; Jin's plan there is fixed rules first, then embeddings and Claude only for the fuzzy cases. This is the fixed-rule part (`news/groups.py`), worked out on every run from the visible items, so the archive does not change and the rules can change freely:
  - Repository series: links to GitHub repositories (`github.com/<owner>/<name>`, nothing after) from the same owner whose names match once a trailing year, decade or version is removed (`formal-papers`, `formal-papers-2026`, `formal-papers-1990s`, `tool-v2`, `tool_1.0`). A bare number is not a version, so `sha-1` and `sha-256`, or `task-1` and `task-2`, stay apart.
  - Links: a social post (Mastodon, Bluesky) or a Lean Zulip topic whose text links to exactly one other item on the page joins it. Only those sources count, because their stored text keeps every link as plain text, while elsewhere a link can hide behind HTML text; a text that was cut short (300 characters for posts, 600 otherwise) is skipped, since a second link may be missing. An item seen to link to two or more (a round-up) takes no part on either side; a link to itself (every Hacker News item's text starts with its own link) does not count.
  - A whole group fits within 7 days, from its first item to its last (Jin's choice of window), so a post that links to an old item, or a repository added to a series weeks later, shows as news of its own.
  - The lead, which the entry shows, is an item that joined by no link (the original the others point to), preferring a repository name without a suffix, then the earliest published. The entry sits where its newest item would, and a closed list under it ("44 related items", Jin's choice of label) gives each other item's title, link and date, with its source when that differs from the lead's.
  - A group counts as one entry toward the 300 in `news.json`, the 50 the page shows at a time, and the 50 in `feed.xml` (Jin's choice: one feed entry per group). A group's feed entry has the lead's link and title, "and N related items" in its summary, and a plain-text list of every related item's title, source and link in its content; its update time is the newest fetch time among its items, so it changes whenever an item joins, even an older one. Single items keep their entries as before. The type and source buttons apply to items before they are grouped, so the Social button still shows the Mathstodon post on its own. In search, a hit on any item shows its whole group, once; the count is of entries.
  - Review: Kimi approved with edits (documentation). Codex rejected the first version with counterexamples: a link a URL parser rejects (a full-width colon) stopped the whole run; the suffix pattern could backtrack exponentially on long dotted names; bare numbers counted as versions; groups could chain past 7 days; a round-up could connect stories through incoming links; feed entries dropped the related items' links; and a single link can be a citation rather than the same story, while cut or HTML text can hide a second link. All but the last are fixed as described above. For the last, Jin chose to keep the link rule, limited to social posts and Lean Zulip topics with complete text, over moving it to step 2: on the live archive 13 of the 14 items linking to exactly one other item still qualify. A post that cites an item while being about something else can still fold under it.
  - Codex's second round confirmed those fixes and found what stored text still cannot show: a link behind HTML text in a federated post, a Lean Zulip link written as `<https://…>` (which the Zulip source erased; it now keeps it), and a target whose own text was cut, which may hide that it is a round-up. So two posts that each link to a hidden round-up can be grouped under it, the same kind of risk as a citation. Proving the links complete would need each item's outbound links stored when it is fetched. Jin chose to ship with this risk (7 Dec 2026) and to bring complete link evidence into step 2, where each item's links are stored when it is fetched and Claude Haiku confirms each pair. Search's Newest order now places a group by its newest item.
  - On the live archive of 7 Dec 2026 (466 visible items), the rules made 7 groups of 57 items, all about one story each: the DeepMind release (42 repositories, the Mathstodon post and the PaperLib thread), the anonymous Lean proof of resolution of singularities (a Hacker News story, a Mathstodon post and a Lean Zulip announcement), and five pairs of a post or paper and a social post sharing it. `news.json` went from 300 to 349 items, and the page now reaches back to 13 Nov instead of 19 Nov. Searching "formal papers" gives 28 entries instead of 71 items. Left for steps 2 and 3: the Lean Zulip announcement "Formal Papers" (no link in its stored text) and the Hacker News story on the same release from another site (a different title and link).
- **D48. AI lab news, and security where AI or proofs meet it** (issue #21; Jin's decisions, 7 Dec 2026). Big lab announcements that matter to this page used none of the keywords, so the filter dropped them: the Anthropic and OpenAI statement of 5 Dec 2026 on weaknesses their models found in cryptography was rejected from OpenAI's feed, and Anthropic was not read at all.
  - The Google DeepMind and OpenAI blogs switch from the keyword list to `needs_claude` (D40): Claude judges each post before it is stored, off-topic posts are dropped, and without Claude posts wait (Jin's choice over a keyword fallback). Anthropic's news, research and engineering blogs come in the same way. Anthropic has no feed, so they come from the third-party project Olshansk/rss-feeds, which scrapes its pages (Jin's choice over writing our own scrapers). Mistral's own feed (mistral.ai/rss.xml) replaces that project's copy. Meta stays off: the project's Meta feed had no post after 27 Jul 2026.
  - Claude's topics gain security and cryptography where AI or formal methods are involved (Jin's choice over all security news): findings that AI systems found vulnerabilities or broke or weakened cryptography, AI-assisted cryptanalysis, what labs report or recommend about such findings, verified cryptographic code and protocols, machine-checked security proofs, and the security of proof assistants themselves. Product, customer and partnership announcements for AI security tools are not findings, and security news with no connection to AI, proof assistants or formal methods is not relevant.
  - `stale_after_days` marks a source whose newest dated post is older than that, or that has shown no dated post for that long since it was first watched (an empty feed). The newest publication time and the first-watched time are kept in the run state, so a "not modified" reply keeps them. Posts without a date of their own do not count: the parser gives an undated or future-dated post its fetch time, which would make a dead feed look alive. `meta.json` gets `last_post` and `stale`, the warning says since when, and the sources column shows "no recent posts". Jin chose limits from each feed's pace over one 21-day limit: in the year to Dec 2026 the longest gaps were 17 days (DeepMind), 11 (OpenAI), 23 (Anthropic News), 20 (Anthropic Research), 35 (Mistral) and 141 (Anthropic Engineering), so the limits are 21, 21, 30, 21, 45 and 180 days.
  - `needs_claude` sources are always fetched in full, without `If-None-Match`: after a "not modified" reply, a post left unjudged (no Claude, an API error, or over the 100-item limit) would otherwise never reach Claude again. Hacker News and Zulip already worked this way. A post comes back until it leaves the feed or the 30-day window. Load: the largest Claude queue in the 24 runs before this change was 9 items; the lab blogs add about 4 posts a day (115 in the last 30 days), and the first run after the change about 25, well under the 100 a run.
  - Measured with Haiku 5.5 on 7 Dec 2026. The 115 lab posts of the last 30 days: 7 kept (both copies of the cryptography statement and of the statement on moving to post-quantum cryptography, DeepMind's posts on AlphaProof Code and on quantum algorithms with formal verification, and OpenAI's "A step toward defining the Standard Model on a lattice"), every model, product and partnership post dropped. A first wording ("AI systems that find vulnerabilities") also kept eight OpenAI security product and partnership posts at score 2 (Codex Security Plugin, Daybreak Red, Shirudo, even the AWS partnership); saying that such announcements are not findings removed them. On the 120 most recently judged items, 113 kept their verdict, in line with the usual run-to-run agreement; "Generation of Cryptography Algorithms Using AI Agents" became relevant through the new topic (off topic three times out of three with the old wording, relevant three times with the new). Two other shifts ("Why fake Lean4 proof if you can RCE instead?", now off topic; a paper on saturation-based theorem proving, now relevant) happen with the old wording too, so they are not caused by this change.
  - The OpenAI and DeepMind posts of the last 30 days were already marked seen by the keyword filter, so only new posts reach Claude; Anthropic's copies of the two statements are new and will appear.
  - Review: Kimi and Codex approved with edits. Codex found that unjudged posts were lost after a "not modified" reply, that an empty feed was never flagged (Kimi too), and that undated or future-dated posts made a feed look alive; Kimi asked for a test of the path from a lab post to the page with Claude on (Claude is faked there; the verdicts are measured above). All are fixed as described; Anthropic Engineering got its own 180-day limit instead of none.

## Follow-ups

- Split `search.json` by year once it passes 15 MB (build plan Phase 2, step 5; not built in version 1): [issue #1](https://github.com/Beneficial-AI-Foundation/ai-formalization-news/issues/1).
