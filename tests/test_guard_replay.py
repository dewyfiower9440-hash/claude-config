"""tests/guard_replay.py: the same inputs against the guard at a base revision and here.

python -I tests/test_guard_replay.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(errors="backslashreplace")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("guard_replay", HERE / "guard_replay.py")
assert _spec and _spec.loader
gr = importlib.util.module_from_spec(_spec)
sys.modules["guard_replay"] = gr
_spec.loader.exec_module(gr)

fails = 0


def check(name: str, got: object, want: object) -> None:
    global fails
    ok = got == want
    fails += not ok
    print(
        ("OK  " if ok else "FAIL"),
        name,
        "->",
        repr(got)[:200],
        "" if ok else f"(want {want!r})",
    )


# ---------------------------------------------------------------- pure
LINES = [
    '{"tool": "Bash", "command": "git status"}',
    "",
    "# a comment",
    '{"tool": "Bash", "command": "kill -0 1", "agent": "code-reviewer"}',
    "not json",
    '{"tool": "Bash"}',
    '{"tool": "Read", "input": {"file_path": "a.py"}}',
]
cases, errors = gr.load_cases("\n".join(LINES))
check(
    "R1 cases: one JSON object per line; blank lines and # comments skipped; a line that "
    "is no object or has neither command nor input is an error with its line number",
    (
        [c.label for c in cases],
        [c.agent for c in cases],
        [n for n, _ in errors],
    ),
    (
        ["git status", "kill -0 1", "Read a.py"],
        [None, "code-reviewer", None],
        [5, 6],
    ),
)
check(
    "R2 the payload a case gives the guard: tool, input, cwd, and the agent when named",
    (
        gr.payload(cases[0], "C:/dev/p"),
        gr.payload(cases[1], "C:/dev/p")["agent_type"],
        gr.payload(cases[2], "C:/dev/p")["tool_input"],
    ),
    (
        {
            "tool_name": "Bash",
            "tool_input": {"command": "git status"},
            "cwd": "C:/dev/p",
        },
        "code-reviewer",
        {"file_path": "a.py"},
    ),
)
check(
    "R3 a change is named by direction: opened (refused or asked before, allowed now), "
    "closed (allowed before, refused or asked now), other; the same verdict is no change",
    [
        gr.change("deny", "allow"),
        gr.change("ask", "allow"),
        gr.change("allow", "deny"),
        gr.change("allow", "ask"),
        gr.change("ask", "deny"),
        gr.change("deny", "deny"),
        gr.change("error", "allow"),  # the base failed: an allow now may be an opening
        gr.change("allow", "error"),
    ],
    ["opened", "opened", "closed", "closed", "other", None, "opened", "other"],
)
check(
    "R4 a guard's answer: exit 2 is deny, an ask decision on stdout is ask, else allow",
    [
        gr.verdict(2, ""),
        gr.verdict(
            0,
            json.dumps({"hookSpecificOutput": {"permissionDecision": "ask"}}),
        ),
        gr.verdict(0, ""),
        gr.verdict(1, "garbage"),
    ],
    ["deny", "ask", "allow", "error"],
)

# ---------------------------------------------------------------- end to end
TMP_ROOT = Path(os.environ.get("GATE_TMP_ROOT") or HERE)
CASES = TMP_ROOT / "_tmp_guard_replay_cases.jsonl"
E2E_LINES = [
    '{"tool": "Bash", "command": "git status"}',
    '{"tool": "Bash", "command": "cat .env"}',
    '{"tool": "Bash", "command": "git commit -h", "agent": "code-reviewer"}',
]
CASES.write_text(
    "\n".join(E2E_LINES) + "\n",
    encoding="utf-8",
)
run = subprocess.run(
    [sys.executable, "-I", str(HERE / "guard_replay.py"), "--base", "HEAD", str(CASES)],
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    check=False,
    timeout=300,
)
CASES.unlink()
check(
    "R5 against HEAD: every case replayed on both sides, no change, exit 0",
    (
        run.returncode,
        "replayed 3" in run.stdout,
        "opened 0" in run.stdout,
        "closed 0" in run.stdout,
    ),
    (0, True, True, True),
)
bad = subprocess.run(
    [
        sys.executable,
        "-I",
        str(HERE / "guard_replay.py"),
        "--base",
        "no-such-rev",
        str(HERE / "guard_replay.py"),
    ],
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    check=False,
    timeout=120,
)
check("R6 a revision git does not know: exit 2", bad.returncode, 2)
dash = subprocess.run(
    [
        sys.executable,
        "-I",
        str(HERE / "guard_replay.py"),
        "--base=--output=x",
        str(HERE / "guard_replay.py"),
    ],
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    check=False,
    timeout=120,
)
check(
    "R7 a revision that looks like an option is refused before git sees it: exit 2",
    (dash.returncode, (HERE.parent / "x").exists()),
    (2, False),
)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
