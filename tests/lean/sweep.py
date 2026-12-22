"""Calls on every code point, for the weekly comparison of `news-lean eval` with `python -m news.eval`
(lean-weekly.yml; docs/IMPLEMENTATION_NOTES.md, D59):

    python tests/lean/sweep.py --only NAME,... [--count]

The generated calls (`news.eval_inputs`) keep to characters that Python 3.10 and 3.12 read the same
way; this script puts each code point (surrogates aside) in a few contexts for each function it
covers, so it runs on Python 3.12 only, the Python the hourly job runs and the Lean backend follows.
It writes the calls of the functions named that it covers, function by function, and names the
others on standard error; a name that is not one of the driver's is refused. `--count` writes only
how many calls it would write.

Covered: `title_starts_with` (the character after a word, as a `#` digit, as a phrase of its own,
and against its own lower and upper case, which must not fold outside ASCII: `ı` and `ſ` upper-case
to `I` and `S`, the Kelvin sign lower-cases to `k`).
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


def _title_starts(c: str) -> Iterator[list[object]]:
    yield ["Bump" + c, ["Bump"]]
    yield ["v" + c, ["v#"]]
    yield [c + "x", [c]]
    yield [c, [c.lower()]]
    yield [c, [c.upper()]]


COVERED: dict[str, tuple[int, Callable[[str], Iterator[list[object]]]]] = {
    "title_starts_with": (5, _title_starts),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python tests/lean/sweep.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", required=True, metavar="NAME,...", help="the functions to write calls for")
    ap.add_argument("--count", action="store_true", help="write only the number of calls")
    args = ap.parse_args(argv)
    if sys.version_info[:2] != (3, 12):
        ap.error(f"Python 3.12 only (this is {sys.version.split()[0]})")
    names = args.only.split(",")
    unknown = [n for n in names if n not in ADAPTERS]
    if unknown:
        ap.error(f"--only: not a driver function: {', '.join(repr(n) for n in unknown)}")
    covered = [n for n in COVERED if n in names]
    others = [n for n in names if n not in COVERED]
    if others:
        print(f"[sweep] not covered yet: {', '.join(others)}", file=sys.stderr)
    points = LAST + 1 - 0x800
    if args.count:
        print(sum(COVERED[n][0] for n in covered) * points)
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
