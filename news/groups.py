"""Group items about the same story, so the page shows them as one entry (issue #20).

Two fixed rules (step 1), then Claude's verdicts (steps 2 and 3):

- Repository series: links to GitHub repositories (github.com/<owner>/<name>, nothing after)
  from the same owner whose names match once a trailing year, decade or version is removed,
  such as formal-papers, formal-papers-2026 and formal-papers-1990s. A bare number is not a
  version: sha-1 and sha-256, or task-1 and task-2, stay apart.
- Links: a social post or a Lean Zulip topic whose text links to exactly one other item joins
  that item. Only those sources count because their stored text keeps every link as plain
  text (elsewhere a link can hide behind HTML text), and a text that was cut short is skipped,
  since a second link may be missing. An item seen to link to two or more (a round-up) takes no
  part on either side. A round-up whose other links are hidden (cut off, or behind HTML text)
  can still join posts that link to it; so can a post that only cites an item.
- Same news event: an item joins the item Claude found reports the same news event, its
  stored `same_as` (news.claude.match). Claude checks each item once, after judging it, against
  the judged visible items published within WINDOW of it (`unchecked`, `plan_check`); `same_as`
  is null when it found none and absent on items never checked. These verdicts only add joins:
  a link-rule pair stays even when Claude matched the post to nothing.

A whole group must fit within WINDOW, from its first item to its last, so a post that links
to an old item, or a repository added to a series weeks later, shows as news of its own.
Hidden items take no part: the caller passes the visible items only.

Each group has a lead, the item the page shows first: an item that joined by no link (the
original the others point to), preferring a repository name without a suffix, then the
earliest published. A join by Claude's verdict does not count as a link here.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from news.dedup import normalize_url, zulip_message
from news.store import sort_newest_first
from news.util import parse_iso

WINDOW = timedelta(days=7)
POOL_LIMIT = 300  # items sent with one same-story check, the checked ones included
REACH = 200  # nearest items each checked item is compared with
CHECK_LIMIT = 100  # items checked in one request, at most; the rest wait for the next run

_REPO = re.compile(r"^https://github\.com/([^/?#]+)/([^/?#]+)$")
# One trailing year, decade or version with its separator: -2026, -1990s, -1500s, -v2, -v1.2,
# _1.0. Bare numbers such as -1 or -256 are not versions. Each alternative is unambiguous, so
# matching takes linear time at each position.
_SUFFIX = re.compile(r"[-_.](?:v\d+(?:\.\d+)*|\d+(?:\.\d+)+|(?:1\d{3}|20\d{2})s?)$")
_URL = re.compile(r"https?://[^\s<>\"'()\[\]]+")
CUT = "…"  # news.util.truncate ends a shortened text with it


def repo_series(url: str) -> tuple[str, str, bool] | None:
    """(owner, name without its suffixes, whether it had one) of a repository link, else None."""
    m = _REPO.match(url)
    if not m:
        return None
    owner, name = m.group(1).lower(), m.group(2).lower()
    stem = name
    while (s := _SUFFIX.search(stem)) and s.start() > 0:
        stem = stem[:s.start()]
    return owner, stem, stem != name


def links(text: str | None) -> set[str]:
    """The normalised links in a text, without trailing punctuation. A link that cannot be
    parsed (such as one with a full-width colon) is left out, never fatal."""
    out = set()
    for u in _URL.findall(text or ""):
        try:
            out.add(normalize_url(u.rstrip(".,;:!?")))
        except ValueError:
            continue
    return out


def _shares_links(item: dict[str, Any]) -> bool:
    """A social post or a Lean Zulip topic whose stored text was not cut short."""
    if item["type"] != "social" and zulip_message(item["url"]) is None:
        return False
    return not (item.get("source_text") or "").endswith(CUT)


def unchecked(items: list[dict[str, Any]], now: datetime, days: int) -> list[dict[str, Any]]:
    """Items Claude has judged but not yet checked for the same news event (no `same_as` key),
    fetched within `days` of `now`, oldest fetch first. The caller passes the visible items."""
    cut = now - timedelta(days=days)
    out = [i for i in items
           if i.get("relevant") is not None and "same_as" not in i and (parse_iso(i["fetched"]) or now) >= cut]
    return sorted(out, key=lambda i: (i["fetched"], i["id"]))


def plan_check(items: list[dict[str, Any]], queue: list[dict[str, Any]], limit: int = POOL_LIMIT,
               reach: int = REACH, most: int = CHECK_LIMIT) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """This run's same-story check: which items of `queue` (oldest first) to check, and the pool
    they are compared with, newest first. Each checked item brings its `reach` nearest judged
    items published within WINDOW of it: all of them in a quiet week; in a busy one the farthest
    (about 4 days away or more) are left out. An item whose neighbours would push the pool past
    `limit` waits for a later run (the first always fits), as do items beyond `most`. Unjudged
    items are left out of the pool: the judge step may still hide them, which would undo a
    group built on them. The caller passes the visible items."""
    judged = {i["id"]: i for i in items if i.get("relevant") is not None}
    check: list[dict[str, Any]] = []
    pool: set[str] = set()
    for q in queue:
        if len(check) >= most:
            break
        want = pool | {q["id"]} | set(_nearest(q, judged.values(), reach))
        if check and len(want) > limit:
            continue
        check.append(q)
        pool = want
    by_id = {**judged, **{c["id"]: c for c in check}}
    return check, sort_newest_first([by_id[x] for x in pool])


def _nearest(item: dict[str, Any], others: Any, n: int) -> list[str]:
    """Ids of the `n` items of `others` published nearest to `item`, within WINDOW."""
    t = parse_iso(item["published"])
    if t is None:
        return []
    near = sorted((abs(u - t), i["id"]) for i in others
                  if i["id"] != item["id"] and (u := parse_iso(i["published"])) is not None and abs(u - t) <= WINDOW)
    return [x for _, x in near[:n]]


def group_ids(items: list[dict[str, Any]]) -> dict[str, str]:
    """Map the id of each item in a group of two or more to the id of its group's lead."""
    when: dict[str, datetime | None] = {i["id"]: parse_iso(i["published"]) for i in items}
    parent = {i["id"]: i["id"] for i in items}
    first = dict(when)  # for each group's root: its earliest and latest item
    last = dict(when)

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(a: str, b: str) -> bool:
        """Join the groups of a and b if the result fits within WINDOW."""
        ra, rb = find(a), find(b)
        if ra == rb:
            return True
        lo = [t for t in (first[ra], first[rb]) if t is not None]
        hi = [t for t in (last[ra], last[rb]) if t is not None]
        if len(lo) < 2 or max(hi) - min(lo) > WINDOW:
            return False
        parent[ra] = rb
        first[rb], last[rb] = min(lo), max(hi)
        return True

    def order(x: str) -> tuple:
        return (when[x] is None, when[x] or datetime.min, x)

    # Repository series, joined from the earliest item on while the group fits the window.
    series: dict[tuple[str, str], list[str]] = {}
    suffixed: set[str] = set()
    for i in items:
        s = repo_series(i["url"])
        if s:
            series.setdefault(s[:2], []).append(i["id"])
            if s[2]:
                suffixed.add(i["id"])
    for ids in series.values():
        ids.sort(key=order)
        for a, b in zip(ids, ids[1:]):
            join(a, b)

    # Links. Targets are worked out for every item first, so that an item linking to two or
    # more can be left out at both ends.
    by_url: dict[str, str] = {}
    for i in items:
        try:
            by_url.setdefault(normalize_url(i["url"]), i["id"])
        except ValueError:
            continue
    targets = {i["id"]: {by_url[u] for u in links(i.get("source_text")) if u in by_url} - {i["id"]} for i in items}
    roundups = {x for x, t in targets.items() if len(t) > 1}
    linking: set[str] = set()
    for i in sorted(items, key=lambda i: order(i["id"])):
        t = targets[i["id"]]
        if len(t) == 1 and _shares_links(i):
            target = next(iter(t))
            if target not in roundups and join(i["id"], target):
                linking.add(i["id"])

    # Claude's verdicts: the same news event as another visible item.
    for i in sorted(items, key=lambda i: order(i["id"])):
        same = i.get("same_as")
        if same and same != i["id"] and same in parent:
            join(i["id"], same)

    members: dict[str, list[str]] = {}
    for x in parent:
        members.setdefault(find(x), []).append(x)
    out: dict[str, str] = {}
    for ids in members.values():
        if len(ids) < 2:
            continue
        candidates = [x for x in ids if x not in linking] or ids
        lead = min(candidates, key=lambda x: (x in suffixed,) + order(x))
        out.update((x, lead) for x in ids)
    return out
