"""Build mode: the published files from a stored archive, without fetching anything (D56).

    python -m news.build --data-dir IN --out DIR                     # config/sources.yaml and the synonyms
    python -m news.build --data-dir IN --out DIR --config P --synonyms Q

Reads IN's archive with the checks a run makes, the config, the synonyms and the schema, and writes
`news.json`, `hidden.json`, `search.json` and `feed.xml` into DIR, a new folder, with one rename from
a private staging folder beside it. The hourly run builds the same four files with the same function
(`build_outputs`), so on the archive a run left, with that run's config, synonyms, schema and code,
build mode writes the files that run published, byte for byte. Exit status: 0 when the files are
written, 2 when an input or the output folder is refused (nothing is written then), 1 for any other
error. One rule, as for a recording (D55): nothing else may change IN, or rename DIR's parent
folders, while a build runs.
"""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from news import serve
from news.config import CONFIG_PATH, ROOT, SYNONYMS_PATH, Config, ConfigError, load_config, load_synonyms
from news.feed_xml import build_atom
from news.groups import group_ids
from news.rank import platform_of, rank_document
from news.store import (
    Archive,
    SchemaError,
    Validator,
    dump_json,
    encode_outputs,
    hidden_document,
    is_hidden,
    news_document,
    search_document,
)
from news.util import writable

PUBLISHED = ("news.json", "hidden.json", "search.json", "feed.xml")


@dataclass
class Outputs:
    """What a run publishes, built from the final archive (`build_outputs`)."""

    items: list[dict[str, Any]]  # every stored item, newest first
    news: dict[str, Any]
    hidden: dict[str, Any]
    search: dict[str, Any]
    months: dict[str, dict[str, Any]]  # every archive month as it would be written, each checked
    site: dict[str, str]

    def published(self) -> dict[str, str]:
        """The text of each published file, by name, in the order a run writes them, from the
        documents as they are now. The feed is built here, so a run, which calls this after reading
        its duration, still builds it after that reading, as before build mode (D54)."""
        return {"news.json": dump_json(self.news), "hidden.json": dump_json(self.hidden),
                "search.json": dump_json(self.search), "feed.xml": build_atom(self.news["items"], self.site)}


def build_outputs(archive: Archive, validator: Validator, cfg: Config, synonyms: list[list[str]],
                  log: Callable[[str], None] = print) -> Outputs:
    """Every output of the final archive: groups, `news.json` and `hidden.json` with their ranks,
    the schema checks (both documents, then every archive month again, as the run may have changed
    them), `search.json`, and the feed. The hourly run (news/run.py) and build mode both call this
    function; nothing else builds these files. A schema error raises SchemaError."""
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
    months = archive.documents()
    for month, doc in months.items():
        validator.check(doc, f"archive/{month}.json")
    search_doc = search_document(all_items, synonyms, groups)
    return Outputs(items=all_items, news=news_doc, hidden=hidden_doc, search=search_doc, months=months, site=cfg.site)


class Refused(ValueError):
    """An input or the output folder that build mode refuses; nothing was written."""


def output_folder(out: Path, data_dir: Path) -> Path:
    """`out` resolved, after refusing a link, or a folder that is, contains or lies inside the code
    checkout (which holds data/, data-branch/, site/ and _site/), the data folder or its archive
    (serve's check, in both directions, as for a recording: D55), or any path that exists, an empty
    folder included (Jin's ruling, 15 Dec 2026: build mode makes a new folder), or one under a file."""
    protected = [ROOT, ROOT / "data", ROOT / "data-branch", ROOT / "site", ROOT / "_site", data_dir,
                 data_dir / "archive"]
    try:
        target = serve.check_overlap(out, ROOT, protected)
    except serve.UnsafeOutput as e:
        raise Refused(f"the output folder: {e}") from None
    if os.path.lexists(target):
        raise Refused(f"the output folder: {out} exists; build mode makes a new folder")
    above = target.parent
    while not os.path.lexists(above):
        above = above.parent
    if not above.is_dir():
        raise Refused(f"the output folder: {above} is not a folder")
    return target


