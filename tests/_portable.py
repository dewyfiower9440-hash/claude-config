"""Platform helpers for the tests: a directory link and a byte lock that work on Windows
(junction, msvcrt) and on Linux (symlink, flock). Not a test module (no `test_` prefix)."""

from __future__ import annotations

import os
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

WINDOWS = os.name == "nt"
# The projects folder: C:/dev on Windows, ~/dev elsewhere (CLAUDE_PROJECTS_ROOT overrides both).
DEV_ROOT = Path(
    os.environ.get("CLAUDE_PROJECTS_ROOT")
    or ("C:/dev" if WINDOWS else str(Path.home() / "dev"))
)


def link_dir(link: Path, target: Path) -> None:
    """A directory link: a junction on Windows (no privilege needed), a symlink elsewhere."""
    if WINDOWS:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        os.symlink(target, link, target_is_directory=True)


def unlink_dir(link: Path) -> None:
    """Remove a link made by `link_dir` without following it; a missing link is no error."""
    if not os.path.lexists(link):
        return
    if WINDOWS:
        os.rmdir(link)
    else:
        os.unlink(link)


def lock_byte(fd: int) -> None:
    """Take the exclusive non-blocking lock the hooks take (raises OSError if held)."""
    if WINDOWS:
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock_byte(fd: int) -> None:
    if WINDOWS:
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


# The same lock as source text, for `python -I -c` child processes.
LOCK_SOURCE = (
    "import os\n"
    "def lock_byte(fd):\n"
    "    if os.name == 'nt':\n"
    "        import msvcrt\n"
    "        os.lseek(fd, 0, os.SEEK_SET)\n"
    "        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)\n"
    "    else:\n"
    "        import fcntl\n"
    "        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
)


@contextmanager
def replace_fails(path: Path, windows: str = "open") -> Iterator[None]:
    """For the block, replacing or moving `path` (os.replace) fails. Windows: the file is
    held open (`windows="open"`) or made read-only (`"readonly"`). Elsewhere its folder
    refuses changes: read-only for an ordinary user; for root, which ignores permissions,
    the immutable attribute (`chattr +i`, also on tmpfs)."""
    if WINDOWS:
        if windows == "open":
            with open(path, "rb"):
                yield
            return
        mode = path.stat().st_mode
        os.chmod(path, stat.S_IREAD)
        try:
            yield
        finally:
            os.chmod(path, mode)
        return
    folder = path.parent
    if os.geteuid() == 0:
        subprocess.run(["chattr", "+i", str(folder)], check=True)
        try:
            yield
        finally:
            subprocess.run(["chattr", "-i", str(folder)], check=True)
        return
    mode = folder.stat().st_mode
    os.chmod(folder, stat.S_IREAD | stat.S_IEXEC)
    try:
        yield
    finally:
        os.chmod(folder, mode)


def python_shim(folder: Path, name: str, script: Path) -> Path:
    """A program `name` in `folder` that runs `python -I script <args>`: a `.cmd` file on
    Windows, an executable shell script elsewhere. Returns the file."""
    import shlex
    import sys

    if WINDOWS:
        shim = folder / f"{name}.cmd"
        shim.write_text(f'@echo off\r\n"{sys.executable}" -I "{script}" %*\r\n')
        return shim
    shim = folder / name
    shim.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(str(script))} "$@"\n'
    )
    shim.chmod(0o755)
    return shim


def wp(path: str) -> str:
    """A Windows path literal of a test case as the same path on this platform: unchanged on
    Windows; elsewhere without its drive letter and with forward slashes."""
    if WINDOWS:
        return path
    import re

    return re.sub(r"^[A-Za-z]:", "", path).replace("\\", "/")
