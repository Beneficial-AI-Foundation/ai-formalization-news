"""Write the goldens of the Lean tests on Unicode, SHA-1 and titles from Python, the oracle (D60):

    python3.12 lean/scripts/text_goldens.py [--check]

- tests/fixtures/lean/unicode.txt: for each lookup of lean/News/Unicode.lean, Python's answer on
  every code point (surrogates aside) for which it is not the plain one, asked of Python's own
  functions and not of the tables gen_tables.py wrote. Lines are `NAME<TAB>WORD WORD ...`, each word
  `FIRST[-LAST][=NUMBER,...]`, all in hexadecimal. The plain answer is the character itself for
  `lowerChar`, the character if it is ASCII and nothing otherwise for `nfkdAscii`, false for the
  sets, and for `finalSigma`, what a character that is neither cased nor case-ignorable gives.
  `finalSigma` has a bit for each of four texts, set where `str.lower` writes the capital sigma in
  it as a final sigma: 8 for `cΣ`, 4 for `acΣ`, 2 for `aΣc`, 1 for `aΣca`.
- tests/fixtures/lean/text.txt: `sha1<TAB>HEX<TAB>DIGEST` for bytes, `lower<TAB>HEX<TAB>HEX` for texts
  in UTF-8 with sigmas in every kind of context, and `call<TAB>CALL<TAB>ANSWER`, the driver's answers
  to calls of the title functions and `truncate` at each limit of their rules.

No part of a line is empty. unicode.txt is Python 3.12's; text.txt is the same on 3.10. `--check`
writes nothing and exits 1 if a file differs or is missing (the test suite runs it).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import random
import re
import sys
import unicodedata
from pathlib import Path
from typing import Callable, Iterator

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import generated_files  # noqa: E402
from news.eval import answer, dumps  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"
SIGMA, FINAL = "\u03a3", "\u03c2"

# ---------- unicode.txt ----------


def numbers(text: str) -> str:
    return ",".join(f"{ord(c):x}" for c in text)


def nfkd_ascii(c: str) -> str | None:
    kept = "".join(x for x in unicodedata.normalize("NFKD", c) if x.isascii())
    return None if kept == (c if c.isascii() else "") else numbers(kept)


def lower_char(c: str) -> str | None:
    return None if c.lower() == c else numbers(c.lower())


def member(test: Callable[[str], object]) -> Callable[[str], str | None]:
    return lambda c: "" if test(c) else None


def final_sigma(c: str) -> str | None:
    texts = [(c + SIGMA, -1), ("a" + c + SIGMA, -1), ("a" + SIGMA + c, 1), ("a" + SIGMA + c + "a", 1)]
    bits = sum(bit for bit, (text, at) in zip((8, 4, 2, 1), texts) if text.lower()[at] == FINAL)
    return None if bits == 3 else f"{bits:x}"


LOOKUPS: dict[str, Callable[[str], str | None]] = {
    "nfkdAscii": nfkd_ascii,
    "nfkcHasDelimiter": member(lambda c: set("/?#@:") & set(unicodedata.normalize("NFKC", c))),
    "isSpace": member(lambda c: re.fullmatch(r"\s", c)),
    "isDecimal": member(lambda c: re.fullmatch(r"\d", c)),
    "lowerChar": lower_char,
    "finalSigma": final_sigma,
}


def unicode_lines() -> Iterator[str]:
    points = [n for n in range(sys.maxunicode + 1) if not 0xD800 <= n <= 0xDFFF]
    for name, ask in LOOKUPS.items():
        line = name + "\t"
        # Runs of neighbours with one answer: their distance from the running count is constant.
        told = ((n, a) for n in points if (a := ask(chr(n))) is not None)
        for (_, value), run in itertools.groupby(enumerate(told), key=lambda x: (x[1][0] - x[0], x[1][1])):
            found = [n for _, (n, _) in run]
            word = f"{found[0]:x}" + (f"-{found[-1]:x}" if len(found) > 1 else "") + (f"={value}" if value else "")
            if len(line) + len(word) > 100:
                yield line.rstrip()
                line = name + "\t"
            line += word + " "
        yield line.rstrip()


# ---------- text.txt ----------

# Around the lengths where SHA-1's padding takes one more block, and bytes no ASCII text has.
SHA1_LENGTHS = [1, 2, 3, 4, *range(53, 67), *range(117, 131), 200]


def sha1_lines() -> Iterator[str]:
    messages = [bytes((7 * n + 151 * i) % 256 for i in range(n)) for n in SHA1_LENGTHS]
    for text in ("Θεώρημα", "é" * 28, "定理" * 10 + "證", "\U0001f9ee" * 16):
        messages.append(text.encode("utf-8"))
    for m in messages:
        yield f"sha1\t{m.hex()}\t{hashlib.sha1(m).hexdigest()}"


# Cased, case-ignorable, both (which counts as ignorable), and neither, in ASCII and outside it.
SIGMA_PARTS = ["a", "Α", "É", "'", ".", "\u0301", "\u0345", "\u02b0", "\u00ad", " ", "1", "中", "\u0130",
               "\U0001d400"]


def lower_lines() -> Iterator[str]:
    texts = ["ΑΣ", "ΑΣΑ", "Σ", "ΣΣ", "ΣΣΣ", " Σ", "ΟΔΥΣΣΕΥΣ, ΣΟΦΟΣ. ΣΑΣ'", "Α.Σ.", "Α'Σ'Α",
             "\u0130\u0131I", "ǅ", "ẞß", "ᏣႠ"]
    rng = random.Random(60)
    for size in range(1, 9):
        for _ in range(12):
            parts = [SIGMA] + [rng.choice([SIGMA, *SIGMA_PARTS]) for _ in range(size)]
            rng.shuffle(parts)
            texts.append("".join(parts))
    for text in texts:
        yield f"lower\t{text.encode('utf-8').hex()}\t{text.lower().encode('utf-8').hex()}"


def calls() -> Iterator[tuple[str, list[object]]]:
    # 16 characters and 3 words are enough for a key; one less of either is not.
    for title in ("abc def ghijklmn", "abc def ghijklm", "abcdefgh ijklmno", "abcdefg hijklm no",
                  "ab cd ef gh ij k", "Abc—def: ghijklmn", "  ABC  def\tghijklmn!  ", "ＡＢＣ ｄｅｆ ｇｈｉｊｋｌｍｎ",
                  "abc def ghijklmé", "ａ²／③ ㎏ ﬃ ½ ℡ №"):
        yield "title_key", [title]
        yield "normalize_title", [title]
    for title in ("", " ", "!?", "a", "\u0301a\u0301b", "a\u00a0b", "a\u2028b", "a\u200bb", "a_b", "Σ=ς",
                  "\u2100\u2a74", "İı", "ſt K Å"):
        yield "normalize_title", [title]
    for args in ([], ["a", "b"], [None], [1], [["a"]]):
        yield "normalize_title", args
        yield "title_key", args
    for limit in range(1, 24):  # each place a space can have against six tenths of the limit
        yield "truncate", ["abcdef gh ijklm, nopqrs tuvwxyz", limit]
        yield "truncate", ["a" * (limit * 3 // 5) + " " + "b" * limit, limit]
        yield "truncate", ["é" * (limit * 3 // 5 + 1) + " " + "ü" * limit, limit]
    for end in " ,.;:-":
        yield "truncate", ["abcdefgh" + end + "ijklm", 10]
    for end in ("_", "!", "…", "–", "\u00a0", "\t", " ,.;:- "):
        yield "truncate", ["abcdefgh" + end + "ijklm", 10]
    for text, limit in [("\u3000abc\u2003", 3), ("\x1f\x85abcd\x1c", 3), ("\u200babc", 3), ("éééé", 4),
                        ("éééé", 3), ("", 1), ("   ", 1), (" .,;", 2), (".,;:x", 4), ("ab", 999999999999999999),
                        ("a\u2003b\u2003c d", 6), ("\U0001f9ee\u0301x yz", 5)]:
        yield "truncate", [text, limit]
    for args in (["abc", 0], ["abc", -1], ["abc", True], ["abc", None], ["abc", "3"], [3, "abc"],
                 ["abc"], ["abc", 3, 3]):
        yield "truncate", args


def call_lines() -> Iterator[str]:
    for fn, args in calls():
        line = json.dumps({"fn": fn, "args": args})
        yield f"call\t{line}\t{dumps(answer(line.encode('ascii')))}"


FILES: dict[str, Callable[[], Iterator[str]]] = {
    "unicode.txt": unicode_lines,
    "text.txt": lambda: itertools.chain(sha1_lines(), lower_lines(), call_lines()),
}


def content(name: str) -> bytes:
    return "".join(line + "\n" for line in FILES[name]()).encode("ascii")


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python3.12 lean/scripts/text_goldens.py [--check]", file=sys.stderr)
        return 2
    if sys.version_info[:2] != (3, 12):
        print(f"text_goldens: Python 3.12 only (this is {sys.version.split()[0]})", file=sys.stderr)
        return 2
    files = {name: content(name) for name in FILES}
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)
    if remove:
        print(f"text_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"text_goldens: missing or stale: {', '.join(stale)} (run python3.12 lean/scripts/text_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