def meta_total(data_dir: Path) -> int | None:
    """`counts.archive_total` of the data folder's meta.json, or None when there is no meta.json
    (an archive kept without one, such as a test snapshot). The file is read once, as a regular
    file and not a link (`record._read_regular`), as strict JSON with no key twice; one that cannot
    be read, or that does not hold a whole number there, is refused."""
    from news import record  # here, as news.record imports news.run, which imports this module

    path = data_dir / "meta.json"
    if not os.path.lexists(path):
        return None
    try:
        meta = record._strict_json(record._read_regular(path, "meta.json").decode("utf-8"))
    except (record.BundleError, UnicodeDecodeError, ValueError, RecursionError):
        raise Refused(f"{path} is a link, not a regular file, or not JSON with each key once") from None
    counts = meta.get("counts") if isinstance(meta, dict) else None
    total = counts.get("archive_total") if isinstance(counts, dict) else None
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise Refused(f"{path} does not give counts.archive_total as a whole number")
    return total


def archive_months(data_dir: Path) -> list[str]:
    """The month files of the data folder's archive, by name, listed once with every error raised:
    the check build mode and the calls on stored items (news/eval_inputs.py) both make before the
    archive is read. Refused: a data folder that is not a folder; an `archive` that is a link or not
    a folder, or cannot be listed; a month file that is a link or not a regular file, or cannot be
    read as UTF-8. With no `archive`, the archive is empty only when there is a meta.json, which
    `read_inputs` then holds to 0 stored items, as after a first run that stored nothing."""
    if not data_dir.is_dir():
        raise Refused(f"{data_dir} is not a folder")
    archive = data_dir / "archive"
    try:
        mode = os.lstat(archive).st_mode
    except FileNotFoundError:
        if os.path.lexists(data_dir / "meta.json"):
            return []
        raise Refused(f"{data_dir} has no archive folder and no meta.json") from None
    except OSError as e:
        raise Refused(f"{archive} cannot be read ({e.strerror})") from None
    if not stat.S_ISDIR(mode):
        raise Refused(f"{archive} is a link or not a folder")
    try:
        entries = sorted(os.scandir(archive), key=lambda e: e.name)
    except OSError as e:
        raise Refused(f"{archive} cannot be listed ({e.strerror})") from None
    names = []
    for entry in entries:
        if not entry.name.endswith(".json"):
            continue
        label = f"archive/{entry.name}"
        try:
            if not entry.is_file(follow_symlinks=False):
                raise Refused(f"{label} is a link or not a regular file")
            (archive / entry.name).read_bytes().decode("utf-8")
        except OSError as e:
            raise Refused(f"{label} cannot be read ({e.strerror})") from None
        except UnicodeDecodeError:
            raise Refused(f"{label} is not UTF-8 text") from None
        names.append(entry.name)
    return names


def read_inputs(data_dir: Path, config_path: Path = CONFIG_PATH,
                synonyms_path: Path | None = None) -> tuple[Config, list[list[str]], Validator, Archive]:
    """The config, the synonyms, a validator and the archive (with the run's checks), after
    `archive_months`; every problem is Refused. `synonyms_path` None reads
    config/search_synonyms.yaml, where a missing file means no synonyms, as in a run; a file named
    here must exist. When the data folder has a meta.json, its `counts.archive_total` must equal the
    rows loaded: a copy whose month files went missing is refused, not read as a smaller archive."""
    names = archive_months(data_dir)
    total = meta_total(data_dir)
    try:
        cfg = load_config(config_path)
        synonyms = load_synonyms(SYNONYMS_PATH) if synonyms_path is None else load_synonyms(synonyms_path, required=True)
        validator = Validator()
        archive = Archive(data_dir, validator)
    except FileNotFoundError as e:
        raise Refused(f"{e.filename} does not exist") from None
    except (ConfigError, SchemaError) as e:
        raise Refused(str(e)) from None
    except OSError as e:  # a folder named as the config, or a file that cannot be read
        raise Refused(f"{e.filename} cannot be read ({e.strerror})") from None
    except RecursionError:  # a month nested deeper than Python's JSON reader goes
        raise Refused(f"{data_dir / 'archive'}: a month file is nested too deeply to read") from None
    if sorted(f"{month}.json" for month in archive.months) != names:
        raise Refused(f"{data_dir / 'archive'} changed while it was read")
    rows = sum(len(items) for items in archive.months.values())
    if total is not None and total != rows:
        raise Refused(f"{data_dir / 'meta.json'} counts {total} stored items, but the archive holds {rows}")
    return cfg, synonyms, validator, archive


