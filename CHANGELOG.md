# Changelog

All notable changes to the AI and formalization news site are recorded here: what the page shows, where its items come from, and how the hourly job runs. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and version numbers follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Each pull request adds a line under Unreleased, and each release moves those lines under its own version (see "Contributing and releases" in the README).

## [Unreleased]

### Added

- `docs/LEAN_BACKEND.md`: what the planned Lean backend must match, how the two backends are tested against each other, and the exact properties to be proved about it (issues #18 and #22) ([#35]).
- Pull requests run the Python and JavaScript tests automatically, and so does main after each merge ([#40]).
- `python -m news.run --record DIR` writes a recording of a run (the data before it, every request, reply and time decision, and the files it wrote), with credentials kept only by kind, and `--replay DIR` runs the recording again offline and checks that it writes the same files: the groundwork for testing the planned Lean backend against Python (issue #18). A feed date written without a year now takes its year from the run's start rather than from the moment it is read, and the config refuses a source address with a user name or password ([#42]).
- `python -m news.build --data-dir DIR --out NEW` builds `news.json`, `hidden.json`, `search.json` and `feed.xml` from a stored archive with the hourly run's own code, and `python -m news.eval` answers calls to single functions, one JSON line each, on hand-written cases, on calls generated from a fixed seed, or on every stored item: the next tools for testing the planned Lean backend against Python (issue #18) ([#43]).
- The hourly update records each run in the runner's temporary folder, which is never uploaded, and after publishing replays the recording as a check that logs one line. A recording that fails never stops the update: refused before the run starts, the run is repeated without it; failing during or after the run, only the recording is dropped and the run's files are kept, unless a credential or a cookie value the run saw is in them, which stops the job before anything is published. `python -m news.run --record` exits with 3 or 4 for those cases, not 2. The job's time limit is now 35 minutes. `python -m news.record export` turns a recording made on your own machine into test fixtures: the first reply of each public source as committed, never Zulip's, never one that came after a redirect, nothing from a recording made with credentials, and no credential, cookie or request header ([#44]).
- The Lean backend's first piece (issue #18): a Lean 4 project in `lean/`, pinned to Lean v4.37.1 with no other package, whose program `news-lean eval` answers calls as `python -m news.eval` does, so far for `title_starts_with`. Every pull request builds and tests it and compares its answers with Python's, byte for byte, on the hand-written cases, on generated calls and on calls made from the stored items, with read-only access and no secrets; a weekly job runs longer comparisons. `python -m news.eval_inputs --only NAME,...` writes the calls of some functions only ([#46]).
- `news-lean eval` also answers `normalize_title`, `title_key` and `truncate` (issue #18), with SHA-1 and Unicode tables of its own; the tables are written from Python 3.12, and every pull request checks that they still match it. The weekly comparison with Python now covers all four functions on every Unicode character ([#48]).
- `news-lean eval` also answers `normalize_url`, `make_id` and `link_id` (issue #18), so the Lean backend gives every link and item the id the Python job gives it, bad links refused alike. The parts of Python's `urllib.parse` that later pieces need are there too ([#131]).
- The README says how to find something to work on: the Lean backend (issue #18) is split into small tasks, many of them open to anyone ([#129]).
- The Lean backend can make a reply's text safe to show in a warning or an error, as the Python job does: links, names and paths quoted, control characters escaped, long texts cut without splitting an escape, and user names and passwords taken out of addresses (issue #18). Nothing calls these functions yet ([#132]).
- The Lean backend can compute SHA-256, as Python does: it will know the schema's exact version by it, and name the replies in a recording (issue #18). Neither of its hashes, SHA-1 and SHA-256, copies the whole text first. Nothing calls SHA-256 yet ([#130]).
- `news-lean eval` also answers `parse_iso` (issue #18): the Lean backend reads a date, in every form that Python 3.12 takes, as the same moment to the microsecond, writes it as Python does, and can add, subtract and compare moments ([#137]).
- The Lean backend has types for the items the job stores and for those of the page's files (issue #18). An item keeps the order of its fields, so files that the job wrote come back byte for byte, and what the page's files add to an item, its place in Top and its group, cannot get into the archive. `news-lean eval` also answers `sort_newest_first`, and every pull request takes every item of the archive, `news.json` and `hidden.json` through these types ([#138]).
- The Lean backend has its view of the outside world: what a request, a reply, a failure and the clock are, and when a request may still start, by the same rules on time as the Python job, to the last bit (issue #18). A key is held in a form that has no way to be printed, and the values of cookies are taken out of a reply's `Set-Cookie` header; a page can still repeat one elsewhere, which a later piece will search for. Later pieces can be tested on a made-up world, without a network. Nothing sends a request yet ([#139]).
- The Lean backend can read the JSON of replies and of the job's own state files as the Python job does (issue #18): every encoding Python takes, keys given twice, broken characters and very long numbers alike, with the same texts refused. (Only for texts nested almost 10,000 deep, where Python's own limit moves with the place that reads them, can the two differ.) A reply nested without end is refused, and cannot exhaust the program's stack. The archive keeps its strict reader, whose answers have not changed. Nothing calls the new one yet ([#140]).

### Changed

- `docs/LEAN_BACKEND.md` now states the rules the Python changes of phase 0 settled, which the Lean backend must follow: how a row with a bad link or text is skipped and where it is reported, the config rules and the list of title starts (so the Lean backend needs no regular-expression engine), the time limits and retries, and the fixed wording of errors and warnings ([#41]).
- The hourly update asks more plainly (D74): it keeps no cookies, sends no prompt on when Claude's address redirects, and takes no reply of more than 32 MiB (it fails as "reply too large"). A key that no request can carry, or an address for Claude without encryption, counts as missing: the job's log says so, and the site is still updated. ([#141])

### Fixed

- A character that XML does not allow, such as a control character in a title, no longer makes the Atom feed unreadable. Rare malformed links, such as one with a repeated default port or extra slashes, are now normalised in one pass, and a link with no host is skipped. Top's points are counted as a whole number. A number in an archive file that Python would change on reading, such as a count written as a decimal, now stops the run with a clear error, as does a `stale_after_days` over 3650. These let the Lean backend match the rules exactly ([#34]).
- One entry with an unreadable link, or one item whose text cannot be saved, no longer costs its source the whole run: it is skipped with a warning. A damaged row in the archive now stops the run before anything is fetched, and a run with a text that cannot be saved leaves every file as it was. A held-back repeat of a story no longer replaces an item already stored when it is released, and runs without Claude keep the held-back repeats ([#36]).
- The hourly update keeps to its time limits: no source request starts once the time for fetching is up, and a slow one is cut off there; Claude's requests stop starting early enough to hold back a minute for publishing; and a server asking for a long wait is not waited for. When a source or Claude fails, the reason is now a short plain phrase, such as "could not connect" or "timed out", instead of a technical error message, and an address in it never shows a password ([#37]).
- The config files are checked strictly, by the rules the planned Lean backend will also read them with: a setting of the wrong type or out of range, a key a source does not have (such as a misspelt `enabled`), a YAML form the files do not use, a feed address the job could not fetch, a keyword with nothing to match, a Zulip address not on `zulipchat.com`, or an empty file now stops the run with a clear error before anything is fetched, and a config error never shows a `url` or `site` value. Feeds skip entries by `exclude_title_starts`, a list of title starts, in place of the `exclude_titles` regular expression, which could be made slow; the old key is refused. Before, `enabled: "false"` switched a source on and a misspelt key was ignored ([#38]).
- A slow source at the top of the config can no longer use up the fetch stage on every run and starve the sources after it (issue #39): when the fetch stage runs out of time, the next run starts at the first source that was skipped, or that was cut short after starting with little time left, and wraps around. A source that is slow by itself is not moved to the front, and the first copy of an item in `config/sources.yaml` order is still kept. This needs the previous run's HTTP cache; without it, the run starts from the top of the config ([#45]).
- When Zulip answers a request with an error message, `meta.json` and the job's public log now say only `Zulip error`: the message could have repeated the bot's key. An HTTP error reads as before. The check that keeps credentials and cookie values out of the published files now also covers cookies set after a recording has stopped, and the hourly job prints the run's log when the run ends, leaving it out when that check finds one. A link left in the data folder is no longer written through ([#50]).
- The job's public log no longer shows a credential or a cookie value that a server's reply repeats, however the run ends: a line that holds one is replaced by a line that says so, also in the traceback of a source that could not be read or of an error that stopped the run, and in a run without a recording (issue #51). The files of a run without a recording are now searched before they are published, as those of a recorded run already were ([#52]).
- When a source's server refuses the connection or its address cannot be found, `meta.json` now says "could not connect"; it said "timed out", or "time budget used up" near the end of the fetch stage, where the source then wrongly counted as cut off by it ([#135]).

## [0.2.0] - 2026-12-08

AI lab news, repeats of one story shown as one entry, and a Top view that ranks stories by importance.

### Added

- A Top view: "Sorting: Newest | Top" above the list orders stories by importance, from Claude's score, how many platforms carried the story, and Hacker News points or Hugging Face upvotes, with older stories sinking: each doubling of importance counts as a week fresher ([#31]).
- Repeats of one story from different sources now show as one entry too, such as a paper and the posts sharing it, or a release and the Hacker News story about it: Claude checks each new item against the week's items for the same news event ([#30]).
- AI lab news: the Anthropic news, research and engineering blogs and Mistral's blog, with Google DeepMind's and OpenAI's, are judged by Claude instead of the keyword list, so lab announcements without formal-methods words get through. Security and cryptography now count where AI or formal methods are involved, such as the Anthropic and OpenAI statement on weaknesses their models found in cryptography. A source that stops posting is marked "no recent posts" ([#29]).
- Related items show as one entry with a list of the others: a series of new repositories from one GitHub owner, such as Google DeepMind's 42 `formal-papers` repositories, and posts that link to an item on the page. Search and the feed show one entry per group too ([#28]).

### Fixed

- A Lean Zulip topic that is renamed or moved to another channel no longer shows up as a second item ([#27]).

## [0.1.0] - 2026-12-07

The first tagged release: the site as it has run since 23 November 2026.

### Added

- An hourly GitHub Actions job that collects new items, removes duplicates and redeploys the page on GitHub Pages, with no server or database ([#2]). The data lives on the `data` branch, where an item can also be fixed by hand ([#10]). A failed deploy is tried twice more before the run fails ([#7]).
- Sources: arXiv (a search, and the cs.LO and cs.PL listings), Hugging Face Daily Papers, Lean 4 releases, the Lean community blog, the Archive of Formal Proofs, Quanta Magazine, the blogs of Terence Tao, Kevin Buzzard and Lawrence Paulson, Hacker News, Rocq Discourse, the Lean FRO on Bluesky, and the #leanprover and #formalverification hashtags on Mathstodon ([#2]); the Rocq changelog, Agda releases, and the #itp, #agda, #rocq and #isabelle hashtags ([#8]); Forsyte and Sigil Logic ([#9]).
- AI lab sources: commits to Anthropic's and OpenAI's formal math repositories, the Google DeepMind and OpenAI blogs filtered by keyword ([#11]), and new Lean repositories of twelve AI labs ([#13]). Hacker News stories with 200 or more points, kept only when Claude judges them relevant ([#14]).
- The Lean Zulip: every new topic in the announcement channels, and busy discussion topics in #general and three channels on AI and formalization ([#12]). Zulip's bot notices, such as "This topic was moved", are skipped ([#25]).
- Claude checks each item's relevance and writes a one-sentence summary, through Anthropic, or through OpenRouter when no Anthropic key is set ([#2], [#3]). When Anthropic fails, OpenRouter takes over for the rest of the run ([#15]). Items that Claude judges off topic are hidden, not deleted, and a button below the list shows them; items from trusted sources such as the Lean blog stay visible ([#5]).
- The page: search over every item since launch, which also matches near spellings; a source list that shows one source's items; an Atom feed; and a warning when the data is more than three hours old ([#2]). Buttons for Papers, Proof assistants, News, Events, Blogs and Social ([#2], [#16], [#24]).
- Job posts and funding calls are left out, whatever their source, and the Lean 4 exercise series on the #leanprover feed is skipped ([#16]).
- This changelog, and a footer line with the site's version and links to its release notes and source code ([#23]).

[Unreleased]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/releases/tag/v0.2.0
[0.1.0]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/releases/tag/v0.1.0
[#2]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/2
[#3]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/3
[#5]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/5
[#7]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/7
[#8]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/8
[#9]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/9
[#10]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/10
[#11]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/11
[#12]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/12
[#13]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/13
[#14]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/14
[#15]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/15
[#16]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/16
[#23]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/issues/23
[#24]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/24
[#25]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/25
[#27]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/27
[#28]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/28
[#29]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/29
[#30]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/30
[#31]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/31
[#34]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/34
[#35]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/35
[#36]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/36
[#37]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/37
[#38]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/38
[#40]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/40
[#41]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/41
[#42]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/42
[#43]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/43
[#44]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/44
[#45]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/45
[#46]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/46
[#48]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/48
[#50]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/50
[#52]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/52
[#129]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/129
[#130]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/130
[#131]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/131
[#132]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/132
[#135]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/135
[#137]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/137
[#138]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/138
[#139]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/139
[#140]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/140
[#141]: https://github.com/Beneficial-AI-Foundation/ai-formalization-news/pull/141
