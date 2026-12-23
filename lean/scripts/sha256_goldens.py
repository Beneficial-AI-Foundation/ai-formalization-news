"""Write the golden of the Lean tests on SHA-256 from Python, the oracle:

    python lean/scripts/sha256_goldens.py [--check]

- tests/fixtures/lean/sha256.txt: `sha256<TAB>HEX<TAB>DIGEST`, a message's bytes in hex and what
  `hashlib.sha256` gives for it, for one message of each length from 1 to 130 bytes. Every remainder
  of a length by 64 is there at least twice, so the padding starts at each place it can, with the
  message's length in the same block and in one more.

The file is the same on any Python. `--check` writes nothing and exits 1 if it differs or is missing
(the test suite runs it).
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import generated_files  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"
LENGTHS = range(1, 131)


def lines() -> list[str]:
    # Neighbouring bytes differ, and so do the messages from their first byte on.
    messages = [bytes((7 * n + 151 * i) % 256 for i in range(n)) for n in LENGTHS]
    return [f"sha256\t{m.hex()}\t{hashlib.sha256(m).hexdigest()}" for m in messages]


def contents() -> dict[str, bytes]:
    return {"sha256.txt": "".join(line + "\n" for line in lines()).encode("ascii")}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python lean/scripts/sha256_goldens.py [--check]", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)  # the other goldens are there too
    if remove:
        print(f"sha256_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"sha256_goldens: missing or stale: {', '.join(stale)} (run python lean/scripts/sha256_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
