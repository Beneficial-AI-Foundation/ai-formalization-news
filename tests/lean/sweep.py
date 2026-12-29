"""Calls on every code point, for the weekly comparison of `news-lean eval` with `python -m news.eval`
(lean-weekly.yml; docs/IMPLEMENTATION_NOTES.md, D59 and D60):

    python tests/lean/sweep.py --only NAME,... [--count]

The generated calls (`news.eval_inputs`) keep to characters that Python 3.10 and 3.12 read the same
way; this script puts each code point (surrogates aside) in a few contexts for each function it
covers, so it runs on Python 3.12 only, the Python the hourly job runs and the Lean backend follows.
It writes the calls of the functions named, function by function. A name that is not one of the
driver's is refused, and so is a function with no contexts here, since the comparison would pass
without it, unless LEFT_OUT gives the reason; such a function is named on standard error. `--count`
writes only how many calls it would write for each function, as `NAME=N,...`.

The code has a section for each topic, and COVERED a block for each: a new function's go at the end of
its topic's (D66). What a function's contexts are for is said where they are made.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from news.eval import ADAPTERS  # noqa: E402

LAST = 0x10FFFF


def code_points() -> Iterator[str]:
    for n in range(LAST + 1):
        if not 0xD800 <= n <= 0xDFFF:
            yield chr(n)


# ---------- text ----------

def _title_starts(c: str) -> Iterator[list[object]]:
    """`title_starts_with`: the character after a word, as a `#` digit, as a phrase of its own, and
    against its own lower and upper case, which must not fold outside ASCII (`ı` and `ſ` upper-case to
    `I` and `S`, the Kelvin sign lower-cases to `k`)."""
    yield ["Bump" + c, ["Bump"]]
    yield ["v" + c, ["v#"]]
    yield [c + "x", [c]]
    yield [c, [c.lower()]]
    yield [c, [c.upper()]]


def _titles(c: str) -> Iterator[list[object]]:
    """`normalize_title`: inside a word, and at both ends."""
    yield ["A" + c + "9"]
    yield [c + " x " + c]


def _title_keys(c: str) -> Iterator[list[object]]:
    """`title_key`: in a long title, whose key takes what the character leaves; as the 16th character; and
    where it decides whether the title has 2 words or 3."""
    yield ["A formal proof of " + c + "s lemma"]
    yield ["abc def ghijklm" + c]
    yield ["abcdefgh" + c + "ijklmnop qrst"]


def _truncations(c: str) -> Iterator[list[object]]:
    """`truncate`: at both ends, to be stripped or not; as the space to cut at (only U+0020 is); and as the
    last character before the cut."""
    yield [c + "ab" + c, 9]
    yield ["abcdefg" + c + "h ijkl", 10]
    yield ["abcdefgh" + c + "ijkl", 10]


# ---------- links ----------

def _links(c: str) -> Iterator[list[object]]:
    """`normalize_url`: in the host, where it is lower-cased or refused; at the path's end, with a query
    after it, so that it is not stripped from the link's end; in a query's key; as the last digit of a
    paper whose link is not in its last form yet; and at the link's start, before a C0 control that only
    `urlsplit` drops."""
    yield ["https://a" + c + "\u03a3/x"]
    yield ["https://a.org/b" + c + "?x=1"]
    yield ["https://a.org/?" + c + "=1"]
    yield _paper(c)
    yield [c + "\x1bhttps://a.org/b"]


def _paper(c: str) -> list[object]:
    return ["https://arxiv.org/pdf/2401.1234" + c + "v1"]


def _ids(c: str) -> Iterator[list[object]]:
    """`make_id`: as a paper's last digit too, and as a Zulip message's, before a last one. It begins with
    `normalize_url`, as `link_id` does, so these are the contexts where the two do something more."""
    yield _paper(c)
    yield ["https://a.zulipchat.com/#narrow/x/near/" + c + "5"]


def _link_ids(c: str) -> Iterator[list[object]]:
    """`link_id`: in the host."""
    yield ["https://a" + c + "b/x"]


# ---------- dates ----------

def _dates(c: str) -> Iterator[list[object]]:
    """`parse_iso`: after `YYYYWww`, where it separates, a digit too; as the last digit of a day; as a digit
    of a fraction; after the seconds, where a fraction or an offset can start; as the one character left
    before an offset, and at the text's end; and after six digits of a fraction, before an offset and in
    one."""
    yield ["2026W48" + c + "03"]
    yield ["2026-11-2" + c + "T03:17"]
    yield ["2026-11-23T03:17:00." + c]
    yield ["2026-11-23T03:17:00" + c + "05"]
    yield ["2026-11-23T03:17:00" + c + "+05:30"]
    yield ["2026-11-23T03:17:00" + c]
    yield ["2026-11-23T03:17:00.123456" + c + "x+05:30"]
    yield ["2026-11-23T03:17:00+05:30:00.123456" + c + "x"]


# ---------- items ----------


# ---------- what is covered ----------

# How many contexts each function has, and what makes them.
COVERED: dict[str, tuple[int, Callable[[str], Iterator[list[object]]]]] = {
    # links
    "normalize_url": (5, _links),
    "make_id": (2, _ids),
    "link_id": (1, _link_ids),

    # text
    "normalize_title": (2, _titles),
    "title_key": (3, _title_keys),
    "truncate": (3, _truncations),
    "title_starts_with": (5, _title_starts),

    # dates
    "parse_iso": (8, _dates),

    # items
}

# The functions of the build with no contexts here, each with its reason.
LEFT_OUT: dict[str, str] = {
    # links

    # text

    # dates

    # items
    "sort_newest_first": "the order reads only ids and dates, which are ASCII by the schema",
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python tests/lean/sweep.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", required=True, metavar="NAME,...", help="the functions to write calls for")
    ap.add_argument("--count", action="store_true", help="write only the number of calls of each")
    args = ap.parse_args(argv)
    names = args.only.split(",")
    unknown = [n for n in names if n not in ADAPTERS]
    if unknown:
        ap.error(f"--only: not a driver function: {', '.join(repr(n) for n in unknown)}")
    missing = [n for n in names if n not in COVERED and n not in LEFT_OUT]
    if missing:
        ap.error(f"--only: no contexts in COVERED and no reason in LEFT_OUT: {', '.join(missing)}")
    if sys.version_info[:2] != (3, 12):
        ap.error(f"Python 3.12 only (this is {sys.version.split()[0]})")
    covered = [n for n in COVERED if n in names]
    for n in names:
        if n in LEFT_OUT:
            print(f"[sweep] {n} left out: {LEFT_OUT[n]}", file=sys.stderr)
    points = LAST + 1 - 0x800
    if args.count:
        print(",".join(f"{n}={COVERED[n][0] * points}" for n in covered))
        return 0
    out = sys.stdout.buffer
    for name in covered:
        _, make = COVERED[name]
        for c in code_points():
            for call_args in make(c):
                out.write(json.dumps({"fn": name, "args": call_args}, ensure_ascii=True).encode("ascii") + b"\n")
    out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
