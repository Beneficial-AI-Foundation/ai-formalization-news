"""Build mode and the single-function driver (phase 0c of #18, D56): the hourly run and build mode
build the published files with one function, build mode reproduces a pinned snapshot and refuses
unsafe folders, and the driver answers each function as a direct call does, with fixed error kinds."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import select
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from news import build as build_module
from news import eval as driver
from news import eval_inputs
from news.claude import accept_matches
from news import dedup
from news import util as util_module
from news.config import ROOT, load_config, load_synonyms
from news.dedup import link_id, make_id, normalize_title, normalize_url, title_key
from news.groups import group_ids
from news.keywords import compile_keywords, item_matches
from news.rank import point_units, rank_document, with_coverage
from news.run import run
from news.sources import feed
from news.sources.feed import title_starts_with
from news.store import (Archive, SchemaError, Validator, dump_json, hidden_document, news_document,
                        search_document, sort_newest_first)
from news.util import clean_line, parse_iso, strip_html, truncate

from .conftest import FIXTURES, NOW, FixtureFetcher
from .test_units import _item as _unit_row

SNAPSHOT = FIXTURES / "build" / "snapshot"
EXPECTED = FIXTURES / "build" / "expected"
CASES = FIXTURES / "eval" / "cases.jsonl"
RESULTS = FIXTURES / "eval" / "expected.jsonl"
CONFIG = FIXTURES / "build" / "config.yaml"
SNAPSHOT_ARGS = ["--config", str(FIXTURES / "build" / "config.yaml"), "--synonyms", str(FIXTURES / "build" / "synonyms.yaml")]

# The functions of the plan for phase 0c (notes of 15 Dec 2026), by the driver's names.
FUNCTIONS = ["normalize_url", "make_id", "link_id", "normalize_title", "title_key", "strip_html", "clean_line",
             "truncate", "item_matches", "title_starts_with", "parse_iso", "sort_newest_first", "with_coverage",
             "group_ids", "point_units", "rank_document", "news_document", "hidden_document", "search_document",
             "accept_matches"]


def _files(folder: Path) -> dict[str, bytes]:
    return {name: (folder / name).read_bytes() for name in build_module.PUBLISHED}


# ---------- build mode ----------

def test_the_run_and_build_mode_call_one_build_outputs_and_write_the_same_files(tmp_path, monkeypatch, capsys):
    calls = []
    real = build_module.build_outputs

    def spy(*args, **kwargs):
        calls.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(build_module, "build_outputs", spy)
    data = tmp_path / "data"
    run(load_config(), data_dir=data, fetcher=FixtureFetcher(), now=NOW, use_claude=False,
        synonyms=[["coq", "rocq"]], log=lambda s: None)
    assert len(calls) == 1
    (tmp_path / "synonyms.yaml").write_text("synonyms:\n  - [coq, rocq]\n", encoding="utf-8")
    assert build_module.main(["--data-dir", str(data), "--out", str(tmp_path / "built"),
                              "--synonyms", str(tmp_path / "synonyms.yaml")]) == 0
    assert len(calls) == 2
    built = _files(tmp_path / "built")
    assert built == _files(data)
    assert json.loads(built["news.json"])["items"] and b"<entry>" in built["feed.xml"]
    assert sorted(p.name for p in (tmp_path / "built").iterdir()) == sorted(build_module.PUBLISHED)


def test_build_mode_on_the_snapshot_gives_the_pinned_files(tmp_path, capsys):
    assert build_module.main(["--data-dir", str(SNAPSHOT), "--out", str(tmp_path / "out"), *SNAPSHOT_ARGS]) == 0
    assert _files(tmp_path / "out") == _files(EXPECTED)
    out = capsys.readouterr().out
    assert "[rank] no readable date, left without a rank: u:fb2e7cce820b0074" in out
    assert "21 items in news.json, 2 in hidden.json, 21 in search.json" in out


def test_the_snapshot_has_what_the_spec_asks_for():
    """Groups (a repository series, a link and a same-story verdict), ties, unreadable dates, every
    state of same_as, hidden items and two months."""
    news = json.loads((EXPECTED / "news.json").read_text(encoding="utf-8"))["items"]
    leads = {i["group"] for i in news if "group" in i}
    assert len(leads) == 3
    assert any("rank" not in i for i in news)
    published = [i["published"] for i in news]
    assert len(set(published)) < len(published)
    rows = [i for f in sorted((SNAPSHOT / "archive").glob("*.json")) for i in json.loads(f.read_text())["items"]]
    states = {("absent" if "same_as" not in i else "null" if i["same_as"] is None else
               "self" if i["same_as"] == i["id"] else "stored" if any(r["id"] == i["same_as"] for r in rows) else
               "missing") for i in rows}
    assert states == {"absent", "null", "self", "stored", "missing"}
    assert any(i.get("hidden") for i in rows) and len(list((SNAPSHOT / "archive").glob("*.json"))) == 2


def test_build_outputs_checks_every_month_again(tmp_path):
    """A run can change the archive after it was read; build_outputs checks each month as it would
    be written, after both documents, and raises before anything is written: here a row holding
    `rank`, which news.json allows (ranks are worked out again) and a month file does not."""
    validator = Validator()
    archive = Archive(SNAPSHOT, validator)
    archive.put(dict(archive.get("u:b8674f129b6d83d0"), rank=1))
    with pytest.raises(SchemaError) as refused:
        build_module.build_outputs(archive, validator, load_config(FIXTURES / "build" / "config.yaml"), [],
                                   log=lambda s: None)
    assert str(refused.value).startswith("archive/2026-11.json: ")


def test_the_published_texts_follow_the_documents():
    """The feed is built at each call of published(), never kept from an earlier one."""
    validator = Validator()
    outputs = build_module.build_outputs(Archive(SNAPSHOT, validator), validator, load_config(CONFIG), [],
                                         log=lambda s: None)
    first = outputs.published()
    outputs.news["items"][0]["title"] = "A changed title"
    second = outputs.published()
    assert "A changed title" not in first["feed.xml"] and "A changed title" in second["feed.xml"]
    assert "A changed title" in second["news.json"]


def _refused(capsys, argv) -> str:
    assert build_module.main(argv) == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("where", ["inside the data folder", "holding the data folder", "the data folder"])
def test_build_mode_refuses_an_output_folder_overlapping_the_data(tmp_path, capsys, where):
    data = tmp_path / "data"
    (data / "archive").mkdir(parents=True)
    out = {"inside the data folder": data / "out", "holding the data folder": tmp_path,
           "the data folder": data}[where]
    before = sorted(p for p in tmp_path.rglob("*"))
    err = _refused(capsys, ["--data-dir", str(data), "--out", str(out)])
    assert "[build] refused: the output folder" in err and "overlaps" in err
    assert sorted(p for p in tmp_path.rglob("*")) == before


@pytest.mark.parametrize("out", ["built", "data-branch/x", "site/x", "_site", ""])
def test_build_mode_refuses_an_output_folder_in_the_code_checkout(tmp_path, capsys, monkeypatch, out):
    """On a checkout of its own, not the real one: a regression aims at the temporary one."""
    checkout = tmp_path / "checkout"
    for folder in ("data", "data-branch", "site", "_site"):
        (checkout / folder).mkdir(parents=True)
    (checkout / "site" / "sentinel").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(build_module, "ROOT", checkout)
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    err = _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(checkout / out)])
    assert "[build] refused: the output folder" in err
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before


def test_build_mode_refuses_an_output_that_exists(tmp_path, capsys):
    """Build mode makes a new folder (Jin's ruling, 15 Dec 2026): an empty folder is refused too,
    as is a path under a file. A new one gets the mode an ordinary new folder gets."""
    full = tmp_path / "full"
    full.mkdir()
    (full / "keep.txt").write_text("mine", encoding="utf-8")
    empty = tmp_path / "empty"
    empty.mkdir()
    afile = tmp_path / "a-file"
    afile.write_text("x", encoding="utf-8")
    for out in (full, empty, afile):
        assert "exists; build mode makes a new folder" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out)])
    assert [p.name for p in full.iterdir()] == ["keep.txt"] and list(empty.iterdir()) == []
    assert "a-file is not a folder" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(afile / "child")])
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "elsewhere")
    assert "symbolic link" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(link)])
    new = tmp_path / "new" / "deeper"
    assert build_module.main(["--data-dir", str(SNAPSHOT), "--out", str(new), *SNAPSHOT_ARGS]) == 0
    assert _files(new) == _files(EXPECTED)
    mask = os.umask(0)
    os.umask(mask)
    assert stat.S_IMODE(os.stat(new).st_mode) == 0o777 & ~mask


def test_build_mode_refuses_bad_inputs_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "out"
    assert "is not a folder" in _refused(capsys, ["--data-dir", str(tmp_path / "none"), "--out", str(out)])
    damaged = tmp_path / "damaged"
    (damaged / "archive").mkdir(parents=True)
    text = (SNAPSHOT / "archive" / "2026-12.json").read_text(encoding="utf-8")
    (damaged / "archive" / "2026-12.json").write_text(text.replace('"score": 4', '"score": 4.0', 1), encoding="utf-8")
    err = _refused(capsys, ["--data-dir", str(damaged), "--out", str(out)])
    assert "archive/2026-12.json" in err
    assert "does not exist" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out),
                                                 "--config", str(tmp_path / "no.yaml")])
    assert "no.yaml does not exist" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out),
                                                         "--synonyms", str(tmp_path / "no.yaml")])
    (tmp_path / "bad.yaml").write_text("synonyms: [1]\n", encoding="utf-8")
    assert "synonyms" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out),
                                           "--synonyms", str(tmp_path / "bad.yaml")])
    assert "cannot be read" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out), "--config", str(tmp_path)])
    assert "cannot be read" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out), "--synonyms", ""])
    notutf8 = tmp_path / "notutf8"
    (notutf8 / "archive").mkdir(parents=True)
    (notutf8 / "archive" / "2026-12.json").write_bytes(b'{"version": 1, "month": "2026-12", "items": []}\xff')
    assert "archive/2026-12.json is not UTF-8 text" in _refused(capsys, ["--data-dir", str(notutf8), "--out", str(out)])
    deep = tmp_path / "deep"
    (deep / "archive").mkdir(parents=True)
    (deep / "archive" / "2026-12.json").write_text('{"version": 1, "month": "2026-12", "items": ' + "[" * 100000
                                                   + "]" * 100000 + "}", encoding="utf-8")
    assert "nested too deeply" in _refused(capsys, ["--data-dir", str(deep), "--out", str(out)])
    assert not out.exists()


def test_build_mode_refuses_an_archive_it_cannot_list(tmp_path, capsys, monkeypatch):
    """A listing that fails is refused, not read as an empty archive; an empty archive builds."""
    data = tmp_path / "data"
    (data / "archive").mkdir(parents=True)
    out = tmp_path / "out"
    assert build_module.main(["--data-dir", str(data), "--out", str(out), *SNAPSHOT_ARGS]) == 0
    assert json.loads((out / "news.json").read_text())["items"] == []
    real = os.scandir

    def denied(path):
        if Path(path) == data / "archive":
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(build_module.os, "scandir", denied)
    err = _refused(capsys, ["--data-dir", str(data), "--out", str(tmp_path / "out2")])
    assert "cannot be listed (Permission denied)" in err and not (tmp_path / "out2").exists()


def test_build_mode_refuses_a_linked_archive_or_month(tmp_path, capsys):
    """IN/archive as a link to an empty folder A: the output A would land where the archive is read."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    (data / "archive").symlink_to(elsewhere)
    assert "overlaps" in _refused(capsys, ["--data-dir", str(data), "--out", str(elsewhere)])  # the archive read
    assert list(elsewhere.iterdir()) == []
    assert "archive is a link or not a folder" in _refused(capsys, ["--data-dir", str(data), "--out", str(tmp_path / "o")])
    assert not (tmp_path / "o").exists()
    linked = tmp_path / "linked"
    (linked / "archive").mkdir(parents=True)
    (linked / "archive" / "2026-12.json").symlink_to(SNAPSHOT / "archive" / "2026-12.json")
    err = _refused(capsys, ["--data-dir", str(linked), "--out", str(tmp_path / "out")])
    assert "archive/2026-12.json is a link or not a regular file" in err and not (tmp_path / "out").exists()


def test_build_mode_publishes_with_one_rename(tmp_path, capsys, monkeypatch):
    """A second build into the same folder, started while the first was staging, is refused when
    it publishes, and leaves the first build's files whole; no staging folder is left."""
    out = tmp_path / "out"
    real = build_module._write
    raced = []

    def racing(path, data):
        if not raced:
            raced.append(path)
            assert build_module.main(["--data-dir", str(SNAPSHOT), "--out", str(out), *SNAPSHOT_ARGS]) == 0
        real(path, data)

    monkeypatch.setattr(build_module, "_write", racing)
    err = _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out)])  # the checkout's own config
    assert "appeared while the files were built" in err
    assert raced[0].parent.parent == tmp_path and raced[0].parent.name.endswith(".staging")
    assert _files(out) == _files(EXPECTED) and sorted(p.name for p in out.iterdir()) == sorted(build_module.PUBLISHED)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out"]


