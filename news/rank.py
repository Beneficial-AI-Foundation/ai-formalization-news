"""The Top order of the page (issue #19, D50).

Each entry (a group of items about one story, or a single item) gets points:

- base: the Claude score of the group's lead; when the lead is not judged yet, the score of
  the earliest published judged member; when no member is judged, UNJUDGED_SCORE.
- coverage: +1 for each platform after the first that carried the story, at most
  +MAX_COVERAGE. A platform is a source's `platform` setting (default: its id), so the
  feeds of one site count once; the sources an item lists in `also_from` count too.
- engagement: up to ENGAGEMENT_MAX from Hacker News points or Hugging Face upvotes.

The rank is the entry's first appearance in days plus HALF_LIFE_DAYS * log2(points), where
the first appearance is the earliest `published` or `earliest_published` of its items.
Sorting by it gives the order of points * 0.5 ** (age / HALF_LIFE_DAYS) at any moment, up to
the rounding to DIGITS decimals: each doubling of points counts as HALF_LIFE_DAYS days
fresher. Because it does not depend on the time of the run, an entry's rank stays the same
while its points and its first appearance do, and news.json is not rewritten every hour.
"""

from __future__ import annotations

import math
from typing import Any, Callable

from news.feed_xml import entries
from news.util import parse_iso

HALF_LIFE_DAYS = 7
MAX_COVERAGE = 2
UNJUDGED_SCORE = 3      # the median Claude score, used while an entry has no judgement
ENGAGEMENT_MAX = 0.5
HN_POINTS_FULL = 200    # points that earn the whole engagement bonus
HF_UPVOTES_FULL = 20
DIGITS = 6              # rank precision, about a tenth of a second

PlatformOf = Callable[[str], str]


def platform_of(cfg: Any) -> PlatformOf:
    """Map a source id to its platform: the source's `platform` setting, else its id
    (also for a source that has left the config)."""
    def lookup(source_id: str) -> str:
        try:
            return str(cfg.source(source_id).param("platform") or source_id)
        except KeyError:
            return source_id
    return lookup


def engagement_bonus(item: dict[str, Any]) -> float:
    counts = item.get("engagement") or {}
    # Capped before dividing, so any count the schema allows is safe.
    hn = min(counts.get("hn_points", 0), HN_POINTS_FULL) / HN_POINTS_FULL
    hf = min(counts.get("hf_upvotes", 0), HF_UPVOTES_FULL) / HF_UPVOTES_FULL
    return ENGAGEMENT_MAX * max(hn, hf)


def judged(item: dict[str, Any]) -> bool:
    """Claude has given its verdict (`relevant`, true or false, as the pending queue reads it)
    and a score. A score without a verdict, as a half-done hand edit leaves, does not count."""
    return item.get("relevant") is not None and item.get("score") is not None


def points(lead: dict[str, Any], members: list[dict[str, Any]], platform: PlatformOf) -> float:
    if judged(lead):
        base = lead["score"]
    else:  # the earliest judged member, by when it first appeared; unreadable dates last
        scored = sorted((m for m in members if judged(m)),
                        key=lambda m: (first_seen(m) is None, first_seen(m) or 0, m["id"]))
        base = scored[0]["score"] if scored else UNJUDGED_SCORE
    platforms = {platform(m["source_id"]) for m in members}
    platforms.update(platform(s) for m in members for s in m.get("also_from") or [])
    coverage = min(MAX_COVERAGE, len(platforms) - 1)
    return base + coverage + max(engagement_bonus(m) for m in members)


def first_seen(item: dict[str, Any]):
    """When the item first appeared: the earlier of `published` and `earliest_published`
    (an earlier date another delivery of it reported), or None if neither can be read."""
    times = [t for t in (parse_iso(item.get("published")), parse_iso(item.get("earliest_published"))) if t]
    return min(times) if times else None


def entry_rank(lead: dict[str, Any], members: list[dict[str, Any]], platform: PlatformOf) -> float | None:
    """The entry's rank, or None when no item of it has a readable date."""
    times = [t for t in (first_seen(m) for m in members) if t]
    if not times:
        return None
    return round(min(times).timestamp() / 86400 + HALF_LIFE_DAYS * math.log2(points(lead, members, platform)), DIGITS)


def rank_document(doc: dict[str, Any], platform: PlatformOf) -> list[str]:
    """Give each item of a published document (news.json or hidden.json) the rank of its
    entry, on copies, so the archive never holds one. Entries are the document's groups
    (`group`) and single items, the same as the feed's. Returns the ids of items left
    without a rank because no item of their entry has a readable date."""
    ranked: dict[str, float] = {}
    unranked: list[str] = []
    for lead, members in entries(doc["items"]):
        r = entry_rank(lead, members, platform)
        for m in members:
            if r is None:
                unranked.append(m["id"])
            else:
                ranked[m["id"]] = r
    out = []
    for i in doc["items"]:
        copy = {k: v for k, v in i.items() if k != "rank"}
        if i["id"] in ranked:
            copy["rank"] = ranked[i["id"]]
        out.append(copy)
    doc["items"] = out
    return unranked


def with_coverage(target: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any] | None:
    """`target` updated with what another delivery of the same item adds: its source in
    `also_from` (when it is not the item's own source), any larger count, and its
    publication date as `earliest_published` when that is earlier than any the target has
    (or the target has no readable date).
    Returns a new dict, or None when nothing changes. Judgement, visibility, `same_as`,
    text and `published` (which places the item in Newest) stay."""
    out = dict(target)
    source = incoming.get("source_id")
    if source and source != target.get("source_id") and source not in (target.get("also_from") or []):
        out["also_from"] = sorted([*(target.get("also_from") or []), source])
    counts = dict(target.get("engagement") or {})
    for key, value in (incoming.get("engagement") or {}).items():
        if value > counts.get(key, -1):
            counts[key] = value
    if counts != (target.get("engagement") or {}):
        out["engagement"] = counts
    theirs, ours = parse_iso(incoming.get("published")), first_seen(target)
    if theirs and (ours is None or theirs < ours):  # also repairs a stored date that cannot be read
        out["earliest_published"] = incoming["published"]
    return out if out != target else None
