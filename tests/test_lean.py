"""The Python side of the Lean backend's first pull request (phase 1a of #18, D59): `--only` for the
driver's inputs, the names and goldens the Lean tests read, the scripts CI runs, and the two Lean
workflows, which build code from pull requests and so must keep to read-only access."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from news import eval as driver
from news import eval_inputs
from news.config import ROOT

from .conftest import FIXTURES

LEAN = ROOT / "lean"
WORKFLOWS = ROOT / ".github" / "workflows"
SNAPSHOT = FIXTURES / "build" / "snapshot"
SNAPSHOT_ARGS = ["--config", str(FIXTURES / "build" / "config.yaml"), "--synonyms", str(FIXTURES / "build" / "synonyms.yaml")]
BASH = shutil.which("bash")
PY312 = sys.version_info[:2] == (3, 12)
# The format of lean/eval-functions.txt, as all three of its readers take it; NewsTest/Harness.lean's
# `sampleDeclarations` holds the same text.
SAMPLE_DECLARATIONS = "# a comment\n  \t# an indented comment\n\ntitle_starts_with\n\titem_matches\tskip=unless-ok  skip=x \n"


def _main_bytes(monkeypatch, argv: list[str]) -> bytes:
    out = io.BytesIO()
    monkeypatch.setattr("sys.stdout", type("Out", (), {"buffer": out})())
    assert eval_inputs.main(argv) == 0
    return out.getvalue()


def _lines_of(data: bytes, names: set[str]) -> bytes:
    return b"".join(line + b"\n" for line in data.split(b"\n")[:-1] if json.loads(line)["fn"] in names)


# ---------- --only ----------

def test_only_gives_exactly_the_lines_the_full_output_has_for_those_functions(monkeypatch):
    names = {"title_starts_with", "normalize_url", "accept_matches"}
    full = _main_bytes(monkeypatch, ["--seed", "7", "--size", "4"])
    only = _main_bytes(monkeypatch, ["--seed", "7", "--size", "4", "--only", "accept_matches,title_starts_with,normalize_url"])
    assert only == _lines_of(full, names) and only.count(b"\n") == len(names) * 4
    full = _main_bytes(monkeypatch, ["--data-dir", str(SNAPSHOT), *SNAPSHOT_ARGS])
    only = _main_bytes(monkeypatch, ["--data-dir", str(SNAPSHOT), *SNAPSHOT_ARGS, "--only", "title_starts_with,parse_iso"])
    assert only == _lines_of(full, {"title_starts_with", "parse_iso"}) and b'"title_starts_with"' in only
    # Each function keeps its own random source, so any one alone gives its lines of the full output.
    full = _main_bytes(monkeypatch, ["--seed", "11", "--size", "3"])
    for name in driver.ADAPTERS:
        assert _main_bytes(monkeypatch, ["--seed", "11", "--size", "3", "--only", name]) == _lines_of(full, {name})


@pytest.mark.parametrize("only", ["", "nope", "Title_starts_with", "title_starts_with,", ",title_starts_with",
                                  "title_starts_with, normalize_url"])
def test_only_takes_driver_function_names_alone(monkeypatch, capsys, only):
    with pytest.raises(SystemExit) as stop:
        eval_inputs.main(["--seed", "7", "--size", "1", "--only", only])
    assert stop.value.code == 2 and "--only: not a driver function" in capsys.readouterr().err


# ---------- names and goldens the Lean tests read ----------

def _names_in(text: str) -> list[str]:
    """The function names of a text in eval-functions.txt's format: comment lines start with `#`
    after optional blanks; other non-blank lines start with a name, then skip=REASON words, all
    separated by spaces or tabs."""
    return [line.split()[0] for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _declared() -> list[str]:
    return _names_in((LEAN / "eval-functions.txt").read_text(encoding="utf-8"))


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_three_readers_of_eval_functions_agree(tmp_path):
    sample = tmp_path / "functions.txt"
    sample.write_text(SAMPLE_DECLARATIONS)
    assert _names_in(SAMPLE_DECLARATIONS) == ["title_starts_with", "item_matches"]
    result = _run([BASH, "lean/scripts/parity.sh", "names", str(sample)], ROOT)
    assert (result.returncode, result.stdout) == (0, "title_starts_with,item_matches\n"), result.stderr
    harness = (LEAN / "NewsTest" / "Harness.lean").read_text(encoding="utf-8")
    lean_sample = re.search(r'def sampleDeclarations : String :=\n\s*"(.*)"\n', harness).group(1)
    assert lean_sample.encode().decode("unicode_escape") == SAMPLE_DECLARATIONS


def test_the_lean_build_names_driver_functions():
    """S7 rests on Lean's list of the 20 names equalling the driver's, in its order; the functions
    the build answers (lean/eval-functions.txt) are some of them, each once."""
    text = (LEAN / "News" / "Eval" / "Registry.lean").read_text(encoding="utf-8")
    block = re.search(r"-- BEGIN known functions.*?\n(.*?)-- END known functions", text, re.S).group(1)
    assert re.findall(r'"([a-z_]+)"', block) == list(driver.ADAPTERS)
    declared = _declared()
    assert declared and len(set(declared)) == len(declared) and set(declared) <= set(driver.ADAPTERS)
    # The comparison knows what a result of each looks like: it lets calls of any other function pass.
    kinds = _check_module()
    assert sorted([*kinds.OK_ONLY, *kinds.LINKS]) == sorted(declared)


def test_lake_test_runs_every_test_module():
    """A module's checks run only if `NewsTest/Main.lean` joins its `reports`: one that is left out would
    build and pass unseen (D66). A module with no checks of its own is named here."""
    folder = LEAN / "NewsTest"
    modules = {".".join(p.relative_to(folder).with_suffix("").parts): p.read_text(encoding="utf-8")
               for p in folder.rglob("*.lean")}
    main = modules.pop("Main")
    with_reports = {name for name, text in modules.items() if re.search(r"^def reports\b", text, re.M)}
    assert set(modules) - with_reports == {"Util", "Fake"}
    assert sorted(re.findall(r"^  ([\w.]+)\.reports\b", main, re.M)) == sorted(with_reports)


def test_the_driver_lines_golden_covers_each_kind_and_raw_bytes():
    rows = [line.split("\t") for line in (FIXTURES / "lean" / "driver-lines.txt").read_text().splitlines()]
    answers = {answer for _, answer in rows}
    assert {'{"error": "bad_line"}', '{"error": "unknown_function"}', '{"error": "bad_arguments"}', '{"ok": true}',
            '{"ok": false}'} <= answers
    raw = [bytes.fromhex(h) for h, _ in rows]
    for needle in (b"\r", "\u2028".encode(), b"\x00", b"\xef\xbb\xbf", b"\xff", b"\xed\xa0\x80"):
        assert any(needle in line for line in raw), needle


# ---------- the sweep ----------

# The functions the weekly sweep calls and the number of contexts it puts each code point in, by hand. A
# new function goes at the end of its topic's block (D66), as in the list of answers further down.
SWEPT = {
    # links
    "normalize_url": 5,
    "make_id": 2,
    "link_id": 1,

    # text
    "normalize_title": 2,
    "title_key": 3,
    "truncate": 3,
    "title_starts_with": 5,

    # dates
    "parse_iso": 8,

    # items
}


def _sweep_module():
    spec = importlib.util.spec_from_file_location("lean_sweep", ROOT / "tests" / "lean" / "sweep.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_sweep_leaves_out_no_function_without_a_reason(monkeypatch, capsys):
    sweep = _sweep_module()
    assert {name: per_point for name, (per_point, _) in sweep.COVERED.items()} == SWEPT
    assert sorted([*SWEPT, *sweep.LEFT_OUT]) == sorted(_declared()) and all(sweep.LEFT_OUT.values())
    monkeypatch.setattr(sweep.sys, "version_info", (3, 12, 0))
    assert sweep.main(["--only", ",".join(SWEPT), "--count"]) == 0
    points = 1_112_064
    assert capsys.readouterr().out == ",".join(f"{name}={per_point * points}" for name, per_point in SWEPT.items()) + "\n"
    # A function with neither contexts nor a reason; then with a reason.
    monkeypatch.delitem(sweep.COVERED, "title_key")
    with pytest.raises(SystemExit) as stop:
        sweep.main(["--only", "title_starts_with,title_key", "--count"])
    assert stop.value.code == 2 and "no reason in LEFT_OUT: title_key" in capsys.readouterr().err
    monkeypatch.setitem(sweep.LEFT_OUT, "title_key", "why not")
    assert sweep.main(["--only", "title_starts_with,title_key", "--count"]) == 0
    said = capsys.readouterr()
    assert said.out == f"title_starts_with={5 * points}\n" and "title_key left out: why not" in said.err


def test_the_sweep_counts_what_it_writes(monkeypatch, capsys):
    sweep, check = _sweep_module(), _check_module()
    for name, (_, make) in sweep.COVERED.items():
        assert name in driver.ADAPTERS
        for c in ("a", "\u0130", "\u0131", "\u017f", "\u212a", "\U0010ffff", "\x00"):
            calls = list(make(c))
            assert len(calls) == SWEPT[name]
            for args in calls:
                answer = driver.dumps(driver.answer(json.dumps({"fn": name, "args": args}).encode()))
                assert check._right(name, answer.encode() + b"\n"), (name, args, answer)
    assert ["\u0131", ["I"]] in list(sweep.COVERED["title_starts_with"][1]("\u0131"))  # upper case is ASCII
    with pytest.raises(SystemExit) as stop:
        sweep.main(["--only", "title_starts_with,nope", "--count"])
    assert stop.value.code == 2 and "not a driver function: 'nope'" in capsys.readouterr().err
    monkeypatch.setattr(sweep.sys, "version_info", (3, 11, 0))
    with pytest.raises(SystemExit) as stop:
        sweep.main(["--only", "title_starts_with", "--count"])
    assert stop.value.code == 2 and "Python 3.12 only" in capsys.readouterr().err


def test_the_sweep_writes_the_calls_of_each_function_under_its_name(monkeypatch):
    sweep = _sweep_module()
    monkeypatch.setattr(sweep.sys, "version_info", (3, 12, 0))
    monkeypatch.setattr(sweep, "code_points", lambda: iter("a\u0663"))
    out = io.BytesIO()
    monkeypatch.setattr("sys.stdout", type("Out", (), {"buffer": out})())
    assert sweep.main(["--only", ",".join(SWEPT)]) == 0
    written = [json.loads(line)["fn"] for line in out.getvalue().splitlines()]
    assert {name: written.count(name) for name in written} == {name: 2 * per_point for name, per_point in SWEPT.items()}


def test_the_sweeps_links_tell_each_rule_from_its_neighbour():
    """What each context of the link functions gives for a space that is not ASCII, a digit that is not,
    a letter, a superscript, and a full-width colon: another answer wherever the rule there makes one."""
    sweep = _sweep_module()

    def results(name: str, c: str) -> list[str]:
        answers = [driver.answer(json.dumps({"fn": name, "args": args}).encode()) for args in sweep.COVERED[name][1](c)]
        return [a.get("ok", a.get("error")) for a in answers]

    # In the host, at the path's end, in a query's key, as a paper's digit, at the link's start.
    assert results("normalize_url", "\u1680") == [
        "https://a\u1680\u03c3/x", "https://a.org/b?x=1", "https://a.org/?%E1%9A%80=1",
        "https://arxiv.org/pdf/2401.1234\u1680v1", "https://a.org/b"]
    assert results("normalize_url", "\u0663") == [
        "https://a\u0663\u03c3/x", "https://a.org/b\u0663?x=1", "https://a.org/?%D9%A3=1",
        "https://arxiv.org/abs/2401.1234\u0663", "bad_link"]
    assert results("normalize_url", "X") == [
        "https://ax\u03c2/x", "https://a.org/bX?x=1", "https://a.org/?X=1",
        "https://arxiv.org/pdf/2401.1234Xv1", "bad_link"]
    assert results("normalize_url", "\uff1a")[0] == "bad_link"
    assert results("make_id", "\u0663") == ["arxiv:2401.1234\u0663", "zulip:a.zulipchat.com/\u06635"]
    assert [i[:2] for c in ("X", "\u00b2") for i in results("make_id", c)] == ["u:"] * 4
    assert results("link_id", "X") == results("link_id", "x") != results("link_id", "\u0663")
    assert results("link_id", "\uff1a") == ["bad_link"]


# ---------- scripts ----------

def _run(args: list[str], cwd: Path, **env: str) -> subprocess.CompletedProcess:
    """The command's result. No `timeout`: with one, `subprocess` sleeps while it waits for a program
    that closed its output but has not ended yet, and the suite's guard refuses any sleep."""
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **env})