def test_a_failure_while_staging_leaves_the_output_folder_as_it_was(tmp_path, monkeypatch):
    out = tmp_path / "out"
    real = build_module._write
    written = []

    def third_fails(path, data):
        written.append(path.name)
        if len(written) == 3:
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(build_module, "_write", third_fails)
    with pytest.raises(OSError):
        build_module.main(["--data-dir", str(SNAPSHOT), "--out", str(out), *SNAPSHOT_ARGS])
    assert written == ["news.json", "hidden.json", "search.json"]
    assert list(tmp_path.iterdir()) == []


def _racing_file(monkeypatch, out: Path) -> None:
    """A regular file (mode 0644) appears at `out` while the files are staged."""
    real = build_module._write

    def racing(path, data):
        if not out.exists():
            out.write_text("someone else's", encoding="utf-8")
            os.chmod(out, 0o644)
        real(path, data)

    monkeypatch.setattr(build_module, "_write", racing)


@pytest.mark.parametrize("umask", [0o022, 0o177])
def test_a_destination_that_appears_as_a_file_is_left_alone(tmp_path, capsys, monkeypatch, umask):
    """No mode is taken from what now holds the name; the staging folder goes, whatever mode it was
    given (with umask 0o177 a new folder has no search permission, so owner access comes back first)."""
    out = tmp_path / "out"
    _racing_file(monkeypatch, out)
    before = os.umask(umask)
    try:
        err = _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out)])
    finally:
        os.umask(before)
    assert "appeared while the files were built" in err
    assert out.read_text(encoding="utf-8") == "someone else's"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out"]


