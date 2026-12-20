"""settings.json for a machine: its hook interpreter, its ~/.claude, its shell (linux-port).

    python -I hooks/render_settings.py --platform linux|windows --python PATH --home DIR
        [--source settings.json] [--out FILE]

Rewrites what differs between machines and keeps everything else:
- every Python hook command `<python> -I <home>/hooks/<name>.py ...`;
- the SessionStart check that warns when the hook interpreter is missing (a POSIX shell
  test on Linux, PowerShell on Windows);
- the projects folder named in the auto-mode environment (C:\\dev on Windows, ~/dev).
Without --out it prints the result. It never writes the live settings by itself: --out is
always named.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Literal

Platform = Literal["linux", "windows"]
MISSING_MARK = "hook interpreter missing"
_HOOK_COMMAND = re.compile(r"^\S+ -I \S+[\\/]hooks[\\/](?P<rest>\S+\.py(?: .*)?)$")


def missing_check(platform: Platform, python: str) -> str:
    """The SessionStart command that warns (exit 0) when the hook interpreter is missing."""
    text = (
        f"[harness] WARNING: {MISSING_MARK} ({python}). All Python hooks (guard, "
        "discipline, format_lint, notify, session_context) are silently disabled. Tell the "
        "user and fix the interpreter path in ~/.claude/settings.json (uv python list "
        "--only-installed; then hooks/render_settings.py)."
    )
    if platform == "linux":
        return f"test -x {shlex.quote(python)} || echo {shlex.quote(text)}"
    ps_text = text.replace("'", "''")
    return (
        'powershell -NoProfile -NonInteractive -Command "if (-not (Test-Path -LiteralPath '
        f"'{python}')) {{ '{ps_text}' }}\""
    )


# The projects folder as the auto-mode environment spells it.
_DEV_SPELLINGS: dict[Platform, list[tuple[str, str]]] = {
    "linux": [
        ("C:\\ itself is not a git repository", "/ itself is not a git repository"),
        ("C:\\dev\\", "~/dev/"),
    ],
    "windows": [
        ("/ itself is not a git repository", "C:\\ itself is not a git repository"),
        ("~/dev/", "C:\\dev\\"),
    ],
}


def render(
    settings: dict[str, Any], platform: Platform, python: str, home: str
) -> dict[str, Any]:
    out = copy.deepcopy(settings)
    home = home.rstrip("/\\")
    for groups in out.get("hooks", {}).values():
        for group in groups:
            for hook in group.get("hooks", []):
                command = hook.get("command")
                if not isinstance(command, str):
                    continue
                if MISSING_MARK in command:
                    hook["command"] = missing_check(platform, python)
                    continue
                m = _HOOK_COMMAND.match(command)
                if m:
                    hook["command"] = f"{python} -I {home}/hooks/{m.group('rest')}"
    env = out.get("autoMode", {}).get("environment")
    if isinstance(env, list):
        lines: list[Any] = []
        for line in env:
            if isinstance(line, str):
                for old, new in _DEV_SPELLINGS[platform]:
                    line = line.replace(old, new)
            lines.append(line)
        out["autoMode"]["environment"] = lines
    return out


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--platform", choices=["linux", "windows"], required=True)
    parser.add_argument(
        "--python", required=True, help="the hook interpreter (absolute)"
    )
    parser.add_argument("--home", required=True, help="the live ~/.claude (absolute)")
    parser.add_argument(
        "--source",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "settings.json",
    )
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    platform: Platform = "linux" if args.platform == "linux" else "windows"
    source = json.loads(args.source.read_text(encoding="utf-8"))
    text = (
        json.dumps(
            render(source, platform, args.python, args.home),
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    if args.out is None:
        sys.stdout.write(text)
    else:
        args.out.write_bytes(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
