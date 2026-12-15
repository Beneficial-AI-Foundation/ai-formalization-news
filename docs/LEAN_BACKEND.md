# The Lean backend: what it must do, and what we prove

Issue #18 adds a second backend for the news pipeline, written in Lean 4, and issue #22 proves
properties of it. This file holds the exact statements both issues refer to. The names are those
of the Python backend (`news/`), as of the fixes in D51 and the Python changes of phase 0a of the
plan for #18 (D52 to D54); the Lean functions mirror them, and on the same input both backends must
behave as described here.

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

- **P1.1 Normalisation.** `normalize_url` either rejects a link (it has no host, or Python's URL
  parser refuses its host, as for a full-width colon) or returns a link that `normalize_url` returns
  unchanged. `normalize_title` returns a title it returns unchanged.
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
  ids, each once. A held-back copy is released only when no stored item has its id or its current
  id (`make_id` of its link), directly or as the current id of the one item stored under an earlier
  id, as at intake; otherwise the next held copy is tried (D52). So a release never replaces a
  stored row. A loaded item changes only by a later copy's coverage (P1.6), a verdict from Claude
  (P2.2) or a same-story answer (P2.5).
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
  schema, `month` differs from the file name, or an id appears twice, in one file or across files,
  and when a stored link does not normalise or a stored text cannot be written as UTF-8 (a lone
  surrogate) (D52). The archive is loaded before any source is fetched. Month files the backend
  writes from a valid archive always load.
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
  match) or an id. An item is eligible when `unchecked` returns it: visible, judged, no `same_as`,
  and fetched within the retry window (inclusive; an unreadable fetch time counts as now).
  `plan_check` chooses which eligible items one request asks about; the rest stay eligible. Items
  are compared only with visible, judged items and the other items checked. When the request gets a
  reply (no request starts after the Claude cutoff, 480 s into the run, and a reply that arrives
  after it is still used), the reply's first row for each item asked about decides
  (`accept_matches`, D52): an empty answer stores null; an id is stored only when it names a
  different item that was sent and both have readable `published` dates at most 7 days apart; any
  other first row stores nothing, and the item stays eligible while the conditions above hold. Rows
  for items not asked about are ignored.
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

Phase 0a of the plan for #18 made the Python backend the reference for the rules below; where a
rule comes from it, the decision that records it is cited: D52 (stored rows and incoming items),
D53 (one config language) or D54 (deadlines and error wording), in `docs/IMPLEMENTATION_NOTES.md`.

### Files and state

- The data branch files are shared: `news.json`, `hidden.json`, `archive/YYYY-MM.json`,
  `search.json`, `seen.json`, `meta.json` and `feed.xml`. JSON is written byte for byte as Python's
  `dump_json` writes it (`indent=1`, non-ASCII kept). Objects keep their keys in the order Python
  has them, which differs from item to item (each field is added when it is first set, so one item
  can have `engagement` before `same_as` and another after it), and an absent field stays absent
  rather than null. Both backends therefore keep objects as ordered pairs from reading to writing.
- `http_cache.json` is optional state kept in the GitHub Actions cache, not on the data branch: the
  validators of each URL, and each source's `last_fetch`, `last_post` and `watched_since`. It is
  written with sorted keys and non-ASCII escaped (`json.dumps(..., indent=1, sort_keys=True)`). Only
  an attempt that is accepted stages its validators (D54); a source's new validators are kept only
  once its items are processed, and when it fails, they are dropped and the earlier ones stay.
  Sources marked `needs_claude` are always fetched in full.
- JSON is decoded by a policy for each boundary. Archive files hold only whole numbers of at most
  18 digits (D51), checked on the number as written, before it is converted. Hacker News and
  Hugging Face replies keep a whole number of more than 18 digits as text (`bounded_int`), so long
  ids stay distinct; the other sources read numbers as Python's `json` does.
- `rank` is `round(days + 7 × log2(point_units / 400), 6)`, computed with Python's operations, and
  printed as Python's `json.dumps` prints a float (its shortest round-trip form, such as `0.0` or
  `1.2e-05`). The Lean backend takes `log2(point_units / 400)` from a table of Python's results
  (2,601 slots, for `point_units` from 400 to 3,000, of which 1,407 occur) rather than from the C
  library; Python keeps `math.log2` as the independent reference the table is checked against. The
  elapsed times in `meta.json` (`duration_seconds`, `claude.seconds`) are floats too, and are not
  compared.
- `meta.json` reports a failed request, a reply that cannot be read, a failed Claude call and a
  skipped row in fixed words of our own, which both backends write, never in the text of a Python or
  Lean library (D54; see "Errors and warnings" below).

### Intake

- Rows: every row a source's parser returns goes through `prepare_items` (in `news/fetch.py`), in
  the parser's order, before the age filter (`within_age`) reads its date (D52). A row is skipped on
  its own, with a problem line, when its link is not text, when a text of the row as delivered
  (keys included) cannot be written as UTF-8, when `normalize_url` or `make_id` rejects its link,
  or when `row_problem` refuses it (the archive's own check of a stored row: the row read back as a
  month file reads it, then the schema, its texts and its link); the first of these that applies
  is reported. Only the rows that pass count toward the source's newest post (`last_post`) and go
  on to the age filter, so a row older than `max_age_days` with a bad link is still reported.
- A reply the parser cannot read, or a row it cannot read (such as a `null` in the Hugging Face or
  releases list), loses that source for the run. A source that fails does not stop the others.
- Dates in feeds are read as `feedparser` reads them. Its ISO 8601 reader fills some parts a date
  leaves out (such as the year of `--11-05`, or the century of a two-digit year) from the clock;
  they come from the run's start (`now`) instead, so the same reply gives the same date on any day
  (D55).