def test_the_four_files_appear_with_one_rename(tmp_path, monkeypatch):
    """The output folder appears whole, with one rename of the staged folder onto a free name."""
    out = tmp_path / "out"
    renames = []
    real = os.rename

    def spy(src, dst):
        renames.append((Path(dst), sorted(p.name for p in Path(src).iterdir()), os.path.lexists(dst)))
        real(src, dst)

    monkeypatch.setattr(build_module.os, "rename", spy)
    assert build_module.main(["--data-dir", str(SNAPSHOT), "--out", str(out), *SNAPSHOT_ARGS]) == 0
    assert renames == [(out, sorted(build_module.PUBLISHED), False)]


def test_a_name_taken_after_the_last_check_is_refused_by_the_rename(tmp_path, capsys, monkeypatch):
    """The rename itself refuses a name taken after the check just before it (here a folder with a
    file in it), so nothing is written into what took it."""
    out = tmp_path / "out"
    real_write, real_lexists = build_module._write, os.path.lexists

    def racing(path, data):
        if not out.exists():
            out.mkdir()
            (out / "theirs.txt").write_text("theirs", encoding="utf-8")
        real_write(path, data)

    monkeypatch.setattr(build_module, "_write", racing)
    monkeypatch.setattr(os.path, "lexists", lambda path: False if Path(path) == out else real_lexists(path))
    assert "appeared while the files were built" in _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out)])
    assert [p.name for p in out.iterdir()] == ["theirs.txt"] and sorted(p.name for p in tmp_path.iterdir()) == ["out"]