def _scan_text() -> str:
    return (LEAN / "scripts" / "scan.sh").read_text(encoding="utf-8")


def strict_modules(text: str | None = None) -> list[str]:
    """The modules scan.sh holds to total definitions. `_scan_tree` writes files at these paths, so
    each word of the array must be the path of a Lean module under lean/, and nothing else. A line whose
    first character after spaces is `#`, such as a topic's name, is a comment, as it is to bash."""
    block = re.search(r"^STRICT=\(\n(.*?)^\)$", text or _scan_text(), re.M | re.S).group(1)
    words = [word for line in block.split("\n") if not line.lstrip(" ").startswith("#") for word in line.split()]
    other = [w for w in words if not re.fullmatch(r"lean(/[A-Za-z][A-Za-z0-9_]*)+\.lean", w)]
    assert not other, f"STRICT in scan.sh holds more than module paths under lean/: {other}"
    return words


def _scan_tree(tmp_path: Path, text: str | None = None) -> tuple[Path, Path]:
    """A tree with scan.sh, its strict modules (one of them returned) and a free one, all clean."""
    text = text or _scan_text()
    modules = strict_modules(text)
    (tmp_path / "lean" / "scripts").mkdir(parents=True)
    (tmp_path / "lean" / "scripts" / "scan.sh").write_text(text, encoding="utf-8")
    for name in modules:
        module = tmp_path / name
        module.parent.mkdir(parents=True, exist_ok=True)
        module.write_text("def f : Nat := 1\n")
    strict = tmp_path / "lean" / "News" / "Text" / "TitleStarts.lean"
    assert strict.exists()
    free = tmp_path / "lean" / "News" / "Free.lean"
    free.write_text("def g : Nat := 2\n")
    return strict, free