- Where a bad link is reported depends on whether the parser reads the link with Python's URL
  parser before `prepare_items` does. Both backends must report the same warnings, in the same
  order:
  - The arXiv readers read every entry's link: `arxiv` tries the entry's id, then its link, and
    `arxiv_rss` reads the link after its announce-type filter. A link Python's URL parser refuses
    (an invalid IPv6 address, or a host with a character that becomes `:` or `/` under NFKC, such
    as a full-width colon) skips the entry with a problem line naming the link that failed
    (`skip_entry`). A link that parses but is not a paper link, one with no host included, skips
    the entry without a warning.
  - The feed reader reads the link only to find a social post's author, when neither the source's
    `author` setting nor the entry names one (`mastodon_author`); there a refused link skips the
    entry the same way. Every other bad link, in a blog or newsletter, in a social source with an
    author, or in any other kind of source, reaches `prepare_items` and is reported there, as is a
    link with no host (`https:example.org`), which the URL parser does not refuse.
  - Zulip skips a topic whose name cannot be written as UTF-8 after its look-back check and before
    its message counts are checked or its first message is looked up, and one whose channel's
    display name cannot be written after that lookup and before its link is built, each with a
    problem line.
  - An entry a parser leaves out before reading its link is never reported: one with no `http`
    link, a title or social text that starts with an excluded phrase, a category not asked for, or
    one dropped by another of the parser's own filters (an arXiv announce type, Hacker News's
    keywords, points and look-back window, a draft or excluded pre-release, a Zulip topic older than
    its look-back window).

  The source's warning is then, joined by `; `: the source's own notices (such as arXiv's skipped
  or full second page, failed Zulip channels, skipped or failed Hacker News searches), then
  `{n} unreadable entr(y|ies) skipped, first: {line}` for the entries the parser skipped
  (`entry_warnings`), then `{n} malformed item(s) skipped, first: {line}` for the rows
  `prepare_items` skipped. That text passes through `writable` and is cut to 300 characters by
  `clip`; a staleness note (`no new post since ...` or `no dated post seen since ...`) is added
  last, whole, and the text before it is cut to leave room for it.
- Feeds: the parser reads the reply as bytes (D52: `feedparser` gets the body as a byte stream, so
  it never reads a file by that name), handles the byte order mark, the encodings our feeds
  declare, bytes that do not decode, and the document type declaration, and never resolves external
  entities or uses the network. It gives the fields the sources read, including the arXiv
  namespace fields (`arxiv_announce_type`). The two backends' parser rows (what a source's parser
  returns, its own filters applied) and their warnings are compared before `prepare_items` and the
  age filter.
- Which copy of an item a run keeps follows `news/run.py`: the first in the order of
  `config/sources.yaml`, except that with Claude off a screened copy does not reserve its id (a
  later ordinary copy is kept), while an ordinary copy rejected by keywords does. #32 may change
  this rule.
- Held-back copies are kept while the item they stand behind waits for Claude, whether or not
  Claude is on, so a later rejection can release them (D52). A held-back copy in `seen.json` that
  `row_problem` refuses, or one held under an id that cannot be written as UTF-8, is dropped when
  the file is loaded, with a log line (`keep_storable_alts`).
- The seen store's 90-day window: an expired id still counts during intake, and expired ids are
  pruned at the end of the run.
- Ids of delivered and stored links, whatever source delivered them (`make_id` in
  `news/dedup.py`): `normalize_url` lower-cases scheme and host, drops a default port and `utm_*`
  parameters, and drops the fragment unless the host ends in `.zulipchat.com` and the fragment
  starts with `narrow/`. Then an arXiv link gets `arxiv:<id>`; a link whose host ends in
  `.zulipchat.com` and whose fragment is `narrow/.../near/<n>` gets `zulip:<host>/<n>`, also on a
  host with more labels (`a.b.zulipchat.com` gives `zulip:a.b.zulipchat.com/41` and `/42`); and any
  other link gets `u:` and the first 16 hex digits of the SHA-1 of the normalised link. So a Zulip
  link on another host loses its fragment first: messages 41 and 42 on `chat.example.org` share one
  `u:` id. Which Zulip sites a source may use is a config rule (see "Configuration").
- Claude replies are accepted as Python accepts them: the request asks for a JSON schema, but the
  reply is read with Pydantic's coercions (`"false"` reads as false, `"9"` as 9, which is then
  clamped to 5, extra fields are ignored). The rules for accepting a reply are specified apart from
  the schema sent. A reply whose token counts are not whole numbers of at least 0 (a boolean
  included), whose content is not a list, or which has a text block whose text is not text, fails
  the call with `unexpected reply` before anything is counted (D54).

### Requests and deadlines

- Deadlines are counted from the start of the run (`Deadline` in `news/util.py`, on a clock tests
  replace; the clock starts when `run` begins, after the config is loaded): 150 s for fetching
  (`FETCH_SECONDS`) and 480 s for Claude's requests (`RUN_SECONDS`, 540, less
  `PUBLISH_RESERVE_SECONDS`, 60) (D54). They are cutoffs for starting attempts, waits included, not
  for ending them. The 60 s after the Claude cutoff are a reserve held back for building, checking
  and writing the files, not a stop: nothing interrupts building or writing, and the job's
  25-minute `timeout-minutes` is the outer stop.
- No request starts with less than 1 s left before its phase's cutoff (`MIN_ATTEMPT_SECONDS`), and
  no wait starts that would leave less; the clock is read once, after any wait, for both that check
  and the attempt's limit. A source reached with less than 1 s left is skipped with the warning
  `time budget used up; fetched on the next run`.