def test_a_staging_folder_left_behind_is_named(tmp_path, capsys, monkeypatch):
    out = tmp_path / "out"
    _racing_file(monkeypatch, out)

    def stuck(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(build_module.shutil, "rmtree", stuck)
    err = _refused(capsys, ["--data-dir", str(SNAPSHOT), "--out", str(out)])
    left = [p for p in tmp_path.iterdir() if p.name.endswith(".staging")]
    assert len(left) == 1 and f"the staging folder {left[0]} could not be removed (Permission denied)" in err


def test_a_publication_error_is_not_called_a_changed_destination(tmp_path, monkeypatch):
    """An I/O error at the rename keeps its own diagnostic (exit 1); nothing is left."""
    out = tmp_path / "out"

    def failing(src, dst):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(build_module.os, "rename", failing)
    with pytest.raises(OSError, match="Input/output error"):
        build_module.main(["--data-dir", str(SNAPSHOT), "--out", str(out), *SNAPSHOT_ARGS])
    assert list(tmp_path.iterdir()) == []


def _no_sources(folder: Path) -> Path:
    config = folder / "no-sources.yaml"
    config.write_text("site:\n  title: Empty\n  url: https://example.org/empty/\nkeywords: [Lean]\nsources: []\n",
                      encoding="utf-8")
    return config


def _stored_main(capsys, argv) -> tuple[int, str]:
    out = io.BytesIO()
    real = sys.stdout
    sys.stdout = type("Out", (), {"buffer": out})()
    try:
        status = eval_inputs.main(argv)
    finally:
        sys.stdout = real
    return status, capsys.readouterr().err


def test_both_commands_share_one_check_of_the_data_folder(tmp_path, capsys):
    """A missing data folder is refused by both; one without `archive/` is an empty archive only
    when its meta.json says so, as after a first run that stored nothing."""
    config = _no_sources(tmp_path)
    first = tmp_path / "first"
    run(load_config(config), data_dir=first, fetcher=FixtureFetcher(), now=NOW, use_claude=False, synonyms=[],
        log=lambda s: None)
    assert not (first / "archive").exists() and json.loads((first / "meta.json").read_text())["counts"]["archive_total"] == 0
    empty_synonyms = tmp_path / "s.yaml"
    empty_synonyms.write_text("synonyms: []\n", encoding="utf-8")
    args = ["--config", str(config), "--synonyms", str(empty_synonyms)]
    assert build_module.main(["--data-dir", str(first), "--out", str(tmp_path / "built"), *args]) == 0
    assert _files(tmp_path / "built") == _files(first)
    assert _stored_main(capsys, ["--data-dir", str(first), *args])[0] == 0
    bare = tmp_path / "bare"
    bare.mkdir()
    lost = tmp_path / "lost"  # a meta.json that counts stored items, and no archive
    lost.mkdir()
    (lost / "meta.json").write_text(json.dumps({"counts": {"archive_total": 3}}), encoding="utf-8")
    for folder, says in ((tmp_path / "none", "is not a folder"), (bare, "has no archive folder and no meta.json"),
                         (lost, "counts 3 stored items, but the archive holds 0")):
        assert _refused(capsys, ["--data-dir", str(folder), "--out", str(tmp_path / "out"), *args]).count(says) == 1
        status, err = _stored_main(capsys, ["--data-dir", str(folder), *args])
        assert status == 2 and err.startswith("[eval_inputs] refused: ") and says in err
    assert not (tmp_path / "out").exists()


def _copy_of_snapshot(folder: Path) -> Path:
    (folder / "archive").mkdir(parents=True)
    for month in (SNAPSHOT / "archive").iterdir():
        (folder / "archive" / month.name).write_bytes(month.read_bytes())
    return folder


@pytest.mark.parametrize("meta, says", [
    ('{"counts": {"archive_total": 23}}', None),
    ('{"counts": {"archive_total": 24}}', "counts 24 stored items, but the archive holds 23"),
    ('{"counts": {"archive_total": 23, "archive_total": 0}}', "not JSON with each key once"),
    ('{"counts": {"archive_total": "23"}}', "does not give counts.archive_total as a whole number"),
    ("link", "is a link, not a regular file"),
])
def test_a_meta_json_beside_the_archive_must_count_its_rows(tmp_path, capsys, meta, says):
    """Read once as a regular file; its count is held to the rows loaded, so a copy whose month
    files went missing is refused. Without a meta.json (the snapshot), any archive is taken."""
    data = _copy_of_snapshot(tmp_path / "data")
    if meta == "link":
        (tmp_path / "real.json").write_text('{"counts": {"archive_total": 23}}', encoding="utf-8")
        (data / "meta.json").symlink_to(tmp_path / "real.json")
    else:
        (data / "meta.json").write_text(meta, encoding="utf-8")
    argv = ["--data-dir", str(data), *SNAPSHOT_ARGS]
    if says is None:
        assert build_module.main([*argv, "--out", str(tmp_path / "out")]) == 0
        assert _stored_main(capsys, argv)[0] == 0
        (data / "archive" / "2026-11.json").unlink()  # a month lost: 23 counted, 19 left
        says = "counts 23 stored items, but the archive holds 19"
    assert says in _refused(capsys, [*argv, "--out", str(tmp_path / "out2")])
    status, err = _stored_main(capsys, argv)
    assert status == 2 and says in err


def test_a_named_synonyms_file_must_exist(tmp_path, capsys):
    missing = tmp_path / "missing.yaml"
    assert load_synonyms(missing) == []
    with pytest.raises(FileNotFoundError):
        load_synonyms(missing, required=True)
    status, err = _stored_main(capsys, ["--data-dir", str(SNAPSHOT), "--config", str(CONFIG), "--synonyms", str(missing)])
    assert status == 2 and "missing.yaml does not exist" in err


# ---------- the driver: lines, kinds and faults ----------

def _drive(data: bytes) -> tuple[int, bytes, str]:
    out, err = io.BytesIO(), io.StringIO()
    status = driver.run(io.BytesIO(data), out, err)
    return status, out.getvalue(), err.getvalue()


def test_the_hand_written_cases_give_the_committed_results():
    status, out, err = _drive(CASES.read_bytes())
    assert (status, err) == (0, "")
    assert out == RESULTS.read_bytes()


def test_every_function_has_an_adapter_a_generator_and_hand_written_cases():
    assert list(driver.ADAPTERS) == FUNCTIONS
    assert list(eval_inputs.GENERATORS) == FUNCTIONS
    lines = CASES.read_bytes().split(b"\n")[:-1]
    answers = [json.loads(line) for line in RESULTS.read_bytes().split(b"\n")[:-1]]
    by_fn: dict[str, set[str]] = {}
    for line, answer in zip(lines, answers):
        try:
            call = json.loads(line)
        except ValueError:
            call = None
        fn = call.get("fn") if isinstance(call, dict) else None
        by_fn.setdefault(fn if isinstance(fn, str) else "", set()).add(answer.get("error", "ok"))
        if answer.get("error") != "bad_line":  # every well-formed case says what it is for
            assert isinstance(call, dict) and call.get("note"), line
    for fn in FUNCTIONS:
        assert {"ok", "bad_arguments"} <= by_fn[fn], fn
    assert {k for kinds in by_fn.values() for k in kinds} == {"ok", *driver.KINDS}


def test_the_cases_and_results_are_one_line_each_and_the_results_ascii():
    cases, results = CASES.read_bytes(), RESULTS.read_bytes()
    assert cases.endswith(b"\n") and results.endswith(b"\n")
    assert cases.count(b"\n") == results.count(b"\n")
    results.decode("ascii")
    for ch in ("\u2028", "\u2029", "\x85"):  # line ends to some readers: written as escapes
        assert ch not in cases.decode("utf-8")


@pytest.mark.parametrize("data, answers", [
    (b"", []),
    (b"\n", ['{"error": "bad_line"}']),
    (b'{"fn": "title_key", "args": ["\xff"]}\n', ['{"error": "bad_line"}']),
    (b'\xef\xbb\xbf{"fn": "title_key", "args": ["abc"]}', ['{"error": "bad_line"}']),
    (b'{"fn": "clean_line", "args": ["a\xe2\x80\xa8b"]}\r\n{"fn": "nope", "args": []}',
     ['{"ok": "a b"}', '{"error": "unknown_function"}']),
    (b'{"fn": "clean_line", "args": ["\xc3\xa9\xf0\x9f\xa7\xae"]}\n', ['{"ok": "\\u00e9\\ud83e\\uddee"}']),
])
def test_lines_end_at_newline_only_and_results_are_ascii(data, answers):
    status, out, err = _drive(data)
    assert (status, err) == (0, "")
    assert out == b"".join(a.encode("ascii") + b"\n" for a in answers)


def test_a_fault_stops_the_driver_with_status_1_and_no_line(monkeypatch):
    def broken(args):
        raise KeyError("x")

    monkeypatch.setitem(driver.ADAPTERS, "title_key", broken)
    status, out, err = _drive(b'{"fn": "clean_line", "args": ["a"]}\n{"fn": "title_key", "args": ["b"]}\n'
                              b'{"fn": "clean_line", "args": ["c"]}\n')
    assert status == 1 and out == b'{"ok": "a"}\n'
    assert err == "[eval] line 2: the call failed in a way no error kind names (KeyError); stopped\n"




@pytest.mark.parametrize(("call", "answer"), [
    # A date whose offset leaves years 1 to 9999 in UTC reads as no date.
    ('{"fn": "parse_iso", "args": ["0001-01-01T00:00:00+01:00"]}', b'{"ok": null}'),
    ('{"fn": "parse_iso", "args": ["9999-12-31T23:59:59-01:00"]}', b'{"ok": null}'),
    # A decimal reference past the last character gives U+FFFD, however many digits.
    ('{"fn": "strip_html", "args": ["&#' + "1" * 4301 + ';}"]}', b'{"ok": "\ufffd"}'),
    # Leading zeros do not count, however many there are.
    ('{"fn": "clean_line", "args": ["&#' + "0" * 5000 + '65;"]}', b'{"ok": "A"}'),
])
def test_a_formerly_refused_call_is_answered_and_the_next_too(call, answer):
    status, out, err = _drive(call.encode("ascii") + b'\n{"fn": "clean_line", "args": ["next"]}\n')
    assert (status, err) == (0, "")
    assert out == answer + b'\n{"ok": "next"}\n'


@pytest.mark.skipif(not hasattr(sys, "set_int_max_str_digits"), reason="a Python with no limit on converting digits")
@pytest.mark.parametrize("setting", [640, 0])
def test_the_html_reference_rule_does_not_depend_on_the_interpreter(setting):
    """4,301 and 1,000 digits are both read, whatever the interpreter's own limit (0: none)."""
    before = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(setting)
    try:
        lines = b"".join(json.dumps({"fn": fn, "args": [text]}).encode() + b"\n" for fn in ("strip_html", "clean_line")
                         for text in ("&#" + "0" * 4299 + "65;", "&#" + "0" * 998 + "65;"))
        status, out, err = _drive(lines)
    finally:
        sys.set_int_max_str_digits(before)
    assert (status, err) == (0, "")
    assert out == b'{"ok": "A"}\n' * 4


def test_a_failure_on_plain_text_stays_a_fault(monkeypatch):
    def failing(text):
        raise ValueError("injected")

    monkeypatch.setattr(util_module, "clean_line", failing)
    status, out, err = _drive(b'{"fn": "clean_line", "args": ["hello"]}\n')
    assert status == 1 and out == b"" and "ValueError" in err


def test_only_normalize_url_decides_a_bad_link(monkeypatch):
    """A failure after the link normalised, here in hashing, is a fault, not a refused link."""
    class Failing:
        @staticmethod
        def sha1(data):
            raise ValueError("hashing failed")

    monkeypatch.setattr(dedup, "hashlib", Failing)
    status, out, err = _drive(b'{"fn": "link_id", "args": ["/no/host"]}\n{"fn": "link_id", "args": ["https://example.org/"]}\n')
    assert status == 1 and out == b'{"error": "bad_link"}\n'
    assert "line 2" in err and "ValueError" in err


def _line_within(fd: int, deadline: float) -> bytes:
    """Bytes from `fd` up to and including the first `\\n`, or fewer if the deadline passes first."""
    got = b""
    while not got.endswith(b"\n"):
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        got += chunk
    return got


def test_each_answer_is_flushed_so_a_client_can_wait_for_it():
    """One call at a time through pipes: the whole answer line comes before the next call is sent,
    within one deadline per line; the child is reaped within a bounded wait, or killed."""
    proc = subprocess.Popen([sys.executable, "-m", "news.eval"], cwd=ROOT, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    try:
        for text in ("one", "two"):
            proc.stdin.write(json.dumps({"fn": "clean_line", "args": [text]}).encode() + b"\n")
            proc.stdin.flush()
            answer = _line_within(proc.stdout.fileno(), time.monotonic() + 20)
            assert answer == json.dumps({"ok": text}).encode() + b"\n", "no whole answer while the driver waits"
        proc.stdin.close()
        deadline = time.monotonic() + 20
        while proc.poll() is None and time.monotonic() < deadline:
            select.select([], [], [], 0.05)  # time.sleep is blocked in the tests
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        if not proc.stdin.closed:
            proc.stdin.close()


def test_the_driver_takes_no_arguments(capsys):
    assert driver.main(["--x"]) == 2
    assert "no arguments" in capsys.readouterr().err


# ---------- the driver against direct calls ----------

def _platform(m):
    return lambda source_id: m.get(source_id, source_id)


def _direct(fn: str, args: list[Any]) -> Any:
    """The function itself on the call's arguments, with the conversions written out again here."""
    a = copy.deepcopy(args)
    if fn in ("normalize_url", "make_id", "link_id"):
        try:
            normalize_url(a[0])
        except ValueError:
            return {"error": "bad_link"}
        return {"ok": {"normalize_url": normalize_url, "make_id": make_id, "link_id": link_id}[fn](a[0])}
    if fn == "parse_iso":
        dt = parse_iso(a[0])
        return {"ok": None if dt is None else f"{dt.year:04d}{dt.strftime('-%m-%dT%H:%M:%S')}.{dt.microsecond:06d}Z"}
    if fn == "item_matches":
        return {"ok": item_matches(a[1], compile_keywords(a[0]))}
    if fn == "group_ids":
        return {"ok": dict(sorted(group_ids(a[0]).items()))}
    if fn == "point_units":
        return {"ok": point_units(a[0], a[1], _platform(a[2]))}
    if fn == "rank_document":
        unranked = rank_document(a[0], _platform(a[1]))
        return {"ok": {"document": a[0], "unranked": unranked}}
    if fn == "accept_matches":
        matches, errors = accept_matches([tuple(x) for x in a[0]], a[1], a[2])
        return {"ok": {"matches": dict(sorted(matches.items())), "errors": errors}}
    plain = {"normalize_title": normalize_title, "title_key": title_key, "strip_html": strip_html,
             "clean_line": clean_line, "truncate": truncate, "title_starts_with": title_starts_with,
             "sort_newest_first": sort_newest_first, "with_coverage": with_coverage, "news_document": news_document,
             "hidden_document": hidden_document, "search_document": search_document}
    return {"ok": plain[fn](*a)}


def test_the_driver_answers_as_a_direct_call_on_generated_calls():
    calls = list(eval_inputs.generated(seed=20261215, size=15))
    data = b"".join(eval_inputs.dumps(c).encode("ascii") + b"\n" for c in calls)
    status, out, err = _drive(data)
    assert (status, err) == (0, "")
    answers = out.split(b"\n")[:-1]
    assert len(answers) == len(calls) == 15 * len(FUNCTIONS)
    kinds = set()
    for call, answer in zip(calls, answers):
        expected = _direct(call["fn"], call["args"])
        assert answer == json.dumps(expected, ensure_ascii=True).encode("ascii"), call["fn"]
        kinds.add(expected.get("error", "ok"))
    assert kinds == {"ok", "bad_link"}  # generated calls stay in each function's domain


def test_generated_calls_are_the_same_bytes_on_every_run():
    """Pinned: the same seed and size give these bytes on Python 3.10 and 3.12 (the 3.12 run of the
    suite checks the same number). A change to a generator changes it on purpose."""
    data = b"".join(eval_inputs.dumps(c).encode("ascii") + b"\n" for c in eval_inputs.generated(seed=7, size=4))
    again = b"".join(eval_inputs.dumps(c).encode("ascii") + b"\n" for c in eval_inputs.generated(seed=7, size=4))
    assert data == again
    assert (len(data), hashlib.sha256(data).hexdigest()) == GENERATED_SEED_7_SIZE_4


GENERATED_SEED_7_SIZE_4 = (201844, "e26947fde9ab94514a3fd2602278fef520d504d5ff8a669f301c1e1060eb24f7")


@pytest.mark.parametrize("name", ["news.json", "hidden.json"])
def test_rank_document_takes_a_published_document_with_its_float_ranks(name):
    """Only there: the ranks are left out and worked out again, so the same document comes back."""
    published = (EXPECTED / name).read_bytes()
    platforms = {"arxiv-api": "arxiv", "hf-papers": "arxiv", "masto": "mastodon", "lab-repos": "github"}
    call = {"fn": "rank_document", "args": [json.loads(published), platforms]}
    status, out, err = _drive(eval_inputs.dumps(call).encode("ascii") + b"\n")
    assert (status, err) == (0, "")
    assert dump_json(json.loads(out)["ok"]["document"]).encode("utf-8") == published


@pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="Python 3.12's answers, as the hourly job runs it")
def test_the_answers_python_3_12_gives_where_3_10_differs():
    """Dates and bracketed hosts that Python 3.10 and 3.12 read differently (D56); CI runs 3.12."""
    status, out, err = _drive((FIXTURES / "eval" / "cases-3.12.jsonl").read_bytes())
    assert (status, err) == (0, "")
    assert out == (FIXTURES / "eval" / "expected-3.12.jsonl").read_bytes()


def test_the_input_command_writes_generated_calls_and_takes_one_mode(tmp_path, capsys, monkeypatch):
    out = io.BytesIO()
    monkeypatch.setattr("sys.stdout", type("Out", (), {"buffer": out})())
    assert eval_inputs.main(["--seed", "7", "--size", "4"]) == 0
    assert out.getvalue() == b"".join(eval_inputs.dumps(c).encode("ascii") + b"\n"
                                      for c in eval_inputs.generated(seed=7, size=4))
    for argv in (["--seed", "7", "--data-dir", str(SNAPSHOT)], [], ["--data-dir", str(SNAPSHOT), "--size", "0"],
                 ["--seed", "7", "--size", "-1"], ["--seed", "7", "--config", str(CONFIG)]):
        with pytest.raises(SystemExit):
            eval_inputs.main(argv)
    assert "--size goes with --seed" in capsys.readouterr().err


def _by_note(calls: list[dict[str, Any]], prefix: str) -> list[tuple[str, list[Any]]]:
    return [(c["fn"], c["args"]) for c in calls if c["note"].startswith(prefix)]


def test_calls_on_stored_items_use_each_items_own_source_and_dates(tmp_path):
    """The title starts of the item's own source (a social feed's text too), none for a source
    without them or no longer in the config; each date as stored, in order."""
    calls = list(eval_inputs.stored(SNAPSHOT, CONFIG, FIXTURES / "build" / "synonyms.yaml"))
    post, blog, paper, early = "u:30eb766c4716c05a", "u:df690d622fc74480", "arxiv:2412.00001", "u:ef6bd4c4ad9bf237"
    masto, blog_starts = ["Round-up", "RT #"], ["Merge pull request", "Bump"]
    assert [c for c in _by_note(calls, post) if c[0] in ("title_starts_with", "parse_iso")] == [
        ("parse_iso", ["2026-12-09T08:00:00Z"]), ("parse_iso", ["2026-12-09T08:00:00Z"]),
        ("title_starts_with", ["Nice paper", masto]),
        ("title_starts_with", ["Read this: https://arxiv.org/abs/2412.00001.", masto])]
    assert [c for c in _by_note(calls, blog) if c[0] == "title_starts_with"] == [
        ("title_starts_with", ["The same story, told once", blog_starts])]
    assert [c for c in _by_note(calls, paper) if c[0] == "title_starts_with"] == []
    assert [c for c in _by_note(calls, early) if c[0] == "parse_iso"] == [
        ("parse_iso", ["2026-11-31T12:00:00Z"]), ("parse_iso", ["2026-11-30T10:00:00Z"]),
        ("parse_iso", ["2026-11-29T00:00:00Z"])]
    probe = next(c for c in calls if c["note"] == f"{paper} alone (probe)")
    assert probe["fn"] == "point_units" and probe["args"][0]["id"] == paper and probe["args"][1] == [probe["args"][0]]
    # Without the masto source in the config, its posts get no title starts.
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG.read_text(encoding="utf-8").replace('exclude_title_starts: ["Round-up", "RT #"]\n', "")
                      .replace("  - id: masto\n", "  - id: masto-gone\n"), encoding="utf-8")
    calls = list(eval_inputs.stored(SNAPSHOT, config, FIXTURES / "build" / "synonyms.yaml"))
    assert [c for c in _by_note(calls, post) if c[0] == "title_starts_with"] == []


