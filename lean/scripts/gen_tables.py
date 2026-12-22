"""Write the Lean backend's Unicode tables from Python 3.12, whose answers it must give (D60):

    python3.12 lean/scripts/gen_tables.py [--check]

Each table becomes a file of lean/News/Unicode/ holding one text: words separated by spaces, one for
each entry, in ascending order, every number in hexadecimal. `3a3=3c3` maps a code point to one or
more others (`130=69,307`); `2000-200a` is a run of code points in a set, `85` a run of one. The
tables hold code points outside ASCII only: lean/News/Unicode.lean, which decodes and searches them,
decides ASCII characters by rule. It needs Python 3.12, the hourly job's, since other versions have
other Unicode tables. `--check` writes nothing and exits 1 if a file differs or is missing, or if the
folder holds anything else, which this script never removes (CI and the test suite run it).

Some tables stand for more than one function of Python's, or are read off its answers rather than
asked for. What that relies on is checked here on every code point first, and a failure stops the
script: that `str.isspace`, `str.strip`, `str.split` and `re`'s `\\s` have the same white space;
that `str.isdecimal` and `re`'s `\\d` have the same digits; that NFKC holds one of `/ ? # @ :`
exactly where NFKD does, so the NFKD table answers for `urlsplit`'s host check too; and that
`str.lower`'s rule for the final sigma tells code points apart in three kinds only, which for ASCII
are the ones lean/News/Unicode.lean gives by rule.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path
from typing import Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generated_files  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "News" / "Unicode"
OUTSIDE_ASCII = 0x80  # the first code point outside it
WIDTH = 100


def need(ok: bool, what: str) -> None:
    if not ok:
        raise SystemExit(f"gen_tables: {what}: the Lean lookups rely on it, so they need a change first")


def points(first: int = 0) -> Iterator[str]:
    """Every code point from `first` on, surrogates aside."""
    return (chr(n) for n in range(first, sys.maxunicode + 1) if not 0xD800 <= n <= 0xDFFF)


# ---------- the tables ----------

def entry(c: str, value: str) -> str:
    return f"{ord(c):x}={','.join(f'{ord(v):x}' for v in value)}"


def runs(members: Iterable[str]) -> list[str]:
    found: list[list[int]] = []
    for n in map(ord, members):
        if found and found[-1][1] == n - 1:
            found[-1][1] = n
        else:
            found.append([n, n])
    return [f"{first:x}" if first == last else f"{first:x}-{last:x}" for first, last in found]


def nfkd_table() -> list[str]:
    words = []
    for c in points(OUTSIDE_ASCII):
        kept = unicodedata.normalize("NFKD", c).encode("ascii", "ignore").decode("ascii")
        need(set("/?#@:") & set(kept) == set("/?#@:") & set(unicodedata.normalize("NFKC", c)),
             f"U+{ord(c):04X}: NFKC and NFKD differ on / ? # @ :")
        if kept:
            words.append(entry(c, kept))
    return words


def lower_table() -> list[str]:
    return [entry(c, c.lower()) for c in points(OUTSIDE_ASCII) if c.lower() != c]


def space_table() -> list[str]:
    for c in points():
        need(len({c.isspace(), not c.strip(), not c.split(), re.fullmatch(r"\s", c) is not None}) == 1,
             f"U+{ord(c):04X}: isspace, strip, split and \\s differ")
    return runs(c for c in points(OUTSIDE_ASCII) if c.isspace())


def decimal_table() -> list[str]:
    for c in points():
        need(c.isdecimal() == (re.fullmatch(r"\d", c) is not None), f"U+{ord(c):04X}: isdecimal and \\d differ")
    return runs(c for c in points(OUTSIDE_ASCII) if c.isdecimal())


def sigma_kind(c: str) -> str:
    """How `str.lower` takes `c` beside a capital sigma, which it writes as a final sigma when the
    nearest character before it that is not passed over is cased, and the nearest one after it is
    not. Python has no function for either property, so they are read off four texts."""
    before = ((c + "\u03a3").lower()[-1] == "\u03c2", ("a" + c + "\u03a3").lower()[-1] == "\u03c2")
    after = (("a\u03a3" + c).lower()[1] == "\u03c3", ("a\u03a3" + c + "a").lower()[1] == "\u03c3")
    kinds = {(True, True): "cased", (False, True): "passed over", (False, False): "other"}
    need(before == after and before in kinds, f"U+{ord(c):04X}: str.lower's final sigma has another rule")
    return kinds[before]


def sigma_tables() -> tuple[list[str], list[str]]:
    """The cased code points, and those passed over."""
    members: dict[str, list[str]] = {"cased": [], "passed over": [], "other": []}
    for c in points():
        kind = sigma_kind(c)
        if c.isascii():  # isCased and isCaseIgnorable in lean/News/Unicode.lean
            rule = "cased" if c.isalpha() else "passed over" if c in "'.:^`" else "other"
            need(kind == rule, f"U+{ord(c):04X}: {kind} beside a sigma, not {rule}")
        else:
            members[kind].append(c)
    return runs(members["cased"]), runs(members["passed over"])


def tables() -> list[tuple[str, str, str, list[str]]]:
    """Each file, its table's name in Lean, what it is, and its words."""
    cased, passed_over = sigma_tables()
    return [
        ("NfkdAscii.lean", "nfkdAscii", "The ASCII characters in a code point's NFKD form, where it has any.",
         nfkd_table()),
        ("Lower.lean", "lower", "What `str.lower` gives for a code point alone, where it is not the code point itself.",
         lower_table()),
        ("Cased.lean", "cased",
         "Cased code points that are not case-ignorable, as `str.lower`'s final-sigma rule has them.", cased),
        ("CaseIgnorable.lean", "caseIgnorable",
         "Case-ignorable code points, as `str.lower`'s final-sigma rule has them.", passed_over),
        ("Space.lean", "space", "White space: `str.isspace`, `str.strip`, `str.split` and `\\s` of `re`.",
         space_table()),
        ("Decimal.lean", "decimal", "Decimal digits: `str.isdecimal` and `\\d` of `re`.", decimal_table()),
    ]


