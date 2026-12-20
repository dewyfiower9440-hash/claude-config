"""linux-port: settings.json rendered for a machine (its hook interpreter and home).

    python -I tests/test_render_settings.py

The repository's settings.json is rendered into a temp file only; the live one is never
written.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(errors="backslashreplace")
HERE = Path(__file__).resolve().parent
HOOKS = HERE.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import render_settings as rs

fails = 0


def check(name: str, got: object, want: object) -> None:
    global fails
    ok = got == want
    fails += not ok
    print(
        ("OK  " if ok else "FAIL"),
        name,
        "->",
        repr(got)[:140],
        "" if ok else f"(want {want!r})",
    )


SOURCE = json.loads((HERE.parent / "settings.json").read_text(encoding="utf-8"))
LINUX_PY = "/home/u/.local/share/uv/python/cpython-3.13-linux-x86_64-gnu/bin/python3.13"
WIN_PY = (
    "C:/Users/u/AppData/Roaming/uv/python/cpython-3.13.5-windows-x86_64-none/python.exe"
)


def commands(settings: dict) -> list[str]:
    return [
        h["command"]
        for groups in settings["hooks"].values()
        for group in groups
        for h in group["hooks"]
    ]


linux = rs.render(SOURCE, "linux", LINUX_PY, "/home/u/.claude")
lc = commands(linux)
hook_lines = [c for c in lc if " -I " in c and "/hooks/" in c]
check(
    "R-T1 every Python hook runs on the given interpreter from the given home",
    (
        len(hook_lines)
        == len([c for c in commands(SOURCE) if "/hooks/" in c and " -I " in c]),
        all(c.startswith(f"{LINUX_PY} -I /home/u/.claude/hooks/") for c in hook_lines),
    ),
    (True, True),
)
check(
    "R-T2 no Windows path or PowerShell is left in a hook command",
    [c for c in lc if "C:/" in c or "powershell" in c.lower() or ".exe" in c],
    [],
)
check_cmd = [c for c in lc if "hook interpreter missing" in c]
check(
    "R-T3 the SessionStart interpreter check is a POSIX shell test of the same interpreter",
    (
        len(check_cmd),
        check_cmd[0].startswith(f"test -x {shlex.quote(LINUX_PY)} ||")
        if check_cmd
        else None,
    ),
    (1, True),
)
probe = subprocess.run(
    ["sh", "-c", rs.missing_check("linux", "/nonexistent/python3")],
    capture_output=True, text=True, check=False,
)  # fmt: skip
check(
    "R-T4 ... which warns for a missing interpreter and exits 0",
    (probe.returncode, "WARNING: hook interpreter missing" in probe.stdout),
    (0, True),
)
quiet = subprocess.run(
    ["sh", "-c", rs.missing_check("linux", sys.executable)],
    capture_output=True, text=True, check=False,
)  # fmt: skip
check(
    "R-T4 ... and says nothing when it is there",
    (quiet.returncode, quiet.stdout),
    (0, ""),
)
env_text = "\n".join(linux["autoMode"]["environment"])
check(
    "R-T5 the auto-mode environment names the Linux projects folder, not C:\\dev",
    ("C:\\" in env_text, "~/dev/tools" in env_text),
    (False, True),
)
check(
    "R-T6 everything else is kept (permissions, env, plugins, matchers)",
    (
        linux["permissions"] == SOURCE["permissions"],
        linux["env"] == SOURCE["env"],
        [g.get("matcher") for gs in linux["hooks"].values() for g in gs]
        == [g.get("matcher") for gs in SOURCE["hooks"].values() for g in gs],
    ),
    (True, True, True),
)
back = rs.render(linux, "windows", WIN_PY, "C:/Users/u/.claude")
check(
    "R-T7 rendered back for Windows: the hooks run from the Windows home, the check is PowerShell",
    (
        all(c.startswith(f"{WIN_PY} -I C:/Users/u/.claude/hooks/") for c in commands(back) if "/hooks/" in c and " -I " in c),
        sum("powershell -NoProfile" in c for c in commands(back)),
    ),
    (True, 1),
)  # fmt: skip
out = Path(tempfile.mkdtemp(prefix="render-")) / "settings.json"
cli = subprocess.run(
    [sys.executable, "-I", str(HOOKS / "render_settings.py"), "--platform", "linux",
     "--python", LINUX_PY, "--home", "/home/u/.claude", "--out", str(out)],
    capture_output=True, text=True, check=False,
)  # fmt: skip
check(
    "R-T8 the command line writes the rendering to --out (UTF-8, LF, ends with a newline)",
    (cli.returncode, json.loads(out.read_text(encoding="utf-8")) == linux, out.read_bytes().endswith(b"}\n"), b"\r\n" in out.read_bytes()),
    (0, True, True, False),
)  # fmt: skip
print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