def test_a_title_start_on_a_stored_title_is_a_probe():
    """The run checks the title as the feed gives it; make_item then cleans it. "Merge  pull
    request 9" (two spaces) passes the blog's filter, is stored as "Merge pull request 9", and the
    same check on the stored title says it starts with "Merge pull request": so the call is a probe."""
    blog = load_config(CONFIG).source("blog")
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>b</title><item><title>Merge  pull request 9'
           '</title><link>https://example.org/merge-9</link><pubDate>Sun, 22 Nov 2026 10:00:00 GMT</pubDate>'
           '</item></channel></rss>').encode()
    [kept] = feed.parse(blog, rss, NOW)
    assert kept["title"] == "Merge pull request 9" and not title_starts_with("Merge  pull request 9", ["Merge pull request"])
    kept["id"] = make_id(kept["url"])
    calls = list(eval_inputs._stored_calls(load_config(CONFIG), [], [kept], [kept]))
    [probe] = [c for c in calls if c["fn"] == "title_starts_with"]
    assert probe["note"] == f"{kept['id']} title, source blog (probe)"
    status, out, err = _drive(eval_inputs.dumps(probe).encode("ascii") + b"\n")
    assert out == b'{"ok": true}\n'


def test_the_archive_sort_gets_the_rows_as_loaded():
    """Month files in name order, rows in file order: not already newest first, so a sort that
    does nothing fails."""
    calls = list(eval_inputs.stored(SNAPSHOT, CONFIG, FIXTURES / "build" / "synonyms.yaml"))
    [sort] = [c for c in calls if c["fn"] == "sort_newest_first"]
    loaded = [i["id"] for f in sorted((SNAPSHOT / "archive").glob("*.json")) for i in json.loads(f.read_text())["items"]]
    assert [i["id"] for i in sort["args"][0]] == loaded
    status, out, err = _drive(eval_inputs.dumps(sort).encode("ascii") + b"\n")
    newest = [i["id"] for i in json.loads(out)["ok"]]
    assert newest == [i["id"] for i in sort_newest_first(sort["args"][0])] and newest != loaded


