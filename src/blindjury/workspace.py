"""Private copies of the user's folder, so that agents never work on the original."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Heavy folders that tools rebuild by themselves, and blindjury's own output.
SKIP_DIRS = {
    "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox",
    "blindjury-runs",
}


def _is_junction(entry: os.DirEntry[str]) -> bool:
    if sys.platform != "win32":
        return False
    return entry.stat(follow_symlinks=False).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT


def copy_tree(source: Path, target: Path, exclude: tuple[Path, ...] = ()) -> list[str]:
    """Copy a folder and return the notes about what was left out."""
    notes: list[str] = []
    excluded = {os.path.normcase(str(p.resolve())) for p in exclude}

    def walk(src: Path, dst: Path) -> None:
        dst.mkdir(parents=True, exist_ok=True)
        with os.scandir(src) as entries:
            for entry in entries:
                path, copy = Path(entry.path), dst / entry.name
                shown = path.relative_to(source).as_posix()
                if entry.is_symlink() or _is_junction(entry):
                    # A link could lead an agent back to the original files.
                    notes.append(f"link not copied: {shown}")
                elif entry.is_dir(follow_symlinks=False):
                    if entry.name in SKIP_DIRS:
                        continue
                    if os.path.normcase(str(path.resolve())) not in excluded:
                        walk(path, copy)
                elif entry.name == ".git":
                    # In worktrees and submodules .git is a file pointing at the original repository.
                    notes.append(f"git link not copied: {shown}")
                elif entry.is_file(follow_symlinks=False):
                    shutil.copy2(path, copy)

    walk(source, target)
    return notes


def fingerprint(folder: Path, exclude: tuple[Path, ...] = ()) -> dict[str, tuple[int, int]]:
    """Size and modification time of every file, to notice changes in the original folder."""
    found: dict[str, tuple[int, int]] = {}
    excluded = {os.path.normcase(str(p.resolve())) for p in exclude}
    for root, dirs, files in os.walk(folder):
        dirs[:] = [
            d for d in dirs
            if d not in SKIP_DIRS and d != ".git" and os.path.normcase(str(Path(root, d).resolve())) not in excluded
        ]
        for name in files:
            path = Path(root, name)
            try:
                info = path.lstat()
            except OSError:
                continue
            found[path.relative_to(folder).as_posix()] = (info.st_size, info.st_mtime_ns)
    return found


def changed_files(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def new_private_dir() -> Path:
    """A folder far from the run and from the original. It separates the agents; it is not a sandbox."""
    return Path(tempfile.mkdtemp(prefix="bj-"))


def remove_tree(folder: Path, wait: float = 0) -> bool:
    """Delete a folder, read-only files included (git objects are read-only on Windows).

    On Windows a file stays locked while a program has it open, and a process an agent left behind
    can hold one for a few seconds after the agent ended: `wait` keeps trying for that long.
    """

    def retry(function: Callable[..., Any], path: str, _error: object) -> None:
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            function(path)
        except OSError:
            pass

    deadline = time.monotonic() + wait
    while True:
        if sys.version_info >= (3, 12):
            shutil.rmtree(folder, onexc=retry)
        else:
            shutil.rmtree(folder, onerror=retry)
        if not folder.exists():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)
