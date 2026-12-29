"""The checks `lean/scripts/parity.sh` makes on calls and answers (D59), each streaming its files:

    python lean/scripts/parity_check.py calls CALLS --names A,B (--each K | --counts A=N,B=M | --at-least N) [--private]
    python lean/scripts/parity_check.py answers ANSWERS COUNT
    python lean/scripts/parity_check.py probes CALLS ANSWERS [--private]
    python lean/scripts/parity_check.py diff CALLS PYTHON LEAN [--private]

- `calls`: every line is a call of one of the names, and the counts are as asked: each name exactly
  K times; each exactly as often as `--counts` says, and never if it is not there; or at least N in
  all, and one of each link function named. Prints the count of each function.
- `answers`: exactly COUNT lines, each ended by `\\n`: a driver that wrote an unterminated fragment
  after its answers fails here.
- `probes`: the answers to the calls of the functions in OK_ONLY are all `{"ok": ...}`, with a result
  of the function's kind. Generated, stored and sweep calls stay in those functions' domains, so an
  error kind there means the calls never reached the function (a misspelt name, arguments of the
  wrong shape), and two drivers that agree on it compared nothing. The link functions, in LINKS, also
  answer `bad_link`, but of each one's calls at least one in LEAST_OK must be `ok`.
- `diff`: the first line where the two answers differ, or where one file ends first, and nothing
  more: its number, and unless `--private`, the call and the two answers, each cut to 1,000
  characters.

`--private` (stored calls, which hold the archive's text) keeps every text of a call out of the
messages: only line numbers and counts. Exit 0 when the check holds, 1 when it does not, 2 for a
usage error.
"""

from __future__ import annotations

import argparse
import collections
import itertools
import json
import re
import sys
from typing import Any

# Functions whose generated, stored and sweep calls must all answer {"ok": ...}, each with what its
# results are and the answer lines that hold one. A function joins with its own rule, here or in LINKS,
# when it joins the build, at the end of its topic's block (D66). A text is as json.dumps writes one:
# printable ASCII, with these escapes only.
_TEXT = ("with a text", re.compile(
    rb'\{"ok": "[ !#-\[\]-~]*(?:\\(?:["\\bfnrt]|u[0-9a-f]{4})[ !#-\[\]-~]*)*"\}\n'))
OK_ONLY = {
    # text
    "normalize_title": _TEXT,
    "title_key": ("with a key or null", re.compile(rb'\{"ok": (?:"[0-9a-f]{16}"|null)\}\n')),
    "truncate": _TEXT,
    "title_starts_with": ("true or false", re.compile(rb'\{"ok": (?:true|false)\}\n')),

    # dates
    "parse_iso": ("with a moment or null", re.compile(
        rb'\{"ok": (?:"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z"|null)\}\n')),

    # items
}
# The same for the functions that may also answer bad_link, by the text they give: a link with a host
# and a path, and the three forms of an id, a paper's or a message's digits of any script.
BAD_LINK = b'{"error": "bad_link"}\n'
_HASH = r"u:[0-9a-f]{16}"
LINKS = {
    "normalize_url": ("with a link or bad_link", re.compile(r"[a-z][a-z0-9+.-]*://[^/?#]+/.*")),
    "make_id": ("with an id or bad_link", re.compile(
        r"arxiv:(?:\d{4}\.\d{4,5}|[a-z][a-z-]*(?:\.[A-Z]{2})?/\d{7})|zulip:[^/?#]*\.zulipchat\.com/\d+|" + _HASH)),
    "link_id": ("with a link id or bad_link", re.compile(_HASH)),
}
# Of the generated links about 68 in 100 normalise, and nearly all of the stored and the sweep's do. One
# in 4 is far below that, whatever the seed, and far above what a broken generator would leave.
LEAST_OK = 4
CUT = 1000


def _fail(message: str) -> int:
    print(f"parity: {message}", file=sys.stderr)
    return 1


def _fn(line: bytes) -> Any:
    try:
        call = json.loads(line)
    except ValueError:
        return None
    return call.get("fn") if isinstance(call, dict) else None


def check_calls(path: str, names: list[str], each: int | None, expected: dict[str, int] | None,
                at_least: int | None, private: bool) -> int:
    counts: collections.Counter[str] = collections.Counter()
    with open(path, "rb") as f:
        for n, line in enumerate(f, 1):
            fn = _fn(line)
            if fn not in names:
                what = "" if private else f" ({str(fn)[:CUT]!r})"
                return _fail(f"call {n} is not of a function this comparison selects{what}")
            counts[fn] += 1
    all_calls = sum(counts.values())
    if each is not None:
        wrong = [f"{name} {counts[name]}" for name in names if counts[name] != each]
        if wrong:
            return _fail(f"not {each} calls of each function: {', '.join(wrong)}")
    if expected is not None:
        wrong = [f"{name} {counts[name]}, not {expected.get(name, 0)}" for name in names
                 if counts[name] != expected.get(name, 0)]
        if wrong:
            return _fail(f"not the calls expected: {', '.join(wrong)}")
    if at_least is not None:
        if all_calls < at_least:
            return _fail(f"{all_calls} calls, fewer than {at_least}")
        if missing := [name for name in names if name in LINKS and not counts[name]]:
            return _fail(f"no call of {', '.join(missing)}")
    print(", ".join(f"{name} {counts[name]}" for name in names))
    return 0


