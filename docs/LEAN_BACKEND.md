# The Lean backend: what it must do, and what we prove

Issue #18 adds a second backend for the news pipeline, written in Lean 4, and issue #22 proves
properties of it. This file holds the exact statements both issues refer to. The names are those
of the Python backend (`news/`), as of the fixes in D51; the Lean functions mirror them, and on the
same input both backends must behave as described here.

## Terms

- **Run**: one execution of `python -m news.run`.
- **Archive**: every stored item, by id, loaded with its checks at the start of the run
  (`Archive(data_dir, Validator())`). The **final archive** is the archive after intake, Claude's
  verdicts and the same-story answers; every output is built from it.
- **Visible**: a stored item without `hidden: true`.
- **Judged**: `relevant` is not null. For the points of an entry, `score` must also be not null.
- **Readable date**: a date `parse_iso` reads.
- **Entry**: a group of visible items found by `group_ids`, or a single visible item. Entries are
  ordered by their newest item, newest first, in the order `sort_newest_first` gives items:
  `published`, then id, compared as strings, descending.
- **Limits** (the hourly job's): 300 entries in `news.json`, 300 items in `hidden.json`, 50 entries
  in `feed.xml`, 300 characters of search text; a group spans at most 7 days; a same-story request
  checks at most 100 items (`CHECK_LIMIT`, or `max_items_per_run` if lower), each with its 200
  nearest items (`REACH`), and sends at most 300 (`POOL_LIMIT`); the retry window is
  `claude.retry_days`.
- **Admitted**: an item stored under a new id during the run. There are three ways: an item taken
  at intake, a screened item Claude judged on topic, and a held-back copy released because the item
  it stood behind was hidden.

## Properties to prove (#22)

Each property has a number; the proofs library lists the Lean name of each, next to these words.

### 1. Nothing lost, nothing repeated

- **P1.1 Normalisation.** `normalize_url` either rejects a link (it has no host) or returns a link
  that `normalize_url` returns unchanged. `normalize_title` returns a title it returns unchanged.
- **P1.2 Ids.** `make_id(u)` depends only on `normalize_url(u)`. arXiv abs, pdf and html links to
  one paper (any version), and its Hugging Face paper page, get `arxiv:<id>`. A link to a message on
  a `*.zulipchat.com` host (`#narrow/.../near/<n>`) gets `zulip:<host>/<n>`, whatever topic or
  channel the link names, so different message numbers on one host get different ids. Other links
  get `u:` and a hash of the normalised link.
- **P1.3 Dedup at intake.** A fetched item whose id is stored, or is the current id of exactly one
  item stored under an earlier id, is not stored again: it only adds its coverage (P1.6). A fetched
  item whose id, or whose earlier link id (the `u:` id of its own link, which Zulip messages had
  before), is in the seen store is skipped. Apart from the keyword filter and screening, intake
  leaves an item out only for these reasons, because it repeats an item already taken in this run,
  or because its title key matches a title kept in the last 7 days or that of an item waiting for
  Claude (it is then held back).
- **P1.4 Store operations.** After `put(i)`, `get(i.id)` is `i`, `i` sits in the month of its
  `published`, and every other id gets what it got before. After `remove(x)`, `get(x)` is nothing
  and every other id gets what it got before. No id is in two months.
- **P1.5 The run's archive.** The final archive's ids are exactly the loaded ids and the admitted
  ids, each once. A loaded item changes only by a later copy's coverage (P1.6), a verdict from
  Claude (P2.2) or a same-story answer (P2.5).
- **P1.6 Coverage.** `with_coverage(target, copy)` changes only three fields. `also_from` gains the
  copy's source, in sorted order, unless it is the target's own source or already there; each count
  in `engagement` becomes the larger of the two; `earliest_published` becomes the copy's
  `published` when that is readable and earlier than every readable date the target has (or the
  target has none). It returns nothing exactly when nothing changes. Merging the same copy twice
  changes nothing, and for one target, merging several copies in any order gives the same record
  (equal as JSON values; the order of keys in the file may differ). At intake, a copy's coverage
  goes to the stored item with its id, or else to the one item stored under an earlier id whose
  current id it is; a copy matched only by its title adds none.
- **P1.7 Loading the archive.** Loading either stops with an error or holds exactly the rows of the
  month files, each under its own id, with the values written. It stops when a file is not JSON,
  an object repeats a key, a number is not a whole number of at most 18 digits, a row fails the
  schema, `month` differs from the file name, or an id appears twice, in one file or across files.
  Month files the backend writes from a valid archive always load.
- **P1.8 What the page reads.** The ids in `news.json` are exactly the items of the first 300
  entries of the final archive (all of them, if there are fewer), each once. The ids in
  `search.json` are exactly the visible ids, each once. Both use the same groups: in `news.json` an
  item of a group carries `group`, its lead's id, and a single item has none; in `search.json` the
  group column holds the lead's id or is empty.

### 2. Readers see what was decided

- **P2.1** No hidden item appears in `news.json`, `search.json` or `feed.xml`.
- **P2.2 Verdicts.** After Claude's verdict on a stored item, the item is hidden exactly when it
  was hidden before, or the verdict types it as an opportunity, or the verdict is "not relevant" and
  its source is not trusted (a source no longer in the config counts as not trusted). So an item
  from a trusted source is never hidden as off topic, and every opportunity is hidden.
- **P2.3 Screening.** Every item stored from the screening queue (sources marked `needs_claude`,
  with Claude on) has `relevant: true` and a type other than opportunity.
- **P2.4** A later copy never changes a stored item's `relevant`, `score`, `summary`, `type`,
  `hidden` or `same_as` (P1.6).
- **P2.5 Same-story answers.** `same_as` is absent (no usable answer stored), null (Claude found no
  match) or an id. An item is checked when it is visible, judged, has no `same_as`, and was fetched
  within the retry window (inclusive; an unreadable fetch time counts as now). It is compared only
  with visible, judged items and the other items checked. For each item asked about, the first row
  of the reply decides: an empty answer stores null; an id is stored only when it names a different
  item that was sent and both have readable `published` dates at most 7 days apart; any other first
  row stores nothing, and the item stays eligible while the conditions above hold. Rows for items
  not asked about are ignored.
- **P2.6 Joining by verdict.** When `group_ids` processes a stored `same_as` between two visible
  items, it joins their groups, as the groups stand at that step, whenever the joined group spans at
  most 7 days of `published` dates.
- **P2.7** Every `group` value in `news.json` names an item in `news.json`.

### 3. The data files are well formed

- **P3.1** Every item in `news.json`, `hidden.json` and the archive files meets
  `schema/news.schema.json`, and archive items never carry `rank` or `group`.
- **P3.2** The ids in `hidden.json` are exactly the 300 newest hidden items (all, if fewer).
  `feed.xml` has one entry for each of the first 50 entries of `news.json`; it links to the entry's
  lead and lists each other item's title, source and link in its text. Each search text is at most
  300 characters.
- **P3.3** `feed.xml` is well-formed XML 1.0 whatever characters the items hold: characters XML does
  not allow are left out.
- **P3.4** `sort_newest_first` returns a permutation of its input, ordered by `published` and then
  id, compared as strings, descending. For readable dates in the stored form this is newest first.
- **P3.5 Groups.** Every group from `group_ids` has at least two items, its lead among them; every
  item has a readable `published` date; and the latest is at most 7 days after the earliest.
- **P3.6 Ranks.** In `news.json` all items of an entry carry the same `rank`, or none; an entry has
  a rank exactly when one of its items has a readable `published` or `earliest_published`. In
  `hidden.json` each item is its own entry, under the same rule.
- **P3.7 Points.** `point_units` of an entry is 400 × (base + coverage) plus the largest, over its
  items, of max(min(`hn_points`, 200), 10 × min(`hf_upvotes`, 20)). The base is the lead's score if
  the lead is judged; else the score of the judged item that appeared first (by `first_seen`, items
  with no readable date last, then by id); else 3. Coverage is min(2, platforms − 1), counting the
  platforms of the items' sources and of their `also_from`. It is a whole number from 400 to 3000.
  The rank, `round(days + 7 × log2(point_units / 400), 6)`, uses `Float`, which the Lean kernel
  cannot reason about, so it is left to the parity tests (#18).
- **P3.8 Request size.** With the hourly limits, `plan_check` checks at most min(100,
  `max_items_per_run`) items, all of them in the pool, and the pool holds at most 300 items, each of
  them checked or visible and judged.

### 4. Behaviour is predictable

- **P4.1** `item_matches` is monotone: for one item, adding a keyword never removes a match.
- **P4.2** Claude's verdicts never split a group the fixed rules made: two visible items that the
  repository-series and link rules alone put in one group stay in one group once the verdicts are
  added.
- **P4.3** For one entry (its items and the platform map otherwise fixed), another platform in an
  item's `also_from`, a larger count, or a higher base score never lowers `point_units`.

### Held by types, not by theorems

- Stored and published items are separate types, so `rank` and `group` never reach the archive; the
  JSON encoder writes exactly what each type holds.
- Scores (1 to 5) and counts (below 10^18) are subtypes.
- The rank takes no clock, so it cannot depend on the time of the run.

### Proof rules

No `sorry`, no `native_decide`, and no axioms beyond Lean's standard ones: CI builds the proofs
library on every pull request, fails on any `sorry` or `native_decide`, and checks with
`#print axioms` every theorem listed here. The proofs are about the definitions the executable
runs; the executable does not depend on the proofs library.

## What the Lean backend must match (#18)

### Files and state

- The data branch files are shared: `news.json`, `hidden.json`, `archive/YYYY-MM.json`,
  `search.json`, `seen.json`, `meta.json` and `feed.xml`. JSON is written byte for byte as Python's
  `dump_json` writes it (`indent=1`, non-ASCII kept, keys in Python's order; the keys in
  `engagement` follow the order in which the counts arrived), or switching backends makes a commit
  that only changes formatting.
- `http_cache.json` is optional state kept in the GitHub Actions cache, not on the data branch: the
  validators of each URL, and each source's `last_fetch`, `last_post` and `watched_since`. A
  source's new validators are kept only once its items are processed; when it fails, they are
  dropped and the earlier ones stay. Sources marked `needs_claude` are always fetched in full.
- Archive files hold only whole numbers of at most 18 digits (D51).
- `rank` is printed as Python's `json.dumps` prints a float (its shortest round-trip form), from
  `round(days + 7 × log2(point_units / 400), 6)` computed as Python computes it.

### Intake

- A row with a link `normalize_url` rejects, or one that fails the schema, is skipped on its own. A
  reply the parser cannot read loses that source for the run; the RSS and Atom parser accepts some
  damaged feeds that still have usable entries, and the Lean parser must accept the same fixtures.
  A source that fails does not stop the others.
- Which copy of an item a run keeps follows `news/run.py`: the first in the order of
  `config/sources.yaml`, except that with Claude off a screened copy does not reserve its id (a
  later ordinary copy is kept), while an ordinary copy rejected by keywords does. #32 may change
  this rule.
- Zulip sources in the config: the config admits a Zulip source only on
  `https://<name>.zulipchat.com`, with one label before `.zulipchat.com`, port 443 or none, and no
  user part, path, query or fragment (D53). That rule decides which sources may be configured, not
  what id a link gets.
- Ids of delivered and stored links, whatever source delivered them (`make_id` in
  `news/dedup.py`): `normalize_url` lower-cases scheme and host, drops a default port and `utm_*`
  parameters, and drops the fragment unless the host ends in `.zulipchat.com` and the fragment
  starts with `narrow/`. Then an arXiv link gets `arxiv:<id>`; a link whose host ends in
  `.zulipchat.com` and whose fragment is `narrow/.../near/<n>` gets `zulip:<host>/<n>`, also on a
  host with more labels (`a.b.zulipchat.com` gives `zulip:a.b.zulipchat.com/41` and `/42`); and any
  other link gets `u:` and the first 16 hex digits of the SHA-1 of the normalised link. So a Zulip
  link on another host loses its fragment first: messages 41 and 42 on `chat.example.org` share one
  `u:` id.

### Configuration

- `--config` is read as YAML when the program runs; a JSON copy made in CI can only serve the
  bundled default.
- The config holds no regular expressions. A feed source's `exclude_title_starts` is a list of up
  to 20 phrases (D53, `title_starts_with` in `news/sources/feed.py`). An entry is skipped when its
  parsed title starts with a phrase (checked first, before the category filter) or, for a social
  source, when its full text does: the entry's summary, else its first content value, with HTML
  tags removed, entities decoded and whitespace collapsed (checked after the category filter, and
  before the text is cut for display). A phrase matches from the first character of the text as
  given, ASCII letters in either case and every other character exactly, with `#` taking one or
  more ASCII digits (all of them). If the phrase's last character is an ASCII letter, digit or
  `_`, or `#`, the next character of the text, if any, must not be an ASCII letter, digit or `_`;
  any other phrase is a plain prefix (`a-` matches `a--b`, `Re:` matches `Re: x`). Both backends
  read the config in the same YAML subset and check the same settings (D53).
- Title keys already in `seen.json` stay valid: `normalize_title` uses NFKD, so "Ｌｅａｎ proof
  assistants" has a key, while ASCII-only folding would give it none. A change of rule needs a
  migration of the stored keys.

### Parity tests

The proofs (#22) show that the Lean backend has the properties above, not that it matches Python;
that rests on differential tests, which give both backends the same input and compare what they
produce. Three kinds run on every pull request, and a fourth runs alongside the live job before
the switch.

Whole runs:

- Replay the same recorded HTTP exchanges (status and headers included, at the transport) and Claude
  replies to both backends, with the wall clock and the deadlines fixed, and compare every file they
  write except the elapsed times `duration_seconds` and `claude.seconds` in `meta.json`.
- Handovers: from the same populated data, run Python then Lean, and Lean then Python, and compare
  each step with Python then Python; once without `http_cache.json` and once with it, including a
  failed parse retried with the earlier validator.
- A run that finds nothing new leaves `news.json`, `hidden.json`, `search.json`, `feed.xml` and the
  archive unchanged (`meta.json`'s `last_run` and the cache's `last_fetch` change by design).
- A damaged archive stops the run before any request or write.
- Fixtures include a config file created after the build, a reply with one unreadable row, a
  recoverable RSS feed, and earlier state: an item stored under an old Zulip id, a held-back copy,
  and an item not yet checked for the same story. Recorded exchanges use dummy credentials.

Single functions, which find a mismatch that no whole-run fixture happens to reach:

- A small Lean command (for example `news-lean eval`) reads JSON lines, each naming a pure function
  and its arguments, and writes one JSON line per call: the result, or the error (such as a rejected
  link). A Python test sends the same lines to the Python functions and requires equal results, and
  the same calls to fail.
- It covers the pure functions behind the properties, among them `normalize_url`, `make_id`, `normalize_title`,
  `title_key`, `item_matches`, `with_coverage`, `point_units`, `sort_newest_first`, `group_ids`,
  `plan_check`, the answer check of `match`, `news_document`, `hidden_document`, `search_document`,
  `rank_document` and `build_atom`.
- The inputs are generated from fixed seeds: the link grid and random links of the URL tests, random
  titles in many scripts (full-width letters, accents, combining marks, emoji), and random archives
  with groups, ties in `published`, unreadable dates and every state of `same_as`; plus every item
  stored on the data branch. Pull requests run a sample; a weekly job runs millions of links.

The stored archive:

- Each backend has a mode that builds every output (`news.json`, `hidden.json`, `search.json` and
  `feed.xml`) from an archive without fetching or asking Claude. Both build from the latest archive
  on the data branch, and from a snapshot kept in the tests so a failure can be reproduced, and the
  files must be identical.

Alongside the live job, before the switch:

- The Python run records what it received: each HTTP exchange (request, status, headers and body,
  with credentials removed), each Claude request and reply, and the clock readings and deadline
  decisions. The recording is kept as a workflow artifact, not on the data branch.
- The Lean backend then runs on a copy of the data as it stood before the Python run, replaying the
  recording, and every difference in the files it writes is logged, without publishing. Both runs
  see the same input, so a difference is a real one, and Claude is not asked twice. A recording
  that shows a difference becomes a fixture.
- The recording mode is built in the Python backend first, before any Lean code, and a recording
  replayed through Python must reproduce its own run.

Parity ends where the files are written. Committing and pushing them
(`.github/scripts/data_branch.sh`) has its own tests, and the Lean backend does not change it.

### The switch

The switch to `lean`, a manual run included, waits until the parity tests pass and groups 1 and 2
above are proved.