def _write(path: Path, data: bytes) -> None:
    """One staged file (its own function, so a test can make a write fail)."""
    path.write_bytes(data)


def _new_folder_mode() -> int:
    """The mode an ordinary new folder gets: 0o777 less the process's umask."""
    mask = os.umask(0)
    os.umask(mask)
    return 0o777 & ~mask


# What a rename onto a name that is no longer free fails with: a folder there that is not empty, or
# a file or link there.
_TAKEN = (errno.EEXIST, errno.ENOTEMPTY, errno.ENOTDIR, errno.EISDIR)


def _publish(target: Path, files: list[tuple[str, bytes]]) -> None:
    """Write `files` into a private staging folder beside `target` (mode 0700, as a recording's,
    D55); just before the rename, give it the mode an ordinary new folder gets; then rename it to
    `target`, which must still be free. A rename refused because something now holds the name is
    Refused; any other error is raised as it is. On a failure, only the staging folder is removed,
    owner access first given back to it; if that fails, standard error says so, naming it."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError):  # a file where a parent folder should be
        raise Refused(f"the output folder: a parent of {target} is not a folder") from None
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", suffix=".staging", dir=target.parent))
    try:
        os.chmod(stage, 0o700)  # whatever the umask took off mkdtemp's 0o700
        for name, data in files:
            _write(stage / name, data)
        os.chmod(stage, _new_folder_mode())
        if os.path.lexists(target):
            raise Refused(f"the output folder: {target} appeared while the files were built; nothing was written")
        try:
            os.rename(stage, target)
        except OSError as e:
            if e.errno in _TAKEN:
                raise Refused(f"the output folder: {target} appeared while the files were built; "
                              "nothing was written") from None
            raise
    except BaseException:
        try:
            os.chmod(stage, 0o700)
            shutil.rmtree(stage)
        except OSError as e:
            print(f"[build] the staging folder {stage} could not be removed ({e.strerror}); remove it by hand",
                  file=sys.stderr)
        raise


def build(data_dir: Path, out: Path, *, config_path: Path = CONFIG_PATH, synonyms_path: Path | None = None,
          log: Callable[[str], None] = print) -> Outputs:
    """Write the four published files of `data_dir`'s archive into `out` (`_publish`). Every input
    is read and every file built and encoded before anything is made."""
    target = output_folder(out, data_dir)
    cfg, synonyms, validator, archive = read_inputs(data_dir, config_path, synonyms_path)
    try:
        outputs = build_outputs(archive, validator, cfg, synonyms, log)
    except SchemaError as e:
        raise Refused(str(e)) from None
    try:
        files = encode_outputs(list(outputs.published().items()))
    except ValueError as e:  # a text that cannot be written as UTF-8; the archive check refuses one first
        raise Refused(str(e)) from None
    _publish(target, files)
    return outputs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m news.build", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, help="the data folder whose archive/ is read")
    ap.add_argument("--out", required=True, help="a new folder (it must not exist) outside the code checkout and the data folder")
    ap.add_argument("--config", default=None, help="default: config/sources.yaml")
    ap.add_argument("--synonyms", default=None,
                    help="default: config/search_synonyms.yaml (missing: no synonyms); a file named here must exist")
    args = ap.parse_args(argv)
    try:
        outputs = build(Path(args.data_dir), Path(args.out),
                        config_path=CONFIG_PATH if args.config is None else Path(args.config),
                        synonyms_path=None if args.synonyms is None else Path(args.synonyms))
    except Refused as e:
        print(f"[build] refused: {writable(str(e))}", file=sys.stderr)
        return 2
    print(f"[build] {len(outputs.news['items'])} items in news.json, {len(outputs.hidden['items'])} in hidden.json, "
          f"{len(outputs.search['rows'])} in search.json; {', '.join(PUBLISHED)} written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
