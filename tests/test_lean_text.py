"""The Python side of the Lean backend's Unicode tables, SHA-1, titles and `truncate` (phase 1c of
#18, D60): the generated tables and the goldens the Lean tests read are what Python 3.12 gives, and
the modules that hold them are scanned as strict ones."""

from __future__ import annotations

import functools
import hashlib
import importlib.util
import os
import re
import stat
import sys
from pathlib import Path

import pytest

from news.config import ROOT

from .conftest import FIXTURES
from .test_lean import strict_modules

LEAN = ROOT / "lean"
PY312 = sys.version_info[:2] == (3, 12)
needs_312 = pytest.mark.skipif(not PY312, reason="the tables are Python 3.12's")


def _script(name: str):
    spec = importlib.util.spec_from_file_location(f"lean_{name}", LEAN / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------- the scripts that write files ----------

# Each with the Python its messages name: python3.12 where that version alone may write its files, python
# where they are the same on any. A new script goes at the end of its topic's block (D66).
PYTHONS = {
    # json
    "goldens": "python",
    "loads_goldens": "python3.12",

    # links
    "link_goldens": "python3.12",

    # text
    "gen_tables": "python3.12",
    "text_goldens": "python3.12",
    "quoting_goldens": "python",

    # hash
    "sha256_goldens": "python",

    # dates
    "date_goldens": "python3.12",

    # items
    "items_goldens": "python",

    # network
    "net_goldens": "python3.12",
}
SCRIPTS = pytest.mark.parametrize("name", list(PYTHONS))
SMALL = {"A.txt": b"one\n", "B.txt": b"two\n"}


def test_every_script_is_in_the_list():
    """One left out would miss the tests below, unseen. The two that write no such files are named here."""
    assert {p.stem for p in (LEAN / "scripts").glob("*.py")} == {*PYTHONS, "generated_files", "parity_check"}


@SCRIPTS
def test_the_files_are_what_python_writes(name, capsys):
    """The files in the repository, as the script makes them from Python now."""
    if PYTHONS[name] == "python3.12" and not PY312:
        pytest.skip("the files are Python 3.12's")
    assert _script(name).main(["--check"]) == 0, capsys.readouterr().err


def _with_small_files(name: str, out: Path, monkeypatch):
    """The script, writing two small files in `out`, under any Python."""
    module = _script(name)
    monkeypatch.setattr(module.sys, "version_info", (3, 12, 0))
    monkeypatch.setattr(module, "OUT", out)
    if name != "text_goldens":
        monkeypatch.setattr(module, "contents", lambda: SMALL)
    else:
        monkeypatch.setattr(module, "FILES", {file: data.decode().splitlines for file, data in SMALL.items()})
    return module


def _held(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir()}


@SCRIPTS
def test_the_scripts_refuse_other_arguments(name, capsys):
    assert _script(name).main(["--chekc"]) == 2
    assert f"usage: {PYTHONS[name]} lean/scripts/{name}.py [--check]\n" == capsys.readouterr().err


@pytest.mark.parametrize("name", [name for name, python in PYTHONS.items() if python == "python3.12"])
def test_the_scripts_on_unicode_refuse_another_python(name, monkeypatch, capsys):
    module = _script(name)
    monkeypatch.setattr(module.sys, "version_info", (3, 11, 0))
    for argv in ([], ["--check"]):
        assert module.main(argv) == 2 and "Python 3.12 only" in capsys.readouterr().err
    # Nothing was worked out before those refusals: no list of the code points, say.
    assert not [k for k, v in vars(module).items() if isinstance(v, (list, dict, str)) and len(v) > 5000]


@SCRIPTS
def test_the_scripts_write_whole_files(name, tmp_path, monkeypatch):
    out = tmp_path / "new" / "out"
    module = _with_small_files(name, out, monkeypatch)
    assert module.main([]) == 0 and _held(out) == SMALL
    assert {stat.S_IMODE(p.stat().st_mode) for p in out.iterdir()} == {0o644}
    assert module.main(["--check"]) == 0
    # A write that fails leaves the file that was there, and no temporary file.
    (out / "A.txt").write_bytes(b"old\n")
    (out / "B.txt").unlink()

    def refuse(*_):
        raise OSError("no")
    with monkeypatch.context() as patch, pytest.raises(OSError, match="no"):
        patch.setattr(os, "replace", refuse)
        module.main([])
    assert _held(out) == {"A.txt": b"old\n"}


@SCRIPTS
def test_the_scripts_write_through_no_link(name, tmp_path, monkeypatch):
    out, kept = tmp_path / "out", tmp_path / "kept"
    out.mkdir()
    kept.mkdir()
    (kept / "B.txt").write_bytes(b"sentinel\n")
    (out / "A.txt").write_bytes(b"old\n")
    module = _with_small_files(name, out, monkeypatch)
    # A link in a file's place, then a folder there: refused before any file is written.
    (out / "B.txt").symlink_to(kept / "B.txt")
    with pytest.raises(SystemExit, match="B.txt is a link, not a file: nothing was written"):
        module.main([])
    assert (out / "B.txt").is_symlink()
    (out / "B.txt").unlink()
    (out / "B.txt").mkdir()
    with pytest.raises(SystemExit, match="B.txt is a folder, not a file: nothing was written"):
        module.main([])
    assert (out / "A.txt").read_bytes() == b"old\n"
    # The folder itself a link.
    monkeypatch.setattr(module, "OUT", tmp_path / "link")
    (tmp_path / "link").symlink_to(kept)
    for argv in ([], ["--check"]):
        with pytest.raises(SystemExit, match="link is a link, not a folder"):
            module.main(argv)
    # A link above it.
    (kept / "out").mkdir()
    monkeypatch.setattr(module, "OUT", tmp_path / "link" / "out")
    for argv in ([], ["--check"]):
        with pytest.raises(SystemExit, match="link is a link, not a folder"):
            module.main(argv)
    assert _held(kept / "out") == {}
    (kept / "out").rmdir()
    assert _held(kept) == {"B.txt": b"sentinel\n"}


@SCRIPTS
def test_the_scripts_compare_names_then_files(name, tmp_path, monkeypatch, capsys):
    out = tmp_path / "out"
    module = _with_small_files(name, out, monkeypatch)
    assert module.main(["--check"]) == 1  # no folder yet
    assert f"A.txt, B.txt (run {PYTHONS[name]} lean/scripts/{name}.py)" in capsys.readouterr().err
    assert not out.exists() and module.main([]) == 0
    (out / "A.txt").write_bytes(b"One\n")
    assert module.main(["--check"]) == 1
    said = capsys.readouterr().err
    assert ": A.txt (run " in said and "remove" not in said
    (out / "A.txt").write_bytes(SMALL["A.txt"])
    # A link in a file's place is not followed, although its target holds what the file should.
    (out / "B.txt").rename(tmp_path / "B.txt")
    (out / "B.txt").symlink_to(tmp_path / "B.txt")
    assert module.main(["--check"]) == 1
    said = capsys.readouterr().err
    assert "/: B.txt (a link)\n" in said and ": B.txt (run " in said
    (out / "B.txt").unlink()
    (tmp_path / "B.txt").rename(out / "B.txt")
    # Other entries: a file, a folder and a link to nothing, which could not be opened. They do not
    # belong among the tables; the goldens share their folder.
    (out / "Old.lean").write_text("")
    (out / "backup").mkdir()
    (out / "nowhere").symlink_to(tmp_path / "nothing")
    if name == "gen_tables":
        assert module.main(["--check"]) == 1
        said = capsys.readouterr().err
        assert "remove from lean/News/Unicode/: Old.lean (a file), backup (a folder), nowhere (a link)\n" in said
        assert "run python3.12" not in said
    else:
        assert module.main(["--check"]) == 0


# ---------- the tables ----------

@needs_312
def test_the_tables_are_what_python_gives(tmp_path, monkeypatch, capsys):
    """`gen_tables.py --check` passes on the committed files and fails on one edited by hand; a plain
    run writes them all. The tables are worked out once."""
    tables = _script("gen_tables")
    monkeypatch.setattr(tables, "contents", functools.cache(tables.contents))
    assert tables.main(["--check"]) == 0, capsys.readouterr().err
    committed = _held(tables.OUT)
    monkeypatch.setattr(tables, "OUT", tmp_path / "Unicode")
    assert tables.main([]) == 0 and _held(tables.OUT) == committed
    lower = tables.OUT / "Lower.lean"
    lower.write_bytes(lower.read_bytes().replace(b" 3a3=3c3 ", b" 3a3=3c2 "))
    assert tables.main(["--check"]) == 1 and "gives: Lower.lean (run " in capsys.readouterr().err


def test_the_final_sigma_kinds_are_checked_on_ascii_too(monkeypatch):
    """Unicode.lean decides ASCII characters by rule: the script stops if `str.lower` has another."""
    tables = _script("gen_tables")
    asked = []
    kind = tables.sigma_kind
    monkeypatch.setattr(tables, "points", lambda first=0: map(chr, range(first, 0x100)))
    monkeypatch.setattr(tables, "sigma_kind", lambda c: asked.append(c) or kind(c))
    cased, passed_over = tables.sigma_tables()
    assert "c0-d6" in cased and "ad" in passed_over and asked == list(map(chr, range(0x100)))
    for char, other, message in [(".", "other", "U+002E: other beside a sigma, not passed over"),
                                 ("a", "passed over", "U+0061: passed over beside a sigma, not cased"),
                                 ("1", "cased", "U+0031: cased beside a sigma, not other")]:
        monkeypatch.setattr(tables, "sigma_kind", lambda c: other if c == char else kind(c))
        with pytest.raises(SystemExit, match=re.escape(message)):
            tables.sigma_tables()


def test_the_tables_are_ascii_and_name_no_patch_release():
    """The files hold ASCII only, so no editor or diff can hide a character, and they name the version
    of Unicode but no patch release of Python, which may move while the tables do not."""
    for path in sorted((LEAN / "News" / "Unicode").iterdir()):
        text = path.read_bytes().decode("ascii")
        assert "from Python 3.12's Unicode 15.0.0 tables" in text and "3.12." not in text, path.name


def test_the_modules_are_strict():
    news = LEAN / "News"
    ours = [news / "Unicode.lean", *(news / "Unicode").iterdir(), news / "Hash" / "Sha1.lean", news / "Text" / "Title.lean",
            news / "Text" / "Truncate.lean"]
    assert {str(p.relative_to(ROOT)) for p in ours} <= set(strict_modules())


# ---------- the goldens ----------

def test_the_text_golden_does_not_depend_on_the_python():
    assert (FIXTURES / "lean" / "text.txt").read_bytes() == _script("text_goldens").content("text.txt")


def test_the_text_golden_covers_each_rule():
    rows = [line.split("\t") for line in (FIXTURES / "lean" / "text.txt").read_text().splitlines()]
    lengths = {len(bytes.fromhex(given)) for name, given, _ in rows if name == "sha1"}
    assert {1, 55, 56, 63, 64, 119, 120, 128} <= lengths
    assert any(b >= 0x80 for name, given, _ in rows if name == "sha1" for b in bytes.fromhex(given))
    lowered = [bytes.fromhex(want).decode() for name, _, want in rows if name == "lower"]
    assert any("ς" in text for text in lowered) and any("σ" in text for text in lowered)
    calls = [(given, want) for name, given, want in rows if name == "call"]
    for fn in ("normalize_title", "title_key", "truncate"):
        answers = {want for given, want in calls if f'"{fn}"' in given}
        assert '{"error": "bad_arguments"}' in answers and len(answers) > 5, fn
    assert '{"ok": null}' in {want for given, want in calls if '"title_key"' in given}


def test_the_sha1_examples_are_right():
    """The hashes NewsTest/Text.lean gives for FIPS 180's examples, against hashlib."""
    text = (LEAN / "NewsTest" / "Text.lean").read_text(encoding="utf-8")
    block = re.search(r"def sha1Examples.*?\n(.*?)\] do\n", text, re.S).group(1)
    block = re.sub(r"\\\n\s*", "", block)  # a text written over two lines
    found = re.findall(r'\("[^"]*", (?:"([^"]*)"|String\.ofList \(List\.replicate (\d+) \'a\'\)),\s*"([0-9a-f]{40})"\)',
                       block)
    assert len(found) == 5
    for message, count, digest in found:
        assert hashlib.sha1((message or "a" * int(count or 0)).encode()).hexdigest() == digest
