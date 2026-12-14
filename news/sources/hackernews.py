"""Hacker News search through the Algolia API, one query per keyword.

With `match: any`, a single query instead lists every story with at least `min_points`
points, whatever its words; such a source sets `needs_claude`, so Claude decides.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from news.config import Source
from news.keywords import Keyword, matched
from news.net import FetchError, request_failed
from news.sources import FetchContext, SourceResult
from news.util import bounded_int, clip, engagement, make_item, strip_html

API_URL = "https://hn.algolia.com/api/v1/search_by_date"


def fetch(source: Source, ctx: FetchContext) -> SourceResult:
    lookback = int(source.param("lookback_hours", 48))
    since = int((ctx.now - timedelta(hours=lookback)).timestamp())
    if source.param("match") == "any":
        min_points = int(source.param("min_points", 5))
        params = {"tags": "story", "numericFilters": f"created_at_i>{since},points>={min_points}", "hitsPerPage": 200}
        resp = ctx.http.get(API_URL, params=params, conditional=False)
        return SourceResult(items=select(source, _hits(resp.content), ctx.keywords, ctx.now), http_status=resp.status)
    hits: dict[str, dict] = {}
    status = None
    errors = []
    skipped = 0
    for kw in ctx.keywords:
        if ctx.out_of_time(check="hackernews.keyword", attrs={"source": source.id, "phrase": kw.phrase}):
            skipped += 1
            continue
        params = {
            "query": kw.phrase,
            "tags": "story",
            "numericFilters": f"created_at_i>{since}",
            "hitsPerPage": 50,
        }
        try:
            resp = ctx.http.get(API_URL, params=params, conditional=False)
        except FetchError as e:
            if e.kind == "out_of_time":  # cut by the end of the fetch stage: skipped, like the rest
                skipped += 1
            else:
                errors.append(f"{kw.phrase}: {e}")
            continue
        status = resp.status
        for h in _hits(resp.content):
            oid = str(h.get("objectID"))
            hits[oid] = _with_larger_counts(h, hits.get(oid))
    if status is None and skipped and not errors:  # every keyword skipped: the source stays due
        raise request_failed(API_URL, "out_of_time")
    if status is None:
        raise FetchError("every Hacker News query failed: " + "; ".join(errors[:3]))
    items = select(source, list(hits.values()), ctx.keywords, ctx.now)
    warnings = [f"{skipped} keyword searches skipped (time budget)"] if skipped else []
    if errors:
        warnings.append(clip(f"{len(errors)} keyword searches failed, first: {errors[0]}", 200))
    return SourceResult(items=items, http_status=status, warnings=warnings)


def _with_larger_counts(latest: dict, earlier: dict | None) -> dict:
    """Two keyword searches can return one submission a moment apart: keep the latest copy,
    as always, but with the larger points and comment counts of the two, so no count falls
    within a poll. Only the counts of the earlier copy are read (safely); nothing else of it
    is used."""
    if earlier is None:
        return latest
    out = dict(latest)
    a = engagement(hn_points=earlier.get("points"), hn_comments=earlier.get("num_comments"))
    b = engagement(hn_points=latest.get("points"), hn_comments=latest.get("num_comments"))
    for field, key in (("points", "hn_points"), ("num_comments", "hn_comments")):
        best = max(a.get(key, -1), b.get(key, -1))
        if best >= 0:
            out[field] = best
    return out


def _hits(content: bytes) -> list[dict]:
    try:
        data = json.loads(content, parse_int=bounded_int)
    except ValueError as e:
        raise FetchError("Hacker News response is not JSON") from e
    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
        raise FetchError("Hacker News response has no hits list")
    return data["hits"]


def select(source: Source, hits: list[dict], keywords: list[Keyword], now: datetime) -> list[dict[str, Any]]:
    """Keep stories whose title or link matches a keyword (any story with `match: any`) and
    that have enough points.

    Stories below the threshold are left out entirely (not marked seen), so a
    story that gains points later can still qualify on a later run. A story whose points
    cannot be read counts as having none; it never costs the other stories of the reply.
    """
    min_points = int(source.param("min_points", 5))
    any_story = source.param("match") == "any"
    since = now - timedelta(hours=int(source.param("lookback_hours", 48)))
    items = []
    for h in hits:
        title = h.get("title") or ""
        url = h.get("url") or ""
        if not title or not (any_story or matched(f"{title} {url}", keywords)):
            continue
        counts = engagement(hn_points=h.get("points"), hn_comments=h.get("num_comments"))
        if counts.get("hn_points", 0) < min_points:
            continue
        hn_url = f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        created = h.get("created_at_i")
        try:
            published = datetime.fromtimestamp(created, tz=timezone.utc) if created else None
        except (TypeError, ValueError, OverflowError, OSError):
            continue  # a time that cannot be read: this copy is skipped, the rest of the reply stays
        if published is not None and published < since:
            continue  # the search asks for the same window; this also holds for a saved reply
        story = strip_html(h.get("story_text") or "")
        text = story or (f"Discussed on Hacker News: {counts.get('hn_points', 0)} points, "
                         f"{counts.get('hn_comments', 0)} comments. {hn_url}")
        if url:
            # Claude sees the title and this text, not the link; a title such as "VP ≠ VNP over
            # Every Field" says little until it reads github.com/anthropics/formal-math/...
            text = f"Link: {url}. {text}"
        item = make_item(
            source_id=source.id,
            source_name=source.name,
            type_=source.type,
            title=title,
            url=url or hn_url,
            published=published,
            fetched=now,
            authors=[h["author"]] if h.get("author") else [],
            text=text,
        )
        if counts:
            item["engagement"] = counts
        items.append(item)
    return items


def parse(source: Source, content: bytes, now: datetime, keywords: list[Keyword]) -> list[dict[str, Any]]:
    return select(source, _hits(content), keywords, now)
