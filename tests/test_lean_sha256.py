"""The Python side of the Lean backend's SHA-256 (task 3a of #18): the golden and the examples the
Lean tests read are what `hashlib` gives, and the modules are scanned as strict ones."""

from __future__ import annotations

import hashlib
import re

from .conftest import FIXTURES
from .test_lean import strict_modules
from .test_lean_text import LEAN, _script


def test_the_modules_are_strict():
    assert {"lean/News/Hash/Words.lean", "lean/News/Hash/Sha256.lean"} <= set(strict_modules())


def test_the_golden_is_what_python_writes(capsys):
    assert _script("sha256_goldens").main(["--check"]) == 0, capsys.readouterr().err


def test_the_golden_has_a_message_of_each_length():
    rows = [line.split("\t") for line in (FIXTURES / "lean" / "sha256.txt").read_text().splitlines()]
    messages = [bytes.fromhex(given) for _, given, _ in rows]
    assert [len(m) for m in messages] == list(range(1, 131))
    assert {b for m in messages for b in m} == set(range(256))
    assert [want for _, _, want in rows] == [hashlib.sha256(m).hexdigest() for m in messages]


def test_the_examples_are_right():
    """The hashes NewsTest/Sha256.lean gives for FIPS 180's examples, against hashlib."""
    text = (LEAN / "NewsTest" / "Sha256.lean").read_text(encoding="utf-8")
    block = re.search(r"def examples.*?\n(.*?)\] do\n", text, re.S).group(1)
    block = re.sub(r"\\\n\s*", "", block)  # a text written over two lines
    found = re.findall(r'\("[^"]*", (?:"([^"]*)"|String\.ofList \(List\.replicate (\d+) \'a\'\)),\s*"([0-9a-f]{64})"\)',
                       block)
    assert len(found) == 5
    for message, count, digest in found:
        assert hashlib.sha256((message or "a" * int(count or 0)).encode()).hexdigest() == digest
