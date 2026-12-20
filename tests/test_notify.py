"""linux-port: the notification a long turn or a prompt for attention shows.

    python -I tests/test_notify.py

Windows: a toast through PowerShell (unchanged). Elsewhere: `notify-send` when the desktop
has one; on a machine without it (a server over SSH) nothing is shown and nothing fails.
Only the command is built here; nothing is shown on this machine.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.stdout.reconfigure(errors="backslashreplace")
HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import notify

fails = 0


def check(name: str, got: object, want: object) -> None:
    global fails
    ok = got == want
    fails += not ok
    print(
        ("OK  " if ok else "FAIL"),
        name,
        "->",
        repr(got)[:120],
        "" if ok else f"(want {want!r})",
    )


check(
    "N-T1 Windows: PowerShell shows the toast",
    (notify.toast_command("t", "b", "nt", lambda _n: None) or [""])[0],
    "powershell",
)
check(
    "N-T2 elsewhere with notify-send: title and body as their own arguments",
    notify.toast_command(
        "작업 끝", "$(rm -rf ~) 'x'", "posix", lambda n: f"/usr/bin/{n}"
    ),
    [
        "/usr/bin/notify-send",
        "--app-name=Claude Code",
        "--",
        "작업 끝",
        "$(rm -rf ~) 'x'",
    ],
)
check(
    "N-T3 elsewhere without notify-send: no command (nothing shown, no error)",
    notify.toast_command("t", "b", "posix", lambda _n: None),
    None,
)
print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