- Source requests retry in our own loop (`HttpClient.get`): at most 3 attempts (`ATTEMPTS`), with
  waits of 0 s before the second and 2 s before the third (`RETRY_WAITS`). A failure to connect, a
  timeout, a lost connection (a reply cut short included) and a status of 429, 500, 502, 503 or 504
  are retried; any other status of 400 or more, too many redirects, an invalid address and running
  out of time are not. A server's `Retry-After` is ignored. A retry starts again from the source's
  address, so a redirect chain is followed again, and a cookie that a failed attempt's reply set is
  sent with the retry.
- Each source attempt is limited as a whole, connect and body together, to the source's timeout
  (20 s, `TIMEOUT_SECONDS`, or the arXiv source's `timeout`) or the time left, whichever is shorter.
  The clock is checked when the headers are in, before the status is read, before each read of the
  body, and after the response is closed, before it is accepted: an attempt past its limit fails,
  whatever its status, with `timed out`, or `time budget used up` when the time left set the limit.
- What can still run past a cutoff, with no fixed bound claimed: in a source attempt, connecting,
  the reply's headers, and each redirect hop with its body (each socket operation there gets the
  whole limit as the attempt starts), the several socket reads that one read of the body can need
  (a compressed body's first bytes, a chunk's size line), and looking up the host's address, which
  the socket timeout does not limit at all; and a Claude attempt in flight (below).
- At the fetch cutoff, a request still running, or one that can no longer start, fails its source
  with `time budget used up`, except in two cases. Hacker News skips the keyword searches left, with
  the warning `{n} keyword searches skipped (time budget)`; when every search was skipped and none
  failed, the source fails with `time budget used up`, so it stays due. arXiv skips its second page
  and keeps the first, with the warning `second page skipped (time budget); older papers may have
  been missed`, when the 3 s pause and a request no longer fit or when that request is cut; any
  other failure of the second page fails the source. A cut GitHub README lookup or Zulip request
  fails its source, so it is fetched in full on the next run. These choices read
  `FetchError.kind` (`out_of_time`).
- Claude requests retry in our own loop (`_Call` in `news/claude.py`), with the SDK's own retries
  off: one attempt and at most one retry (`CALL_RETRIES`), each with a timeout of 120 s
  (`CALL_TIMEOUT_SECONDS`) or the time left, whichever is shorter; a timeout while the time left
  set the limit ends the call with `time budget used up`. The retry follows the Anthropic SDK's
  rule (`retry_wait`): a connection error and a timeout are retried, and so is a status error when
  its `x-should-retry` header says `true`; when it says `false` it is not, even for 429 or 5xx, and
  with no such header or any other value, 408, 409, 429 and 5xx are retried. The wait is the reply's
  `Retry-After` when it is positive (`retry-after-ms`, else `retry-after` in seconds or as an HTTP
  date against `util.wall_clock`; a date Python cannot convert counts as none), and otherwise 0.5 s
  less up to a quarter at random (`util.jitter`). A wait over 60 s (`MAX_RETRY_AFTER_SECONDS`), or
  one after which less than 1 s would be left before the Claude cutoff, ends the call at once with
  `time budget used up`; a failure of the last attempt ends the call without working out a wait.
  The OpenRouter fallback then applies as for any failed call.
- A Claude attempt in flight can end well after the Claude cutoff: the SDK gives each operation of
  the attempt (looking up the host, connecting, sending, each read) the attempt's timeout, and each
  redirect it follows starts them again. A reply that arrives late is used; no later request
  starts. With less than 1 s left, no chunk of the judge step and no same-story check is sent (its
  items wait for the next run, with an error that says so), and no switch to OpenRouter is made.
- Redirects drop credentials on a change of scheme, host or port and on a downgrade, and cookies
  set by a reply are sent with later requests of the same run only, as a `requests` session does.

### Errors and warnings

The words below appear in `meta.json` (a source's `error` and `warning`, the `errors` list and
`claude.errors`), so both backends write them alike (D54).

- A failed source request reads `HTTP {status} from {url}`, or `request to {url} failed: {phrase}`
  with the phrase one of `could not connect` (DNS, refused, TLS), `timed out`, `connection lost`,
  `too many redirects`, `invalid address` and `time budget used up` (`PHRASES` in `news/net.py`).
  The address is shown by `shown_url`: trimmed of white space at either end, without a user name or
  password (everything after `//` up to the last `@` before the next `/`, `?` or `#`), its query
  kept, and cut so that the whole error fits a source's 300 characters.
- A reply a source cannot read fails it in that source's own fixed words, such as
  `not a valid feed`, `feed has no entries and no title`, `{what} response is not JSON`,
  `unexpected releases response`, `unexpected Zulip response` or `Zulip error: {msg}`; any other
  failure while reading a reply reads `unexpected error while reading the reply`, with the
  traceback in the job's log only.
- Problem lines for skipped rows: `bad link {link}: not readable`; `bad link {value}: not text`,
  the value written as compact JSON with an object's keys sorted, or `?` for a value JSON cannot
  write (NaN and infinities included), then quoted; `{link}: {path} cannot be written as UTF-8`;
  `{link}: {problem}` for a row `row_problem` refuses, where the link is the normalised one; and
  for Zulip `topic {topic} in #{channel}: a name cannot be written as UTF-8`. A schema problem reads
  `{path}: {rule} ({keyword})` (`schema_problem`): the first error by path (`Validator.errors`;
  errors at one path in the order `jsonschema` gives them), the rule in the words of
  `SCHEMA_RULES` (`breaks a rule of the schema` for any other keyword), with a missing field, the
  first field not allowed in code-point order, or the first field a forbidden form requires named
  in the path, and `item` for an empty path.
