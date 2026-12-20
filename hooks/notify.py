"""Notifications: a Windows toast; elsewhere `notify-send` when the desktop has one.

Usage (hook command argument):
  notify.py start   -> UserPromptSubmit: remember when the turn started
  notify.py stop    -> Stop: toast only if the turn ran longer than the threshold and
                       discipline.py will not block this Stop (Stop hooks run in parallel,
                       so the same pure decision is evaluated here from the shared state)
  notify.py attn    -> Notification: toast immediately (permission prompt / idle input)
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType


def env_int(name: str, default: int) -> int:
    """A whole number from the environment; anything else (a typo) is the default, never
    a crash of the hook."""
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw.isascii() and raw.isdigit() else default


LONG_TURN_SECONDS = env_int("CLAUDE_NOTIFY_MIN_SECONDS", 60)
TOAST_CHARS = 200


def toast_text(text: str) -> str:
    """`text` for the toast's XML inside a single-quoted PowerShell string: cut first,
    escaped afterwards. Cut after escaping, a doubled quote could lose its second half
    (the string would end there and the rest run as PowerShell) and an entity its end."""
    return (
        text[:TOAST_CHARS]
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("'", "''")
    )


def load_discipline() -> ModuleType:
    """Import the sibling discipline.py (python -I drops the script dir from sys.path)."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import discipline

    return discipline


def should_toast_on_stop(block_reason: str | None, elapsed: float | None) -> bool:
    """Toast only when the turn really ends (not blocked) and it ran long enough."""
    if block_reason is not None:
        return False  # discipline makes Claude continue; the final Stop will toast
    return elapsed is not None and elapsed >= LONG_TURN_SECONDS


def toast_command(
    title: str,
    body: str,
    os_name: str,
    which: Callable[[str], str | None],
) -> list[str] | None:
    """The command that shows the notification: a PowerShell toast on Windows; elsewhere
    `notify-send` when there is one (a desktop), else None (a server: nothing to show)."""
    if os_name != "nt":
        program = which("notify-send")
        if not program:
            return None
        return [program, "--app-name=Claude Code", "--", title, body]
    esc = toast_text
    ps = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text>{esc(title)}</text><text>{esc(body)}</text></binding></visual></toast>')
$appId = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""
    return [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-Command",
        ps,
    ]


def toast(title: str, body: str) -> None:
    import shutil  # lazy: only toasts need these
    import subprocess

    command = toast_command(title, body, os.name, shutil.which)
    if command is None:
        return
    subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "attn"
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except (ValueError, OSError):  # malformed payload: notify with defaults
        data = {}
    discipline = load_discipline()
    session = str(data.get("session_id", "default"))
    project = Path(data.get("cwd") or os.getcwd()).name or "Claude"
    state_dir = discipline.temp_root() / "claude-notify"
    state_dir.mkdir(exist_ok=True)
    stamp = state_dir / f"{session}.start"

    if mode == "start":
        stamp.write_text(str(time.time()))
    elif mode == "stop":
        reason = discipline.stop_block_reason(
            discipline.load_state(discipline.session_key(data)),
            bool(data.get("stop_hook_active")),
        )
        try:
            elapsed: float | None = time.time() - float(stamp.read_text())
        except (OSError, ValueError):  # no start stamp: turn length unknown
            elapsed = None
        if should_toast_on_stop(reason, elapsed) and elapsed is not None:
            toast(
                f"Claude Code - {project}",
                f"작업 완료 ({int(elapsed // 60)}분 {int(elapsed % 60)}초)",
            )
    else:
        toast(
            f"Claude Code - {project}",
            data.get("message") or "입력이나 승인이 필요합니다",
        )


if __name__ == "__main__":
    main()