SCAN = [BASH or "bash", "lean/scripts/scan.sh"]


@pytest.mark.parametrize("entry", ["{}/outside/Absolute.lean", "lean/../../outside/Up.lean", "lean/News/Free.lean  # why"])
def test_the_scan_tree_is_built_from_module_paths_alone(tmp_path, entry):
    """A STRICT entry that is absolute, climbs with `..` or has a comment on its line stops the test that
    would write files at those paths before it writes any."""
    (tmp_path / "outside").mkdir()
    (tmp_path / "tree").mkdir()
    text = _scan_text().replace("STRICT=(\n", f"STRICT=(\n  {entry.format(tmp_path)}\n")
    with pytest.raises(AssertionError, match="more than module paths"):
        _scan_tree(tmp_path / "tree", text)
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["outside", "tree"]


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_scan_refuses_each_banned_word(tmp_path):
    strict, free = _scan_tree(tmp_path)
    free.write_text("partial def g : Nat → Nat := g\n")
    assert _run(SCAN, tmp_path).returncode == 0  # `partial` outside the strict modules is allowed
    for word in ("sorry", "sorryAx", "admit", "axiom", "native_decide", "ofReduceBool", "ofReduceNat",
                 "dbg_trace", "dbgTrace", "dbgTraceVal", "dbgTraceIfShared", "dbgStackTrace", "dbgStackTraceIf", "dbgSleep",
                 "panic", "panic!", "panicCore", "panicWithPos", "panicWithPosWithDecl"):
        free.write_text(f"theorem t : True := by exact Lean.{word}\n")
        result = _run(SCAN, tmp_path)
        assert result.returncode == 1 and f"Free.lean:1:theorem t : True := by exact Lean.{word}" in result.stderr, word
    free.write_text("def ok := 1\n")
    for word in ("partial", "unsafe", "implemented_by", "extern", "opaque"):
        strict.write_text(f"{word} def f : Nat := 1\n")
        result = _run(SCAN, tmp_path)
        assert result.returncode == 1 and "a strict module" in result.stderr, word
        # However the path is written, the strict module is the strict module.
        for path in ("./lean/News/Text/TitleStarts.lean", str(strict), "lean/News/../News/Text/TitleStarts.lean"):
            result = _run([*SCAN, path], tmp_path)
            assert result.returncode == 1 and "a strict module" in result.stderr, (word, path)
    strict.write_text("def partially := 1\n")
    assert _run(SCAN, tmp_path).returncode == 0  # whole words only
    strict.unlink()
    result = _run(SCAN, tmp_path)
    assert result.returncode == 1 and "listed in STRICT but not found" in result.stderr


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_scan_refuses_loops_without_a_bound_in_strict_modules(tmp_path):
    """`while ... do` on a line of a strict module, and `while` or `repeat` as its first word or after
    `do`, `=>` or `;`; not in a longer word or a name, nor elsewhere in prose, nor in another module."""
    strict, free = _scan_tree(tmp_path)
    loops = ["  while i < n do", "while a do b", "  while i < n", "  repeat", "repeat i := i + 1", "\trepeat", "  if a then while b do c",
             "  for x in xs do while f x", "def f := Id.run do repeat", "  | 0 => repeat", "  i := 1; repeat", "  i := 1;while a",
             "a loop: while a do b, in a comment"]
    for loop in loops:
        strict.write_text(f"def f := Id.run do\n{loop}\n  return 1\n")
        result = _run(SCAN, tmp_path)
        assert result.returncode == 1 and f"TitleStarts.lean:2:{loop} (a strict module: no loop" in result.stderr, loop
    strict.write_text("\n".join([
        "/- It stops while there is time, and tries again: no repeat.", "Meanwhile, do not repeat it. -/", "def u := xs.takeWhile p do",
        "def v := n.repeat f", "def repeated := awhile do", "  repeated", "  whiles a do b", "  a.while b do c", "  undo repeat"]) + "\n")
    result = _run(SCAN, tmp_path)
    assert result.returncode == 0, result.stderr
    strict.write_text("def f := 1\n")
    free.write_text("def g := Id.run do\n" + "\n".join(loops) + "\n")
    assert _run(SCAN, tmp_path).returncode == 0


def test_a_strict_module_imports_only_strict_ones_of_ours():
    """What a strict module calls is then scanned too. (`lake build` finds imports by these lines.)"""
    strict = strict_modules()
    for name in strict:
        imports = re.findall(r"^import (News\S*)", (ROOT / name).read_text(encoding="utf-8"), re.M)
        assert {f"lean/{module.replace('.', '/')}.lean" for module in imports} <= set(strict), name


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_scan_checks_every_set_option_on_a_line(tmp_path):
    strict, free = _scan_tree(tmp_path)
    free.write_text("set_option maxHeartbeats 0 in\ndef h := 1\n")
    result = _run(SCAN, tmp_path)
    assert result.returncode == 1 and "Free.lean:1: set_option maxHeartbeats is not allowed" in result.stderr
    # Allow maxHeartbeats in Free.lean: then a second option on the same line is still refused.
    script = tmp_path / "lean" / "scripts" / "scan.sh"
    script.write_text(script.read_text().replace("ALLOWED_OPTIONS=()", "ALLOWED_OPTIONS=(lean/News/Free.lean:maxHeartbeats)"))
    assert _run(SCAN, tmp_path).returncode == 0
    assert _run([*SCAN, "./lean/News/Free.lean"], tmp_path).returncode == 0  # by identity, not spelling
    free.write_text("set_option maxHeartbeats 0 in set_option linter.all false in\ndef h := 1\n")
    result = _run(SCAN, tmp_path)
    assert result.returncode == 1 and "set_option linter.all is not allowed" in result.stderr
    assert "set_option maxHeartbeats is not allowed" not in result.stderr
    free.write_text("def h := 1 -- set_option\n")
    result = _run(SCAN, tmp_path)
    assert result.returncode == 1 and "set_option (no option) is not allowed" in result.stderr


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_scan_reads_through_nul_bytes(tmp_path):
    strict, free = _scan_tree(tmp_path)
    free.write_bytes(b"def g := 1\n\x00 sorry\n")
    result = _run(SCAN, tmp_path)
    assert result.returncode == 1 and "Free.lean:2:" in result.stderr


