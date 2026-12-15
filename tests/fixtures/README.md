# Test fixtures

One saved response per source, named after the source id in `config/sources.yaml`.
Saved on 23 Nov 2026 with the bot's User-Agent, except:

- `arxiv-rss.xml` is constructed: the live feed was empty at the weekend, so it uses the
  rss.arxiv.org item format filled with five real papers from `arxiv-api.xml`.
  `arxiv-rss-weekend.xml` is the real (empty) weekend response.
- `lean-zulip.json` and `lean-zulip-discussions.json` are synthetic: each maps a channel to a
  reply shaped like the real Zulip `GET /api/v1/messages` reply, so the repository stores no
  one's messages. They hold topics on both sides of each rule (an old topic, a busy topic with
  too few people, a quiet topic). The live channels were checked with the bot on 24 Nov 2026.
- `hackernews.json` is the real reply for the query "Lean 4"; no story in it had 5 points yet.
- The fixtures for `mathstodon-itp`, `mathstodon-agda`, `mathstodon-rocq`, `mathstodon-isabelle`,
  `rocq-changelog` and `agda-releases` were saved on 24 Nov 2026. Items published after the tests'
  fixed time (23 Nov 2026, 03:17 UTC) were removed, and `agda-releases.json` keeps only the fields
  the parser reads, with release notes cut to 1,500 characters.
- `forsyte.xml` and `sigil-logic.xml` were saved on 24 Nov 2026. `forsyte.xml` keeps the newest 30
  dated items of the feed's 334, plus two of its 159 static pages, which are dated 1 Jan 0001 and have
  empty titles; the 30-day window always drops those.

- `anthropic-formal-math.xml`, `openai-math.xml`, `deepmind-blog.xml` and `openai-news.xml` were
  saved on 24 Nov 2026. Items published after the tests' fixed time were removed, among them the
  VP != VNP commits and DeepMind's post on quantum algorithms. `deepmind-blog.xml` keeps the newest
  30 posts. `openai-news.xml` keeps the newest 30 of its 1,425 posts, plus "Sharing AI progress in
  mathematics" (6 Oct 2026), the one post the keyword filter keeps.
- `anthropic-news.xml`, `anthropic-research.xml` and `anthropic-engineering.xml` (from the third-party
  Olshansk/rss-feeds project) and `mistral.xml` (Mistral's own feed) were saved on 7 Dec 2026. Each
  keeps the newest 12 posts published before the tests' fixed time.
- `lab-lean-repos.json` joins the two replies of GitHub's repository search (Lean repositories of
  the source's 12 organizations created since 26 Jul 2026), saved on 24 Nov 2026. It keeps only
  the fields the parser reads, and repositories created before the tests' fixed time (all 56).
- `hackernews-top.json` is the real Algolia reply, saved on 24 Nov 2026, for stories with 200 points
  or more in the 48 hours before the tests' fixed time (27 stories; points as of the saving day).
  It keeps only the fields the parser reads.
- `config-yaml-cases.json` is not a source's reply: it lists raw YAML inputs with the value each
  reads as (written as JSON, so `true` and `1` stay apart), or `"refused": true`, for the config
  reader of both backends (D53). The expected values were written by hand, not read back from the
  loader.

- `eval/cases.jsonl` holds hand-written calls for the single-function driver (`python -m news.eval`,
  D56), one per line, each with a `note`, and `eval/expected.jsonl` Python's answer to each, line for
  line. Every value is synthetic. Only characters that Python 3.10 and 3.12 read the same way are
  used, so the answers hold on both. `eval/cases-3.12.jsonl` and `eval/expected-3.12.jsonl` hold the
  inputs the two read differently (dates, bracketed hosts) with Python 3.12's answers (3.12.16); the
  test checks them only on 3.12.
- `build/` is the snapshot for build mode (`python -m news.build`, D56): `snapshot/archive/` (23
  synthetic rows in two months, with groups, ties, unreadable dates, hidden items and every state of
  `same_as`), its own `config.yaml` and `synonyms.yaml` (with title starts for two sources, which the
  calls on stored items use), and `expected/`, the four files they give.
  The folder is not named `data`, which `.gitignore` leaves out at any depth.

To refresh a fixture, download the source's URL again and run `pytest`. A fixture can also be exported
from a recording made on your own machine (`python -m news.record export`, see the README); review it
and remove what the tests' fixed time rules out, as above, before copying it here.
