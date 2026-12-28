"""How gen_tables.py, goldens.py, text_goldens.py and quoting_goldens.py write their files and look for
differences (D60).

A write never goes through a link and never leaves half a file: `save` refuses, before it writes
anything, a folder or a file's place taken by anything else, and puts each file in place whole. A
comparison opens regular files of the names it expects and nothing else.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path


def kind(path: Path) -> str | None:
    """What is at `path` itself, a link not followed, or None when nothing is."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(mode):
        return "a link"
    if stat.S_ISDIR(mode):
        return "a folder"
    return "a file" if stat.S_ISREG(mode) else "a special file"


def _need_folder(folder: Path) -> None:
    """`folder` is a folder or missing, and nothing above it is a link. The scripts give a path below
    their own, resolved; nothing else may change the tree meanwhile."""
    for path in (*reversed(folder.parents), folder):
        if kind(path) not in (None, "a folder"):
            raise SystemExit(f"{path} is {kind(path)}, not a folder: nothing was read or written")


def save(folder: Path, files: dict[str, bytes]) -> None:
    """Write `files` in `folder`, each to a temporary file there that then takes its place."""
    _need_folder(folder)
    for name in files:
        if kind(folder / name) not in (None, "a file"):
            raise SystemExit(f"{folder / name} is {kind(folder / name)}, not a file: nothing was written")
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        handle, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=folder)
        try:
            with os.fdopen(handle, "wb") as f:
                f.write(data)
                os.fchmod(f.fileno(), 0o644)  # mkstemp makes it private
            os.replace(temporary, folder / name)
        except BaseException:
            os.unlink(temporary)
            raise


def differences(folder: Path, files: dict[str, bytes], *, alone: bool) -> tuple[list[str], list[str]]:
    """The names of `files` that are missing from `folder` or hold something else, and the entries to
    remove: whatever is not a file at one of the names, and, when `files` should be `alone` in the
    folder, any other entry. Entries to remove are not opened."""
    _need_folder(folder)
    names = sorted(os.listdir(folder)) if kind(folder) else []
    remove = [f"{name} ({kind(folder / name)})" for name in names
              if (kind(folder / name) != "a file" if name in files else alone)]
    stale = [name for name, data in files.items()
             if kind(folder / name) != "a file" or (folder / name).read_bytes() != data]
    return stale, remove