@pytest.mark.skipif(BASH is None or os.geteuid() == 0, reason="needs bash, and a user that file modes bind")
def test_the_scan_fails_when_it_cannot_list_or_read(tmp_path):
    strict, free = _scan_tree(tmp_path)
    free.chmod(0)
    try:
        result = _run(SCAN, tmp_path)
        assert result.returncode == 2 and "the scan did not finish" in result.stderr and "no findings" not in result.stdout
    finally:
        free.chmod(0o644)
    hidden = tmp_path / "lean" / "News" / "Hidden"
    hidden.mkdir()
    (hidden / "More.lean").write_text("def m := 1\n")
    hidden.chmod(0)
    try:
        result = _run(SCAN, tmp_path)
        assert result.returncode == 2 and "listing the .lean files" in result.stderr and "no findings" not in result.stdout
    finally:
        hidden.chmod(0o755)


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_scan_fails_when_grep_fails(tmp_path):
    """A grep that fails (status 2) is not a file without findings."""
    _scan_tree(tmp_path)
    fake = tmp_path / "bin" / "grep"
    fake.parent.mkdir()
    fake.write_text(f"#!{BASH}\necho 'grep: read error' >&2\nexit 2\n")
    fake.chmod(0o755)
    result = _run(SCAN, tmp_path, PATH=f"{fake.parent}:{os.environ['PATH']}")
    assert result.returncode == 2 and "grep could not read" in result.stderr and "no findings" not in result.stdout


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_scan_passes_the_lean_files():
    result = _run(SCAN, ROOT)
    assert result.returncode == 0, result.stderr


# ---------- the comparison script ----------