- A failed Claude call reads `HTTP {status} {type}: {message}`, with the error type and message
  the reply's body gives (the server's words; either is left out when missing), or
  `could not connect`, `timed out`, `time budget used up` or `unexpected reply` (a reply the SDK
  could not read, or one whose fields are malformed). It is framed as `{wording} (items: {ids})`,
  `same-story check: {wording}`, or, at the switch to OpenRouter, `Anthropic failed ({wording})`,
  which gains `; this run used OpenRouter instead` when the first OpenRouter attempt starts; only
  then are `fallback`, the route and the model set. A stop reason the SDK does not know reads
  `stop_reason=unknown`. `claude.requests` counts the replies received whose fields are well
  formed; a failed attempt, a retry, a malformed reply or a request never sent does not count.
- Quoting: a link, a Zulip topic, a key or an id that a line quotes from a reply or a stored file is
  written as Python's `json.dumps` writes a string with ASCII escapes (`quoted`): in double quotes,
  with `\"`, `\\`, `\n`, `\r`, `\t`, `\b` and `\f`, and every other character outside space to `~`
  as `\uXXXX` in lower-case hex (a character above U+FFFF as the two escapes of its surrogate pair,
  a lone surrogate as itself, such as `\ud800`). Where a cap applies (80 characters for a link or
  topic, `LINK_LIMIT`; 60 for a key or id, `NAME_LIMIT`), the text is first cut to its longest
  beginning whose quoted form, quotes included, fits. A name in a field's path is escaped the same
  way without quotes, except that an empty name or one holding `/` is quoted (`path_segment`); a key
  that cannot be written as UTF-8 ends the path quoted and followed by ` (a key)`; and the path is
  cut to 100 characters.
- Words a server sent (Zulip's `msg`, Claude's error type and message, a refusal's category) are
  shown as they are, except that a backslash reads `\\`, and U+0000 to U+001F, U+007F to U+009F,
  U+2028, U+2029 and lone surrogates read `\uXXXX` (`plain`), in at most 200 characters (60 for a
  category). A source's whole warning and error pass through `writable`, which writes each
  backslash as `\\` and each lone surrogate as `\uXXXX`, so an escape `quoted` wrote reads
  `\\u00e9` there.
- One escape grammar holds for all of these: each backslash starts an escape of two characters, or
  of six when a `u` follows it. A text made of several parts (a source's warning and error, 300
  characters; a Zulip or Hacker News warning, 200; the Claude errors joined in `errors`, 300) is cut
  by `clip`, which reads that grammar and never splits an escape.

### Configuration

- `--config` is read as YAML when the program runs; a JSON copy made in CI can only serve the
  bundled default.
- One configuration language for both backends (D53). `config/sources.yaml` and
  `config/search_synonyms.yaml` are read in a subset of YAML (`SubsetLoader`): one document of
  block and flow mappings and lists, plain, quoted and block (`|`, `>`) texts, and comments.
  Refused, with the line: anchors, aliases, tags and merge keys; directives (`%YAML`, `%TAG`),
  document markers (`---`, `...`) and complex keys (`? key`); a key given twice, or one that is not
  text; a text that cannot be written as UTF-8, which includes any `\u` escape of a surrogate, even
  a pair; an escape past U+10FFFF; and a control character or a byte that is not UTF-8, with lines
  counted at YAML's line breaks (`\r\n`, `\r`, `\n`, U+0085, U+2028, U+2029). A plain value that
  YAML 1.1 reads as a boolean, null or number is accepted only as `true`, `false`, `null` (or
  empty), or a decimal whole number without a leading zero or `+`, of at most 6 digits; every other
  spelling of those (`yes`, `Yes`, `~`, `017`, `0x1F`, `1_000`, `1:30`, `+5`) and every float is
  refused, while `yEs`, `09` and `1e3` are text, as PyYAML reads them. Dates are read as text, and a
  quoted value is never converted. `tests/fixtures/config-yaml-cases.json` holds raw inputs with
  the value each reads as, or a refusal, for both backends.
- Every key the config may hold is in one table, `SETTINGS` in `news/config.py`, with the source
  kinds or section it belongs to, its type, its range or allowed values, and its default. The type
  is checked first (`enabled: "false"` and `enabled: 1` are not booleans, and `max_tokens: true` is
  not a number), then the range. A key with no value, an empty text, a key the source's kind does
  not have, an unknown key in `claude` or `site`, and an unknown section are refused, and
  `exclude_titles` is refused with a message naming `exclude_title_starts`. Cross checks: each
  keyword must give the keyword matcher something besides spaces and hyphens; an enabled source with
  `filter: keywords`, or a Hacker News source that searches by keyword, needs at least one keyword;
  an empty or `null` file, or one without `sources`, is refused (`sources: []` is the empty form),
  and so is an empty synonyms file, while a missing one means no synonyms; `needs_claude: true`
  cannot go with `filter: keywords`; a Zulip source's `min_messages` and `min_people` must each be
  at most its `messages`; and source ids must differ.
- A source's `url` must pass `check_link`: no white space; `http://` or `https://`; no user name or
  password before the host (D55); a host that is an IPv6 address in brackets, or else
  dot-separated, non-empty labels of ASCII letters, digits and hyphens (an international name is
  written in punycode, `xn--`); and a port, if one is named, a number up to 65535. The `site`
  section's `url`, when given, must not hold a user name or password either (D55).
- Zulip sources in the config: the config admits a Zulip source only on
  `https://<name>.zulipchat.com`, with one label before `.zulipchat.com`, port 443 or none, and no
  user part, path (other than `/`), query or fragment, written in printable ASCII without spaces,
  scheme and host compared in lower case (`check_zulip_site`, D53); a source that leaves `site` out
  has the default checked. That rule decides which sources may be configured, not what id a link
  gets (see the ids under "Intake").
- The config holds no regular expressions. A feed source's `exclude_title_starts` is a list of 1 to
  20 phrases of at most 100 characters each (D53, `title_starts_with` in `news/sources/feed.py`).
  An entry is skipped when its parsed title starts with a phrase (checked first, before the category
  filter) or, for a social source, when its full text does: the entry's summary, else its first
  content value, with HTML tags removed, entities decoded and whitespace collapsed (checked after
  the category filter, and before the text is cut for display). A phrase matches from the first
  character of the text as given, ASCII letters in either case and every other character exactly,
  with `#` taking one or more ASCII digits (all of them); a `#` in a phrase always stands for
  digits, and a phrase in which a `#` is followed by a digit or another `#`, which could never
  match, is refused. If the phrase's last character is an ASCII letter, digit or `_`, or `#`, the
  next character of the text, if any, must not be an ASCII letter, digit or `_`; any other phrase is
  a plain prefix (`a-` matches `a--b`, `Re:` matches `Re: x`).
- The Lean backend therefore needs no regular-expression engine: keyword patterns, which the code
  generates from plain phrases (`compile_keywords`), use a dedicated matcher, and the schema's
  patterns are fixed by the one revision the Lean backend supports (below).
- Python's config check rejects anything outside these rules, so a file one backend accepts the
  other accepts too, and both compare the settings they resolve, defaults included:
  `resolved_settings(cfg)` gives every setting as JSON in the order of `SETTINGS`, with the
  fallbacks the code applies (a source's id for a missing `platform`, `[channel]` for missing Zulip
  `channels`, the repo for a missing release `label`, 20 for a missing arXiv `timeout`), and null
  only where nothing takes the setting's place. A config error stops the run before anything is
  fetched; it names the file, the source or section, and the key (a YAML error, the file and line),
  and never shows a `url` or `site` value. `python -m news.config [sources [synonyms]]` checks both
  files offline.
- Title keys already in `seen.json` stay valid: `normalize_title` uses NFKD, so "Ｌｅａｎ proof
  assistants" has a key, while ASCII-only folding would give it none. A change of rule needs a
  migration of the stored keys.
- The schema is read when the program runs. The Lean backend supports one exact revision of it (by
  its hash) and refuses any other before a request or write, since even a changed bound (a score
  maximum of 6) would not fit its types; a schema change is an explicit upgrade of both backends,
  and CI tries that score-six change. The revision's `pattern` keywords (such as `^https?://` for
  `url`) are fixed with it, and each must give the result `jsonschema` gets from Python's
  `re.search` (so `$` also matches before a final line break); its one `format` (`date-time`, on
  `updated`) is not checked at all, since `Validator` passes no format checker. A skipped row's
  warning names the first error by path (see "Errors and warnings"); a document that fails stops
  the run and names its first error by path.

