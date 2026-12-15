"""One hourly run: fetch, dedup, filter, optionally ask Claude, and write data/.

    python -m news.run                    # update data/
    python -m news.run --data-dir DIR     # what the workflow runs, on the data branch checkout
    python -m news.run --no-claude        # keyword filter only
    python -m news.run --ignore-schedule  # fetch every enabled source now
    python -m news.run --record DIR       # also write a recording of the run to DIR, a new folder
    python -m news.run --replay DIR       # run DIR's recording again, offline, and compare the files
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from news import claude, util
from news.config import ROOT, Config, load_config, load_synonyms
from news.dedup import SeenStore, make_id, title_key
from news.feed_xml import build_atom
from news.fetch import DEFAULT_MAX_AGE_DAYS, FETCH_SECONDS, fetch_sources
from news.groups import CHECK_LIMIT, group_ids, plan_check, unchecked
from news.keywords import compile_keywords, item_matches
from news.net import HttpClient
from news.rank import platform_of, rank_document, with_coverage
from news.store import (
    Archive,
    Validator,
    dump_json,
    encode_outputs,
    hidden_document,
    is_hidden,
    load_json,
    news_document,
    row_problem,
    search_document,
    write_if_changed,
)
from news.util import NAME_LIMIT, Deadline, clip, iso, quoted, unwritable_text, utcnow, writable

DATA_DIR = ROOT / "data"
# Deadlines, all counted from the start of the run (D54): fetching ends FETCH_SECONDS after it,
# and the run by RUN_SECONDS; Claude's requests end PUBLISH_RESERVE_SECONDS before that, which
# keeps time to build, check and write the files (0.2 s on the live archive in December 2026).
RUN_SECONDS = 540
PUBLISH_RESERVE_SECONDS = 60


def keep_storable_alts(seen: SeenStore, validator: Validator, log: Callable[[str], None]) -> int:
    """Drop the held-back copies in `seen.json` that could not be stored: one the archive's
    check would refuse (`row_problem`), or a queue whose item id cannot be written as UTF-8.
    `seen.json` is read without the archive's checks, and a damaged copy would otherwise stop
    the run when the file is written, or when a new copy of the same story is held behind it.
    The other copies keep their order. Returns how many were dropped."""
    dropped = 0
    for rep_id in list(seen.alts):
        copies = seen.alts[rep_id] if isinstance(seen.alts[rep_id], list) else [seen.alts[rep_id]]
        if unwritable_text(rep_id):
            del seen.alts[rep_id]
            dropped += len(copies)
            log(f"[dedup] held-back copies of {quoted(rep_id, NAME_LIMIT)} dropped: the id cannot be written as UTF-8")
            continue
        kept = []
        for n, copy in enumerate(copies):
            problem = row_problem(copy, validator)
            if problem:
                dropped += 1
                log(f"[dedup] held-back copy number {n} of {rep_id} dropped: {writable(problem)[:200]}")
            else:
                kept.append(copy)
        seen.alts[rep_id] = kept
    return dropped


def run(
    cfg: Config,
    *,
    data_dir: Path = DATA_DIR,
    http: HttpClient | None = None,
    now: datetime | None = None,
    use_claude: bool | None = None,
    claude_client: Any | None = None,
    ignore_schedule: bool = False,
    synonyms: list[list[str]] | None = None,
    fetcher: Any | None = None,
    log: Callable[[str], None] = print,
    synonyms_path: Path | None = None,
) -> dict[str, Any]:
    """One run. One run per process: a second, started in another thread while one (or a
    recording or replay) is in progress, is refused before it starts (D55). `synonyms_path` reads
    the synonyms from that file instead of config/search_synonyms.yaml, still after the start."""
    with util.exclusive_run("run"):
        return _run(cfg, data_dir=data_dir, http=http, now=now, use_claude=use_claude, claude_client=claude_client,
                    ignore_schedule=ignore_schedule, synonyms=synonyms, fetcher=fetcher, log=log,
                    synonyms_path=synonyms_path)


def _run(
    cfg: Config,
    *,
    data_dir: Path,
    http: HttpClient | None,
    now: datetime | None,
    use_claude: bool | None,
    claude_client: Any | None,
    ignore_schedule: bool,
    synonyms: list[list[str]] | None,
    fetcher: Any | None,
    log: Callable[[str], None],
    synonyms_path: Path | None,
) -> dict[str, Any]:
    start = util.checkpoint("run.start")  # elapsed time in a recording counts from here (D55)
    fetch_end = Deadline(start + FETCH_SECONDS)
    claude_end = Deadline(start + RUN_SECONDS - PUBLISH_RESERVE_SECONDS)
    now = now or utcnow()
    cache_path = data_dir / "http_cache.json"
    cache = load_json(cache_path, {"version": 1, "validators": {}, "sources": {}})
    http = http or HttpClient(cache.setdefault("validators", {}))
    if synonyms is None:
        synonyms = load_synonyms(synonyms_path) if synonyms_path is not None else load_synonyms()
    use_claude = claude.enabled() if use_claude is None else use_claude
    # The archive first: a month file broken by a hand edit stops the run before any source is
    # fetched or Claude is asked, and before anything could be written.
    validator = Validator()
    archive = Archive(data_dir, validator)

    # 1. Fetch.
    kwargs: dict[str, Any] = {"ignore_schedule": ignore_schedule, "log": log, "max_age_days": DEFAULT_MAX_AGE_DAYS}
    if fetcher is not None:
        kwargs["fetcher"] = fetcher
    reports = fetch_sources(cfg, http, cache, now, deadline=fetch_end, **kwargs)

    # 2. Dedup and keyword filter. Links were normalised and ids set in the fetch stage.
    seen = SeenStore.load(data_dir / "seen.json")
    dropped = keep_storable_alts(seen, validator, log)
    if dropped:
        log(f"[dedup] {dropped} damaged held-back copies dropped from seen.json")
    renamed = seen.add_current_ids(archive.all_items(), now)
    if renamed:
        log(f"[dedup] {renamed} stored items have a new id; marked seen under it too")
    keywords = compile_keywords(cfg.keywords)
    retry_days = cfg.claude.retry_days

    def is_trusted(item: dict[str, Any]) -> bool:
        """Sources marked `trusted: true` are on topic by design: Claude writes the
        summary, type and score for their items but never hides them."""
        try:
            return bool(cfg.source(item["source_id"]).param("trusted", False))
        except KeyError:  # the source was removed from the config
            return False

    def waiting() -> list[dict[str, Any]]:
        """Items still waiting for Claude: unjudged, young enough, never refused."""
        return [i for i in archive.pending(now, retry_days) if i["id"] not in seen.refused]

    # Titles of items still waiting for Claude: a later item with the same title is
    # held back as an alternative instead of being dropped, in case Claude rejects
    # the first copy.
    waiting_titles: dict[str, str] = {}
    if use_claude:
        for i in waiting():
            k = title_key(i["title"])
            if k:
                waiting_titles.setdefault(k, i["id"])
    batch_ids: set[str] = set()
    new_items: list[dict[str, Any]] = []
    # Items from sources marked `needs_claude` (broad sources such as every Hacker News story
    # with 200 points): Claude judges them before anything is stored. On topic, they are
    # stored like any item; off topic, they are dropped and marked seen, not hidden, so the
    # list of hidden items stays worth reading; not judged, they are left for the next run.
    to_screen: list[dict[str, Any]] = []
    origin: dict[str, str] = {}  # item id -> source id, for per-source counts
    kept: dict[str, dict[str, Any]] = {}  # this run's items to store or to screen, by id
    covered: set[str] = set()  # stored items that gained a source, a count or an earlier date
    # Stored items whose id has changed since (make_id's rule moved on, as for Zulip
    # messages): their current id, when only one stored item has it, maps to the stored id.
    current: dict[str, list[str]] = {}
    for i in archive.all_items():
        new_id = make_id(i["url"])
        if new_id != i["id"]:
            current.setdefault(new_id, []).append(i["id"])
    stored_as = {new_id: ids[0] for new_id, ids in current.items() if len(ids) == 1}

    def stored_copy(item_id: str) -> dict[str, Any] | None:
        """The stored item with this id, or else the one stored item under an earlier id whose
        current id it is."""
        return archive.get(item_id) or archive.get(stored_as.get(item_id, ""))

    rejected = 0
    for rep in reports:
        src = cfg.source(rep.id)
        for item in rep.items:
            # The same item again (the same id), from another source or a later poll: not
            # new, but its source, counts and date feed the Top order (news.rank). Which copy
            # is kept does not change: the first one this run, as before. A copy found only by
            # its title is skipped below without this, as its origin is uncertain.
            stored = stored_copy(item["id"])
            if stored is not None:
                updated = with_coverage(stored, item)
                if updated is not None:
                    archive.put(updated)
                    covered.add(stored["id"])
                continue
            if item["id"] in batch_ids:
                first = kept.get(item["id"])
                updated = with_coverage(first, item) if first is not None else None
                if updated is not None:
                    first.update(updated)
                continue
            if seen.has_item(item, now):
                continue
            tkey = title_key(item["title"])
            if seen.has_title(item["title"], now):
                seen.add(item["id"], now)  # same story as an item already kept
                continue
            if src.param("needs_claude"):
                if use_claude:  # without Claude, wait: the item is not marked seen
                    batch_ids.add(item["id"])
                    rep.new += 1
                    to_screen.append(item)
                    kept[item["id"]] = item
                continue
            batch_ids.add(item["id"])
            rep.new += 1
            if src.filter == "keywords" and not item_matches(item, keywords):
                seen.add(item["id"], now)
                rejected += 1
                continue
            if tkey and tkey in waiting_titles:
                seen.hold_alt(waiting_titles[tkey], item)  # same story as an item waiting for Claude
                seen.add(item["id"], now)
                continue
            if tkey:
                if use_claude:
                    waiting_titles[tkey] = item["id"]
                else:
                    seen.add_title(item["title"], now)  # kept now, so later copies are duplicates
            new_items.append(item)
            kept[item["id"]] = item
            origin[item["id"]] = src.id

    # Copies of a kept item that came before it in this run (for example a screened copy left
    # for a run with Claude, ahead of a trusted source's copy) add their coverage too, so it is
    # complete in the first run; later copies were merged as they came.
    for rep in reports:
        for item in rep.items:
            first = kept.get(item["id"])
            if first is not None and first is not item:
                updated = with_coverage(first, item)
                if updated is not None:
                    first.update(updated)

    for item in new_items:
        archive.put(item)
        seen.add(item["id"], now)
    if covered:
        log(f"[coverage] {len(covered)} stored items gained a source, a larger count or an earlier date")

    # 3. Claude: judge new items and any earlier ones still waiting.
    claude_meta: dict[str, Any] = {"enabled": bool(use_claude), "model": None, "route": None, "fallback": False,
                                   "input_tokens": 0, "output_tokens": 0,
                                   "requests": 0, "items_sent": 0, "judged": 0, "hidden": 0, "dropped": 0, "kept_trusted": 0,
                                   "released": 0, "refusals": [], "errors": [],
                                   "same_story_checked": 0, "same_story_found": 0}
    # No Claude request or retry wait (judging or the same-story check) passes claude_end.
    if use_claude:
        # Stored items first; screened items fill what is left of max_items_per_run.
        queue = sorted(waiting(), key=lambda i: (i["fetched"], i["id"])) + to_screen
        screening = {i["id"]: i for i in to_screen}
        if queue:
            result = claude.judge(queue, cfg.claude, client=claude_client, deadline=claude_end)
            claude_meta.update(result.usage())
            claude_meta.update(items_sent=min(len(queue), cfg.claude.max_items_per_run), refusals=result.refusals,
                               errors=result.errors, judged=len(result.judgements))
            log(f"[claude] {result.model} via {result.route}: {len(queue)} waiting, {len(result.judgements)} judged, "
                f"input {result.input_tokens} tokens, output {result.output_tokens} tokens, "
                f"{len(result.refusals)} refusals, {len(result.errors)} errors")
            for r in result.refusals:  # never sent again; the item stays with the keyword filter only
                seen.refused[r["id"]] = now.strftime("%Y-%m-%d")
                if r["id"] in screening:  # a screened item needs Claude's verdict, so it is dropped
                    seen.add(r["id"], now)
            for item_id, j in result.judgements.items():
                if item_id in screening:
                    seen.add(item_id, now)
                    if not j.relevant or j.type == "opportunity":
                        claude_meta["dropped"] += 1
                        continue
                    item = dict(screening[item_id], relevant=True, score=j.score, summary=j.summary, type=j.type)
                    archive.put(item)
                    seen.add_title(item["title"], now)
                    origin[item_id] = item["source_id"]
                    continue
                item = archive.get(item_id)
                if item is None:
                    continue
                # Judged off topic, from a source that is not trusted: hide it instead of
                # deleting it. It stays in the archive (and hidden.json), so a wrong call
                # can be undone; the page, search and the feed leave it out. Job posts and
                # funding calls ("opportunity") are hidden from every source, trusted or not,
                # and keep their earlier type, since the page has no such type.
                opportunity = j.type == "opportunity"
                hide = opportunity or (not j.relevant and not is_trusted(item))
                item = dict(item)
                item.update(relevant=j.relevant, score=j.score, summary=j.summary)
                if item["type"] != "social" and not opportunity:  # the Social button keeps every post
                    item["type"] = j.type
                if hide:
                    item["hidden"] = True
                archive.put(item)
                if hide:
                    claude_meta["hidden"] += 1
                    # Give the next copy of the same story its own judgement on a later run: the
                    # first held-back copy not already stored is released, and the copies after it
                    # stay held behind it. A copy already stored, under its id or, as at intake,
                    # under an earlier id with the same current id, is passed over, since putting
                    # it would replace that row and its verdict. Every held copy passed the
                    # archive's row check (at intake, or when seen.json was loaded).
                    alts = seen.alts.pop(item_id, [])
                    for n, alt in enumerate(alts):
                        nxt = dict(alt, fetched=iso(now))
                        if stored_copy(nxt["id"]) or stored_copy(make_id(nxt["url"])):
                            continue
                        archive.put(nxt)
                        current_id = make_id(nxt["url"])
                        if current_id != nxt["id"]:  # a later release of the same item must find it
                            stored_as[current_id] = nxt["id"]
                        if alts[n + 1:]:
                            seen.alts[nxt["id"]] = alts[n + 1:]
                        claude_meta["released"] += 1
                        break
                    continue
                if not j.relevant:
                    claude_meta["kept_trusted"] += 1  # on topic by design: shown, marked not relevant
                seen.add_title(item["title"], now)
                seen.alts.pop(item_id, None)  # its copies were duplicates after all
        else:
            log("[claude] no items waiting; no request sent")
            claude_meta.update(model=claude.model_name(cfg.claude), route=claude.api_route())

        # 3b. Claude: does an item judged in the last few days report the same news event as
        # another visible item? The answer is stored on the item as `same_as` (an id, or null for
        # none), so each item is checked once; news.groups joins the pairs. An item with no usable
        # answer is checked again on the next run, while it is younger than retry_days.
        visible = [i for i in archive.all_items() if not is_hidden(i)]
        queue = unchecked(visible, now, retry_days)
        check, pool = plan_check(visible, queue, most=min(cfg.claude.max_items_per_run, CHECK_LIMIT))
        if check:
            m = claude.match(check, pool, cfg.claude, client=claude_client,
                             deadline=claude_end, on_openrouter=bool(claude_meta["fallback"]))
            for item_id, same in m.matches.items():
                archive.put(dict(archive.get(item_id), same_as=same))
            found = sum(1 for same in m.matches.values() if same)
            claude_meta.update(
                requests=claude_meta["requests"] + m.requests,
                input_tokens=claude_meta["input_tokens"] + m.input_tokens,
                output_tokens=claude_meta["output_tokens"] + m.output_tokens,
                seconds=round(claude_meta.get("seconds", 0.0) + m.seconds, 1),
                errors=[*claude_meta["errors"], *m.errors],
                same_story_checked=len(m.matches), same_story_found=found,
            )
            if m.fallback:
                claude_meta.update(fallback=True, route=m.route, model=m.model)
            log(f"[claude] same story: {len(queue)} waiting, {len(check)} sent with {len(pool)} to compare, "
                f"{len(m.matches)} checked, {found} found, "
                f"input {m.input_tokens} tokens, output {m.output_tokens} tokens, {len(m.errors)} errors")

    for rep in reports:
        rep.kept = sum(1 for i, s in origin.items() if s == rep.id and (archive.get(i) or {"hidden": True}).get("hidden") is not True)

    # 4. Build every output, check the schema, then write.
    all_items = archive.all_items()
    groups = group_ids([i for i in all_items if not is_hidden(i)])
    news_doc = news_document(all_items, groups)
    hidden_doc = hidden_document(all_items)
    # The Top order, for the entries actually published; hidden items stand alone.
    platform = platform_of(cfg)
    unranked = rank_document(news_doc, platform) + rank_document(hidden_doc, platform)
    if unranked:
        log(f"[rank] no readable date, left without a rank: {', '.join(unranked[:10])}")
    validator.check(news_doc, "news.json")
    validator.check(hidden_doc, "hidden.json")
    # Every month again, as the run may have changed them (each file was checked as read).
    archive_docs = archive.documents()
    for month, doc in archive_docs.items():
        validator.check(doc, f"archive/{month}.json")
    search_doc = search_document(all_items, synonyms, groups)
    # Held-back copies are kept while their item still waits for Claude, with Claude on or off:
    # a run without Claude must not lose the copies a later rejection would release.
    seen.prune(now, waiting_ids={i['id'] for i in waiting()} if seen.alts else set())

    errors = [{"source": r.id, "error": r.error} for r in reports if r.status == "error"]
    if claude_meta["errors"]:
        errors.append({"source": "claude", "error": clip("; ".join(claude_meta["errors"]), 300)})
    meta = {
        "version": 1,
        "last_run": iso(now),
        "duration_seconds": round(util.clock() - start, 1),
        "counts": {
            "items_in_news": len(news_doc["items"]),
            "items_in_hidden": len(hidden_doc["items"]),
            "archive_total": len(all_items),
            "new_kept": sum(r.kept for r in reports),
            "new_rejected": rejected,
            "new_hidden": claude_meta["hidden"],
            "new_dropped": claude_meta["dropped"],
        },
        "sources": [r.to_json() for r in reports],
        "errors": errors,
        "claude": claude_meta,
    }

    # Every output is encoded before the first file is replaced, so one with a text that cannot be
    # written as UTF-8 leaves every file as it was. meta.json and http_cache.json change every run and are not
    # reported as changed.
    outputs = [(f"archive/{month}.json", dump_json(archive_docs[month])) for month in sorted(archive.dirty)]
    outputs += [(name, dump_json(doc)) for name, doc in (("news.json", news_doc), ("hidden.json", hidden_doc),
                                                         ("search.json", search_doc), ("seen.json", seen.to_json()))]
    outputs += [("feed.xml", build_atom(news_doc["items"], cfg.site)), ("meta.json", dump_json(meta)),
                ("http_cache.json", json.dumps(cache, indent=1, sort_keys=True) + "\n")]
    changed = []
    for name, data in encode_outputs(outputs):
        if write_if_changed(data_dir / name, data) and name not in ("meta.json", "http_cache.json"):
            changed.append(name)

    log(f"[done] {meta['counts']['new_kept']} new items kept, {meta['counts']['new_rejected']} rejected by keywords, "
        f"{meta['counts']['new_hidden']} hidden by Claude, {meta['counts']['new_dropped']} dropped by Claude, "
        f"{len(errors)} source errors; changed: {', '.join(changed) or 'nothing'}")
    meta["_changed"] = changed  # for tests; not written
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-claude", action="store_true", help="skip the Claude step even when a key exists")
    ap.add_argument("--ignore-schedule", action="store_true", help="fetch every enabled source, due or not")
    ap.add_argument("--config", default=None)
    ap.add_argument("--data-dir", default=None, help="where the data files live (default: data/)")
    ap.add_argument("--record", metavar="DIR", default=None,
                    help="also write a recording of the run (its inputs, requests, replies and time decisions) "
                         "to DIR, a new folder outside the data and the site")
    ap.add_argument("--replay", metavar="DIR", default=None,
                    help="run the recording in DIR again into a new folder DIR/replay (or replay-2, ...), with "
                         "Python's sockets and name lookups blocked in this process, and compare the files it "
                         "writes with the recorded ones; takes its flags and data from the recording, and shows "
                         "only counts of the run's own output")
    ap.add_argument("--diagnostics", action="store_true",
                    help="with --replay: also show the replayed run's log and tracebacks, which can quote "
                         "server text from the recorded replies")
    args = ap.parse_args(argv)
    if args.diagnostics and args.replay is None:
        ap.error("--diagnostics goes with --replay")
    if args.replay is not None:
        others = args.record is not None or args.no_claude or args.ignore_schedule or args.config
        if others or args.data_dir is not None:
            ap.error("--replay takes its flags, config and data from the recording; give it alone")
        from news import record

        return record.replay_command(Path(args.replay), diagnostics=args.diagnostics)
    data_dir = Path(args.data_dir) if args.data_dir is not None else DATA_DIR
    if args.record is not None:
        from news import record

        # The recording reads the config from its own copy, so the run and the bundle agree. A
        # recording that fails exits with 3 when the run wrote nothing and 4 when it wrote its
        # files (record.record_command, D57); the run's own error exits as without --record.
        return record.record_command(Path(args.record), data_dir=data_dir, config_path=args.config or None,
                                     no_claude=args.no_claude, ignore_schedule=args.ignore_schedule)
    cfg = load_config(args.config) if args.config else load_config()
    run(
        cfg,
        data_dir=data_dir,
        use_claude=False if args.no_claude else None,
        ignore_schedule=args.ignore_schedule,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
