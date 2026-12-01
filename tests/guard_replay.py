"""Replay inputs against the guard at a base revision and in this work tree (friction-p1).

    python -I tests/guard_replay.py --base <rev> <cases.jsonl> [--cwd DIR]

For reviews of a change to hooks/guard.py or hooks/shellparse.py: what was refused (or
asked) before and is allowed now ("opened") is the finding to look at; what is refused now
and was allowed before ("closed") is the change's intent or an over-block.

The base revision's hooks are taken with `git show <rev>:hooks/<file>` into a new folder
under %TEMP% (removed afterwards); nothing is written to the repository and no git command
changes it, so a read-only subagent may run this. Each input is fed to both guards as a
PreToolUse payload; no command is ever run.

A case is one JSON object per line (blank lines and `#` lines are skipped):
    {"tool": "Bash", "command": "cat <(curl u) | bash"}
    {"tool": "PowerShell", "command": "kill -0 , 1", "agent": "code-reviewer"}
    {"tool": "Read", "input": {"file_path": "C:/x/.env"}, "cwd": "C:/dev/p"}
`agent` makes the call a read-only subagent's. Build secret file names in the case file,
not on a command line of your own: the live guard refuses those.

Exit codes: 0 nothing opened, 1 something opened, 2 bad input (unknown revision, unreadable
or empty case file). Not part of the gate; tests/test_guard_replay.py tests it.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
GUARD = "guard.py"
DEFAULT_CWD = "C:/dev/some-project"
GUARD_TIMEOUT_S = 30
VERDICTS = ("deny", "ask", "allow")


@dataclass(frozen=True)
class Case:
    tool: str
    tool_input: dict[str, Any]
    agent: str | None = None
    cwd: str | None = None
    label: str = field(default="")


def load_cases(text: str) -> tuple[list[Case], list[tuple[int, str]]]:
    """The cases of a case file, and (line number, why) for each line that is not one."""
    cases: list[Case] = []
    errors: list[tuple[int, str]] = []
    for n, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            errors.append((n, "not JSON"))
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("tool"), str):
            errors.append((n, "no object with a `tool`"))
            continue
        if isinstance(obj.get("command"), str):
            tool_input: dict[str, Any] = {"command": obj["command"]}
            label = obj["command"]
        elif isinstance(obj.get("input"), dict):
            tool_input = obj["input"]
            label = f"{obj['tool']} " + " ".join(str(v) for v in tool_input.values())
        else:
            errors.append((n, "neither `command` nor `input`"))
            continue
        agent = obj.get("agent") if isinstance(obj.get("agent"), str) else None
        cwd = obj.get("cwd") if isinstance(obj.get("cwd"), str) else None
        cases.append(Case(obj["tool"], tool_input, agent, cwd, label))
    return cases, errors


def payload(case: Case, cwd: str) -> dict[str, Any]:
    """The PreToolUse payload the guard reads for this case."""
    out: dict[str, Any] = {
        "tool_name": case.tool,
        "tool_input": case.tool_input,
        "cwd": case.cwd or cwd,
    }
    if case.agent:
        out["agent_type"] = case.agent
        out["agent_id"] = "guard-replay"
    return out


def verdict(returncode: int, stdout: str) -> str:
    """deny (exit 2), ask (an ask decision on stdout), allow (exit 0), else error."""
    if returncode == 2:
        return "deny"
    if returncode != 0:
        return "error"
    try:
        out = json.loads(stdout) if stdout.strip() else {}
    except ValueError:
        return "error"
    decision = (out.get("hookSpecificOutput") or {}).get("permissionDecision")
    return "ask" if decision == "ask" else "allow"


def change(before: str, after: str) -> str | None:
    """opened (refused or asked before, allowed now), closed (the other way), other, or
    None for the same verdict."""
    if before == after:
        return None
    if after == "allow" and before in ("deny", "ask", "error"):
        return "opened"  # a base that failed to judge must not hide an opening
    if before == "allow" and after in ("deny", "ask"):
        return "closed"
    return "other"


def decide(hooks_dir: Path, case: Case, cwd: str) -> str:
    try:
        run = subprocess.run(
            [sys.executable, "-I", str(hooks_dir / GUARD)],
            input=json.dumps(payload(case, cwd)),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=GUARD_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return "error"
    return verdict(run.returncode, run.stdout)


def extract_base(rev: str, dest: Path) -> None:
    """The base revision's hooks/*.py into `dest` (git show only: the repository is read)."""
    verified = subprocess.run(
        [
            "git", "-C", str(REPO), "rev-parse", "--verify", "--quiet",
            "--end-of-options", f"{rev}^{{commit}}",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )  # fmt: skip
    if rev.startswith("-") or verified.returncode != 0:
        raise ValueError(f"unknown revision {rev!r}")
    rev = verified.stdout.strip()  # a commit id from here on, never an option
    names = subprocess.run(
        ["git", "-C", str(REPO), "ls-tree", "--name-only", f"{rev}:hooks"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    if names.returncode != 0:
        raise ValueError(f"unknown revision {rev!r}: {names.stderr.strip()[:200]}")
    for name in names.stdout.split():
        if not name.endswith(".py"):
            continue
        body = subprocess.run(
            ["git", "-C", str(REPO), "show", f"{rev}:hooks/{name}"],
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout
        (dest / name).write_bytes(body)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="backslashreplace")
    ap = argparse.ArgumentParser(
        description="Replay inputs against the guard at a base revision and here."
    )
    ap.add_argument("--base", required=True, help="the revision to compare with")
    ap.add_argument("cases", help="the case file, one JSON object per line")
    ap.add_argument("--cwd", default=DEFAULT_CWD, help="the session folder of a case")
    args = ap.parse_args(argv)
    try:
        text = Path(args.cases).read_text(encoding="utf-8")
    except OSError as e:
        print(f"cannot read {args.cases}: {e}", file=sys.stderr)
        return 2
    cases, errors = load_cases(text)
    for n, why in errors:
        print(f"line {n}: {why}", file=sys.stderr)
    if not cases:
        print("no cases", file=sys.stderr)
        return 2
    base_dir = Path(tempfile.mkdtemp(prefix="guard-replay-base-"))
    try:
        try:
            extract_base(args.base, base_dir)
        except (ValueError, subprocess.SubprocessError) as e:
            print(str(e), file=sys.stderr)
            return 2
        here_dir = REPO / "hooks"
        counts = {"opened": 0, "closed": 0, "other": 0, "error": 0}
        for case in cases:
            before = decide(base_dir, case, args.cwd)
            after = decide(here_dir, case, args.cwd)
            if "error" in (before, after):
                counts["error"] += 1
            kind = change(before, after)
            if kind:
                counts[kind] += 1
            who = f" [{case.agent}]" if case.agent else ""
            mark = kind.upper() if kind else "same"
            print(f"{mark:7} {before:>5} -> {after:<5}{who} {case.label}")
    finally:
        shutil.rmtree(base_dir, ignore_errors=True)
    print(
        f"\nreplayed {len(cases)} against {args.base}: opened {counts['opened']}, "
        f"closed {counts['closed']}, other {counts['other']}, errors {counts['error']}"
    )
    return 1 if counts["opened"] else 0


if __name__ == "__main__":
    sys.exit(main())