def test_hidden_document_keeps_the_newest_300_of_301():
    rows = [_unit_row(k, hidden=True, relevant=False, score=1) for k in range(301)]  # k hours before NOW
    status, out, err = _drive(eval_inputs.dumps({"fn": "hidden_document", "args": [rows]}).encode("ascii") + b"\n")
    assert (status, err) == (0, "")
    kept = [i["id"] for i in json.loads(out)["ok"]["items"]]
    assert kept == [r["id"] for r in rows[:300]] and rows[300]["id"] not in kept


def test_calls_on_every_stored_item_match_the_built_files():
    """The stored-item calls on the snapshot: each item's calls, then the archive's; the driver
    answers every one, and its documents are the files build mode wrote."""
    calls = list(eval_inputs.stored(SNAPSHOT, CONFIG, FIXTURES / "build" / "synonyms.yaml"))
    rows = [i for f in sorted((SNAPSHOT / "archive").glob("*.json")) for i in json.loads(f.read_text())["items"]]
    starts = {"masto": 2, "blog": 1}  # title starts: a social feed checks its text too
    per_item = sum(13 + ("earliest_published" in i) + starts.get(i["source_id"], 0) for i in rows)
    assert len(calls) == per_item + 8
    data = b"".join(eval_inputs.dumps(c).encode("ascii") + b"\n" for c in calls)
    status, out, err = _drive(data)
    assert (status, err) == (0, "")
    answers = [json.loads(a) for a in out.split(b"\n")[:-1]]
    assert all("ok" in a for a in answers)
    assert [c["fn"] for c in calls[-8:]] == ["sort_newest_first", "group_ids", "news_document", "hidden_document",
                                             "rank_document", "rank_document", "search_document", "accept_matches"]
    news, hidden, search = (a["ok"] for a in answers[-4:-1])
    assert dump_json(news["document"]).encode("utf-8") == (EXPECTED / "news.json").read_bytes()
    assert dump_json(hidden["document"]).encode("utf-8") == (EXPECTED / "hidden.json").read_bytes()
    assert dump_json(search).encode("utf-8") == (EXPECTED / "search.json").read_bytes()