def _check_module():
    spec = importlib.util.spec_from_file_location("lean_parity_check", LEAN / "scripts" / "parity_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _lines(path: Path, *lines: str, end: str = "\n") -> str:
    path.write_text("\n".join(lines) + end)
    return str(path)


ITEM = '{"id": "u:\\u00e9", "published": "2026-12-01T00:00:00Z", "title": "SECRET"}'


def test_the_comparison_checks_counts_names_answers_and_probes(tmp_path, capsys):
    check = _check_module().main
    calls = _lines(tmp_path / "calls", *['{"fn": "a"}'] * 3, '{"fn": "b"}')
    assert check(["calls", calls, "--names", "a,b", "--counts", "a=3,b=1"]) == 0
    assert check(["calls", calls, "--names", "b,a,c", "--counts", "b=1,a=3"]) == 0  # c is left out, and has none
    capsys.readouterr()
    # The same number in all, but of other functions; and a function the counts do not name.
    assert check(["calls", calls, "--names", "a,b", "--counts", "a=2,b=2"]) == 1
    assert "not the calls expected: a 3, not 2, b 1, not 2" in capsys.readouterr().err
    assert check(["calls", calls, "--names", "a,b", "--counts", "a=3"]) == 1
    assert "b 1, not 0" in capsys.readouterr().err
    assert check(["calls", calls, "--names", "a,b", "--each", "2"]) == 1  # 4 in all, but not 2 of each
    assert "not 2 calls of each function: a 3, b 1" in capsys.readouterr().err
    assert check(["calls", calls, "--names", "a", "--at-least", "1"]) == 1  # b is not selected
    assert "call 4 is not of a function this comparison selects ('b')" in capsys.readouterr().err
    assert check(["calls", calls, "--names", "a", "--at-least", "1", "--private"]) == 1
    assert "'b'" not in capsys.readouterr().err
    # Of the stored calls, at least one of each link function named.
    links = _lines(tmp_path / "links", '{"fn": "normalize_url"}', '{"fn": "make_id"}', '{"fn": "make_id"}')
    assert check(["calls", links, "--names", "normalize_url,make_id,truncate", "--at-least", "1"]) == 0
    assert check(["calls", links, "--names", "normalize_url,make_id,link_id", "--at-least", "1", "--private"]) == 1
    assert "no call of link_id" in capsys.readouterr().err
    # Of a function on the whole archive, one; generated calls may hold any number.
    sort = '{"fn": "sort_newest_first"}'
    for number, status in [(0, 1), (1, 0), (2, 1)]:
        stored = _lines(tmp_path / "stored", '{"fn": "truncate"}', *[sort] * number)
        assert check(["calls", stored, "--names", "truncate,sort_newest_first", "--at-least", "1", "--private"]) == status
        said = capsys.readouterr().err
        assert not status or f"not the calls on the whole archive: sort_newest_first {number}, not 1" in said
    assert check(["calls", stored, "--names", "truncate,sort_newest_first", "--counts", "truncate=1,sort_newest_first=2"]) == 0
    assert set(_check_module().ON_THE_ARCHIVE) <= set(_declared())
    answers = _lines(tmp_path / "answers", "x", "y")
    assert check(["answers", answers, "2"]) == 0 and check(["answers", answers, "3"]) == 1
    assert check(["answers", _lines(tmp_path / "cut", "x", "y", end=""), "2"]) == 1
    assert check(["answers", _lines(tmp_path / "extra", "x", "y", "z", end=""), "2"]) == 1
    tsw = '{"fn": "title_starts_with", "args": ["SECRET", []]}'
    probes = _lines(tmp_path / "probes", tsw, tsw, '{"fn": "other"}')
    assert check(["probes", probes, _lines(tmp_path / "ok", '{"ok": true}', '{"ok": false}', '{"error": "x"}')]) == 0
    capsys.readouterr()
    assert check(["probes", probes, _lines(tmp_path / "no", '{"ok": true}', '{"error": "bad_arguments"}', "1"),
                  "--private"]) == 1
    assert "call 2 of title_starts_with was not answered true or false" in capsys.readouterr().err
    # Each other function by the kind of its own results.
    for name, good, bad in [
            # text
            ("normalize_title", '{"ok": ""}', '{"ok": null}'),
            ("title_key", '{"ok": null}', '{"ok": "0123"}'),
            ("title_key", '{"ok": "0123456789abcdef"}', '{"error": "bad_arguments"}'),
            ("truncate", '{"ok": "x"}', '{"ok": true}'),

            # dates
            ("parse_iso", '{"ok": null}', '{"error": "bad_arguments"}'),
            ("parse_iso", '{"ok": "2026-11-23T03:17:00.123456Z"}', '{"ok": "2026-11-23T03:17:00Z"}'),
            ("parse_iso", '{"ok": "0001-01-01T00:00:00.000000Z"}', '{"ok": "2026-11-23T03:17:00.123456+00:00"}'),
            ("parse_iso", '{"ok": null}', '{"ok": true}'),
            ("parse_iso", '{"ok": null}', '{"ok": "2026-11-23T03:17:00.12345Z"}'),
            ("parse_iso", '{"ok": null}', '{"ok": "2026-11-23T03:17:00.1234567Z"}'),
            ("parse_iso", '{"ok": null}', '{"ok": "2026-11-23T03:17:00x123456Z"}'),

            # items
            *(("sort_newest_first", good, bad) for good in ('{"ok": []}', f'{{"ok": [{ITEM}, {ITEM}]}}') for bad in (
                '{"error": "bad_arguments"}', '{"ok": null}', f'{{"ok": {ITEM}}}', '{"ok": ["u:a"]}', '{"ok": [{}]}', '[]', "null",
                # Beside an item: what is no object, no JSON, or no item; and another key.
                *(f'{{"ok": [{ITEM}, {other}, {ITEM}]}}' for other in ("42", "null", '"x"', "[]", "{bad json}", '{"id": "u:a"}',
                  '{"id": "u:a", "published": 1}', '{"id": null, "published": "x"}', '{"id": "u:a", "published": "x", "rank": NaN}')),
                f'{{"ok": [{ITEM}], "error": [0, {ITEM}]}}', f'{{"error": 0, "ok": [{ITEM}]}}', f'{{"ok": [0], "ok": [{ITEM}]}}',
                # Not as json.dumps writes it: a space less, one more, a character outside ASCII, another escape.
                f'{{"ok":[{ITEM}]}}', f'{{"ok": [{ITEM}]}} ', '{"ok": [{"id": "\u00e9", "published": "x"}]}',
                '{"ok": [{"id": "\\u00E9", "published": "x"}]}', f'{{"ok": [{ITEM}]', "[" * 100000)),
    ]:
        probe = _lines(tmp_path / "probe", json.dumps({"fn": name, "args": ["x"]}))
        assert check(["probes", probe, _lines(tmp_path / "good", good)]) == 0, name
        assert check(["probes", probe, _lines(tmp_path / "bad", bad)]) == 1, name
        assert f"call 1 of {name} was not answered {_check_module().OK_ONLY[name][0]}" in capsys.readouterr().err
        assert check(["probes", probe, str(tmp_path / "bad"), "--private"]) == 1, name
        assert "SECRET" not in capsys.readouterr().err


def test_the_comparison_takes_a_refused_link_but_not_too_many(tmp_path, capsys):
    check = _check_module().main
    bad_link = '{"error": "bad_link"}'
    good = {"normalize_url": ['"https://a/"', '"svn+ssh://\\u00e9/?b=\\"#"', '"https://\\"@[::1]:8/a?b=//#c"'],
            "make_id": ['"u:0123456789abcdef"', '"arxiv:math.AG/0601001"', '"arxiv:2401.1234\\u0663"',
                        '"arxiv:h-/9901001"', '"zulip:a.zulipchat.com/5"', '"zulip:.zulipchat.com/\\ud835\\udfce7"'],
            "link_id": ['"u:0123456789abcdef"']}
    bad = {"normalize_url": ['"a.org"', '"//a/"', '""', "null", '"https://"', '"https:///a"', '"https://a"',
                             '"https://a?b/"', '"HTTPS://a/"', '"https://\u00e9/"', '["https://a/"]'],
           "make_id": ['"u:0123456789abcde"', '"x:1"', '"https://a/"', "null", '"arxiv:"', '"arxiv:garbage"',
                       '"arxiv:2401.123"', '"arxiv:2401.12345v1"', '"arxiv:math.ag/0601001"', '"zulip:"',
                       '"zulip:a.zulipchat.com/"', '"zulip:a.zulipchat.com/x"', '"zulip:a.org/5"'],
           "link_id": ['"u:0123456789abcdef0"', '"arxiv:2401.12345"', '"0123456789abcdef"', "null"]}
    for name in good:
        call = json.dumps({"fn": name, "args": ["https://SECRET/"]})
        one = _lines(tmp_path / "one", call)
        for result in good[name]:
            assert check(["probes", one, _lines(tmp_path / "answer", f'{{"ok": {result}}}')]) == 0, (name, result)
        two = _lines(tmp_path / "two", call, call)
        assert check(["probes", two, _lines(tmp_path / "answer", bad_link, f'{{"ok": {good[name][0]}}}')]) == 0
        wrong = [f'{{"ok": {result}}}' for result in bad[name]]
        for answer in (*wrong, '{"error": "bad_arguments"}', '{"error": "bad_line"}'):
            assert check(["probes", one, _lines(tmp_path / "answer", answer)]) == 1, (name, answer)
            assert f"call 1 of {name} was not answered with a" in capsys.readouterr().err
        # One in four must have a result; each function counts for itself.
        fewest = [(1, 1), (2, 1), (3, 1), (4, 1), (5, 2), (6, 2), (7, 2), (8, 2), (400, 100)]
        for calls, results, status in [(c, r - less, less) for c, r in fewest for less in (0, 1)]:
            asked = _lines(tmp_path / "asked", *['{"fn": "truncate", "args": ["x", 1]}'] * 400, *[call] * calls)
            answers = _lines(tmp_path / "answers", *['{"ok": "x"}'] * 400, *[f'{{"ok": {good[name][0]}}}'] * results,
                             *[bad_link] * (calls - results))
            assert check(["probes", asked, answers, "--private"]) == status, (name, calls, results)
            said = capsys.readouterr().err
            assert "SECRET" not in said
            assert not status or f"{calls - results} of {calls} calls of {name} were answered bad_link" in said


def test_a_text_answer_is_one_text_as_json_dumps_writes_it():
    text = _check_module().OK_ONLY["truncate"][1]
    samples = ["", "a", '"', "\\", '\\"', 'a"b\\', "\b\f\n\r\t/", "é定\U0001f9ee", *map(chr, range(0x180)),
               "".join(map(chr, range(0x180)))]
    for sample in samples:
        assert text.fullmatch(driver.dumps({"ok": sample}).encode() + b"\n"), repr(sample)
    for bad in (rb'{"ok": "x", "error": "bad_arguments"}', rb'{"ok": "x", "ok": "y"}', rb'{"ok": "a"} {"ok": "b"}',
                rb'{"ok": "a"b"}', rb'{"ok": "a\"}', rb'{"ok": "a\\"b"}', rb'{"ok": "\x41"}', rb'{"ok": "\/"}',
                rb'{"ok": "\u00E9"}', rb'{"ok": "\u00e"}', '{"ok": "é"}'.encode(), b'{"ok": "\t"}', b'{"ok": "\x7f"}',
                b'{"ok": "a\nb"}', rb'{"ok":"a"}', rb'{"ok": "a" }', rb'{"ok": ["a"]}', rb'["a"]', b""):
        assert not text.fullmatch(bad + b"\n"), bad
    assert not text.fullmatch(b'{"ok": "a"}') and not text.fullmatch(b'{"ok": "a"}\n\n')


def test_the_comparison_shows_the_first_difference_alone(tmp_path, capsys):
    check = _check_module().main
    calls = _lines(tmp_path / "calls", "call SECRET 1", "call SECRET 2", "call SECRET 3")
    same = _lines(tmp_path / "same", "a", "b", "c")
    assert check(["diff", calls, same, same]) == 0
    assert check(["diff", calls, same, _lines(tmp_path / "other", "a", "B", "C")]) == 1
    err = capsys.readouterr().err
    assert "first at line 2" in err and "call SECRET 2" in err and "SECRET 3" not in err and "C" not in err.split("lean:")[0][-3:]
    assert check(["diff", calls, same, _lines(tmp_path / "short", "a", "b")]) == 1
    assert "first at line 3" in (err := capsys.readouterr().err) and "<the file ended>" in err
    assert check(["diff", calls, same, _lines(tmp_path / "longer", "a", "b", "c", "extra", end="")]) == 1
    assert "first at line 4" in (err := capsys.readouterr().err) and "call:   <the file ended>" in err
    assert check(["diff", calls, same, _lines(tmp_path / "other2", "a", "B", "C"), "--private"]) == 1
    err = capsys.readouterr().err
    assert "first at line 2" in err and "SECRET" not in err and "call:" not in err


def _fake(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!{BASH}\n{body}\n")
    path.chmod(0o755)
    return str(path)


def _maker(body: str) -> str:
    """A stand-in for Python whose `-m news.eval_inputs` runs `body` instead; anything else runs
    the real interpreter."""
    return f'if [ "$1 $2" = "-m news.eval_inputs" ]; then {body}; exit 0; fi\nexec "{sys.executable}" "$@"'


def _parity(tmp_path: Path, *args: str, lean: str, python: str = sys.executable,
            summary: str = "", root: Path = ROOT) -> subprocess.CompletedProcess:
    return _run([BASH, "lean/scripts/parity.sh", *args], root, PYTHON=python, NEWS_LEAN=lean,
                TMPDIR=str(tmp_path), GITHUB_STEP_SUMMARY=summary)


def _build_of(tmp_path: Path, *names: str) -> Path:
    """A top folder like the repository's, of a build with these functions, whatever the real one has."""
    root = tmp_path / "build"
    (root / "lean").mkdir(parents=True)
    (root / "lean" / "eval-functions.txt").write_text("".join(f"{name}\n" for name in names))
    (root / "lean" / "scripts").symlink_to(LEAN / "scripts")
    (root / "news").symlink_to(ROOT / "news")
    return root


def _work_folders(tmp_path: Path) -> list[str]:
    return [p.name for p in tmp_path.iterdir() if p.name.startswith("lean-parity.")]


@pytest.mark.skipif(BASH is None or not PY312, reason="needs bash and Python 3.12, as parity.sh does")
@pytest.mark.parametrize("fake, refusal", [
    ('exec "$PYTHON" -m news.eval', None),
    ('"$PYTHON" -m news.eval; exit 3', "lean exited with 3"),
    ('"$PYTHON" -m news.eval | sed \'$d\'', "answers to {n} calls"),
    ('"$PYTHON" -m news.eval | sed \'1s/.*/{"ok": null}/\'', "the answers differ"),
    ('"$PYTHON" -m news.eval; printf extra', "the last answer is not ended by a newline"),
    ('cat > /dev/null', "0 answers to {n} calls"),
])
def test_the_comparison_needs_both_drivers_to_answer_every_call_alike(tmp_path, fake, refusal):
    """parity.sh with a stand-in for news-lean: only answers equal to Python's, one newline-ended
    answer per call, from a driver that exited 0, pass. Counts come from the build's functions."""
    n = 4 * len(_declared())
    result = _parity(tmp_path, "generated", "3", "4", lean=_fake(tmp_path, "news-lean", fake))
    if refusal is None:
        assert result.returncode == 0 and "the same answers from both" in result.stdout, result.stderr
        assert result.stdout.startswith("Python 3.12.")
    else:
        assert result.returncode == 1 and refusal.format(n=n) in result.stderr, result.stderr
    assert _work_folders(tmp_path) == []  # its temporary folder is gone


@pytest.mark.skipif(BASH is None or not PY312, reason="needs bash and Python 3.12, as parity.sh does")
@pytest.mark.parametrize("calls, refusal", [
    ('{"fn": "typo", "args": []}', "call 1 is not of a function this comparison selects"),
    ('{"fn": "title_starts_with", "args": []}', "call 1 of title_starts_with was not answered true or false"),
])
def test_the_comparison_refuses_calls_that_reach_no_function(tmp_path, calls, refusal):
    """Two drivers that agree on unknown_function or bad_arguments for every call compared nothing."""
    lean = _fake(tmp_path, "news-lean", 'exec "$PYTHON" -m news.eval')
    python = _fake(tmp_path, "python", _maker(f"for _ in 1 2 3 4; do echo '{calls}'; done"))
    result = _parity(tmp_path, "generated", "3", "4", "title_starts_with", lean=lean, python=python)
    assert result.returncode == 1 and refusal in result.stderr, result.stderr


@pytest.mark.skipif(BASH is None or not PY312, reason="needs bash and Python 3.12, as parity.sh does")
def test_the_comparison_takes_only_functions_of_the_build(tmp_path):
    lean = _fake(tmp_path, "news-lean", 'exec "$PYTHON" -m news.eval')
    root = _build_of(tmp_path, "title_starts_with")
    for names in ("nope", "make_id", "title_starts_with,make_id"):
        result = _parity(tmp_path, "generated", "3", "4", names, lean=lean, root=root)
        assert result.returncode == 1 and "is not a function of this build" in result.stderr, names
    for names in ([], ["title_starts_with"]):
        result = _parity(tmp_path, "generated", "3", "4", *names, lean=lean, root=root)
        assert result.returncode == 0 and "4 calls (title_starts_with 4)" in result.stdout, result.stderr
    result = _parity(tmp_path, "generated", "3", "0", lean=lean, root=root)
    assert result.returncode == 1 and "SIZE must be" in result.stderr
    # An empty archive has no title to call this function on (those on documents are called on it even so).
    empty = tmp_path / "empty"
    (empty / "archive").mkdir(parents=True)
    result = _parity(tmp_path, "stored", str(empty), lean=lean, root=root)
    assert result.returncode == 1 and "fewer than 1" in result.stderr, result.stderr


def _sweeper(tmp_path: Path, count: str, calls: list[tuple[str, list]], said: list[str]) -> str:
    """A stand-in for Python whose sweep.py says `said` and writes `count` or `calls`."""
    return _fake(tmp_path, "python", "\n".join([
        'if [ "$1" = tests/lean/sweep.py ]; then', *(f"  echo '{line}' >&2" for line in said),
        f'  if [ "${{@: -1}}" = --count ]; then echo {count}; exit 0; fi',
        *(f"  echo '{json.dumps({'fn': name, 'args': args})}'" for name, args in calls), "  exit 0", "fi",
        f'exec "{sys.executable}" "$@"']))


@pytest.mark.skipif(BASH is None or not PY312, reason="needs bash and Python 3.12, as parity.sh does")
@pytest.mark.parametrize("left_out", [[], ["title_key", "truncate"]])
def test_the_sweep_says_what_it_leaves_out(tmp_path, left_out):
    """A comparison that passes names the functions sweep.py wrote no calls for, each with its
    reason, in the log and in the job's summary, so they do not pass as compared."""
    said = [f"[sweep] {name} left out: reason {n}" for n, name in enumerate(left_out)]
    calls = [("title_starts_with", ["Bump x", ["Bump"]]), ("normalize_title", ["A b"])]
    python = _sweeper(tmp_path, "title_starts_with=1,normalize_title=1", calls,
                      [*said, "x.py:1: DeprecationWarning: old"])
    summary = tmp_path / "summary.md"
    result = _parity(tmp_path, "sweep", lean=_fake(tmp_path, "news-lean", 'exec "$PYTHON" -m news.eval'), python=python,
                     summary=str(summary))
    assert result.returncode == 0 and "every code point: 2 calls" in result.stdout, result.stderr
    after = result.stdout.splitlines()[2:]  # Python's version and the comparison come first, the two times last
    assert after[:-2] == said and "DeprecationWarning" in result.stderr
    assert summary.read_text().splitlines()[1:-2] == [f"  - {line}" for line in said]


@pytest.mark.skipif(BASH is None or not PY312, reason="needs bash and Python 3.12, as parity.sh does")
def test_the_sweep_needs_the_calls_of_every_function(tmp_path):
    """One function's calls in the place of another's are as many in all, and both drivers answer them."""
    lean = _fake(tmp_path, "news-lean", 'exec "$PYTHON" -m news.eval')
    calls = [(name, ["https://a.org/b"]) for name in ("make_id", "link_id")]
    for swept, status in [(calls, 0), ([calls[0]] * 2, 1), (calls[1:], 1)]:
        result = _parity(tmp_path, "sweep", lean=lean, python=_sweeper(tmp_path, "make_id=1,link_id=1", swept, []))
        assert result.returncode == status, result.stderr
        assert bool(status) == ("the calls are not as expected" in result.stderr)
        assert ("link_id 0, not 1" in result.stderr) == (swept == [calls[0]] * 2)


@pytest.mark.skipif(BASH is None or not PY312, reason="needs bash and Python 3.12, as parity.sh does")
def test_the_comparison_keeps_stored_text_private(tmp_path):
    """A failure on stored calls is told by stage, status and line number, never with the archive's
    text: not the maker's refusal, not a driver's messages, not a differing call."""
    secret = "SENTINEL-4f1c"
    archive = tmp_path / "data" / "archive"
    shutil.copytree(SNAPSHOT / "archive", archive)
    month = sorted(archive.iterdir())[0]
    doc = json.loads(month.read_text(encoding="utf-8"))
    doc["items"][0]["url"] = f"https://[bad/{secret}"
    month.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    lean = _fake(tmp_path, "news-lean", 'exec "$PYTHON" -m news.eval')
    result = _parity(tmp_path, "stored", str(tmp_path / "data"), lean=lean)
    assert result.returncode == 1 and "news.eval_inputs exited with 2" in result.stderr, result.stderr
    assert secret not in result.stdout + result.stderr
    title = {"fn": "title_starts_with", "args": [f"{secret} title", ["Merge"]], "note": f"{secret} (probe)"}
    links = [{"fn": fn, "args": [f"https://example.org/{secret}"]} for fn in ("normalize_url", "make_id", "link_id")]
    order = {"fn": "sort_newest_first", "args": [[]], "note": f"{secret} archive"}
    python = _fake(tmp_path, "python", _maker("; ".join(f"echo '{json.dumps(call)}'" for call in [title, *links, order])))
    for fake, refusal in [('cat >&2; exit 1', "lean exited with 1"),
                          ('"$PYTHON" -m news.eval | sed \'s/.*/{"ok": null}/\'', "the answers differ")]:
        result = _parity(tmp_path, "stored", str(tmp_path / "data"), lean=_fake(tmp_path, "news-lean", fake), python=python)
        assert result.returncode == 1 and refusal in result.stderr, result.stderr
        assert secret not in result.stdout + result.stderr
    assert _work_folders(tmp_path) == []


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_comparison_needs_python_3_12(tmp_path):
    lean = _fake(tmp_path, "news-lean", 'exec "$PYTHON" -m news.eval')
    result = _parity(tmp_path, "generated", "3", "4", lean=lean, python=_fake(tmp_path, "python", "echo 3.10.12"))
    assert result.returncode == 1 and "Python 3.12 is needed" in result.stderr and "3.10.12" in result.stdout
    if not PY312:
        result = _parity(tmp_path, "generated", "3", "4", lean=lean)
        assert result.returncode == 1 and "Python 3.12 is needed" in result.stderr


def test_the_elan_installer_is_pinned_and_checked():
    script = LEAN / "scripts" / "install-elan.sh"
    text = script.read_text(encoding="utf-8")
    assert re.search(r"^version=v\d+\.\d+\.\d+ ", text, re.M)
    assert re.search(r"^sha256=[0-9a-f]{64} ", text, re.M)
    assert 'releases/download/${version}/' in text and "/latest/" not in text
    assert 'sha256sum --check --strict' in text and not re.search(r"\| *(ba)?sh\b", text)
    for name in ("install-elan.sh", "scan.sh", "parity.sh", "parity_check.py"):
        assert stat.S_IMODE((LEAN / "scripts" / name).stat().st_mode) & 0o111 == 0o111, name


# ---------- the workflows ----------

TOOLCHAIN_KEY = ("lean-toolchain-${{ runner.os }}-${{ hashFiles('lean/lean-toolchain') }}-"
                 "${{ hashFiles('lean/scripts/install-elan.sh') }}")


def _workflow(name: str) -> tuple[dict, str]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return yaml.safe_load(text), text


def _keys(value, found: set[str]) -> set[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            found.add(str(k))
            _keys(v, found)
    elif isinstance(value, list):
        for v in value:
            _keys(v, found)
    return found


@pytest.mark.parametrize("name, triggers", [
    ("lean.yml", {"pull_request": {}, "push": {"branches": ["main"]}}),
    ("lean-weekly.yml", {"schedule": [{"cron": "41 4 * * 1"}], "workflow_dispatch": {}}),
])
def test_the_lean_workflows_keep_to_read_only_access(name, triggers):
    """A Lean build runs the code it builds, so these jobs get read access to the contents and
    nothing else: no pull_request_target, no secrets, no token or other environment, and checkouts
    that keep no credentials. PyYAML reads the `on` key as True."""
    doc, text = _workflow(name)
    assert doc[True] == triggers
    assert doc["permissions"] == {"contents": "read"}
    assert "secrets." not in text and "github.token" not in text and "GITHUB_TOKEN" not in text
    assert "env" not in _keys(doc, set()) and "permissions" not in _keys(doc["jobs"], set())
    steps = [s for job in doc["jobs"].values() for s in job["steps"]]
    checkouts = [s for s in steps if s.get("uses", "").startswith("actions/checkout@")]
    assert checkouts and all(s["with"]["persist-credentials"] is False for s in checkouts)
    uses = {s["uses"].split("@")[0] for s in steps if "uses" in s}
    assert uses <= {"actions/checkout", "actions/cache/restore", "actions/cache/save", "actions/setup-python"}
    install = [s for s in steps if "install-elan" in s.get("run", "")]
    assert [s["run"] for s in install] == ["lean/scripts/install-elan.sh"]
    assert "curl" not in text and "elan-init" not in text and "upload-artifact" not in text


def test_the_python_tests_run_with_read_only_access():
    """test.yml runs a pull request's code too, a fork's included: no more than read access to the
    contents, and checkouts that keep no credentials."""
    doc, text = _workflow("test.yml")
    assert doc[True] == {"pull_request": {}, "push": {"branches": ["main"]}, "workflow_dispatch": {}}
    assert doc["permissions"] == {"contents": "read"} and "permissions" not in _keys(doc["jobs"], set())
    assert "secrets" not in text and "github.token" not in text and "GITHUB_TOKEN" not in text
    assert "env" not in _keys(doc, set())
    steps = [s for job in doc["jobs"].values() for s in job["steps"]]
    checkouts = [s for s in steps if s.get("uses", "").lower().startswith("actions/checkout@")]
    assert checkouts and all(s["with"]["persist-credentials"] is False for s in checkouts)


def test_the_lean_workflow_builds_tests_scans_and_compares():
    doc, _ = _workflow("lean.yml")
    steps = doc["jobs"]["lean"]["steps"]
    runs = [s.get("run", "") for s in steps]
    assert any("lake build --wfail" in r for r in runs) and "lake test" in runs and "lean/scripts/scan.sh" in runs
    assert [r for r in runs if r.startswith("lean/scripts/parity.sh")] == [
        "lean/scripts/parity.sh generated 1 1000", 'lean/scripts/parity.sh generated "$GITHUB_RUN_NUMBER" 200',
        "lean/scripts/parity.sh stored data-branch"]
    # The tables are compared under the same Python, before the comparisons that rest on them.
    names = [s.get("name") for s in steps]
    tables = runs.index("python lean/scripts/gen_tables.py --check")
    assert names.index("Install dependencies") < tables < runs.index("lean/scripts/parity.sh generated 1 1000")
    data = next(s for s in steps if s.get("name") == "Check out the data branch")
    assert data["with"] == {"ref": "data", "path": "data-branch", "fetch-depth": 1, "persist-credentials": False}
    python = next(s for s in steps if s.get("uses", "").startswith("actions/setup-python@"))
    assert python["with"]["python-version"] == "3.12"
    caches = {s["with"]["path"]: s["with"] for s in steps if s.get("uses", "").startswith("actions/cache/restore@")}
    assert caches["~/.elan"]["key"] == TOOLCHAIN_KEY
    lake = caches["lean/.lake"]
    assert lake["key"] == lake["restore-keys"] + "${{ github.run_id }}"
    assert "hashFiles('lean/lean-toolchain')" in lake["key"] and "hashFiles('lean/lake-manifest.json')" in lake["key"]
    saves = {s["with"]["path"]: s for s in steps if s.get("uses", "").startswith("actions/cache/save@")}
    assert {path: s["with"]["key"] for path, s in saves.items()} == {path: caches[path]["key"] for path in ("~/.elan", "lean/.lake")}
    # Each saved only when its exact key missed (a re-run of a run would find the .lake key taken).
    restores = {s["with"]["path"]: s.get("id") for s in steps if s.get("uses", "").startswith("actions/cache/restore@")}
    assert saves["~/.elan"]["if"] == f"steps.{restores['~/.elan']}.outputs.cache-hit != 'true'"
    assert saves["lean/.lake"]["if"] == f"steps.{restores['lean/.lake']}.outputs.cache-hit != 'true'"


def test_the_weekly_workflow_runs_main_only_with_named_functions():
    doc, _ = _workflow("lean-weekly.yml")
    job = doc["jobs"]["weekly"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    steps = job["steps"]
    restore = next(s for s in steps if s.get("uses", "").startswith("actions/cache/restore@"))
    assert restore["with"] == {"path": "~/.elan", "key": TOOLCHAIN_KEY}
    runs = [s.get("run", "") for s in steps]
    volume = next(r for r in runs if "parity.sh generated" in r)
    assert re.search(r'parity\.sh generated "\$\(\( GITHUB_RUN_NUMBER \* 10 \+ n \)\)" 200000 '
                     r'normalize_url,make_id,link_id,title_starts_with$', volume.strip(), re.M)
    assert "for n in 1 2 3 4 5; do" in volume
    assert "lean/scripts/parity.sh sweep" in runs


def test_the_lean_toolchain_is_pinned_exactly():
    assert (LEAN / "lean-toolchain").read_text() == "leanprover/lean4:v4.37.1\n"
    manifest = json.loads((LEAN / "lake-manifest.json").read_text())
    assert manifest["packages"] == []  # core Lean and Std only (D59)
    lakefile = (LEAN / "lakefile.toml").read_text()
    assert "require" not in lakefile