def check_answers(path: str, count: int) -> int:
    lines = 0
    last = b""
    with open(path, "rb") as f:
        for line in f:
            lines += 1
            last = line
    if lines and not last.endswith(b"\n"):
        return _fail(f"{path}: the last answer is not ended by a newline")
    if lines != count:
        return _fail(f"{path}: {lines} answers to {count} calls")
    return 0


def _right(fn: str, answer: bytes) -> bool:
    """Whether `answer` is a line that `fn` may give to a call in its domain."""
    if fn in OK_ONLY:
        return bool(OK_ONLY[fn][1].fullmatch(answer))
    if answer == BAD_LINK:
        return True
    return bool(_TEXT[1].fullmatch(answer) and LINKS[fn][1].fullmatch(json.loads(answer)["ok"]))


def check_probes(calls: str, answers: str, private: bool) -> int:
    asked: collections.Counter[str] = collections.Counter()
    refused: collections.Counter[str] = collections.Counter()
    with open(calls, "rb") as fc, open(answers, "rb") as fa:
        for n, (call, answer) in enumerate(zip(fc, fa), 1):
            fn = _fn(call)
            if fn not in OK_ONLY and fn not in LINKS:
                continue
            if not _right(fn, answer):
                kind, _ = OK_ONLY.get(fn) or LINKS[fn]
                what = "" if private else f": {answer[:CUT]!r}"
                return _fail(f"call {n} of {fn} was not answered {kind}{what}")
            asked[fn] += 1
            refused[fn] += answer == BAD_LINK
    for fn, count in asked.items():
        if (count - refused[fn]) * LEAST_OK < count:
            return _fail(f"{refused[fn]} of {count} calls of {fn} were answered bad_link: too few links to compare")
    return 0


def first_difference(calls: str, python: str, lean: str, private: bool) -> int:
    def show(line: bytes | None) -> str:
        if line is None:
            return "<the file ended>"
        text = line.rstrip(b"\n").decode("utf-8", "replace")
        return text if len(text) <= CUT else text[:CUT] + "…"

    with open(calls, "rb") as fc, open(python, "rb") as fp, open(lean, "rb") as fl:
        for n, (c, p, l) in enumerate(itertools.zip_longest(fc, fp, fl), 1):
            if p != l:
                print(f"parity: the answers differ, first at line {n}", file=sys.stderr)
                if not private:
                    print(f"call:   {show(c)}\npython: {show(p)}\nlean:   {show(l)}", file=sys.stderr)
                return 1
    return 0


def _counts(text: str) -> dict[str, int]:
    """`A=N,B=M`, as sweep.py's `--count` writes it."""
    return {name: int(count) for name, _, count in (word.partition("=") for word in text.split(",") if word)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="parity_check.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="check", required=True)
    c = sub.add_parser("calls")
    c.add_argument("calls")
    c.add_argument("--names", required=True)
    group = c.add_mutually_exclusive_group(required=True)
    group.add_argument("--each", type=int)
    group.add_argument("--counts", type=_counts, metavar="NAME=N,...")
    group.add_argument("--at-least", type=int)
    c.add_argument("--private", action="store_true")
    a = sub.add_parser("answers")
    a.add_argument("answers")
    a.add_argument("count", type=int)
    p = sub.add_parser("probes")
    p.add_argument("calls")
    p.add_argument("answers")
    p.add_argument("--private", action="store_true")
    d = sub.add_parser("diff")
    d.add_argument("calls")
    d.add_argument("python")
    d.add_argument("lean")
    d.add_argument("--private", action="store_true")
    args = ap.parse_args(argv)
    if args.check == "calls":
        names = args.names.split(",")
        if "" in names or len(set(names)) != len(names):
            ap.error("--names: function names, each once")
        return check_calls(args.calls, names, args.each, args.counts, args.at_least, args.private)
    if args.check == "answers":
        return check_answers(args.answers, args.count)
    if args.check == "probes":
        return check_probes(args.calls, args.answers, args.private)
    return first_difference(args.calls, args.python, args.lean, args.private)


if __name__ == "__main__":
    raise SystemExit(main())
