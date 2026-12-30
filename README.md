# AI and formalization news

A static news page kept by the Beneficial AI Foundation. Every hour a GitHub Actions job collects new papers, proof assistant updates (Lean, Isabelle, Rocq and more), blog posts and social posts about AI and formal verification, removes duplicates, optionally asks Claude to check relevance and write a one-sentence summary, and redeploys the page on GitHub Pages. There is no server and no database.

- Page: <https://beneficial-ai-foundation.github.io/ai-formalization-news/>
- Atom feed: `feed.xml` on the same site
- Want to help? See [Find something to work on](#find-something-to-work-on)

## How it works

What happens to each item, from its source to the page:

```mermaid
flowchart TD
    run["Hourly run<br>minute 17, UTC"] --> due{"Source<br>due?"}
    due -- "no: sources run<br>every 1h, 6h or daily" --> wait(["Skipped this run"])
    due -- yes --> fetch["Fetch the source, keep<br>items from the last 30 days"]
    fetch --> dup{"Duplicate?"}
    dup -- "yes: seen in 90 days,<br>or same title as an<br>item kept in 7 days" --> dropped(["Dropped"])
    dup -- no --> kw{"Keyword<br>filter?"}
    kw -- "no match, on sources<br>with filter: keywords" --> rejected(["Rejected,<br>never stored"])
    kw -- "match, or no filter:<br>stored in the archive" --> judge["Claude Haiku 5.5 judges up to 100 items:<br>relevant or not, type, score 1 to 5, summary"]
    judge -- "no API key, or not judged:<br>error, refusal, over the limit" --> plain(["On the page, with<br>the source's own text"])
    judge --> rel{"Relevant, or<br>from a trusted<br>source?"}
    rel -- yes --> shown(["On the page, with<br>Claude's summary"])
    rel -- no --> hidden(["Hidden, in hidden.json:<br>the switch below the<br>list shows it"])
```

Items on the page go into `news.json` (newest 300 entries), `search.json` and `feed.xml` (newest 50 entries). Related items show as one entry that opens to list the others (`news/groups.py`): repositories from the same GitHub owner whose names differ only by a year, decade or version (`formal-papers`, `formal-papers-2026`), a social post or Lean Zulip topic whose text links to exactly one other item, and items Claude finds report the same news event (the same announcement, release, paper or repository, from different sources). A group spans at most 7 days, from its first item to its last. The job commits to the `data` branch only if something changed, then deploys the page. Items Claude could not judge are retried on later runs for up to 3 days; an item Claude refuses to judge is not sent again. Hacker News stories also need 5 points.

Broad sources take a shorter path: every Hacker News story with 200 points or more (`hackernews-top`) and every post on the AI labs' blogs (Google DeepMind, OpenAI, Anthropic news, research and engineering, Mistral) go straight to Claude, whatever their words; these sources are marked `needs_claude`. Claude's verdict comes before anything is stored: on topic, the post is kept like any item; off topic, it is dropped, not hidden, so the hidden list is not filled with general news. Without Claude these posts wait; these sources are always fetched in full, so a post left unjudged comes back on the next run. Anthropic has no feed of its own, so its three come from a third-party project (Olshansk/rss-feeds) that scrapes its pages; Meta is left out because that project's Meta feed stopped in July 2026.

Where each rule is set:

| To change | Edit |
| --- | --- |
| Which sources run, and how often | `enabled` and `every` for the source in `config/sources.yaml` |
| How far back a source looks | `max_age_days` for the source (default 30) |
| The keyword list, and which sources use it | `keywords`, and `filter: keywords` for the source |
| Which sources are never hidden | `trusted: true` for the source |
| Which broad sources only Claude decides on | `needs_claude: true` for the source (`hackernews-top`, with `min_points`, and the AI lab blogs) |
| When a source counts as stopped | `stale_after_days` for the source (the AI lab blogs) |
| The model, and how many items it judges per run | `claude.model` (or the repository variable `CLAUDE_MODEL`) and `claude.max_items_per_run` |
| What counts as relevant | the instructions to Claude (`SYSTEM_PROMPT`) in `news/claude.py` |
| What counts as the same news event | the instructions to Claude (`MATCH_PROMPT`) in `news/claude.py` |
| How Top orders the news | the numbers at the top of `news/rank.py`, and each source's `platform` |

Step by step:

1. `.github/workflows/update.yml` runs at minute 17 of every hour (UTC), or by hand from the Actions tab.
2. `python -m news.run` fetches every enabled source in `config/sources.yaml` that is due, sending `If-None-Match` and `If-Modified-Since`, so unchanged feeds answer 304.
3. Links are normalised and each item gets an id. Items already seen, or with the same title as an item kept in the last 7 days, are dropped. An item that arrives again under the id of a stored item, from another source or in a later poll, is not new, but for the Top order its source joins the stored item's `also_from`, its Hacker News or Hugging Face counts raise the stored ones (`engagement`), and an earlier publication time is kept as `earliest_published`. Which copy is kept when several sources deliver the same item does not change: the first, in the order of `config/sources.yaml`.
4. Sources marked `filter: keywords` keep only items that match a keyword.
5. If an `ANTHROPIC_API_KEY` or `OPENROUTER_API_KEY` secret is set (see Claude summaries), one Claude request tags each new item as relevant or not, picks its type, scores it from 1 to 5 and writes a summary of at most 160 characters. Items judged off topic are hidden, not deleted: the page, search and the feed leave them out, and a switch below the list shows them. Items from sources marked `trusted` are never hidden. Without the key, the page shows each source's own text.

   Two types get special handling. Calls for papers and announcements of conferences, workshops, schools, courses and competitions are typed `event` and have their own Events button (posts from Bluesky and Mastodon stay under Social). Job and position posts, scholarships, fellowships, and grant or funding calls are typed `opportunity` and hidden from every source, trusted or not; from a `needs_claude` source they are dropped. The Lean 4 exercise series on Mathstodon ("Lean 4 challenge N", "Reto N de Lean 4") is skipped at the source by `exclude_title_starts`.

   The Proof assistants button shows news from the community of any proof assistant (Lean and Mathlib, Isabelle, Rocq, Agda, HOL and others): releases, libraries and tools built for one, formalization projects and milestones, and community announcements. In the data and in links the type keeps its original name, `lean` (for example `#lean`); Claude answers `proof_assistant`, which the job stores as `lean`.

   A second Claude request, at medium effort, checks each item judged in the last 3 days, once, against the judged items on the page published nearest to it, within 7 days, and asks whether it reports the same news event as one of them. The answer is stored on the item as `same_as`: the other item's id, or `null` for none. An item without a usable answer (an API error, a refusal, an answer naming an item too far apart) is checked again on the next run, within those 3 days.
6. The job groups related items (see above), then writes `news.json` (newest 300 entries), `hidden.json` (newest 300 hidden items), `archive/YYYY-MM.json` (every kept item, never trimmed), `search.json` (compact rows for search), `meta.json` (run time, counts, errors) and `feed.xml`, checks them against `schema/news.schema.json`, commits them to the `data` branch only if items changed, and deploys the page (trying twice more, 2 and 5 minutes later, if GitHub's deploy fails).

A failing source never stops the run; its error shows in `meta.json` and on the page.

## How Top orders the news

"Sorting: Newest | Top" sits above the list. Newest, the default, shows the newest entries first. Top orders the same entries, the latest 300 in `news.json`, by a rank the hourly job writes on each item (`news/rank.py`); every item of a group carries the group's rank. Top is kept in the address (`?sort=top`), so a reload or a shared link keeps it. Search results keep their own order.

Each entry, a group or a single item, gets points:

- the Claude score (1 to 5) of the item the entry is named after. If Claude has not judged it, the score of the group's earliest judged item counts instead, or 3, the median score, for as long as no item of the entry is judged (Claude retries an item for 3 days, and never an item it refused);
- +1 for each platform after the first that carried the story, at most +2. Feeds of one site count once: sources that can deliver the same post share a `platform` in `config/sources.yaml` (the Mathstodon hashtag feeds, Hacker News search and top stories, and so on). This is the coverage the job saw: an item that arrives again under the same id adds its source, but a copy recognised only by its title does not;
- up to +0.5 from Hacker News points (all of it at 200 points) or Hugging Face upvotes (at 20).

The rank is the time the entry first appeared (the earliest publication time any of its items, or any delivery of them, reported) plus 7 days × log2(points): each doubling of points counts as 7 days fresher, so a story with 6 points stays above a fresh story with 3 for a week. Age runs from the entry's earliest item, so a later repost does not make a story fresher. The rank depends only on the data, not on when the job runs: it stays the same while a story's score, group, platforms, counts and first appearance stay the same. An entry with no readable date gets no rank and comes last in Top.

## Where the data lives

The code is on `main`; the generated data is on a separate `data` branch, which the workflow starts on its first run and commits to every hour that brings something new. The page is built from `main`'s `site/` and the `data` branch's files. So `main` keeps its pull-request rule and holds only code, and the hourly commits stay out of its history.

- To show, hide or remove an item by hand, see Fix an item on the page.
- To preview the live data locally: `git fetch origin data && git worktree add ../news-data origin/data`, then `.venv/bin/python -m news.serve --data-dir ../news-data`.
- Locally, `python -m news.run` writes to `data/`, which is git-ignored on `main`.

## Fix an item on the page

Every item is stored in `archive/YYYY-MM.json` on the `data` branch, where `YYYY-MM` is the month in the item's `published` date. Each run rebuilds `news.json`, `hidden.json`, `search.json` and `feed.xml` from the archive, so edit only the archive. The job judges only items that have no verdict yet and never changes what an archived item says, so a hand edit stays; it only adds `same_as` once, and updates `also_from`, `engagement` and `earliest_published` when the story arrives again.

1. On GitHub, switch to the `data` branch, open the archive file and choose "Edit this file" (the pencil).
2. Press Ctrl+F and search for the item's link, as shown on the page. Each item is one `{ ... }` block that starts with its `"id"`.
3. Make one of the changes below, then commit directly to `data` with a message that says why, for example "Show arxiv:2611.27631: type systems for safe learning".
4. The page changes after the next run (minute 17 of every hour), or run "Update news" by hand from the Actions tab.

| To | Change in the item's block |
| --- | --- |
| Show an item Claude hid | Delete the line `"hidden": true,`. Also change `"relevant": false` to `true`, to record the correction, and rewrite `summary` if it reads as a verdict, for example "..., not involving formal proofs". |
| Hide an item | Add the line `"hidden": true,`. The item moves behind the switch below the list. This works for items from `trusted` sources too. |
| Take an item off the site entirely | Delete its whole `{ ... }` block, and the comma that separates it from the next block. `seen.json` keeps the item from coming back. |
| Correct a summary | Edit `summary`, at most 160 characters. |
| Take an item out of a group Claude made | Change its `same_as` to `null`. If other items name this one in their `same_as`, change theirs too. Groups made by the fixed rules (repository names, links) cannot be undone this way. An id that names no item on the page is ignored (the items stay apart), so check the spelling when adding one by hand. To have Claude check an item again, delete its `same_as` line; this works only within 3 days of the item's `fetched` time. |
| Move a story up or down in Top | Change the `score` (1 to 5) of the item the entry's rank is based on: in `news.json`, find the row and look at its `group`; edit the archived item with that id, or the row's own id when it has no `group`. Under a filter the page may show another item of the group first, but its rank still comes from that item. This works for an item Claude has judged (`relevant` is not `null`); for one still waiting, Claude's verdict would replace your score, so either wait for it or set `relevant` (and `summary`) along with `score`. The rank follows on the next run. |
| Have Claude judge an item again | Set `relevant`, `score` and `summary` to `null`, and delete `"hidden": true` if it is there. This works only within 3 days of the item's `fetched` time, and Claude may hide it again. |

Each run checks every archive file before it does anything else. Check the "Update news" run after your edit. A file that is not valid JSON (often a missing or extra comma) or that breaks a rule in `schema/news.schema.json` (such as a summary over 160 characters) stops the run: the page stops updating, while still showing its last good version, until the file is fixed. If the hourly job is running when you commit, it replays its own commit on top of yours, so your edit is not lost; if both changed the same lines, that run fails and the next run starts from your edit.

## Repository layout

```
.github/workflows/update.yml   hourly schedule: run, commit to the data branch if changed, deploy
.github/scripts/data_branch.sh check out and commit to the data branch
.github/scripts/recording.sh   record the hourly run, run it again without recording if that fails, replay the recording
.github/workflows/lean.yml     build and test the Lean backend and compare it with Python, on every pull request
.github/workflows/lean-weekly.yml  the long comparisons with Python, weekly
config/sources.yaml            sources, keywords and Claude settings
config/search_synonyms.yaml    synonym groups for the search box
news/                          the Python job (one module per kind of source in news/sources/)
lean/                          the Lean backend in progress (issue #18): library News, program news-lean, tests in NewsTest/
schema/news.schema.json        item schema
data/                          generated data from local runs (git-ignored; the workflow keeps its data on the data branch)
site/                          the page: HTML, CSS, JavaScript, fonts, MiniSearch
tests/                         pytest on saved responses; tests/js for search
docs/                          build plan, sketch, implementation notes, model comparison, the Lean backend's spec
CHANGELOG.md                   what changed in each release
```

## Run it locally

```
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m news.fetch --dry-run    # fetch every enabled source and print what came back
.venv/bin/python -m news.run --no-claude    # update data/ without Claude
.venv/bin/python -m news.serve              # build _site/ and open http://127.0.0.1:8000/
```

Tests run offline from saved responses:

```
.venv/bin/pytest -q
node --test 'tests/js/*.test.mjs'
```

GitHub runs both on every pull request and after each merge to main (`.github/workflows/test.yml`, Python 3.12 and Node 22).

### Record and replay a run

A run can write a recording of everything it depended on, and the recording can be run again offline. This is how the planned Lean backend will be tested against Python (issue #18). Keep both folders outside the code checkout, for example beside it:

```
.venv/bin/python -m news.run --no-claude --data-dir ../news-data-copy --record ../news-recording   # a normal run on the copy, recorded
.venv/bin/python -m news.run --replay ../news-recording                                            # the same run again, into ../news-recording/replay
```

- `--record DIR` needs a new folder outside the code checkout (which holds `data/`, `data-branch/`, `site/` and `_site/`) and outside the data folder, in both directions. The run itself writes the same files as without it. The folder gets the run's flags and start, every file the run manages as it was before (`before/`), every request, reply and time decision in order (`events.jsonl`, with the bodies in `bodies/`), the size and sha256 of every file afterwards (`produced.json`), and `complete.json`. It is private (mode 0700). The folder is made at once, empty, to reserve the name; its contents are written beside it, searched, and moved in with one rename only when complete, and a recording that fails removes what it made and nothing else. A run that fails with an error of its own still leaves its recording, without `complete.json`, for inspection; a process killed outright can leave a `.staging` folder beside it. docs/LEAN_BACKEND.md ("Recordings") describes the format.
- One rule while recording: nothing else may write the data folder until the run ends (the hourly job's concurrency group already guarantees one run at a time). If something does, the recording no longer matches what the run read, and its replay reports the difference. In one Python process only one run, recording or replay may be in progress; another is refused before it starts.
- Credentials are recorded only by kind (set or not, Basic or Bearer), never by value, and a reply's Set-Cookie values are removed. A request that would carry credentials the code did not supply itself (from `~/.netrc`) stops the recording, since no clean replay could match it; the request goes out as without a recording. The config's `site.url`, like every source `url`, must not hold a user name or password. Before the recording appears, it is searched, as it is and percent-decoded, for every credential the run was given, also one it could not use, and every cookie value of 8 or more characters that any reply set, redirects included (shorter cookie values, such as `no`, would match ordinary text, so they are not searched), and it is not kept if one is found. It still holds whole replies, Zulip messages included: do not commit or share one.
- `--replay DIR` takes everything from the recording. It checks the whole recording first, reading each file once and using the bytes it checked, then restores `before/` into a new folder (`DIR/replay`, or `DIR/replay-2` and on if that exists; nothing is ever removed), runs there with dummy credentials and no credentials from `~/.netrc`, and stops at the first request, time decision or wait that differs from the recording. Its messages name the event, the endpoint and parameter names, and kinds, lengths and hashes, never a value from a request or reply. The replayed run's own log and error output, which can quote a server's words, are counted, not shown, and an error that stops the replayed run shows only its type; `--diagnostics` shows them all. At the end it compares the files with `produced.json` (`meta.json` without its two elapsed times). It exits with 0 when everything matches, 1 when the run differs from a valid recording, and 2 when the recording cannot be replayed (unfinished, damaged, unreadable, or made with another schema). Replay with the code the recording was made with.
- The replay's network guard covers this Python process only: its socket connections and datagram sends and its host-name lookups. To be sure nothing reaches the network, replay where the operating system denies it, for example in `docker run --network none`.
- A run with Claude costs as much as any other.
- Once the run has started, a failure of the recorder (a body that cannot be written, the bodies passing 512 MB, a write that would leave less than 1 GB free on the disk) stops only the recording: the run goes on as without one, and no bundle is kept.
- `--record` exits with 0 when the recording is complete; 3 when the recording was refused before the run started (its folder exists or overlaps, too little disk space for its copy of the data), so nothing ran; and 4 when the run wrote its files, as without a recording, but the recording was not kept. It exits with 2 when the run's own inputs are refused (a config that cannot be read or does not load, a link in the data folder, checked first). After every recorded run that finished, the run's own files are searched for every credential the run was given and every cookie value the run saw; a find, or a search that cannot finish, exits with 1, as they must not be published. The run's log is printed when the run ends, after that search, and left out when it exits with 1 for that reason, since a warning can quote what the files hold. It exits with 1 too when an error escaped while the run was running, since whether it wrote its files is then unknown. The run's own error exits as it does without `--record`.

The hourly job records every run into the runner's temporary folder (`$RUNNER_TEMP/news-recording`), which is never uploaded and is wiped with the runner (`.github/scripts/recording.sh`, D57). A recording that fails never stops the update: after exit 3 the step runs again without recording, and after exit 4 it goes on with the files the run wrote; the log says why. Exit 1 or 2 fails the step, so nothing is committed or deployed. After the site is deployed, a last step, "Replay the recording", copies the bundle and replays the copy, both within 4 minutes, and logs one fixed line: the replay's own output and temporary files stay in the copy's folder. It runs only when this run's bundle is complete, and skips itself when too little of the job's 35 minutes is left. A difference shows on that step as a warning and does not fail the job.

To make test fixtures from a recording made on your own machine:

```
.venv/bin/python -m news.record export ../news-recording --out ../news-fixtures   # add --source ID to pick sources
```

It writes, for each public source in the recording, the body of its first reply of 200 as `<source-id>.xml` or `.json` (when a source sends several requests, such as arXiv's two pages or one Hacker News search per keyword, the first is its main one; a fixture that joins several replies, such as `lab-lean-repos.json`, needs the others joined by hand), and `manifest.json` (the address without its fragment, which of the source's requests it was, the status, the content type, the size and the sha256). A source is exported only if its settings are those of `config/sources.yaml` as committed in this checkout, all of them but `enabled`, and for a Hacker News keyword search the keywords too (read from git: the checkout must be a git checkout of its own, so one without `.git` exports nothing), the run read it without error, and its reply came with no redirect. A recording in which any source but Zulip was asked with credentials, such as GitHub with a token, exports nothing. A cookie is allowed: each run starts with an empty cookie jar, so any cookie a request sent was set by a server earlier in the same run, never by you. Zulip is never exported (its fixtures stay synthetic). No request header, cookie or credential is written, and the folder is searched for every credential in your environment before its files appear. A body is copied as it came, so a cookie value of fewer than 8 characters echoed in it would not be found: inspect the files on your own machine before you push anything, since a pushed branch is public. The folder must be new, outside the code checkout, and not inside a data folder (one holding `seen.json` or `meta.json`). Its name is taken at once, as an empty folder, and the files appear in it in one step; exit 0 means it is ready. An interrupted export can leave that empty folder and a `.staging` folder beside it. Review the files, trim them to the tests' fixed time (23 Nov 2026) where needed, and copy the ones you keep into `tests/fixtures` yourself.

### Build the published files, and test single functions

Two more tools for testing the planned Lean backend against Python (issue #18; docs/LEAN_BACKEND.md, "Build mode" and "The single-function driver"):

```
.venv/bin/python -m news.build --data-dir ../news-data-copy --out ../news-built \
    --config config/sources.yaml --synonyms config/search_synonyms.yaml               # news.json, hidden.json, search.json, feed.xml
.venv/bin/python -m news.eval_inputs --seed 1 --size 100 > ../calls.jsonl            # 100 generated calls of each function
.venv/bin/python -m news.eval_inputs --data-dir ../news-data-copy > ../stored.jsonl  # calls on every stored item
.venv/bin/python -m news.eval < ../calls.jsonl > ../answers.jsonl                    # one answer per call
```

- `news.build` reads the archive with the run's checks, the config and the synonyms, and writes the four published files with the same code the hourly run uses. On the archive a run left, and with the config, synonyms, schema and code that run had, it writes the files that run published, byte for byte: the data branch holds the archive, the code checkout the rest, so name both revisions when you compare. The output folder must not exist yet (an empty one is refused too), and must lie outside the code checkout and the data folder; the files are written in a folder beside it and moved in with one rename. When the data folder has a `meta.json`, its count of stored items must match the archive. It exits with 0 when the files are written, 2 when an input or the folder is refused (nothing is written then), and 1 for any other error.
- One rule while it runs, as for a recording: nothing else may change the data folder, or rename the folders above the output folder, until the build ends. It checks those paths once, then reads and writes by them.
- `news.eval` reads one call per line, such as `{"fn": "normalize_url", "args": ["HTTPS://Example.org/a/"]}`, and writes one answer per line, `{"ok": ...}` or `{"error": KIND}`, where KIND is `bad_line`, `unknown_function`, `bad_arguments` or `bad_link`. The hand-written cases and their answers are in `tests/fixtures/eval/`. After a deliberate change to a function, write the answers to a new file beside the old ones, and move it over them only when the driver exited with 0 and wrote one answer per case; then review the diff:

  ```
  tmp=$(mktemp tests/fixtures/eval/expected.jsonl.XXXXXX) &&
    { .venv/bin/python -m news.eval < tests/fixtures/eval/cases.jsonl > "$tmp" &&
      [ "$(wc -l < "$tmp")" = "$(wc -l < tests/fixtures/eval/cases.jsonl)" ] &&
      chmod 644 "$tmp" && mv "$tmp" tests/fixtures/eval/expected.jsonl || { rm -f "$tmp"; false; }; }
  ```

- To compare two backends, use the calls only when `news.eval_inputs` exited with 0 and wrote the number of calls expected: 20 times `--size` for `--seed`, and at least 8 (the calls on the whole archive) for `--data-dir`. Then compare the answers only when both drivers exited with 0 and wrote one answer per call. A failed `news.eval_inputs` leaves an empty file, and two drivers given no calls agree on nothing:

  ```
  .venv/bin/python -m news.eval_inputs --seed 1 --size 100 > ../calls.jsonl &&
    [ "$(wc -l < ../calls.jsonl)" = 2000 ] &&
    .venv/bin/python -m news.eval < ../calls.jsonl > ../answers.jsonl &&
    [ "$(wc -l < ../answers.jsonl)" = 2000 ]
  ```

- `news.eval_inputs --data-dir` writes the whole corpus, every stored text included, to standard output (`--size` goes with `--seed` only): send it to a file outside the repository, like the copy it comes from.
- `--only NAME,...`, in either mode, writes only the calls of those functions, exactly the lines the full output holds for them: `--size` calls of each name with `--seed`.

## Lean backend

The Lean backend (issue #18) is being built in `lean/`, one piece at a time, to answer exactly as the Python job does; docs/LEAN_BACKEND.md says what it must match and docs/IMPLEMENTATION_NOTES.md (D59 onward) how it is built. It uses Lean 4 only, at the version `lean/lean-toolchain` pins (v4.37.1), with no other package. So far it has the single-function driver, `news-lean eval`, and answers the functions `lean/eval-functions.txt` lists. Its Unicode tables, `lean/News/Unicode/`, are written from Python 3.12 by `lean/scripts/gen_tables.py`: do not edit them. From the repository's top folder, install [elan](https://github.com/leanprover/elan) your own way, or with the pinned installer (x86-64 Linux; it checks the archive's hash and leaves your shell's PATH alone):

```
lean/scripts/install-elan.sh && export PATH="$HOME/.elan/bin:$PATH"
```

Then, still from the top folder, with a Python 3.12 that has `requirements.txt` for the comparisons:

```
(cd lean && lake build --wfail && lake test)           # library, news-lean and tests, warnings as errors; then the tests
lean/scripts/scan.sh                                   # no sorry, admit, axiom, native_decide, dbg_trace or panic; no set_option
.venv/bin/python -m news.eval_inputs --seed 1 --size 100 --only "$(lean/scripts/parity.sh names)" > ../calls.jsonl
lean/.lake/build/bin/news-lean eval < ../calls.jsonl > ../answers-lean.jsonl   # one answer per call, as news.eval
PYTHON=python3.12 lean/scripts/parity.sh generated 1 1000        # compare with Python byte for byte
PYTHON=python3.12 lean/scripts/parity.sh stored ../news-data-copy   # the same on the calls on every stored item
```

Some files are written from Python, the oracle, by these scripts: the Unicode tables, and the goldens in `tests/fixtures/lean/`, which hold what the Lean code must give. Without `--check` a script writes its files. With it, it writes nothing and fails if they are not what Python gives, as the test suite does:

```
# json
python lean/scripts/goldens.py --check                 # the driver's lines, JSON and floats
python3.12 lean/scripts/loads_goldens.py --check       # JSON as `json.loads` reads it, for replies and state files

# links
python3.12 lean/scripts/link_goldens.py --check        # links and ids

# text
python3.12 lean/scripts/gen_tables.py --check          # the Unicode tables, lean/News/Unicode/
python3.12 lean/scripts/text_goldens.py --check        # Unicode, SHA-1 and titles
python lean/scripts/quoting_goldens.py --check         # the functions that make a reply's text safe to show in a warning

# hash
python lean/scripts/sha256_goldens.py --check          # SHA-256

# dates
python3.12 lean/scripts/date_goldens.py --check        # parse_iso, iso, and adding and comparing moments

# items
python lean/scripts/items_goldens.py --check           # items: read, written, sorted, compared, and grouped in entries

# network
python3.12 lean/scripts/net_goldens.py --check         # time limits, sign-ins, headers and time checks
```

- `news-lean eval` reads the same lines as `python -m news.eval` and must write the same answers, byte for byte. A call of one of the driver's 20 functions that this build does not have yet stops it with status 1 and `not in this build` on standard error; it never answers `unknown_function` for one. Feed it calls of the functions it has (`--only`), as above.
- The backend's JSON writers give the bytes Python gives: the driver's lines, the data files (`dump_json`) and `http_cache.json`, floats included. `lean/scripts/roundtrip.sh ../news-data-copy` checks the second on a copy of the `data` branch: it reads each JSON file there, writes it back, and fails on one that differs or that it does not know, and on any symbolic link or special file, naming the file and a byte offset only. Then it takes each item of the archive, `news.json` and `hidden.json` through its Lean type and back, and fails on one that is refused or comes back different, by its file and number, and when there is no item at all. The five files at the top and at least one archive month must be there; it does not check that every month is.
- `lake test` compares `news-lean eval` with Python's answers in `tests/fixtures/eval/` on every line Python answered `bad_line` or `unknown_function`, and every line of a function the build has, but for the skips `lean/eval-functions.txt` declares; it prints how many lines it compared for each and fails if a function has none. It also checks the goldens.
- `parity.sh` needs Python 3.12, the hourly job's, since Lean follows it. It takes the functions from `lean/eval-functions.txt` (or, for generated calls, those named after the size), makes the calls with `--only`, and compares the answers only when every call is of those functions in the number expected, both drivers exited with 0 with one answer per call, and the calls reached their function: each answer is a result of the function's own kind, which `lean/scripts/parity_check.py` lists, or, for the link functions, `bad_link` for at most three calls in four. Stored calls and every message about them stay in a temporary folder that it deletes.
- CI runs all of this on every pull request (`lean.yml`; the goldens in `test.yml`), with read-only access and no secrets, since building Lean runs the code it builds; `lean-weekly.yml`, on main only, compares 200,000 generated calls of each link function and of title starts on each of five seeds, and calls on every code point of each function whose answer could depend on it (`tests/lean/sweep.py`).

Tasks are built side by side, so the lists that every task adds to have a block for each topic: driver, json, links, text, hash, dates, items and network, as far as they apply. Add your line at the end of your topic's block, or in its empty block if you are the first, with a comma at its end where the list has commas. A new topic's block goes above all the others. Leave the other blocks alone. A task that adds:

- a module of the library: its import in `lean/News.lean` and, if it must be total, its path in `STRICT` in `lean/scripts/scan.sh`;
- a function of the driver: its adapter and entry in the topic's file in `lean/News/Eval/` (a new file is joined in `Registry.lean`), its name in `lean/eval-functions.txt`, its kind of result in `lean/scripts/parity_check.py` (and, if it is called on the whole archive, how many stored calls it has), its calls in `tests/lean/sweep.py` (`COVERED`, or `LEFT_OUT` with the reason), and its lines in `tests/test_lean.py` (the table of right and wrong answers and, for a function in `COVERED`, `SWEPT`);
- a test module: a list `reports` in it, and its import and its line in `lean/NewsTest/Main.lean`;
- a script that writes files: its line in `PYTHONS` in `tests/test_lean_text.py`, which also has the test suite run its `--check`, and in the list of scripts above.

## Add or remove a source

Edit `config/sources.yaml`. Copy an existing entry, give it a new `id`, and set:

- `kind`: `feed` for any RSS or Atom link; the other kinds are for arXiv, GitHub releases, new GitHub repositories, Hacker News, Hugging Face Daily Papers and Lean Zulip.
- `url`: the feed's address. Never put a password or key in it: a user name or password before the host is refused, and an error message in `meta.json`, which the site publishes, shows the address with its query. Credentials go in repository secrets, as for Zulip and GitHub.
- `type`: the tag on the page (`paper`, `lean`, `news`, `blog`, `social`).
- `filter`: `none` keeps every item; `keywords` keeps only items that match the `keywords` list. Use `keywords` for broad feeds.
- `every`: `1h`, `6h` or `daily`.
- `enabled`: `true` or `false`.
- `trusted`: optional. Set `true` for a source that is on topic by design (a Lean or proof-assistant blog, for example). With Claude on, its items still get a summary but are never hidden as not relevant.
- `stable_only`: optional, for `github_releases` sources. Set `true` to skip release candidates and nightly builds.
- `exclude_title_starts`: optional, for `feed` sources. A list of up to 20 phrases, each at most 100 characters; an entry is skipped when its title starts with one of them, and for a social source also when its full text does (the post's summary or content with the HTML removed and spaces collapsed, before it is cut for display; the title is checked first). A phrase is matched from the very first character; ASCII letters match in either case, every other character only itself; `#` stands for one or more digits (`0` to `9`). If a phrase ends in an ASCII letter, digit, underscore or `#`, the next character must not be a letter, digit or underscore, so `Bump` skips "Bump lean" and "Bump: lean" but not "Bumped"; any other phrase is a plain prefix, so `a-` skips "a--b" and `Re:` skips "Re: x". The GitHub commit feeds use `["Merge pull request", "Merge branch", "Bump"]`, and the Lean exercise series `["Lean 4 challenge #", "Reto # de Lean 4"]`. Quote a phrase that holds a `#`: after a space, YAML takes the rest of the line for a comment. (This replaced `exclude_titles`, a regular expression, which is now refused.)
- `platform`: optional. Sources that can deliver the same post or article share a platform name (`mastodon`, `hackernews`, `github`, `quanta`, and so on), so Top counts a story's coverage once per platform. The default is the source's own `id`.
- `stale_after_days`: optional, from 1 to 3650. When the source's newest post is older than this many days, `meta.json` and the sources column say "no recent posts", so a feed that has stopped (such as a third-party scraper feed) is noticed. Set it from how often the source posts: the lab blogs use 21 to 180 days. A feed that shows no dated post at all is flagged once this many days have passed since it was first watched.
- `site`, `channels`, `min_messages`, `min_people` and `lookback_hours`: for `zulip` sources (see Lean Zulip).
- `orgs`, `language` and `watch_start`: for `github_repos` sources, which list new repositories of some GitHub organizations. `lab-lean-repos` watches the Lean repositories of AI labs and AI-for-mathematics companies; to watch another organization, add it to `orgs`. GitHub does not say when a repository became public, so after `watch_start` a repository found more than 2 days after its creation (it was private until then) is dated by the run that finds it.

### How the config is checked

Both config files are read in a small part of YAML and checked against one table of settings (`SETTINGS` in `news/config.py`), the same rules the planned Lean backend will apply (#18). A mistake stops the run before anything is fetched. An error in a setting names the file, the source or section, and the key; a YAML error names the file and the line, and also the section, source and key once the reader has got that far (not for a syntax error, a directive, a document marker or a complex key). A config error never shows a `url` or `site` value, which may hold a password or a token, and describes a list or mapping where a single value belongs only by its type. To check both files offline before pushing a change: `.venv/bin/python -m news.config` (or give the two files' paths; any other argument is refused).

- YAML: mappings and lists, in block form or written `{a: 1}` and `[a, b]`; plain, quoted and block texts (`|`, `>`, `>-`); and comments. Anchors (`&a`), aliases (`*a`), tags (`!!str`), merge keys (`<<`), directives (`%YAML`, `%TAG`), document markers (`---`, `...`, even around the one document), complex keys (`? key`) and a key given twice are refused. An empty file is refused too: write `sources: []` for a config with no sources, and `synonyms: []` (or delete the file) for no synonyms.
- Values: a boolean is `true` or `false`, and a number is a whole number in decimal without a leading zero or a `+` (`0`, `42`, `-3`), of at most 6 digits. The other spellings YAML 1.1 reads as booleans, null or numbers are refused: `yes`, `no`, `on`, `off`, `true` and `false` written with a capital or in capitals (`Yes`, `TRUE`; `yEs` stays text), `~`, `Null`, `017`, `0x1F`, `1_000`, `1:30`, `+5`, and numbers with a fraction (`1.0`, `.5`); quote them if they are text. `09` and `1e3` are text already. Dates are text (`watch_start: 2026-11-24`). No setting takes `null` or an empty value: leave the key out to get its default. A `\u` escape of a surrogate is refused, even a pair such as `"\ud83d\ude80"`: write the character itself. `tests/fixtures/config-yaml-cases.json` lists these cases with what each reads as.
- Types: a value of the wrong type is refused, quoted or not. `enabled: "false"` is a text, not a boolean, and `max_tokens: true` is not a number.
- Keys: a key the source's kind does not have (a typo such as `enable`, or `repo` on a feed) is refused, and so is an unknown key in `site` or `claude`, or an unknown section.
- Keywords: each must hold something besides spaces and hyphens, which the matcher ignores, and an enabled source that keeps only matching items (`filter: keywords`), or a Hacker News source that searches by keyword (any without `match: any`), needs at least one. Otherwise such a source would reject every item and remember it as seen for 90 days. A source cannot have both `needs_claude: true` and `filter: keywords`: Claude screens its items before the keyword filter, which would never run.
- Ranges and forms:

  | Setting | Allowed |
  |---|---|
  | `id` | lower-case letters, digits and hyphens; each id once |
  | `kind`, `type`, `filter`, `every`, `match` | one of the values in the header of `config/sources.yaml` (`match`: `any`) |
  | `enabled`, `trusted`, `needs_claude`, `stable_only` | `true` or `false` |
  | `url` | an `http://` or `https://` link with no user name or password, whose host is an IPv6 address in brackets or ASCII letters, digits and hyphens between dots (an international name in punycode, `xn--`), with a valid port if it names one; needed by `feed`, `arxiv_rss` and `hf_papers`, and not a setting of the other kinds |
  | `repo` | `owner/name`; needed by `github_releases` |
  | `orgs` | 1 to 100 names; needed by `github_repos` |
  | `channels`, `categories` | 1 to 100 names |
  | `watch_start` | a date, `YYYY-MM-DD` |
  | `max_age_days`, `stale_after_days`, `search_days` | 1 to 3650 |
  | `timeout` (arXiv, seconds) | 1 to 120 |
  | `lookback_hours` | 1 to 8760 |
  | `min_points` | 0 to 100000 |
  | `messages` | 1 to 5000 |
  | `min_messages`, `min_people` | 1 to 1000, and at most `messages` |
  | `keywords` | 1 to 200 entries, each at most 100 characters |
  | `exclude_title_starts` | 1 to 20 phrases, each at most 100 characters; a `#` is not followed by a digit or another `#` |
  | `claude.max_items_per_run` | 1 to 1000 |
  | `claude.max_tokens` | 1 to 128000 |
  | `claude.retry_days` | 1 to 30 |
  | any other text (`name`, `note`, `platform`, `site.title`, `claude.model`, ...) | not empty |

- The Zulip `site`: `https://<name>.zulipchat.com`, with one name before `.zulipchat.com` (compared in lower case), port 443 or none, and a final `/` at most: no user name, other port, path, query or fragment.

Merge the change into `main` through a pull request; the next hourly run picks it up, or run the workflow by hand from the Actions tab. To test it first, run `python -m news.fetch --dry-run --source <id>` locally.

The keyword list, the Claude model and the synonym groups are in the same two config files.

## Claude summaries

- Add `ANTHROPIC_API_KEY` as a secret of the `github-pages` environment (Settings, Environments, github-pages, Environment secrets, Add environment secret). The workflow switches the Claude step on only when the secret exists.
- Why an environment secret: only jobs running on `main` may use the `github-pages` environment, so only they can read its secrets. A repository secret would also reach a workflow pushed on any branch, and every BAIF member can push branches here. A repository secret with the same name still works, but is less protected.
- The model is `claude-haiku-5-5` by default (`claude.model` in `config/sources.yaml`). To change it without a commit, set the repository variable `CLAUDE_MODEL`.
- Each run logs input and output token counts; `meta.json` keeps them under `claude`, the same-story check included, with `same_story_checked` and `same_story_found` counting its answers.
- If Claude refuses to judge an item (rare), the item is kept with its source text and no summary, and is not sent again. With a Sonnet or Opus model the request first falls back to another model server-side; a refusal means the whole chain declined.
- Set a monthly spending cap on the key in the Claude Console.

A key that no request can carry, such as one pasted with a line break inside it, counts as missing: the job's log says `[keys] ANTHROPIC_API_KEY is not used` with the reason, never the key, and the run goes on without it. The same holds for every other secret. If you set `ANTHROPIC_BASE_URL`, to reach Claude through a gateway, it has to be an `https://` address (or an `http://` one of your own machine) without a user name, password, query or fragment; otherwise the Anthropic key is not used either.

To rotate the key: create a new key in the Claude Console, replace the `ANTHROPIC_API_KEY` secret with it, run the workflow once by hand to check, then revoke the old key.

### Through OpenRouter (instead, or as a backup)

The same model (Claude Haiku 5.5, same prompt and schema) can also be reached through OpenRouter:

- Add `OPENROUTER_API_KEY` as a secret of the `github-pages` environment, the same way. Use a key made for this site with a monthly credit limit (for example $5), not a shared key: the site needs well under $1 a month.
- The workflow uses Anthropic when `ANTHROPIC_API_KEY` is set and OpenRouter only when it is not. `meta.json` records the route under `claude.route`.
- With both keys set, OpenRouter is the backup: if a request through Anthropic fails (no credit left, a revoked key, an outage), the job sends it again through OpenRouter, and the rest of that run stays on OpenRouter. The next run tries Anthropic first again. `meta.json` then shows `claude.fallback: true`, and its `errors` list keeps the Anthropic error, so the cause stays visible.
- `CLAUDE_MODEL` and `claude.model` keep Anthropic's names (`claude-haiku-5-5`); the job translates them to OpenRouter's (`anthropic/claude-haiku-5.5`). The server-side fallback for Sonnet and Opus is Anthropic-only.

Without a working route, the page still updates: new items show the source's own text, nothing is hidden, and each run retries them for 3 days. Posts from sources marked `needs_claude` wait instead.

To move to Anthropic: add `ANTHROPIC_API_KEY` (the next run uses it, with OpenRouter as the backup). To drop the backup, delete `OPENROUTER_API_KEY` and ask the OpenRouter admin to revoke the site key. Stored summaries stay as they are; nothing is judged again.

## Lean Zulip

A Zulip bot, "BAIF news reader", reads the Lean Zulip once an hour and never posts. Its address and key are the `ZULIP_EMAIL` and `ZULIP_API_KEY` secrets of the `github-pages` environment. Every channel it reads is web-public: anyone can read it without an account.

- `lean-zulip` (trusted): every new topic in "General announcements" and "Project announcements", moderated channels with about one new topic every two or three days.
- `lean-zulip-discussions` (judged by Claude): new topics in `general`, "AI authored projects", "Autoformalization" and "Machine Learning for Theorem Proving" that, within 48 hours of their first message, reach 10 messages from 5 people (`min_messages`, `min_people`, `lookback_hours`). A topic below the thresholds is not marked seen, so it can still qualify on a later run.

A source's `site` is the Zulip organization, `https://leanprover.zulipchat.com` unless set. Only organizations on `zulipchat.com` are accepted: only their message links keep the part that gives each message its own id.

Each item shows the topic title, links to its first message, and keeps up to 600 characters of that message. Zulip returns a channel's newest messages, so for each topic that qualifies the job also asks for the topic's real first message, to skip old topics that only have new replies. Messages from Zulip's own bots (Notification Bot, Welcome Bot) are ignored: when a topic moves to another channel, Notification Bot leaves "This topic was moved to …" as the only message in the old topic, which would otherwise look like a new topic. An item is known by the id of its first message, which Zulip keeps when a topic is renamed or moved, so a renamed topic does not come back as a new item; the page keeps the name it had when it was collected.

If a channel is renamed, its run reports "channel(s) failed" in `meta.json` and the other channels still work; update the names in `channels`. To replace the key: in Zulip, open Settings, Personal settings, Bots, and generate a new API key for the bot (or deactivate the bot to stop it at once), then update `ZULIP_API_KEY`.

## If the page stops updating

GitHub disables scheduled workflows in a public repository after 60 days with no repository activity. The page shows a warning when its data is more than 3 hours old. To turn the schedule back on: open the Actions tab, select "Update news", and press "Enable workflow". Then run it once by hand.

## One-time setup (organization admin)

1. Make the repository public. Actions minutes are free for public repositories; a private one would spend about 720 to 1,440 of the organization's included minutes a month, and Pages on a private repository needs a paid plan.
2. Settings, Pages: set the source to "GitHub Actions".
3. Settings, Actions, General: set workflow permissions to "Read and write".
   `main` can require pull requests, since the workflow never pushes to it. On the `data` branch, block only deletion and force pushes (a ruleset): the workflow pushes to it as `github-actions[bot]`, and people commit corrections to it directly.
4. Optional: add `ANTHROPIC_API_KEY` (or `OPENROUTER_API_KEY` as a stopgap), and `ZULIP_EMAIL` and `ZULIP_API_KEY`, as secrets of the `github-pages` environment (see Claude summaries and Lean Zulip).

## Contributing and releases

### Find something to work on

Anyone can pick up an issue in this repository. For now we are working on [issue #18](https://github.com/Beneficial-AI-Foundation/ai-formalization-news/issues/18), a second backend for the hourly job, written in Lean 4. It is split into small tasks, each with an issue of its own and meant for one pull request.

In the task table of issue #18, look for a task that is both:

1. **Not waiting for another task.** Its "Needs" column is empty (`—`), or everything listed there is done. "Status" then says `ready`.
2. **Open to everyone.** Its "Who" column says `open`. The `team` tasks are kept for BAIF.

Then:

1. **Read the task's own issue, and the rules in issue #18, right before you start.** BAIF team members may update the issues at any time, so read them again even if you know them.
2. Comment on the task's issue that you would like to do it, and wait to be assigned, so that two people do not do the same work.
3. Open one pull request for the task, with its ID at the start of the title, for example `[1d] Answer strip_html and clean_line in Lean`. For these tasks, leave `CHANGELOG.md` alone and put your suggested line in the pull request; a maintainer adds it.

### Pull requests

Changes to `main` go through pull requests. Each pull request adds a line to `CHANGELOG.md` under Unreleased, in the group that fits (Added, Changed, Fixed or Removed), written for readers of the page and linking to the pull request; the pull request form has a reminder. A change nobody outside would notice, such as a test or a comment, needs no line, and neither does a fix to an item on the `data` branch.

### Releases

Releases mark milestones, not every change: v0.1.0 is the site as it ran in December 2026, v0.2.0 (8 December 2026) added lab news, grouping and ranking, and v1.0.0 is to run the hourly job on the Lean backend ([issue #23](https://github.com/Beneficial-AI-Foundation/ai-formalization-news/issues/23)). Version numbers follow Semantic Versioning, so a fix between milestones would be, for example, v0.2.1. To release version 1.0.0:

1. In a pull request, move the lines under Unreleased into a new section `## [1.0.0] - YYYY-MM-DD` below an empty `## [Unreleased]`, and update the links at the end of the file: `[Unreleased]` compares from `v1.0.0`, and a new `[1.0.0]` link points at its release. Set the same version in the footer text of `site/index.html` and in `pyproject.toml`. A test checks that the three agree and that the changelog's headings, dates and links are in order.
2. After merging, tag the release pull request's merge commit, with that commit's changelog section as the notes. Until the release exists, the footer's "latest release" link still opens the previous one.

   ```
   sha=$(gh pr view NUMBER --json mergeCommit --jq .mergeCommit.oid)
   git fetch origin && git switch --detach "$sha"
   notes=$(mktemp) && .venv/bin/python -m news.changelog 1.0.0 > "$notes" &&
     gh release create v1.0.0 --target "$sha" --title v1.0.0 --notes-file "$notes"
   git switch main
   ```

   `news.changelog` fails, and the release is not created, if the changelog is malformed or the section is missing or empty.

## Licence

Code: MIT (see `LICENSE`). Headlines and summaries belong to their sources; each item links to the original. Fonts: Manrope and Poppins under the SIL Open Font License (`site/fonts/OFL.txt`). Search: MiniSearch under the MIT licence (`site/vendor/MINISEARCH_LICENSE.txt`).