### Parity tests

The proofs (#22) show that the Lean backend has the properties above, not that it matches Python;
that rests on differential tests, which give both backends the same input and compare what they
produce. Several kinds run on every pull request, and two run alongside the live job, before and
after the switch.

Recordings. A recording is a bundle that holds everything one run depends on:

- the bytes, or absence, of every file the run manages before it starts (the archive, `seen.json`,
  `http_cache.json` and the published files), the config, synonyms and schema, the command-line
  flags, whether Claude is enabled, which routes were available and the model, whether both Zulip
  credentials were present and how GitHub requests authenticate (never the values), the code and
  data revisions, and the clock's starting time;
- every event in order: each request (method, address, the headers that matter, and the body),
  each reply as the application saw it (status, final address, headers and body) or the failure
  that came instead (a timeout, a refused connection, a TLS error), each Claude request and reply,
  how long each took, the elapsed time at each deadline check (such as the fetch loop, each attempt
  and retry wait, arXiv's second page and each Claude request), and the values the wall clock and
  the random source gave a Claude retry's wait (`util.wall_clock`, `util.jitter`);
- the manifest of the files the run produced, saved just before the commit step.

Replaying a bundle runs a backend on a copy of that data, with no network (for Lean too, whose
replay replaces the `curl` call). Each request must match the next recorded one before its reply is
served (authentication is matched by kind, with dummy values); a missing, extra or unmatched
request fails the replay. Time is virtual: each deadline check reads its recorded elapsed time, and
a Claude retry's wait its recorded wall clock and random value, so deadlines and waits fall where
they fell; time read by dependencies (such as `feedparser`'s year for a date written without one) is
frozen at the recorded start; and a retry's sleep counts once. A bundle restored in a clean folder
and replayed through Python must reproduce the run's files exactly, with nothing missing and nothing
extra.

The bundle (D55) is a folder, which `python -m news.run --record DIR` writes beside a normal run and
`python -m news.run --replay DIR` replays:

- `bundle.json`: `format` (1); `run_finished`; `start`, the run's `now` (the wall clock in ISO 8601
  UTC to the second, read just before the run starts, and the value the run itself uses);
  `start_wall`, the wall clock in seconds since the epoch, read together with `run.start`'s
  monotonic reading; `flags` (`no_claude`, `ignore_schedule`, `config`, the path given or null);
  `claude` (`enabled`, the `routes` that had a key, and the `model`); `zulip_credentials` (both
  set); `github_auth` (`token` or `none`); `credentials`, each of `ANTHROPIC_API_KEY`,
  `ANTHROPIC_AUTH_TOKEN`, `OPENROUTER_API_KEY`, `ZULIP_EMAIL`, `ZULIP_API_KEY` and `GITHUB_TOKEN`
  as `absent`, `empty`, `blank` (only white space) or `set`; `settings`, `ANTHROPIC_BASE_URL`
  (trimmed) and `CLAUDE_MODEL` as they were, or null; `code_revision` and `code_changed`
  (uncommitted changes to tracked files); `data_revision`, when the data folder is a git checkout
  of its own; `versions` of Python and the libraries; and `before`: `absent`, the managed files
  (and the synonyms file) that did not exist; `files`, each managed file that did, with its `size`
  and `sha256`; and `inputs`, the same for `config/sources.yaml`, `config/search_synonyms.yaml`
  (when there was one) and `schema/news.schema.json`. `absent` and `files` together name each
  fixed managed file exactly once.
- `before/data/`: the bytes of every file the run manages that existed (`archive/*.json`,
  `seen.json`, `http_cache.json`, `news.json`, `hidden.json`, `search.json`, `meta.json`,
  `feed.xml`); `before/config/sources.yaml` and `before/config/search_synonyms.yaml`, and
  `before/schema/news.schema.json`, the copies the run itself read. Nothing else, and no links.
- `events.jsonl`: the events, one JSON object per line, in the order they happened; only `\n` ends
  a line, and the file ends with one.
- `bodies/<sha256>`: each body once, as exact bytes, named by its sha256 in lower-case hex.
- `produced.json`: `{"format": 1, "files": {...}}`, each managed file after the run by path, with
  its `size` and `sha256`, or null when absent. The bytes of `meta.json` are kept in `bodies/` too.
- `complete.json`: `{"format": 1, "files": {...}}`, the sha256 of `bundle.json`, `events.jsonl`
  and `produced.json`. A bundle without it did not finish and is not replayed.

Writing a bundle: the folder must not exist, and must not be, contain or lie inside the code
checkout (which holds `data/`, `data-branch/`, `site/` and `_site/`) or the data folder. A second
run, recording or replay in the same process is refused before anything changes (one run per
process). `ANTHROPIC_BASE_URL` is trimmed and parsed once, and one with a user name, password,
query or fragment is refused, as is a config whose `site.url` has a user part. The folder is
reserved at once (an exclusive `mkdir`, mode 0700). Everything is written into a private staging
folder beside it, which is searched for credentials, gets `complete.json` last, and is renamed into
place in one step; a failure or a find removes only what that recording made. The search reads
each file as it is and once percent-decoded, for every credential value in the environment, of any
length, as it is, URL-encoded and JSON-escaped; the Zulip pair as Basic authentication writes it;
and every cookie value of at least 8 characters that any reply set, each redirect hop included
(shorter cookie values, such as `no`, would match ordinary text). A request carrying
authentication the code did not supply (from `~/.netrc`), or a failure of the recorder itself (a
body that cannot be written, too little disk space), stops the recording and keeps no bundle; the
run goes on as an unrecorded one would, with its clocks as they were (D57). The run reads its config, synonyms (after `run.start`, as an unrecorded run does) and schema
(for every validator) from the copies in the staging folder. The data folder is the run's own:
nothing else may write it until the run ends (the single-writer rule, which the hourly job's
concurrency group keeps); if something does, the bundle no longer matches what the run read, and
its replay reports the difference. The recorder's own time (describing requests, hashing, writing)
is left out of the run's monotonic and wall clocks, so a recorded run decides as an unrecorded one
would.

Checkpoints. Each time decision reads the clock once, under a name and with attributes that tell it
apart from the others of its name. A replay gives back the recorded elapsed time, and stops if the
name, the attributes or the order differ.

- `run.start` (no attributes): the origin of elapsed time, t = 0.
- `fetch.source` (`source`, its id): the fetch loop letting a source start; only for a source that
  is due (or every enabled source with `--ignore-schedule`).
- `http.wait` (`url`, `wait` in seconds): before the wait for a source's second and third attempt.
- `http.attempt` (`url`): each source attempt's start, after any wait, which sets its limit.
- `arxiv.second_page` (`source`): whether arXiv's pause and second page fit; only when the first
  page is full and recent.
- `hackernews.keyword` (`source`, `phrase`): before each keyword search of a Hacker News source that
  searches by keyword (not one with `match: any`).
- `judge.chunk` (`items`, the number of items in the chunk): before each judge chunk: the first;
  each smaller chunk or single item a refused or cut-off reply is retried in; and the same chunk
  again after a switch to OpenRouter.
- `claude.attempt` (`step`, `judge` or `match`): before each Claude attempt, the first and the
  retry, which sets its timeout.
- `claude.wait` (`step`, `wait`): before a Claude retry's wait; only when the failed attempt is
  retried and its wait is at most 60 s (a longer one ends the call without this check).
- `claude.fallback` (`step`): whether the switch to OpenRouter can still start a request; only when
  a request on Anthropic failed, OpenRouter's key is set, and the step has not switched yet.
- `match.check` (no attributes): before the same-story request is built, before it is sent, and
  again before it is sent through OpenRouter after a switch.

A checkpoint's `url` is the address the source asked for, before the parameters the code adds,
without a user name or password; it is compared by the address rule below. Clock readings that only
measure (`duration_seconds`, Claude's `seconds`) are not checkpoints; in a replay they read the time
of the last event. Readings inside a source attempt (its headers, body and end against its limit)
belong to the attempt: their outcome is recorded with it, and a replay serves that outcome. While a
run is recorded, its own clock reads elapsed time too (less the recorder's own time), so a replay,
given the same numbers, makes the same decisions to the last bit.

Events. Each has `event`, its kind. The times `t`, `t0` and `t1` are elapsed seconds since
`run.start`, written so that they read back exactly, with `t0` at most `t1`. A number in an
attribute that is not finite is written as the string `NaN`, `Infinity` or `-Infinity`.

- `check`: `name`, `attrs`, `t`.
- `http`, a source attempt (redirect hops are not events): `request`, described from the very
  object `requests` sends (its first hop), with `prepared` (false when the request could not be
  prepared and the attempt failed before sending; it is then described from what the client was
  given, and never has a reply); `method`; `url`, the address as sent, its query included, without
  a user name or password; `headers`, those sent of `accept`, `content-type`, `if-modified-since`,
  `if-none-match`, `user-agent` and `x-github-api-version`, names in lower case; `auth`, the kinds
  of authentication, sorted (`basic`, `bearer`, `api_key` for an X-Api-Key header, `other`);
  `cookie`, whether a cookie went with it; and `timeout`, the attempt's limit in seconds. Then
  `outcome`: either `reply`, with `status` (100 to 999), `url` (the final address), `headers` (all
  of them, names in lower case, repeated headers joined with `, `, a Set-Cookie value replaced by
  `<removed>`) and `body` (always given: the sha256 of the body as the code read it, decoded; null
  exactly for a status of 400 or more, whose body the code does not read and which fails the
  attempt as `HTTP {status} from {url}`); or `failure`, with `kind` (`connect`, `timeout`, `broken`,
  `redirects`, `address`, `out_of_time`, or `unexpected` for a fault in the attempt itself) and
  `status` (null). Then `cookies`, only when the attempt changed the session's cookies: all of them
  after it, each with `name`, `domain`, `path`, `secure` and `expires` (seconds since the epoch, or
  null), never a value; `cookie_clock`, for a prepared request, the second the cookie jar judged
  expiry by when the request was prepared; then `t0`, the `http.attempt` time, and `t1`.
- `claude`, one Claude attempt: the SDK's HTTP client's `send`, which follows redirects inside it
  (redirect hops are not events). `request`, as the SDK built it, with `method`, `url`, `headers`
  (those sent of `accept`, `anthropic-beta`, `anthropic-version` and `content-type`), `auth`,
  `cookie`, `timeout` (the read timeout) and `body` (the sha256 of the JSON sent). Then `outcome`:
  `reply`, with `status`, `url` (the final address), `headers` (as for a source) and `body`
  (decoded); or `failure`, with `kind`: `timeout`, `connect`, `redirects` (too many), or `protocol`
  for any other failure. Then `cookies` (as for a source, for that client's jar), `cookie_clock`,
  `t0` and `t1`.
- `wait`: `seconds`, and `t`, when it began. A replay does not wait; its time then reads `t` plus
  `seconds`.
- `value`: `which` (`wall_clock`, less the recorder's own time, or `jitter`) and `value`.

Matching. A request matches the recorded one when both were prepared, or neither; the method, the
address before `?`, the fragment, the headers kept, the kinds of authentication and the cookie flag
are equal; the query parameters are equal as decoded name-value pairs in any order (a `+` reads as
a space; an octet that is not UTF-8 stays apart from every other); the timeout is the same number
(20 and 20.0 are equal); and, for Claude, the bodies are equal as JSON with exact numbers (key order
and spacing ignored; an integer and a decimal differ; two decimals are equal when their exact values
are), or else byte for byte: a body that is not standard JSON, repeats a key, or holds a number past
what the comparer can hold (an integer of more than 4,300 digits, or an exponent `Decimal` cannot
represent). A checkpoint's attributes match by the same address rule for `url`, as numbers for
numbers, and exactly for texts.

Replaying a bundle: refused at once when another run, recording or replay is in progress in the
process. The whole bundle is checked first, before anything changes, reading each file once without
following a link and keeping the bytes it checked (`complete.json` and the files it seals; the shape
of every file and event, by the same outcome rule the writer follows; the recorded `meta.json`, as
the run writes it; every body referenced: 64 hex digits, a regular file with that size and sha256;
`before/`: exactly the declared files and inputs, with their size and sha256), and its schema must
be the code's. A bundle that fails, or one that cannot be read or in which no replay folder can be
made, exits with 2, naming the file and the event's line. The replay then restores the checked bytes
into a fresh folder (`DIR/replay`, or `replay-2`, ... ; an existing one is never reused or removed),
and runs there with the recorded flags and start, the checked config, synonyms and schema; each
credential unset, empty, blank (`" "`) or a dummy value as it was recorded; `NETRC` naming no file,
so no credentials come from `~/.netrc`; and the cookies recorded for each jar, with dummy values,
less those expired at the second each recorded request's jar judged expiry by (`cookie_clock`). It
serves the recorded reply only to a request that was prepared, or raises the recorded failure
(rebuilt with the code's own wording), and stops at the first mismatch, at a call past the end of
the recording, or at the end of the run with events left (exit 1), showing the event's number, what
was expected and what came, by endpoint, parameter names, JSON paths, kinds, lengths, sha256 and the
first differing offset, never a value from a query, a header or a body, nor a checkpoint's free
text. The replay command counts the replayed run's own log lines and error output (which can quote
a server's words) without showing them, and shows only the type of an error that stops the replayed
run (exit 1), unless `--diagnostics` is given. The CLI's guard, in the
replaying process, stops socket `connect`, `connect_ex`, `sendto` and `sendmsg`,
`create_connection`, and the name lookups `getaddrinfo`, `gethostbyname`, `gethostbyname_ex` and
`gethostbyaddr`; it does not reach other processes or code that bypasses Python's socket module, for
which a replay runs where the operating system denies the network (the live gate uses `docker run
--network none`). Last, the files written are compared with `produced.json`: each by size and
sha256, except `meta.json`, which must be strict JSON (no repeated key) written as the run writes
it, with `duration_seconds` and `claude.seconds` numbers in both or absent from both, and equal byte
for byte once the recorded elapsed values are put in; a file missing or extra counts.

On every pull request:

- Whole runs on recorded bundles, without and then with Claude: every file the two backends write
  must match, except the elapsed times in `meta.json`.
- Handovers: from the same data, Python then Lean, and Lean then Python, each step compared with
  Python then Python; without `http_cache.json` and with it, including a failed parse retried with
  the earlier validator; a run without Claude between holding back a copy and releasing it; a
  stored row under a held-back copy's id, which the release must leave alone; an expired seen id
  with a fresh delivery of its link; both orders of fields in one archive month, with a third row
  there changed so the month is rewritten and its bytes compared.
- A run whose effective input changes nothing (the same coverage, verdicts, groups and config)
  leaves `news.json`, `hidden.json`, `search.json`, `feed.xml` and the archive unchanged; a run with
  no new item can still change them (a larger count changes the archive and the rank), and has its
  own fixture.
- A damaged archive, including a stored link that does not normalise and a text that cannot be
  written as UTF-8, stops the run before any request or write; every output is encoded before the
  first file is replaced (D52).
- Single functions: a small Lean command (`news-lean eval`) reads JSON lines, each naming a pure
  function and its arguments, and writes one line per call with the result or the error; a Python
  test sends the same lines to the Python functions. Each function has an adapter for its
  signature: a function that changes a document returns the changed document (`rank_document`
  returns it with the ids it left unranked), the platform map is passed as data, keywords as the
  phrases to compile, and the same-story answer check is its own function in both backends
  (`accept_matches`, D52). Inputs are generated from fixed seeds (links, including bad percent
  escapes, `+`, blank and repeated parameters, Unicode spaces, control characters and full-width
  colons; titles in many scripts; HTML references such as `&notit;`, `&#x80;` and `&#0;`; archives
  with groups, ties, unreadable dates and every state of `same_as`), plus every stored item. Pull
  requests run a sample; a weekly job runs millions of links.
- The stored archive: each backend builds `news.json`, `hidden.json`, `search.json` and `feed.xml`
  from one pinned input (an archive and its config) into an empty folder, and the files must be
  identical; the inputs are the latest data-branch archive and a snapshot kept in the tests.
- The `curl` adapter against a local test server: redirects (a change of host, of port on the same
  host, and a downgrade to HTTP, each dropping credentials), a cookie set by one reply and sent with
  the next, compressed replies, conditional requests, final headers, timeouts, exhausted retries and
  a long `Retry-After` (which a source request ignores and which ends a Claude call), with dummy
  credentials; and both Claude routes, headers included.
- Fixtures include a full reply from every enabled source (namespace fields, encodings, a damaged
  feed the parser recovers, a feed with no entries), raw Claude replies (coerced values, extra
  fields, refusals, replies cut off), a config file created after the build, and earlier state (an
  item under an old Zulip id, a held-back copy, an item not yet checked for the same story). A
  `304` reply gives no parser coverage. Fixtures use dummy credentials, and Zulip fixtures are
  synthetic.

Alongside the live job:

- Raw recordings never leave the runner: they hold whole replies, including people's messages and
  addresses, which removing keys does not hide. The Python run records into a temporary folder
  outside the data and Pages folders. After the deploy step, in the same job, the Lean backend
  replays that recording on a copy of the data as it stood before the run, with its own time limit
  and without affecting the publication, and its files are compared with the producer's manifest;
  only a summary of differences (file, item id and field, never a body) is logged. Until the Lean
  backend exists, Python replays a copy of the recording in that place (D57): after the
  publication, with its own time limit, logging only the replay's summary. A recording becomes a
  fixture only through an allowlist with scrubbing (`python -m news.record export`, D57), and
  Zulip fixtures stay synthetic.
- Live canary: before the switch, the Lean backend fetches every source kind for real, on copied
  data, with Claude off, fresh scheduling state and unconditional requests, and nothing is
  published; both parsers read the bodies it received. A canary that times out or skips a source is
  incomplete.
- After the switch, for a burn-in period of four weeks, the roles reverse and the comparison comes
  before publishing: the Lean run records, Python replays the recording on the data as it was before
  the run, and data and cache are committed only when the two agree; on a difference, Python's result
  is published and the difference reported. The way back is to set the switch to `python`.

Parity of a run ends where its files are written. Committing and pushing them
(`.github/scripts/data_branch.sh`) has its own tests, and the Lean backend does not change it. The
site build is compared on its own (see "The switch").

### The switch

The switch to `lean`, a manual run included, waits until the parity tests pass, no enabled source
has an unresolved difference, groups 1 and 2 above are proved, and the release build, run on
full-size replies with the real clock (a cold start included), finishes every source within the
150 s fetch cutoff.

With the switch set to `lean`, the site is built by the Lean program as well:
`news-lean build-site --out DIR --data-dir DIR` does what `python -m news.serve --build-only` does
(it copies `site/`, writes `app.js` as `feed-core.js`, a newline and `app.js`, copies the public
data files and `feed.xml`, and writes `.nojekyll` and the build marker, with the same safety
checks), byte for byte, so either can replace the other's; the local preview server stays Python.
With the switch, the workflow also tells either builder which backend produced the data, and the
builder writes it into the footer, so a rollback shows Python again (`build_site` takes no such
input yet); the two builds are compared with that input equal, and both labels are tested. The
publication path is tested with Python absent: during burn-in the job installs Python only for the
replay, and afterwards it needs no Python.