def lean_file(name: str, about: str, words: list[str]) -> str:
    lines, line = [], ""
    for word in words:
        if line and len(line) + len(word) + 5 > WIDTH:  # two blanks before, a space and a `\` after
            lines.append(line + " \\")
            line = word
        else:
            line = f"{line} {word}" if line else word
    lines.append(line)
    text = "\n  ".join(lines)
    return (f"/-\nWritten by lean/scripts/gen_tables.py from Python 3.12's Unicode {unicodedata.unidata_version} "
            "tables. Do not edit: run the\nscript, which CI repeats to compare. The script gives the form; "
            "News/Unicode.lean decodes it.\n-/\n"
            f"namespace News.Unicode.Packed\n\n/-- {about}\n{len(words)} entries, outside ASCII only. -/\n"
            f'def {name} : String := "\\\n  {text}"\n\nend News.Unicode.Packed\n')


def contents() -> dict[str, bytes]:
    return {file: lean_file(name, about, words).encode("ascii") for file, name, about, words in tables()}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python3.12 lean/scripts/gen_tables.py [--check]", file=sys.stderr)
        return 2
    if sys.version_info[:2] != (3, 12):
        print(f"gen_tables: Python 3.12 only (this is {sys.version.split()[0]})", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    given = f"Python {sys.version.split()[0]} (Unicode {unicodedata.unidata_version})"
    stale, remove = generated_files.differences(OUT, files, alone=True)
    if remove:
        print(f"gen_tables: remove from lean/News/Unicode/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"gen_tables: missing or not what {given} gives: {', '.join(stale)} "
              "(run python3.12 lean/scripts/gen_tables.py)", file=sys.stderr)
    if stale or remove:
        return 1
    print(f"gen_tables: {len(files)} tables are what {given} gives")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
