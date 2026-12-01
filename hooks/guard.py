"""PreToolUse guard: blocks destructive shell commands and access to secrets, keeps the
read-only subagents read-only, keeps the approval folders from being read through the shell,
and asks before a command ends processes.

Exit code 2 blocks the tool call; stderr is shown to Claude as the reason. A question to the
user is a PreToolUse permissionDecision of "ask" on stdout.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import sys
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from shellparse import SimpleCommand

# python -I drops the script dir; os.path instead of pathlib keeps this hook's startup fast
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

Dialect = Literal["bash", "powershell"]

# ---------------------------------------------------------------- secrets
SECRET_PATH_PATTERNS = [
    r"(^|[\\/])\.env(\.[^\\/]*)?$",  # .env, .env.local ... (examples allowed below)
    r"(^|[\\/])\.credentials\.json$",
    r"(^|[\\/])Migration_Secrets([\\/]|$)",
    r"\.(pem|key|pfx|p12|ppk|kdbx)$",
    r"(^|[\\/])id_(rsa|ed25519|ecdsa|dsa)$",
    r"(^|[\\/])\.ssh[\\/]",
    r"(^|[\\/])\.aws[\\/]credentials$",
    r"(^|[\\/])\.git-credentials$",
    r"(^|[\\/])\.netrc$",
    r"(^|[\\/])secrets?\.(json|ya?ml|toml)$",
    # discipline's signed plan approvals and their HMAC key: hooks only, never tools
    r"(^|[\\/])\.claude[\\/]discipline([\\/]|$)",
]
SECRET_ALLOW = [r"\.env\.(example|sample|template)$", r"\.pub$"]

# Commands that dump secret material even without touching a file path.
SECRET_COMMANDS = [
    r"\bgh\s+auth\s+token\b",
    r"\bcmdkey\s+/list\b",
    r"Get-StoredCredential",
    r"GetNetworkCredential\(\)\.Password",
    r"\bkeyring\s+get\b",
    r"\bprintenv\b|\benv\s*$|Get-ChildItem\s+env:|\bgci\s+env:|\bls\s+env:",
]

# ---------------------------------------------------------------- destructive
DANGEROUS = [
    (
        r"\brm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*r[a-zA-Z]*f?[a-zA-Z]*\s+(/|~|\$HOME|/c/?|[A-Za-z]:[\\/]?)(\s|$|\*)",
        "recursive delete of a root or home directory",
    ),
    (r"\brm\s+-[a-zA-Z]*\s+.*--no-preserve-root", "rm --no-preserve-root"),
    (
        r"Remove-Item\b.*-Recurse.*\s['\"]?([A-Za-z]:[\\/]?|~|\$env:USERPROFILE|\$HOME)['\"]?(\s|$)",
        "recursive delete of a drive root or home directory",
    ),
    (
        r"Remove-Item\b.*\s['\"]?([A-Za-z]:[\\/]?|~|\$env:USERPROFILE|\$HOME)['\"]?\s.*-Recurse",
        "recursive delete of a drive root or home directory",
    ),
    (
        r"\b(rd|rmdir)\s+/s\b.*\s[A-Za-z]:[\\/]?(\s|$)",
        "recursive delete of a drive root",
    ),
    (r"\bdel\s+/[sqf].*\s[A-Za-z]:[\\/]\*?(\s|$)", "mass delete on a drive root"),
    (r"\bformat(\.com)?\s+[A-Za-z]:", "disk format"),
    (
        r"\b(Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition|Set-Partition)\b",
        "disk/partition operation",
    ),
    (r"\bdiskpart\b", "diskpart"),
    (r"\bmkfs(\.\w+)?\b|\bdd\s+.*of=/dev/", "raw disk write"),
    (r"\bgit\s+push\b.*(--force\b|-f\b|--force-with-lease\b|\s\+\w)", "force push"),
    (
        r"\bgit\s+reset\s+--hard\b",
        "git reset --hard (discards work; ask the user first)",
    ),
    (
        r"\bgit\s+clean\s+-[a-zA-Z]*f",
        "git clean -f (deletes untracked files; ask the user first)",
    ),
    (r"\bgit\s+filter-(branch|repo)\b", "history rewrite"),
    (r"\b(shutdown|Stop-Computer|Restart-Computer)\b", "shutdown/restart"),
    (
        r"\bbcdedit\b|\breg\s+delete\s+HKLM\b|Remove-Item\s+.*HKLM:",
        "boot/registry system change",
    ),
    (r"\bvssadmin\s+delete\b|\bwbadmin\s+delete\b", "backup/shadow copy deletion"),
    (r"\bcipher\s+/w\b|\bsdelete\b", "secure wipe"),
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "fork bomb"),
    (
        r"\b(curl|wget|iwr|Invoke-WebRequest|irm|Invoke-RestMethod)\b[^|]*\|\s*(ba|z)?sh\b",
        "pipe from internet to shell",
    ),
    (
        r"\b(iwr|Invoke-WebRequest|irm|Invoke-RestMethod)\b.*\|\s*(iex|Invoke-Expression)\b",
        "pipe from internet to iex",
    ),
    (
        r"\bdocker\s+system\s+prune\b.*(-a|--all).*--volumes|\bdocker\s+volume\s+prune\b",
        "docker volume wipe",
    ),
    (r"\bDROP\s+(DATABASE|SCHEMA)\b", "DROP DATABASE/SCHEMA"),
]


def block(reason: str) -> None:
    print(
        f"BLOCKED by guard hook: {reason}. If this is really intended, ask the user to run it themselves.",
        file=sys.stderr,
    )
    sys.exit(2)


def ask(reason: str) -> None:
    """Hand the decision to the user (PreToolUse permissionDecision "ask")."""
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "ask",
                    "permissionDecisionReason": f"guard hook: {reason}. Confirm that this "
                    "is what you want.",
                }
            }
        )
    )
    sys.exit(0)


def block_secret(token: str, reason: str) -> None:
    """Refuse a secret-file hit. The protected folders (~/.claude/discipline, state) are in
    SECRET_PATH_PATTERNS too, but are refused under their own reason, so the message says
    what the folder is (guard-false-positives 1)."""
    if _STATE_NAME.search(token):
        block(PROTECTED_REASON.format(path=token))
    block(reason)


def is_secret_path(path: str) -> bool:
    p = path.replace("\\", "/")
    if any(re.search(a, p, re.IGNORECASE) for a in SECRET_ALLOW):
        return False
    return any(re.search(s, p, re.IGNORECASE) for s in SECRET_PATH_PATTERNS)


# Search commands: their pattern argument is a content regex, not a file, so a pattern such
# as '.env' must not count as touching a secret file. Every other argument is still checked.
SEARCH_HEADS = {
    "grep",
    "egrep",
    "fgrep",
    "rg",
    "ag",
    "ack",
    "findstr",
    "select-string",
    "sls",
}
PATTERN_FLAGS = {"-e", "--regexp", "-pattern"}
VALUE_FLAGS = {  # flags whose next token is a value, never the positional pattern
    "-A", "-B", "-C", "-m", "--max-count", "-g", "--glob", "-t", "--type", "-T",
    "--type-not", "-f", "--file", "-j", "--threads",
    "-path", "-literalpath", "-include", "-exclude", "-encoding", "-context",
}  # fmt: skip


def search_patterns(tokens: list[str]) -> set[int]:
    """Indexes of the pattern arguments when `tokens` is a grep-like command, else empty."""
    if not tokens:
        return set()
    head = tokens[0].lower().removesuffix(".exe")
    start = 1
    if head == "git" and len(tokens) > 1 and tokens[1] == "grep":
        start = 2
    elif head not in SEARCH_HEADS:
        return set()
    ps = head in ("select-string", "sls")
    found: set[int] = set()
    positional_open = True
    expect: str | None = None
    for i in range(start, len(tokens)):
        tok = tokens[i]
        if expect == "pattern":
            found.add(i)
            expect = None
        elif expect == "value":
            expect = None
        elif tok == "--":
            break  # everything after is a file operand
        elif tok.startswith("-") and len(tok) > 1:
            name, eq, _ = tok.partition("=")
            key = name.lower() if ps or name.startswith("--") else name
            if key in PATTERN_FLAGS or (ps and key == "-pattern"):
                positional_open = False
                if eq:
                    found.add(i)  # --regexp=PATTERN in one token
                else:
                    expect = "pattern"
            elif key in VALUE_FLAGS and not eq:
                expect = "value"
        elif positional_open:
            found.add(i)
            positional_open = False
    return found


def split_segment(segment: str) -> list[str]:
    import shlex  # lazy: only shell commands need it

    try:
        return shlex.split(
            segment, posix=False
        )  # posix=False keeps Windows backslashes
    except ValueError:  # unbalanced quotes: fall back to checking the raw text
        return [segment]


def tokens_look_secret(command: str) -> str | None:
    for segment in re.split(r"\|\|?|&&?|;|\n", command):
        tokens = split_segment(segment)
        skip = search_patterns(tokens)
        checked = " ".join(t for i, t in enumerate(tokens) if i not in skip)
        for tok in re.split(r"[\s'\"<>|;&()=,]+", checked):
            if tok and is_secret_path(tok):
                return tok
    return None


def staged_secrets(cwd: str | None = None) -> list[str]:
    """Staged files that look like secrets, in the repository the commit runs in (`cwd`:
    the session's folder after the command's own `cd`s, not the hook process's folder)."""
    import subprocess  # lazy: only `git commit` checks need it (~20 ms import)

    try:
        out = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            cwd=cwd if cwd and os.path.isdir(cwd) else None,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [f for f in out.stdout.splitlines() if is_secret_path(f)]


def _git_folder(args: list[str], cwd: str) -> str:
    """Where a git command runs: `cwd`, or what its `-C <path>` options lead to."""
    from verification import _resolve

    folder = cwd
    for k, a in enumerate(args[:-1]):
        if a == "-C":
            folder = _resolve(folder, args[k + 1])
    return folder


def legacy_check(cmd: str) -> None:
    """Whole-string checks; used only when the command cannot be parsed (conservative)."""
    for pattern, reason in DANGEROUS:
        if re.search(pattern, cmd, re.IGNORECASE):
            block(reason)
    for pattern in SECRET_COMMANDS:
        if re.search(pattern, cmd, re.IGNORECASE):
            block("command would print secrets or credentials")
    hit = tokens_look_secret(cmd)
    if hit:
        block_secret(hit, f"command touches a secret file ({hit})")
    if re.search(r"\bgit\s+add\b.*(\s-f\b|--force)", cmd):
        block("git add --force can stage ignored secret files")
    if re.search(r"\bgit\s+commit\b", cmd):
        leaked = staged_secrets()
        if leaked:
            block(f"staged files look like secrets: {', '.join(leaked)} (unstage them)")


# ---------------------------------------------------------------- parsed checks
# Rules matched (re.match, anchored) against one simple command rendered as
# "<program> <args...>" after quote removal, so text inside another command's
# arguments (a commit message, an echo) can no longer trigger them.
COMMAND_RULES = [
    (
        r"rm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*r[a-zA-Z]*f?[a-zA-Z]*\s+(--\s+)?(/|~|\$HOME|/c/?|[A-Za-z]:[\\/]?)(\s|$|\*)",
        "recursive delete of a root or home directory",
    ),
    (r"rm\s+.*--no-preserve-root", "rm --no-preserve-root"),
    (
        r"(remove-item|ri)\b.*-recurse.*\s([A-Za-z]:[\\/]?|~|\$env:USERPROFILE|\$HOME)(\s|$)",
        "recursive delete of a drive root or home directory",
    ),
    (
        r"(remove-item|ri)\b.*\s([A-Za-z]:[\\/]?|~|\$env:USERPROFILE|\$HOME)\s.*-recurse",
        "recursive delete of a drive root or home directory",
    ),
    (r"(rd|rmdir)\s+/s\b.*\s[A-Za-z]:[\\/]?(\s|$)", "recursive delete of a drive root"),
    (r"(del|erase)\s+/[sqf].*\s[A-Za-z]:[\\/]\*?(\s|$)", "mass delete on a drive root"),
    (r"format\s+[A-Za-z]:", "disk format"),
    (
        r"(format-volume|clear-disk|initialize-disk|remove-partition|set-partition)\b",
        "disk/partition operation",
    ),
    (r"diskpart\b", "diskpart"),
    (r"mkfs(\.\w+)?\b|dd\s+.*of=/dev/", "raw disk write"),
    (r"git\s+push\b.*(\s--force\b|\s-f\b|\s--force-with-lease\b|\s\+\S)", "force push"),
    (
        r"git\s+reset\b.*\s--hard\b",
        "git reset --hard (discards work; ask the user first)",
    ),
    (
        r"git\s+clean\b.*\s-[a-zA-Z]*f",
        "git clean -f (deletes untracked files; ask the user first)",
    ),
    (r"git\s+filter-(branch|repo)\b", "history rewrite"),
    (r"(shutdown|stop-computer|restart-computer)\b", "shutdown/restart"),
    (
        r"bcdedit\b|reg\s+delete\s+HKLM\b|(remove-item|ri)\s+.*HKLM:",
        "boot/registry system change",
    ),
    (r"(vssadmin|wbadmin)\s+delete\b", "backup/shadow copy deletion"),
    (r"cipher\s+/w\b|sdelete\b", "secure wipe"),
    (
        r"docker\s+system\s+prune\b.*(-a|--all).*--volumes|docker\s+volume\s+prune\b",
        "docker volume wipe",
    ),
]
# Still matched against the whole raw text: SQL and .NET calls live inside arguments.
LINE_RULES = [
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "fork bomb"),
    (r"\bDROP\s+(DATABASE|SCHEMA)\b", "DROP DATABASE/SCHEMA"),
    (
        r"Get-StoredCredential|GetNetworkCredential\(\)\.Password",
        "command would print secrets or credentials",
    ),
]
DOWNLOADERS = {"curl", "wget", "iwr", "invoke-webrequest", "irm", "invoke-restmethod"}
POSIX_SHELLS = {"sh", "bash", "zsh", "dash"}
PS_HOSTS = {"powershell", "pwsh"}
INTERPRETERS = (
    POSIX_SHELLS | PS_HOSTS | {"python", "python3", "py", "node", "ruby", "perl", "cmd"}
)
DATA_ARG_PROGRAMS = {
    "echo",
    "printf",
    "write-output",
    "write-host",
    "write-information",
    "write-verbose",
}
REDIRECTS = {">", ">>", ">|", ">&", "&>", "<"}
GIT_GLOBAL_WITH_VALUE = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--exec-path",
}
MAX_DEPTH = 4


def git_subcommand(args: list[str]) -> list[str]:
    """Drop git's global options (`git -C repo push` -> `push`)."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in GIT_GLOBAL_WITH_VALUE else 1
    return args[i:]


# git queries that can name a file but never print its content: sub-command -> (flags
# allowed as they are, prefixes of `--flag=value` forms, flags that take the next word).
# An allow-list: any other flag (-p, -S, -G, -L, --cc, --word-diff, --output, ...) keeps
# the ordinary secret-file check.
GIT_NAME_QUERIES: dict[str, tuple[set[str], tuple[str, ...], set[str]]] = {
    "log": (
        {
            "--all",
            "--oneline",
            "--follow",
            "--name-only",
            "--name-status",
            "--stat",
            "--reverse",
            "--no-merges",
            "--full-history",
        },
        (
            "--diff-filter=",
            "--format=",
            "--pretty=",
            "--date=",
            "--since=",
            "--until=",
            "--after=",
            "--before=",
            "--max-count=",
        ),
        {"-n"},
    ),
    "ls-files": (
        {
            "--error-unmatch",
            "-c",
            "--cached",
            "-o",
            "--others",
            "-i",
            "--ignored",
            "--exclude-standard",
            "-z",
        },
        (),
        set(),
    ),
    "check-ignore": (
        {"-v", "--verbose", "-q", "--quiet", "-n", "--non-matching", "--no-index"},
        (),
        set(),
    ),
}


# What may read a names-only git listing through a pipe, and with which options: these
# print parts of the names and never open them. Not `xargs cat`, a shell, and not every
# option of the filters either: GNU `sort`/`wc --files0-from=-` open the names they read,
# `sort -o`/`--compress-program` write or run (final review and audit, 2026-11-27).
# program -> (flag letters that take no value, flags that take the next word, positionals)
NAME_FILTERS: dict[str, tuple[str, set[str], int]] = {
    "head": ("qv", {"-n", "-c"}, 0),
    "tail": ("qv", {"-n", "-c"}, 0),
    "wc": ("lwcm", set(), 0),
    "sort": ("urnfb", set(), 0),
    "uniq": ("cudi", set(), 0),
    "grep": ("civEFnwxoqh", {"-e", "-m"}, 1),  # one pattern, no file operand
    "cut": ("", {"-d", "-f", "-c"}, 0),
}


def name_filter_ok(program: str, args: list[str]) -> bool:
    """Whether `program args` only cuts down the names it reads (NAME_FILTERS)."""
    spec = NAME_FILTERS.get(program)
    if spec is None:
        return False
    letters, valued, positionals = spec
    if "-e" in valued and any(a.startswith("-e") for a in args):
        positionals = (
            0  # `grep -e P FILE`, `grep -eP FILE`: a plain word there is a file
        )
    k = 0
    while k < len(args):
        a = args[k]
        if a in valued:
            k += 2
            continue
        if any(a.startswith(v) and len(a) > len(v) for v in valued):
            pass  # `-n3`, `-d,`, `-f1`: the value attached
        elif re.fullmatch(r"-\d+", a) and program in ("head", "tail"):
            pass  # `head -3`
        elif re.fullmatch(r"-[A-Za-z]+", a) and set(a[1:]) <= set(letters):
            pass
        elif not a.startswith("-") and positionals > 0:
            positionals -= 1
        else:
            return False
        k += 1
    return True


def _downstream(
    commands: Sequence[SimpleCommand], index: int
) -> list[tuple[str, list[str]]] | None:
    """The stages commands[index]'s output is piped through, as (program, args), in order;
    None when a stage has a substitution in it (its nested commands come just before it)."""
    from shellparse import program_and_args

    out: list[tuple[str, list[str]]] = []
    j = index
    while commands[j].op_after in ("|", "|&"):
        j += 1
        if j >= len(commands) or commands[j].nested:
            return None
        program, args = program_and_args(commands[j])
        if len(commands[j].words) != len(args) + 1:
            # a wrapper, keyword or VAR= the parser stripped: `xargs head` hands the
            # names to head as files (re-audit, 2026-11-27)
            return None
        out.append((program, args))
    return out


def git_names_only(
    cmd: object,
    args: list[str],
    downstream: list[tuple[str, list[str]]] | None = None,
) -> bool:
    """True for one plain `git log` / `git ls-files` / `git check-ignore` whose arguments
    may name a secret file without the command being able to print it: git called directly
    (no VAR=value prefix, no wrapper), no global option but `-C <dir>`, only allow-listed
    flags, nothing substituted or redirected, not nested, and its output piped on only
    through name filters (`downstream`, as _downstream gives it; see name_filter_ok). A
    piped `--format`/`--pretty` is not a list of names: its text is the caller's."""
    words = getattr(cmd, "words", None) or []
    piped = getattr(cmd, "op_after", None) in ("|", "|&")
    if piped and (
        not downstream
        or not all(name_filter_ok(p, a) for p, a in downstream)
        or any(a.startswith(("--format", "--pretty")) for a in args)
    ):
        return False
    if (
        getattr(cmd, "nested", True)
        or getattr(cmd, "heredoc", None) is not None
        or len(words) != len(args) + 1
        or any(re.search(r"[<>$`]", a) or a in REDIRECTS for a in args)
    ):
        return False
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] != "-C" or i + 1 >= len(args):
            return False
        i += 2
    sub = args[i:]
    if not sub or sub[0] not in GIT_NAME_QUERIES:
        return False
    exact, prefixes, valued = GIT_NAME_QUERIES[sub[0]]
    j = 1
    while j < len(sub):
        a = sub[j]
        if a == "--":
            # only paths follow; a `rev:path` word there is still not a plain name
            return not any(":" in rest for rest in sub[j + 1 :])
        if not a.startswith("-") and ":" in a:
            return False  # `rev:path`: left to the ordinary check
        if a.startswith("-"):
            if a in valued and sub[0] == "log":
                if j + 1 >= len(sub) or not sub[j + 1].isdigit():
                    return False
                j += 1
            elif not (
                a in exact
                or a.startswith(prefixes)
                or (sub[0] == "log" and re.fullmatch(r"-\d+", a))
            ):
                return False
        j += 1
    return True


def message_value_indexes(program: str, args: list[str]) -> set[int]:
    """Argument indexes that are free text (commit messages, PR bodies, echo output)."""
    if program in DATA_ARG_PROGRAMS:
        return {
            i
            for i, a in enumerate(args)
            if a not in REDIRECTS and (i == 0 or args[i - 1] not in REDIRECTS)
        }
    data: set[int] = set()
    if program == "git":
        sub = git_subcommand(args)
        offset = len(args) - len(sub)
        if sub[:1] in (["commit"], ["tag"]):
            for j in range(1, len(sub)):
                a = sub[j]
                if a == "--":
                    break
                if a in ("-m", "--message") or (
                    re.fullmatch(r"-[a-zA-Z]*m", a) and not a.startswith("--")
                ):
                    data.add(offset + j + 1)
                elif a.startswith("--message=") or (re.fullmatch(r"-m.+", a)):
                    data.add(offset + j)
    elif program == "gh" and args[:1] and args[0] in ("pr", "issue", "release"):
        for j, a in enumerate(args):
            if a in ("--title", "-t", "--body", "-b", "--notes", "-n"):
                data.add(j + 1)
            elif re.match(r"--(title|body|notes)=", a):
                data.add(j)
    return data


def nested_scripts(program: str, args: list[str]) -> list[tuple[str, Dialect]]:
    """Command strings another shell will execute: `bash -c X`, `powershell -Command X`, ..."""
    import base64

    if program in POSIX_SHELLS:
        for j, a in enumerate(args):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", a) and j + 1 < len(args):
                return [(args[j + 1], "bash")]
        return []
    if program in PS_HOSTS:
        for j, a in enumerate(args):
            low = a.lower()
            if low in ("-command", "-c", "-com", "-comm", "-comma", "-comman"):
                return [(" ".join(args[j + 1 :]), "powershell")]
            if low in ("-encodedcommand", "-enc", "-e", "-ec") and j + 1 < len(args):
                try:
                    return [
                        (
                            base64.b64decode(args[j + 1]).decode("utf-16-le"),
                            "powershell",
                        )
                    ]
                except ValueError:  # undecodable payload: treat as hostile
                    block("unreadable -EncodedCommand payload")
            if not a.startswith("-"):
                return [
                    (" ".join(args[j:]), "powershell")
                ]  # `powershell "Remove-Item ..."`
        return []
    if program == "cmd":
        for j, a in enumerate(args):
            # `//c` is how Git Bash spells it (MSYS turns a lone `/c` into C:\)
            if a.lower() in ("/c", "/k", "//c", "//k"):
                # guard-b15 4: read as PowerShell, which is nearer to cmd (a backslash is
                # not an escape, `/s` stays a switch); as Bash, `rd /s /q C:\dev` lost the
                # backslash and named no folder the guard knew
                return [(" ".join(args[j + 1 :]), "powershell")]
        return []
    if program == "eval":
        return [(" ".join(args), "bash")]
    if program in ("iex", "invoke-expression") and args:
        return [(" ".join(args), "powershell")]
    return []


def check_secret_command(program: str, args: list[str], first_word: str) -> None:
    lowered = [a.lower() for a in args]
    words = [program, *(_basename(a) for a in args)]
    if (
        (program == "gh" and lowered[:2] == ["auth", "token"])
        # `gh auth status --show-token` / `-t` prints the token like `gh auth token`
        or (
            program == "gh"
            and lowered[:2] == ["auth", "status"]
            and any(a in ("--show-token", "-t") for a in lowered)
        )
        # `git credential fill|get` asks the helper for a stored password and prints it
        or (
            program == "git"
            and git_subcommand(args)[:1] == ["credential"]
            and any(a in ("fill", "get") for a in git_subcommand(args)[1:2])
        )
        or (program == "cmdkey" and "/list" in lowered)
        # `keyring get`, also as `python -m keyring get`, `uv run keyring get`
        or any(
            a == "keyring" and words[k + 1] == "get" for k, a in enumerate(words[:-1])
        )
        or program == "printenv"
        or (program in ("env", "") and _basename(first_word) == "env")
        or (
            program in ("get-childitem", "gci", "ls", "dir")
            and any(a.startswith("env:") for a in lowered)
        )
    ):
        block("command would print secrets or credentials")


def _basename(word: str) -> str:
    from shellparse import SimpleCommand, program_and_args

    return program_and_args(SimpleCommand(words=[word]))[0]


# ---------------------------------------------------------------- devenv-fix-m
# Who runs the tool call and where. A subagent's tool calls reach this hook with its
# agent_type (the hooks of settings.json run for subagents as for the main session).
_ctx: dict[str, str | None] = {"agent": None, "cwd": None}
_asks: list[str] = []  # questions for the user; a block anywhere in the command wins

# Subagents whose definitions say "read-only". Their definitions have no edit tool; this
# makes the shell follow (2026-11-18: a reviewer killed every grep on the machine by name).
READ_ONLY_AGENTS = {
    "code-reviewer",
    "result-verifier",
    "security-auditor",
    "test-runner",
}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_ONLY_REASON = (
    "the read-only subagent ({agent}) may not {what}; say so in your report and leave it "
    "to the main session"
)
KILLERS = {"kill", "pkill", "killall", "taskkill", "tskill", "stop-process", "spps"}
# guard-b15 6: an allow-list. The deny-list before it missed checkout-index, read-tree,
# update-ref, reflog expire, and any alias set on the line (`-c alias.z=!… z`): a
# subcommand the list does not know writes until shown otherwise.
GIT_READS = {
    "blame", "cat-file", "check-attr", "check-ignore", "count-objects", "describe",
    "diff", "diff-index", "diff-tree", "for-each-ref", "grep", "help", "log", "ls-files",
    "ls-remote", "ls-tree", "merge-base", "name-rev", "rev-list", "rev-parse", "shortlog",
    "show", "show-ref", "status", "var", "version", "whatchanged", "fsck", "range-diff",
    "cherry",
}  # fmt: skip
GIT_SCOPE_FLAGS = {"--global", "--local", "--system", "--worktree"}  # `config` scopes
# Built-in subcommands that write: an alias cannot take their names, so `git <one> -h`
# is git's own usage text. Not `submodule`: a script in git-core (git 2.55), so with
# `--exec-path` elsewhere an alias of that name runs instead.
GIT_BUILTINS = {
    "add", "am", "apply", "bisect", "branch", "checkout", "cherry-pick", "clean", "clone",
    "commit", "config", "fetch", "gc", "init", "merge", "mv", "notes", "prune", "pull",
    "push", "rebase", "reflog", "remote", "reset", "restore", "revert", "rm", "stash",
    "switch", "tag", "worktree",
}  # fmt: skip
GIT_READ_FORMS = {  # subcommands that write unless used in one of these read forms
    "branch": {"", "-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--remotes",
               "--show-current", "--contains", "--merged", "--no-merged"},
    "stash": {"list", "show"},
    "tag": {"", "-l", "--list", "-n", "--contains"},
    "worktree": {"list"},
    "remote": {"", "-v", "show", "get-url"},
    "config": {"--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin"},
    "submodule": {"status", "summary"},
    "notes": {"", "list", "show"},
    "reflog": {"", "show"},
}  # fmt: skip


def read_only_agent() -> str | None:
    agent = _ctx["agent"]
    return agent if agent in READ_ONLY_AGENTS else None


def ends_processes(program: str, args: list[str], dialect: Dialect = "bash") -> bool:
    if program == "kill" and dialect == "bash":
        # signal 0 only checks that the process exists; only plain process ids may follow
        # (`kill -0 -s 9 1` sends 9). In PowerShell `kill` is Stop-Process: no signal 0.
        pids = (
            args[1:]
            if args[:1] == ["-0"]
            else args[2:]
            if args[:2] == ["-s", "0"]
            else None
        )
        if pids and all(p.isdigit() for p in pids):
            return False
    if program in KILLERS:
        return True
    low = [a.lower() for a in args]
    return (
        program == "wmic"
        and "process" in low
        and any(a in ("delete", "terminate") or "terminate" in a for a in low)
    )


def git_writes(sub: list[str]) -> bool:
    """True when the git subcommand (as git_subcommand gives it) changes the repository."""
    if not sub:
        return False
    head, rest = sub[0], sub[1:]
    if rest == ["-h"] and head in GIT_BUILTINS:
        # `git commit -h`: a built-in prints its usage text. Not `--help` (it starts the
        # configured viewer, `man.<tool>.cmd`), not an alias (`git z -h` runs `!cmd -h`).
        return False
    if any(a == "--output" or a.startswith("--output=") for a in rest):
        return True  # `git diff --output=x.patch`: a reading subcommand writing a file
    forms = GIT_READ_FORMS.get(head)
    if forms is None:
        return head not in GIT_READS
    if head == "config":
        rest = [a for a in rest if a not in GIT_SCOPE_FLAGS]  # `config --global --list`
        if len(rest) == 1 and "." in rest[0] and not rest[0].startswith("-"):
            # `git config core.autocrlf`: one key and no value reads it. A key has a dot;
            # the subcommands (`edit`, `list`, `set`, ... since git 2.46) have none.
            return False
    first = rest[0] if rest else ""
    if first.startswith("-") and head == "reflog":
        first = ""  # `git reflog -5` shows
    if first not in forms:
        return True
    # `git branch --list x` reads; `git branch -l` followed by nothing else reads too
    return head == "branch" and any(
        a in ("-d", "-D", "-m", "-M", "-c", "-C", "-f", "--delete", "--move", "--copy")
        for a in rest
    )


# Programs that write files without a target on the command line (a formatter, an
# installer, a downloader, a folder maker): what a read-only subagent may not run. The
# check forms (`--check`, `--diff`) read only.
# Options of a runner (`uv run --with ruff ruff format`) that take a value: skipped on the
# way to the program the runner runs.
RUNNER_VALUED = {
    "--with", "--with-requirements", "--with-editable", "--python", "-p", "--extra",
    "--group", "--only-group", "--package", "--project", "--directory", "--env-file",
    "--index", "--find-links", "-w", "--filter", "-C", "--prefix", "--workspace",
    "--spec", "--from",
}  # fmt: skip
PACKAGE_COMMANDS = {  # the runners' own verbs that are not a program they run
    "run", "test", "start", "build", "lint", "dev", "list", "ls", "why", "outdated",
    "audit", "licenses", "view", "info", "config", "env", "store", "exec", "dlx",
    "create", "init", "publish", "pack", "login", "logout", "whoami", "version",
}  # fmt: skip


def _inner_command(args: list[str], start: int) -> tuple[str, list[str]] | None:
    """The program a runner runs, found after the runner's own options from args[start:]."""
    k = start
    while k < len(args):
        if args[k].startswith("-"):
            k += 2 if args[k] in RUNNER_VALUED else 1
            continue
        return _basename(args[k]), args[k + 1 :]
    return None


def _run_by(
    program: str, args: list[str], plain: list[str]
) -> tuple[str, list[str]] | None:
    """What a runner (`uv run`, `uvx`, `npx`, `pnpm exec`, `pnpm <bin>`, `python -m`) runs,
    or None when the command is not a runner's."""
    if program in ("uvx", "npx"):
        return _inner_command(args, 0)
    if program in ("uv", "pipx", "poetry") and plain[:1] == ["run"]:
        return _inner_command(args, args.index("run") + 1)
    if program == "uv" and plain[:2] == ["tool", "run"]:
        return _inner_command(args, args.index("run") + 1)
    if program in ("pnpm", "npm", "yarn") and plain:
        if plain[0] == "exec":
            return _inner_command(args, args.index("exec") + 1)
        if plain[0].lower() not in PACKAGE_WRITES[program] | PACKAGE_COMMANDS:
            return _inner_command(args, args.index(plain[0]))  # `pnpm prettier --write`
    if program in ("python", "python3", "py") and "-m" in args:
        return _inner_command(args, args.index("-m") + 1)  # `python -m pip install`
    return None


PACKAGE_WRITES = {
    "uv": {"sync", "add", "remove", "lock", "pip", "python", "venv", "init", "build", "publish", "cache"},
    "pnpm": {"install", "i", "add", "remove", "rm", "uninstall", "update", "up", "ci", "dlx", "link", "prune", "rebuild", "store"},
    "npm": {"install", "i", "add", "remove", "rm", "uninstall", "update", "up", "ci", "link", "prune", "rebuild", "cache"},
    "yarn": {"install", "add", "remove", "up", "upgrade", "link", "cache"},
    "pip": {"install", "uninstall", "download", "cache"},
    "pipx": {"install", "uninstall", "upgrade", "inject"},
    "poetry": {"install", "add", "remove", "update", "lock", "build", "publish"},
    "cargo": {"build", "install", "update", "add", "remove", "fmt", "fix", "clean"},
    "go": {"build", "install", "get", "mod", "fmt", "generate", "clean"},
}  # fmt: skip
FETCHERS = {"iwr", "invoke-webrequest", "irm", "invoke-restmethod"}
# (mkdir, touch, New-Item and ln name what they make: shellwrites sees them as writes)


def hidden_writer(program: str, args: list[str]) -> str | None:
    """Why this command writes files it does not name as a target (None when it does not)."""
    low = [a.lower() for a in args]
    plain = [a for a in args if not a.startswith("-")]
    inner = _run_by(program, args, plain)
    if inner is not None:
        return hidden_writer(*inner)  # the program the runner runs decides
    if program == "uv" and plain[:1] == ["tool"]:
        verb = plain[1].lower() if len(plain) > 1 else ""
        return (
            f"uv tool {verb}"
            if verb in ("install", "uninstall", "upgrade", "update-shell")
            else None
        )
    checks = {"--check", "--diff", "--check-only", "--dry-run"}
    if program == "ruff" and plain[:1] == ["format"] and not checks & set(low):
        return "ruff format"
    if (
        program == "ruff"
        and plain[:1] == ["check"]
        and {"--fix", "--unsafe-fixes", "--fix-only"} & set(low)
    ):
        return "ruff check --fix"
    if program in ("black", "isort", "autopep8", "yapf") and not checks & set(low):
        return program
    if (
        program in ("prettier", "biome")
        and {"--write", "-w", "format"} & set(low)
        and not checks & set(low)
    ):
        return f"{program} --write"
    if program == "eslint" and "--fix" in low:
        return "eslint --fix"
    if (
        program in PACKAGE_WRITES
        and plain
        and plain[0].lower() in PACKAGE_WRITES[program]
    ):
        return f"{program} {plain[0].lower()}"
    if program == "curl" and any(
        a in ("--output", "--remote-name", "--remote-name-all")
        or re.fullmatch(r"-[a-zA-Z]*[oO][a-zA-Z]*", a)
        for a in args
    ):
        return "curl -o"
    if program == "wget" and not any(
        a in ("-O-", "-qO-", "--output-document=-", "--spider")
        or re.fullmatch(r"-[a-zA-Z]*O-", a)
        or (a in ("-O", "--output-document") and args[k + 1 : k + 2] == ["-"])
        for k, a in enumerate(args)
    ):
        return "wget"
    if program in FETCHERS and any(a.startswith("-outf") for a in low):
        return f"{program} -OutFile"
    return None


# The folders of the approval store and of the session records. settings.json denies the
# Read tool for one of them; a shell command reads them all the same.
HOME_DIR = os.path.expanduser("~")
CLAUDE_HOME = os.path.join(HOME_DIR, ".claude")


def _temp_root() -> str:
    """The temp folder as discipline.py finds it (its temp_root), without importing it."""
    for var in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(var)
        if value and os.path.isdir(value):
            return value
    import tempfile  # fallback only; slow import

    return tempfile.gettempdir()


# The approval store, the hooks' records, and the session state the discipline hook keeps
# under the temp folder (what is unverified, which approval is active: devenv-final 14).
PROTECTED = [
    *(os.path.join(CLAUDE_HOME, name) for name in ("discipline", "state")),
    os.path.join(_temp_root(), "claude-discipline"),
]
PROTECTED_REASON = (
    "{path} is inside a protected folder of ~/.claude (discipline, state) or the hooks' "
    "session state under the temp folder: it is not read or written through a tool"
)
SWEEP_REASON = (
    "a recursive command starting at {root} walks through the protected folders of "
    "~/.claude (discipline, state) or the hooks' session state under the temp folder: "
    "start from a subfolder (hooks, tests, docs, ...) or use `git grep`"
)
_HOME_FORM = re.compile(
    r"^(~|\$HOME|\$\{HOME\}|%USERPROFILE%|\$env:USERPROFILE|\$\{env:USERPROFILE\}|\$env:HOME)"
    r"(?=$|[\\/])",
    re.IGNORECASE,
)
# The names a shell gives the temp folder (Git Bash's /tmp is the Windows temp folder).
# Without them the session state under it was protected under its literal path only.
_TEMP_FORM = re.compile(
    r"^(/tmp|\$TMPDIR|\$TEMP|\$TMP|\$\{TMPDIR\}|\$\{TEMP\}|\$\{TMP\}|%TEMP%|%TMP%"
    r"|\$env:TEMP|\$env:TMP|\$\{env:TEMP\}|\$\{env:TMP\})(?=$|[\\/])",
    re.IGNORECASE,
)
# The state folder by name, in a word whose start cannot be told (another variable).
_STATE_NAME = re.compile(
    r"(^|[\\/])(claude-discipline|\.claude[\\/](discipline|state))($|[\\/])",
    re.IGNORECASE,
)
# The current folder by the names a shell gives it (`rm -rf $PWD`, `cat ~+/.e*`); `$(pwd)`
# is substituted before the word is split (see _words).
_CWD_FORM = re.compile(
    r"^(\$PWD|\$\{PWD\}|\$env:PWD|\$\{env:PWD\}|%CD%|~\+)(?=$|[\\/])", re.IGNORECASE
)
# guard-b15: the profile folders a shell names by variable (`$env:APPDATA\..\..\.claude`),
# resolved from the environment like the home forms above.
_ENV_FORM = re.compile(
    r"^(?:\$env:|\$\{env:|\$\{|\$|%)(APPDATA|LOCALAPPDATA)[}%]?(?=$|[\\/])",
    re.IGNORECASE,
)


def _env_value(m: re.Match[str]) -> str:
    value = os.environ.get(m.group(1).upper())
    return value if value else m.group(0)  # unset: left as it is (then not a path)


# guard-b15 2: Bash expands `{a,b}` before anything else, so one word can name several
# paths (`~/.claude/{discipline,x}/key`). The innermost brace with a comma first; a brace
# without a comma is literal, as in Bash.
BRACE_LIMIT = 64


_SEQUENCE = re.compile(r"^(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])$")


def _sequence(body: str, limit: int) -> list[str] | None:
    """The words of a Bash sequence `x..y` (`{1..3}`, `{a..c}`, `{e..e}`), at most `limit`."""
    m = _SEQUENCE.match(body)
    if not m:
        return None
    lo, hi = m.group(1), m.group(2)
    if lo.lstrip("-").isdigit() != hi.lstrip("-").isdigit():
        return None
    if lo.lstrip("-").isdigit():
        a, b = int(lo), int(hi)
        step = 1 if a <= b else -1
        return [str(n) for n in itertools.islice(range(a, b + step, step), limit)]
    a, b = ord(lo), ord(hi)
    step = 1 if a <= b else -1
    return [chr(n) for n in itertools.islice(range(a, b + step, step), limit)]


def _first_brace(word: str, limit: int) -> tuple[int, list[str], int] | None:
    """(start, alternatives, end) of the leftmost brace Bash expands in `word`: `{a,b}`
    with a comma at its own level, or a sequence `{x..y}`; braces inside it are left as
    they are. One pass over the word (the closing review timed the earlier rescans at
    O(n^2) on a word of two thousand braces)."""
    stack: list[tuple[int, list[int]]] = []
    best: tuple[int, list[str], int] | None = None
    for i, c in enumerate(word):
        if c == "{":
            stack.append((i, []))
        elif c == "," and stack:
            stack[-1][1].append(i)
        elif c == "}" and stack:
            start, commas = stack.pop()
            if best is not None and best[0] < start:
                continue  # a brace further left already expands
            if commas:
                bounds = [start, *commas, i]
                alts = [word[a + 1 : b] for a, b in itertools.pairwise(bounds)]
            else:
                found = _sequence(word[start + 1 : i], limit)
                if found is None:
                    continue  # `{x}`: literal, as in Bash
                alts = found
            best = (start, alts, i)
    return best


def brace_alternatives(word: str, limit: int = BRACE_LIMIT) -> list[str]:
    """The words Bash makes of `word` by brace expansion (the word itself when it has no
    `{a,b}` or `{x..y}`), at most `limit` of them: the leftmost brace first, each
    alternative then expanded in turn (`{a,b{1,2}}` -> a, b1, b2)."""
    found = _first_brace(word, limit)
    if found is None:
        return [word]
    start, alts, end = found
    out: list[str] = []
    for alt in alts:
        rest = word[:start] + alt + word[end + 1 :]
        for expanded in brace_alternatives(rest, limit):
            out.append(expanded)
            if len(out) >= limit:
                return out
    return out


def _words(arg: str, dialect: Dialect, cwd: str) -> list[str]:
    """What the shell makes of one argument before the program sees it: `$(pwd)` is the
    current folder, a brace names several words."""
    if dialect != "bash":
        return [arg]
    arg = re.sub(r'"?\$\(pwd\)"?', lambda _m: cwd, arg)
    return brace_alternatives(arg) if "{" in arg else [arg]


# Programs whose plain-word arguments are files or folders. For any other program a word
# without a path separator (`state` inside a line of Python, a branch name, a subcommand) is
# not taken for a path: only words that look like one are.
FILE_PROGRAMS = {
    "cat", "ls", "dir", "type", "head", "tail", "less", "more", "wc", "cp", "mv", "rm",
    "rmdir", "find", "tree", "du", "tar", "zip", "7z", "7za", "stat", "file", "sort", "uniq",
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "findstr", "sed", "awk", "cut", "xxd",
    "strings", "od", "nl", "tac", "diff", "cmp", "xcopy", "robocopy", "start", "explorer",
    "notepad", "code", "get-content", "gc", "get-childitem", "gci", "get-item", "gi",
    "copy-item", "cpi", "copy", "move-item", "remove-item", "select-string", "sls",
    "test-path", "resolve-path", "get-filehash", "import-csv", "compress-archive",
    "cd", "pushd", "chdir", "set-location", "sl",
}  # fmt: skip
# Programs that print a file's name or metadata, never its content (guard-b15 3: `ls .env*`
# is not a read of .env).
LISTING_PROGRAMS = {"ls", "dir", "gci", "get-childitem", "test-path", "stat"}
# Search flags whose value is a filter over names, not a path the search walks (`rg -g`,
# `grep --include`). An include filter still selects files to read, so a secret file it
# names or matches is a read of it (closing review: `rg -g .env .` had passed); an exclude
# filter reads nothing. `-f`/`--file` reads a pattern file and is in neither set on purpose.
INCLUDE_FILTER_FLAGS = {
    "-g",
    "--glob",
    "--iglob",
    "-t",
    "--type",
    "--include",
    "-include",
}
EXCLUDE_FILTER_FLAGS = {"-T", "--type-not", "--exclude", "--exclude-dir", "-exclude"}
FILTER_FLAGS = INCLUDE_FILTER_FLAGS | EXCLUDE_FILTER_FLAGS
GLOB_MATCH_LIMIT = 200


def as_path(word: str, cwd: str, bare: bool = True) -> str | None:
    """The absolute path a command word names, or None when it names none that can be told
    (a flag, a variable, a URL). A glob counts as the folder it starts in. With `bare`
    false, a word that does not look like a path (no separator, no home form, not `.` or
    `..`) is not one."""
    from verification import _resolve

    text = word.strip("'\"")
    if not text or text.startswith("-") or "://" in text:
        return None
    looks = bool(_HOME_FORM.match(text)) or "/" in text or "\\" in text
    if not bare and not looks and text not in (".", ".."):
        return None
    text = _HOME_FORM.sub(lambda _m: HOME_DIR, text)
    text = _TEMP_FORM.sub(lambda _m: _temp_root(), text)
    text = _ENV_FORM.sub(_env_value, text)
    text = _CWD_FORM.sub(lambda _m: cwd, text)
    cut = re.search(r"[*?\[]", text)
    if cut:
        text = text[: cut.start()]
        text = text[: max(text.rfind("/"), text.rfind("\\")) + 1] or "."
    if re.search(r"[$%`]", text):
        return None
    try:
        return _resolve(cwd, text)
    except (ValueError, OSError):
        return None


def in_protected(path: str) -> bool:
    from verification import _inside

    return any(_inside(path, root) for root in PROTECTED)


def above_protected(path: str) -> bool:
    """True for a folder that holds a protected folder somewhere below it: ~/.claude and
    every folder above it, the temp folder (guard-b15: the session state is under it) and
    every folder above that."""
    from verification import _inside

    return any(_inside(root, path) for root in PROTECTED)


def glob_reaches_protected(word: str, cwd: str, walks: bool = True) -> bool | None:
    """For a word with a pattern in it (`*.py`, `s*`, `~/.claude/*`): whether the pattern
    can match the way down to a protected folder. None when the word has no pattern.
    `walks`: the word is where a command that walks a tree starts, so matching the first
    folder on the way is enough. Otherwise the word names files, and every part of the
    pattern must match the folder at its depth: `disc*/key` reaches ~/.claude/discipline
    from ~/.claude, while `/*/*.jsonl` (a file two levels below the root) does not reach
    C:\\Users\\<name>\\.claude\\state."""
    import fnmatch

    from verification import _inside, _resolve

    text = word.strip("'\"").rstrip(",")
    cut = re.search(r"[*?\[]", text)
    if not cut:
        return None
    split = max(text.rfind("/", 0, cut.start()), text.rfind("\\", 0, cut.start())) + 1
    folder = as_path(text[:split] or ".", cwd)
    parts = [p for p in re.split(r"[\\/]", text[split:]) if p]
    pattern = parts[0] if parts else "*"
    if folder is None:
        return False
    start = _resolve(folder, ".")
    if in_protected(start):
        return True  # the pattern starts inside a protected folder
    for root in PROTECTED:
        if not _inside(root, start) or os.path.normcase(root) == os.path.normcase(
            start
        ):
            continue  # this protected folder is not below the folder the pattern starts in
        down = [d.lower() for d in re.split(r"[\\/]", os.path.relpath(root, start))]
        if walks:
            if fnmatch.fnmatch(down[0], pattern.lower()):
                return True
            continue
        if "**" in parts[: len(down)]:
            return True  # any depth
        if len(parts) >= len(down) and all(
            fnmatch.fnmatch(d, p.lower()) for d, p in zip(down, parts, strict=False)
        ):
            return True
    return False


# devenv-final 19: a pattern is not a name, so `cat .en*` passed the name rules. Names a
# pattern is tried against (the secret files the rules above know by name); a pattern
# counts only when its literal characters make up a real part of the name it matches, so
# `*`, `*.json` or `s*` are not taken for an attempt on every secret there is.
SECRET_NAMES = (
    ".env", ".env.local", ".env.production", ".env.development", ".credentials.json",
    ".git-credentials", ".netrc", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "secrets.json", "secret.json", "secrets.yaml", "secrets.yml", "secrets.toml",
    "credentials", "Migration_Secrets",
)  # fmt: skip
GLOB_MIN_LITERALS = 3
# Share of the name the pattern spells out: `.en*` (3 of 4) and `id_*` (3 of 6) count,
# `*.json` (5 of the 12 of secrets.json) does not. A pattern that starts with a dot is
# rarer and counts sooner (`.git-c*`), but `.git*` is not an attempt on .git-credentials.
GLOB_MIN_SHARE = 0.5
GLOB_MIN_SHARE_DOT = 0.3


def expand_glob(
    word: str, cwd: str, dialect: Dialect, files_only: bool = True
) -> list[str] | None:
    """What a pattern word names where the command runs (absolute paths, at most
    GLOB_MATCH_LIMIT; by default files only: a folder a pattern matches is not read, and a
    bare `*` in a line of code matched the protected folders), judged by expanding it as
    the shell would: Bash matches a dot file only with a segment that starts with a dot,
    PowerShell always. None when the guard cannot see the folder the pattern starts in (a
    variable, a folder that is not there) or the pattern walks any depth (`**`): the caller
    falls back to the name rules."""
    import glob

    text = word.strip("'\"").rstrip(",")
    cut = re.search(r"[*?\[]", text)
    if not cut or "**" in text:
        return None
    split = max(text.rfind("/", 0, cut.start()), text.rfind("\\", 0, cut.start())) + 1
    folder = as_path(text[:split] or ".", cwd)
    if folder is None or not os.path.isdir(folder):
        return None
    pattern = text[split:]
    try:
        found = glob.glob(
            pattern, root_dir=folder, include_hidden=dialect == "powershell"
        )
    except (OSError, ValueError, re.error):
        return None
    paths = [os.path.join(folder, f) for f in found[:GLOB_MATCH_LIMIT]]
    return [p for p in paths if os.path.isfile(p)] if files_only else paths


def glob_reaches_secret(word: str, dot_free: bool = False) -> str | None:
    """The secret file name a pattern word (`.en*`, `./.e[n]v`, `id_*`) can match, or None.
    As in a shell, a pattern that does not start with a dot does not match a dot file,
    unless `dot_free` (a search's include filter: `--include='*.env'` selects .env). A
    dotted segment needs two literals (`.e*` is an attempt on .env), others three."""
    import fnmatch

    text = word.strip("'\"").rstrip(",")
    if not re.search(r"[*?\[]", text):
        return None
    for segment in re.split(r"[\\/]+", text):
        if not re.search(r"[*?\[]", segment):
            continue
        literals = len(re.sub(r"\[[^\]]*\]|[*?]", "", segment))
        if literals < (
            GLOB_MIN_LITERALS - 1 if segment.startswith(".") else GLOB_MIN_LITERALS
        ):
            continue
        for name in SECRET_NAMES:
            if name.startswith(".") and not segment.startswith(".") and not dot_free:
                continue
            share = GLOB_MIN_SHARE_DOT if name.startswith(".") else GLOB_MIN_SHARE
            if (
                literals >= share * len(name)
                and fnmatch.fnmatchcase(name.lower(), segment.lower())
                and not any(re.search(p, name, re.IGNORECASE) for p in SECRET_ALLOW)
            ):
                return name
    return None


SCRIPT_PROGRAMS = {"sed", "awk", "gawk", "perl"}  # their first plain word is a script
# The Python launchers, whose code (`python -c X`, a heredoc) Python's own tokenizer reads.
# Other interpreters' code is read as text: without a tokenizer, a string holding a shell
# command (`system("type c.key (x")`) cannot be told from a call (review of step 2).
PYTHONS = {"python", "python3", "py"}


def without_calls(code: str) -> str:
    """Python code with the dotted names it calls (`handoff.key(x)`) blanked out, for the
    secret-name check. Strings and comments are left as they are, so a path in a string
    (`open("c.key")`, `os.system("type c.key (x")`) and a name not called (`x = c.key`)
    stay; code the tokenizer cannot read is returned unchanged."""
    import io
    import tokenize

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, SyntaxError):
        return code
    starts = [
        0
    ]  # the same lines the tokenizer read (`splitlines` also splits at \r, \f)
    for line in io.StringIO(code).readlines():
        starts.append(starts[-1] + len(line))
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(tokens):
        j = i
        while (
            j + 2 < len(tokens)
            and tokens[j].type == tokenize.NAME
            and tokens[j + 1].exact_type == tokenize.DOT
            and tokens[j + 2].type == tokenize.NAME
        ):
            j += 2  # NAME (. NAME)+
        if j > i and j + 1 < len(tokens) and tokens[j + 1].exact_type == tokenize.LPAR:
            (r0, c0), (r1, c1) = tokens[i].start, tokens[j].end
            spans.append((starts[r0 - 1] + c0, starts[r1 - 1] + c1))
        i = max(j, i + 1)
    for a, b in reversed(spans):
        code = code[:a] + " " * (b - a) + code[b:]
    return code


def python_reads_code(args: list[str]) -> bool:
    """Whether Python reads its program from stdin (a heredoc is code): no `-c`, no `-m`,
    no script before a `-` or the end. With `python -c X <<E` or `python run.py <<E` the
    heredoc is the program's data (final review)."""
    k = 0
    while k < len(args):
        a = args[k]
        if a == "-":
            return True
        if a in ("-c", "-m", "--") or not a.startswith("-"):
            return False
        valued = a == "--check-hash-based-pycs" or re.fullmatch(r"-[A-Za-z0-9]*[WX]", a)
        if not valued and not a.startswith("--") and re.match(r"-[A-Za-z0-9]*?[cm]", a):
            # `-Ic`, `-mjson.tool`, `-cimport sys; …`: the code or module flag, its value
            # attached or not (a `c`/`m` inside an attached -W/-X value reads as one too:
            # the stricter way)
            return False
        k += 2 if valued else 1
    return True


def code_indexes(program: str, args: list[str]) -> set[int]:
    """The argument that is Python code on the command line (`python -I -c X`): the one
    after the first `-c` among the interpreter's own options. After a script, `-m mod` or
    `-`, and after the code itself, every word is the program's (`sys.argv`), not code."""
    if program not in PYTHONS:
        return set()
    k = 0
    while k < len(args):
        a = args[k]
        if a == "-c":
            return {k + 1} if k + 1 < len(args) else set()
        if a in ("-m", "-", "--") or not a.startswith("-"):
            return set()
        # `-X v`, `-W v`, and a cluster ending in one (`-IW v`), take the next word
        valued = a == "--check-hash-based-pycs" or re.fullmatch(r"-[A-Za-z0-9]*[WX]", a)
        k += 2 if valued else 1
    return set()


def script_indexes(program: str, args: list[str]) -> set[int]:
    """The arguments of sed, awk and the like that are program text, not files."""
    if program not in SCRIPT_PROGRAMS:
        return set()
    out = {
        k + 1 for k, a in enumerate(args) if a in ("-e", "--expression", "-f", "--file")
    }
    if not out:
        first = next((k for k, a in enumerate(args) if not a.startswith("-")), None)
        if first is not None:
            out.add(first)
    # whatever has braces or statement ends in it is program text wherever it stands
    # (`awk -F : '/x/{getline}'`)
    return out | {k for k, a in enumerate(args) if re.search(r"[{};]", a)}


def _flag_letters(args: list[str]) -> str:
    return "".join(a[1:] for a in args if re.fullmatch(r"-[A-Za-z]+", a))


def _ps_switch(args: list[str], name: str) -> bool:
    """A PowerShell switch given in full or by an unambiguous-looking prefix (-Recurse, -r),
    or with a value (`-Recurse:$true`; `:$false` turns it off)."""
    for a in args:
        head, colon, value = a.partition(":")
        if (
            len(head) >= 2
            and head.startswith("-")
            and name.startswith(head[1:].lower())
        ):
            return value.lower() not in ("$false", "0") if colon else True
    return False


PS_VALUED = {"-filter", "-include", "-exclude", "-depth", "-pattern", "-destination",
             "-name", "-attributes", "-encoding"}  # fmt: skip
SWEEP_ALWAYS = {"rg", "find", "tree", "du", "fd", "fdfind", "ag", "ack"}
ARCHIVERS = {"tar", "zip", "7z", "7za", "compress-archive", "xcopy", "robocopy"}


def sweep_starts(program: str, args: list[str], dialect: Dialect) -> list[str] | None:
    """Where a command that walks a folder tree starts: the words naming its start folders,
    [] for "the current folder", None when the command does not walk a tree."""
    letters = _flag_letters(args)
    ps = dialect == "powershell"
    skip: set[int] = set()
    for k, a in enumerate(args):
        low = a.lower()
        if low in VALUE_FLAGS or low in PATTERN_FLAGS or (ps and low in PS_VALUED):
            skip.add(k + 1)
    skip |= {k - 1 for k in search_patterns([program, *args]) if k >= 1}
    # `/s` is a switch for the Windows programs (and for everything in PowerShell); in a
    # Bash line `/tmp` or `/etc` is a path (guard-b15: `grep -r x /tmp` named no start).
    switches = ps or program in ("findstr", "xcopy", "robocopy", "dir", "rd", "rmdir")
    words = [
        a
        for k, a in enumerate(args)
        if k not in skip
        and not a.startswith("-")
        and not (switches and re.fullmatch(r"/[A-Za-z?]+", a))
    ]
    default_here = True
    if program in ("grep", "egrep", "fgrep"):
        walks = (
            "r" in letters
            or "R" in letters
            or any(a in ("--recursive", "--dereference-recursive") for a in args)
        )
    elif program in SWEEP_ALWAYS:
        walks = True
        if program == "find":  # roots come before the first expression
            cut = next(
                (k for k, a in enumerate(args) if a.startswith(("-", "(", "!"))),
                len(args),
            )
            words = [a for a in args[:cut]]
            # `find X -maxdepth 1` lists X's entries like `ls X`: it walks nothing below
            if any(
                a == "-maxdepth" and args[k + 1 : k + 2] in (["0"], ["1"])
                for k, a in enumerate(args)
            ):
                return None
        elif program in ("fd", "fdfind"):
            words = words[1:]  # the first word is the pattern
    elif program in ("ls", "dir", "gci", "get-childitem"):
        walks = (
            _ps_switch(args, "recurse")
            if ps
            else "R" in letters
            or "--recursive" in args
            or any(a.lower() == "/s" for a in args)
        )
    elif program == "findstr":
        walks = any(a.lower() == "/s" for a in args)
    elif program in ("cp", "copy-item", "cpi", "copy"):
        walks = (
            _ps_switch(args, "recurse")
            if ps
            else any(c in letters for c in "rRa")
            or "--recursive" in args
            or "--archive" in args
        )
        words, default_here = words[:1] if ps else words[:-1], False
    elif program in ARCHIVERS:
        walks, default_here = True, False
        if program in ("xcopy", "robocopy"):
            words = words[:1]
    else:
        return None
    if not walks:
        return None
    return words if words or not default_here else []


# devenv-final 18: what a recursive delete names is resolved like any path (`~/`, `~/*`,
# `$HOME/`, `/c/Users/x`, a `cd` before it) instead of being matched as text.
PROJECTS_ROOT = os.path.normpath(os.environ.get("CLAUDE_PROJECTS_ROOT") or "C:/dev")
DELETE_REASON = (
    "recursive delete of {path}: the home folder, the projects folder, a drive root, or a "
    "folder above them"
)


PS_LISTERS = {"get-childitem", "gci", "ls", "dir", "get-item", "gi"}
# PowerShell stages that pass the lister's objects on unchanged in kind (closing review:
# `gci X | Sort-Object | Remove-Item -Recurse` passed because only the stage just before
# the delete was looked at)
PS_PASSTHROUGH = {
    "sort-object", "sort", "where-object", "where", "?", "select-object", "select",
    "foreach-object", "foreach", "%", "tee-object", "tee", "out-null",
}  # fmt: skip


def _feeder(
    commands: Sequence[SimpleCommand], index: int
) -> tuple[str, list[str]] | None:
    """The command whose output reaches commands[index] through the pipe, looking back past
    pass-through stages; None when nothing is piped in."""
    from shellparse import program_and_args

    j = index - 1
    if j >= 0 and commands[j].nested:
        # `Remove-Item -Recurse (gci X)`: the subexpression is the argument, parsed just
        # before the command it belongs to
        program, args = program_and_args(commands[j])
        if program in PS_LISTERS:
            return program, args
    while j >= 0:
        if commands[j].nested:
            j -= 1  # a script block inside a stage (`? { $_ }`): part of that stage
            continue
        if commands[j].op_after != "|":
            return None
        program, args = program_and_args(commands[j])
        if program not in PS_PASSTHROUGH:
            return program, args
        j -= 1
    return None


def _delete_targets(
    program: str,
    args: list[str],
    dialect: Dialect,
    fed_by: tuple[str, list[str]] | None = None,
) -> list[str]:
    """The words a recursive delete names ([] when the command is not one). `fed_by` is the
    command piped into this one: `Get-ChildItem X | Remove-Item -Recurse` empties X."""
    low = [a.lower() for a in args]
    switch = next((s for s in ("/c", "//c", "/k", "//k") if s in low), None)
    if program == "cmd" and switch:  # cmd /c rd /s /q X; Git Bash spells it cmd //c
        rest = args[low.index(switch) + 1 :]
        return _delete_targets(_basename(rest[0]), rest[1:], dialect) if rest else []
    if program in ("rd", "rmdir", "del", "erase") and "/s" in low:
        # rd /s removes the tree; del /s removes every file below (the folders stay)
        return [a for a in args if not re.fullmatch(r"/[A-Za-z]", a)]
    if dialect == "powershell" and program in (
        "remove-item", "ri", "rm", "rmdir", "rd", "del", "erase",
    ):  # fmt: skip
        if not _ps_switch(args, "recurse"):
            return []
        from shellwrites import _powershell_targets

        targets = _powershell_targets("remove-item", args)
        if not targets and fed_by and fed_by[0] in PS_LISTERS:
            # what the lister names (or the current folder) is what gets emptied
            return _powershell_targets("remove-item", fed_by[1]) or ["."]
        return targets
    if program == "rm":
        letters = _flag_letters(args)
        if "r" in letters or "R" in letters or "--recursive" in args:
            from shellwrites import _positionals

            return _positionals(args, set())
    return []


def check_recursive_delete(
    program: str,
    args: list[str],
    dialect: Dialect,
    cwd: str,
    fed_by: tuple[str, list[str]] | None = None,
) -> None:
    from verification import _inside, _resolve

    for word in (
        w
        for target in _delete_targets(program, args, dialect, fed_by)
        for w in _words(target, dialect, cwd)
    ):
        text = word.strip("'\"")
        # `X/*`, `X/*/*`, `X/*/`, `X/.*`, `X/?*` all empty X (closing review: only one
        # trailing `*` was stripped): every trailing segment made of pattern characters goes
        while True:
            shorter = re.sub(r"[\\/][*?.]*[*?][*?.]*[\\/]?$", "", text)
            if shorter == text:
                break
            text = shorter
        if not text or re.fullmatch(r"\.?[\\/]?[*?.]*[*?][*?.]*[\\/]?", text):
            text = "."  # `*`, `./*`, `.*`: everything in the current folder
        text = _CWD_FORM.sub(lambda _m: cwd, text)
        text = _HOME_FORM.sub(lambda _m: HOME_DIR, text)
        if re.search(r"[$%`*?\[]", text):
            continue  # cannot be told (the text rules above still judge `$HOME`, `~`)
        try:
            path = _resolve(cwd, text)
        except (ValueError, OSError):
            continue
        if any(
            _inside(keep, path) for keep in (HOME_DIR, PROJECTS_ROOT)
        ) or re.fullmatch(r"[A-Za-z]:[\\/]*", path):
            block(DELETE_REASON.format(path=word))


def check_confirmations(program: str, args: list[str]) -> None:
    """Commands that throw work away or act on every match: the user's to confirm."""
    if program == "find":
        acts = [
            a for a in args if a in ("-delete", "-exec", "-execdir", "-ok", "-okdir")
        ]
        if acts:
            _asks.append(f"`find {acts[0]}` acts on every file it matches")
        return
    if program != "git":
        return
    sub = git_subcommand(args)
    verb, rest = (sub[0] if sub else ""), sub[1:]
    everything = any(a in (".", ":/", "*") for a in rest)
    if verb == "switch" and any(
        a in ("--discard-changes", "-f", "--force") for a in rest
    ):
        _asks.append("`git switch --discard-changes` throws away uncommitted changes")
    elif verb == "checkout" and everything:
        _asks.append("`git checkout -- .` throws away every uncommitted change")
    elif (
        verb == "restore"
        and everything
        and not ("--staged" in rest and "--worktree" not in rest and "-W" not in rest)
    ):
        _asks.append("`git restore .` throws away every uncommitted change")
    elif verb == "stash" and rest[:1] in (["drop"], ["clear"]):
        _asks.append(f"`git stash {rest[0]}` deletes stashed work")
    elif verb == "push" and (
        any(a in ("--mirror", "--delete", "-d") for a in rest)
        or any(re.fullmatch(r":[^:\s]+", a) for a in rest)
    ):
        _asks.append("this `git push` deletes or overwrites remote branches")


def check_isolation(
    program: str,
    args: list[str],
    dialect: Dialect,
    cwd: str,
    data: set[int],
    fed_by: tuple[str, list[str]] | None = None,
) -> None:
    """The rules of devenv-fix-m for one simple command at `cwd`; `data` are the indexes of
    arguments that are message text or search patterns, not paths; `fed_by` is the command
    whose output is piped into this one."""
    agent = read_only_agent()
    if ends_processes(program, args, dialect):
        if agent:
            block(READ_ONLY_REASON.format(agent=agent, what="end processes"))
        _asks.append(f"`{program}` ends processes")
    if agent and program == "git" and git_writes(git_subcommand(args)):
        block(READ_ONLY_REASON.format(agent=agent, what="change a git repository"))
    hidden = hidden_writer(program, args) if agent else None
    if agent and hidden:
        block(READ_ONLY_REASON.format(agent=agent, what=f"write files ({hidden})"))
    data = data | script_indexes(program, args)
    for k, arg in enumerate(args):
        if k in data:
            continue
        for tok in (
            t
            for w in _words(arg, dialect, cwd)
            for t in re.split(r"[\s'\"<>|;&()=,]+", w)
        ):
            path = as_path(tok, cwd, program in FILE_PROGRAMS) if tok else None
            if path and in_protected(path):
                block(PROTECTED_REASON.format(path=tok))
            # a variable in front of the state folder's name: refused whether or not the
            # guard can expand the variable (guard-b15: `$env:LOCALAPPDATA\Temp\…` resolved
            # to a path outside the temp folder the gate had moved, and passed)
            if tok and re.search(r"[$%`]", tok) and _STATE_NAME.search(tok):
                block(PROTECTED_REASON.format(path=tok))
            # a pattern that can match a protected folder, or a secret file by name
            pathlike = program in FILE_PROGRAMS or "/" in tok or "\\" in tok
            if tok and pathlike and glob_reaches_protected(tok, cwd, walks=False):
                block(PROTECTED_REASON.format(path=tok))
            # guard-b15 3: what the pattern matches where the command runs decides, for
            # any program; the name-share rule only where the folder cannot be seen
            hit: str | None = None
            if tok and re.search(r"[*?\[]", tok) and program not in LISTING_PROGRAMS:
                matches = expand_glob(tok, cwd, dialect)
                if matches is None:
                    hit = glob_reaches_secret(tok) if pathlike else None
                else:
                    hit = next((m for m in matches if is_secret_path(m)), None)
            if hit:
                block(
                    f"command touches a secret file (the pattern {tok} matches {hit})"
                )
    check_recursive_delete(program, args, dialect, cwd, fed_by)
    check_confirmations(program, args)
    starts = sweep_starts(program, args, dialect)
    if starts is None:
        return
    if dialect == "powershell":
        # a word that is all pattern (`*vm*bundle*`) is a filter there, not a start folder
        named = [
            w for w in starts if not re.fullmatch(r"[^\\/]*[*?][^\\/]*", w.rstrip(","))
        ]
        if starts and not named:
            return
        starts = named
    for word in starts or ["."]:
        reaches = glob_reaches_protected(word, cwd)
        if reaches is False:
            continue  # a pattern that matches neither folder nor the way to them
        path = as_path(word, cwd)
        if path and above_protected(path):
            block(SWEEP_REASON.format(root=word if starts else "the current folder"))


def check_read_only_writes(command: str, dialect: Dialect, cwd: str) -> None:
    """A read-only subagent writes nothing a command line shows, outside the temp folder."""
    agent = read_only_agent()
    if not agent:
        return
    import tempfile

    from shellwrites import write_targets
    from verification import _inside

    targets, unknown = write_targets(command, dialect, cwd)
    temp = tempfile.gettempdir()
    outside = [t for t in targets if not _inside(t, temp)]
    if outside:
        block(
            READ_ONLY_REASON.format(
                agent=agent, what=f"write files ({os.path.basename(outside[0])})"
            )
        )
    if unknown:
        block(
            READ_ONLY_REASON.format(
                agent=agent, what="write to a target it does not name"
            )
        )


SCRIPT_READERS = INTERPRETERS | {"source", "."}
SCRIPT_RUNNERS = POSIX_SHELLS | PS_HOSTS | {"iex", "invoke-expression"}
# What a read-only subagent may feed a `<( )` to: programs that read it as data (sed only
# without a script file, see check_substituted_script).
SUBSTITUTION_DATA_READERS = {
    "diff",
    "cmp",
    "comm",
    "cat",
    "head",
    "tail",
    "grep",
    "sed",
}


def sed_reads_script(arg: str) -> bool:
    """Whether one sed argument names a script file: `-f`, a short cluster with `f`
    before any value (`-nf<(…)`, `-f<(…)`), or `--file` and the abbreviations GNU
    getopt_long accepts for it (`--fi`, `--fil=…`; re-review, 2026-11-27)."""
    if arg.startswith("--"):
        name = arg.split("=", 1)[0]
        return len(name) >= 4 and "--file".startswith(name)
    if not arg.startswith("-"):
        return False
    for ch in arg[1:]:
        if ch == "f":
            return True
        if ch in "eli":  # the rest of the word is this option's value
            return False
    return False


def _substitutes(cmd: SimpleCommand) -> bool:
    return any("<(" in w or "$(" in w or "`" in w for w in cmd.words)


def check_outer_pipelines(commands: Sequence[SimpleCommand]) -> None:
    """A download piped into a shell, judged on the command line's own pipelines: the
    outer commands joined by `|`, together with the commands their substitutions run.
    The loop in check_parsed reads every nested command as a pipeline of its own, so a
    substitution in a later stage (`curl u | bash -s <(true)`) or in the first one
    (`cat <(curl u) | bash`, `echo "$(curl u)" | bash`) used to hide the download. A
    substitution's commands are parsed just before the outer command they belong to."""
    from shellparse import program_and_args

    def prog(k: int) -> str:
        return program_and_args(commands[k])[0]

    n = len(commands)
    i = 0
    while i < n:
        if commands[i].nested:
            i += 1
            continue
        progs: list[str] = []
        if _substitutes(commands[i]):
            j = i - 1
            while j >= 0 and commands[j].nested:
                progs.append(prog(j))
                j -= 1
        consumers: list[str] = []  # the stages after the first, which read the pipe
        k = i
        while True:
            progs.append(prog(k))
            if k != i:
                consumers.append(prog(k))
            if commands[k].op_after not in ("|", "|&"):
                break
            k += 1
            while k < n and commands[k].nested:  # the next stage's substitutions
                progs.append(prog(k))
                k += 1
            if k >= n:
                break
        if any(p in DOWNLOADERS for p in progs) and any(
            p in SCRIPT_RUNNERS for p in consumers
        ):
            block("pipe from internet to a shell")
        i = k + 1


def check_substituted_script(
    commands: Sequence[SimpleCommand], index: int, program: str, args: list[str]
) -> None:
    """A shell or interpreter that reads a process substitution (`bash <(curl URL)`,
    `source <(…)`, `sh < <(…)`) runs what the inner commands print: a download there is
    refused as a pipe to a shell, and a read-only subagent may not run it at all (its
    content cannot be read). The inner commands are parsed just before the outer one."""
    from shellparse import program_and_args

    # anywhere in a word: bash expands `--require=<(…)` and `./<(…)` too. The reader may
    # also stand behind a wrapper the parser does not strip (`stdbuf -o0 bash <(…)`).
    # all the words: a wrapper stripped by the parser can leave the `<( )` in the program's
    # place (`xargs -a <(echo f) rm`: program `<(echo f)`, args `rm`)
    if not any("<(" in w for w in commands[index].words):
        return
    reads = program in SCRIPT_READERS or any(
        _basename(a) in SCRIPT_READERS for a in args
    )
    agent = read_only_agent()
    if not reads:
        # final audit: `awk -f <(…)`, `sed -f <(…)`, `xargs -a <(…) rm`, `make -f`, `curl
        # -K`, `sort --files0-from=<(…)` read a program or names from it. A read-only agent's
        # <( ) feeds only programs that read it as data.
        sed_script = program == "sed" and any(sed_reads_script(a) for a in args)
        if agent and (program not in SUBSTITUTION_DATA_READERS or sed_script):
            block(
                READ_ONLY_REASON.format(
                    agent=agent, what="run a command that cannot be read"
                )
            )
        return
    inner: list[str] = []
    j = index - 1
    while j >= 0 and commands[j].nested:
        inner.append(program_and_args(commands[j])[0])
        j -= 1
    if any(p in DOWNLOADERS for p in inner):
        block("pipe from internet to a shell")
    if agent:
        block(
            READ_ONLY_REASON.format(
                agent=agent, what="run a command that cannot be read"
            )
        )


def check_parsed(
    command: str, dialect: Dialect, depth: int = 0, cwd: str | None = None
) -> None:
    from shellparse import ParseError, parse, program_and_args
    from verification import cwd_at

    if depth > MAX_DEPTH:
        block("too deeply nested shell command")
    base = cwd or _ctx["cwd"] or os.getcwd()
    try:
        commands = parse(command, dialect)
    except ParseError:
        legacy_check(command)
        if read_only_agent():
            block(
                READ_ONLY_REASON.format(
                    agent=read_only_agent(), what="run a command that cannot be read"
                )
            )
        return
    check_read_only_writes(command, dialect, base)
    pipeline: list[str] = []
    piped_heredocs: list[str] = []
    for index, cmd in enumerate(commands):
        here = cwd_at(commands, index, base)
        program, args = program_and_args(cmd)
        canonical = " ".join(
            [program, *(git_subcommand(args) if program == "git" else args)]
        )
        for pattern, reason in COMMAND_RULES:
            if re.match(pattern, canonical, re.IGNORECASE):
                block(reason)
        check_secret_command(program, args, cmd.words[0] if cmd.words else "")
        check_substituted_script(commands, index, program, args)
        if index == 0:
            check_outer_pipelines(commands)

        pipeline.append(program)
        if cmd.heredoc is not None and cmd.op_after == "|":
            piped_heredocs.append(
                cmd.heredoc
            )  # `cat <<EOF | bash`: the body is executed
        if cmd.op_after != "|":
            shells_downstream = [
                p
                for p in pipeline[1:]
                if p in POSIX_SHELLS | PS_HOSTS | {"iex", "invoke-expression"}
            ]
            if any(p in DOWNLOADERS for p in pipeline) and shells_downstream:
                block("pipe from internet to a shell")
            for body in piped_heredocs if shells_downstream else []:
                ps = shells_downstream[0] in PS_HOSTS | {"iex", "invoke-expression"}
                check_parsed(body, "powershell" if ps else "bash", depth + 1, here)
            pipeline = []
            piped_heredocs = []

        for script, sub_dialect in nested_scripts(program, args):
            check_parsed(script, sub_dialect, depth + 1, here)
        if cmd.heredoc is not None and program in INTERPRETERS:
            if program in POSIX_SHELLS:
                check_parsed(cmd.heredoc, "bash", depth + 1, here)
            elif program in PS_HOSTS:
                check_parsed(cmd.heredoc, "powershell", depth + 1, here)
            else:
                body = cmd.heredoc
                code = program in PYTHONS and python_reads_code(args)
                hit = tokens_look_secret(without_calls(body) if code else body)
                if hit:
                    block_secret(hit, f"command touches a secret file ({hit})")

        data = message_value_indexes(program, args)
        data |= {k - 1 for k in search_patterns([program, *args]) if k >= 1}
        if program in SEARCH_HEADS:  # `rg -g '*.py'`, `grep --include=*.env`: filters
            flagged = {
                k for k, a in enumerate(args) if a.lower().split("=")[0] in FILTER_FLAGS
            }
            data |= flagged | {k + 1 for k in flagged if "=" not in args[k]}
            for k in flagged:
                if args[k].lower().split("=")[0] not in INCLUDE_FILTER_FLAGS:
                    continue
                value = (
                    args[k].partition("=")[2]
                    if "=" in args[k]
                    else " ".join(args[k + 1 : k + 2])
                )
                chosen = value.strip("'\"")
                hit = (
                    chosen
                    if is_secret_path(chosen)
                    else glob_reaches_secret(chosen, dot_free=True)
                )
                if hit:
                    block(
                        f"command touches a secret file (the filter {chosen} selects {hit})"
                    )
        downstream = _downstream(commands, index)
        if downstream and not (index == 0 and len(commands) == 1 + len(downstream)):
            # final audit: piped on, the listing is names only when that pipeline is the
            # whole line; a statement before it can redefine a filter (`function head {
            # xargs cat; }`, an alias, PATH). Each tool call starts a fresh shell.
            downstream = []
        if program == "git" and git_names_only(cmd, args, downstream):
            data = set(range(len(args)))  # names a file, cannot print it
        fed_by = _feeder(commands, index)
        check_isolation(program, args, dialect, here, data, fed_by)
        code = code_indexes(program, args)
        for k, arg in enumerate(args):
            if k in data or program in LISTING_PROGRAMS:
                continue
            if k in code:
                arg = without_calls(arg)
            for tok in (
                t
                for w in _words(arg, dialect, here)
                for t in re.split(r"[\s'\"<>|;&()=,]+", w)
            ):
                if tok and is_secret_path(tok):
                    block_secret(tok, f"command touches a secret file ({tok})")
                # git's `<revision>:<path>` and `-L<range>:<path>` name a file too
                path = tok.rpartition(":")[2] if program == "git" else ""
                if path and path != tok and is_secret_path(path):
                    block_secret(path, f"command touches a secret file ({path})")
        if is_secret_path(cmd.words[0]) if cmd.words else False:
            block_secret(
                cmd.words[0], f"command touches a secret file ({cmd.words[0]})"
            )

        if program == "git":
            sub = git_subcommand(args)
            if sub[:1] == ["add"] and ("-f" in sub or "--force" in sub):
                block("git add --force can stage ignored secret files")
            if sub[:1] == ["commit"]:
                leaked = staged_secrets(_git_folder(args, here))
                if leaked:
                    block(
                        f"staged files look like secrets: {', '.join(leaked)} (unstage them)"
                    )


# devenv-final 11b: the `## Verification` section of a CLAUDE.md declares the gate that
# decides what counts as verified. Weakening it (or adding one in a folder below the real
# one) would turn any command into "the gate", so a change of it is the user's to confirm.
POLICY_FILE = "claude.md"
POLICY_REASON = (
    "this changes the `## Verification` section of {path} (the gate that decides what "
    "counts as verified)"
)
POLICY_SHELL_REASON = (
    "this command writes {path}, which can hold the `## Verification` section (the gate "
    "that decides what counts as verified)"
)


def _policy_section(text: str) -> str:
    from verification import SECTION

    found = SECTION.search(text.replace("\r\n", "\n"))
    return found.group(0).strip() if found else ""


def changes_policy(tool: str, ti: dict[str, object], full: str) -> bool:
    """True when this Edit/Write/MultiEdit would leave the file's Verification section
    different from what it is now (added, removed or changed)."""
    if os.path.basename(full).lower() != POLICY_FILE:
        return False
    try:
        with open(full, encoding="utf-8", errors="replace", newline="") as f:
            before = f.read().replace("\r\n", "\n")
    except OSError:  # no such file yet (or unreadable): whatever it gets is new
        before = ""
    if tool == "Write":
        after = str(ti.get("content") or "")
    else:
        listed = ti.get("edits")
        edits = listed if tool == "MultiEdit" and isinstance(listed, list) else [ti]
        after = before
        for e in edits:
            if not isinstance(e, dict):
                continue
            old, new = str(e.get("old_string") or ""), str(e.get("new_string") or "")
            if not old or old not in after:
                continue  # this edit will not apply
            after = (
                after.replace(old, new)
                if e.get("replace_all")
                else after.replace(old, new, 1)
            )
    return _policy_section(before) != _policy_section(after)


# devenv-final 20: the hooks, settings and agent definitions under ~/.claude are what runs
# in every session. They are changed in the work tree and reach ~/.claude by a merge of a
# commit that passed the gate (CLAUDE.md, Release); a change made in place is the user's
# to confirm.
LIVE_FOLDERS = ("hooks", "agents", "skills", "rules", "commands")
LIVE_FILES = ("settings.json", "settings.local.json")
# git subcommands that rewrite the working files of the repository they run in
LIVE_GIT_VERBS = {
    "checkout", "switch", "restore", "clean", "cherry-pick", "revert", "am", "apply",
    "rm", "mv", "sparse-checkout", "checkout-index", "read-tree",
}  # fmt: skip
LIVE_REASON = (
    "this changes {path} in place: the live hooks, settings and agents of ~/.claude are "
    "changed in the work tree and merged after the gate (CLAUDE.md, Release)"
)


def is_live_config(full: str) -> bool:
    from verification import _inside

    return any(
        _inside(full, os.path.join(CLAUDE_HOME, name)) for name in LIVE_FOLDERS
    ) or any(
        os.path.normcase(os.path.normpath(full))
        == os.path.normcase(os.path.join(CLAUDE_HOME, name))
        for name in LIVE_FILES
    )


def _git_live_writes(command: str, dialect: Dialect, cwd: str) -> list[str]:
    """guard-b15 5: a git command that rewrites the working files of ~/.claude (`checkout
    <ref> -- hooks`, `restore`, `reset --hard`, `stash pop`, `clean`) changes the live
    configuration as surely as a redirect does. `merge`, `pull` and `fetch` are not here:
    the fast-forward merge is how a gated commit reaches ~/.claude (CLAUDE.md, Release)."""
    from shellparse import ParseError, parse, program_and_args
    from verification import _inside, cwd_at

    try:
        cmds = parse(command, dialect)
    except ParseError:
        return []
    out: list[str] = []
    for i, c in enumerate(cmds):
        program, args = program_and_args(c)
        if program != "git":
            continue
        sub = git_subcommand(args)
        verb, rest = (sub[0] if sub else ""), sub[1:]
        writes = (
            (verb in LIVE_GIT_VERBS and not (verb == "apply" and "--check" in rest))
            or (
                verb == "reset"
                and any(a in ("--hard", "--merge", "--keep") for a in rest)
            )
            or (verb == "stash" and rest[:1] not in (["list"], ["show"]))
        )
        if writes and _inside(_git_folder(args, cwd_at(cmds, i, cwd)), CLAUDE_HOME):
            out.append(
                LIVE_REASON.format(path=f"the working files of ~/.claude (git {verb})")
            )
    return out


def shell_guarded_writes(command: str, dialect: Dialect, cwd: str) -> list[str]:
    """Reasons to ask about what a command line visibly writes (best effort, see
    shellwrites): a CLAUDE.md, or the live configuration under ~/.claude."""
    from verification import _inside

    low = command.lower()
    # `.cl` also catches `~/.cl*`; a relative path from inside ~/.claude names nothing
    # (closing review: `~/.c?aude`, `~/.[c]laude`, `~/.c""laude` slipped past a `.cl` test)
    names_home = any(
        s in low
        for s in (POLICY_FILE, ".cl", "~", "$home", "userprofile", "homepath", "users")
    )
    if not names_home and not _inside(cwd, CLAUDE_HOME):
        return []
    from shellwrites import write_targets

    targets, _unknown = write_targets(command, dialect, cwd)
    return (
        [
            POLICY_SHELL_REASON.format(path=t)
            for t in targets
            if os.path.basename(t).lower() == POLICY_FILE
        ]
        + [LIVE_REASON.format(path=t) for t in targets if is_live_config(t)]
        + _git_live_writes(command, dialect, cwd)
    )


# What the protected folders hold, by name form: a Grep `glob` without a folder part
# (`*.json`) matches at any depth, so it reaches them when it can match one of these.
PROTECTED_NAME_FORMS = ("x.json", "x.jsonl", "x.key", "x.lock", "x.log", "x.txt", "x")


def tool_glob_reaches_protected(where: str, pattern: str) -> bool:
    """Whether a Grep `glob` (or a Glob `pattern`) applied at `where`, a folder above the
    protected ones, can match files in them. `hooks/**` cannot; `state/**`, `st*/x` can; a
    pattern starting with `**`, or without a folder part, can when it can match a file
    name found there."""
    import fnmatch

    text = pattern.strip().lstrip("!").replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    deep = text.startswith("**/") or text == "**"
    while text.startswith("**/"):
        text = text[3:]
    if text in ("", "**"):
        return True
    if "/" not in text:
        return any(fnmatch.fnmatch(name, text.lower()) for name in PROTECTED_NAME_FORMS)
    if deep:
        return True  # `**/x/y`: any folder, the protected ones among them
    return bool(glob_reaches_protected(os.path.join(where, text), where))


def check_command(cmd: str, dialect: Dialect = "bash") -> None:
    for pattern, reason in LINE_RULES:
        if re.search(pattern, cmd, re.IGNORECASE):
            block(reason)
    check_parsed(cmd, dialect)


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except (
        ValueError,
        OSError,
    ):  # malformed payload: never block on hook input problems
        sys.exit(0)
    tool = data.get("tool_name", "")
    ti = data.get("tool_input", {}) or {}
    agent = data.get("agent_type")
    _ctx["agent"] = agent if isinstance(agent, str) and data.get("agent_id") else None
    cwd = data.get("cwd")
    _ctx["cwd"] = cwd if isinstance(cwd, str) and cwd else os.getcwd()

    if tool in EDIT_TOOLS and read_only_agent():
        block(READ_ONLY_REASON.format(agent=read_only_agent(), what="edit files"))
    if tool in ("Bash", "PowerShell"):
        dialect: Dialect = "powershell" if tool == "PowerShell" else "bash"
        check_command(ti.get("command", ""), dialect)
        _asks.extend(
            shell_guarded_writes(str(ti.get("command", "")), dialect, str(_ctx["cwd"]))
        )
        if _asks:
            ask("; ".join(dict.fromkeys(_asks)))
    elif tool in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = ti.get("file_path") or ti.get("notebook_path") or ""
        if path and is_secret_path(path):
            block_secret(str(path), f"access to secret file {path}")
        full = as_path(str(path), str(_ctx["cwd"])) if path else None
        if full and in_protected(full):
            block(PROTECTED_REASON.format(path=path))
        if full and tool != "Read" and changes_policy(tool, ti, full):
            ask(POLICY_REASON.format(path=path))
        if full and tool != "Read" and is_live_config(full):
            ask(LIVE_REASON.format(path=path))
    elif tool in ("Grep", "Glob"):
        # Grep's "pattern" is a regex over content, not a path; only Glob's pattern is a path.
        keys = ("path", "pattern") if tool == "Glob" else ("path", "glob")
        target = " ".join(str(ti.get(k, "")) for k in keys)
        hit = tokens_look_secret(target)
        if hit:
            block_secret(hit, f"search targets a secret file ({hit})")
        where = as_path(str(ti.get("path") or "."), str(_ctx["cwd"]))
        if where and in_protected(where):
            block(PROTECTED_REASON.format(path=ti.get("path")))
        above = bool(where) and above_protected(str(where))
        if above and not ti.get("glob") and tool == "Grep":
            # a content search over all of ~/.claude or above it reads the protected folders
            block(SWEEP_REASON.format(root=ti.get("path") or "the current folder"))
        reaches = (
            above
            and tool == "Grep"
            and bool(ti.get("glob"))
            and tool_glob_reaches_protected(str(where), str(ti.get("glob")))
        )
        if reaches:  # ... and so does one whose `glob` can match files in them
            block(SWEEP_REASON.format(root=f"{ti.get('path') or '.'} ({ti['glob']})"))
        if above and tool == "Glob":
            # a pattern that names a protected folder (`discipline/**`, `st*/**`); a plain
            # `**/*.py` lists names everywhere and stays allowed, as before
            pattern = str(ti.get("pattern") or "").replace("\\", "/")
            if not pattern.startswith("**") and glob_reaches_protected(
                os.path.join(str(where), pattern), str(where)
            ):
                block(PROTECTED_REASON.format(path=pattern))
            literal = as_path(os.path.join(str(where), pattern), str(where))
            if literal and in_protected(literal):
                block(PROTECTED_REASON.format(path=pattern))
    sys.exit(0)


def run() -> None:
    """devenv-final 20: fail closed. An error inside the guard used to end it with exit
    code 1, which the harness reads as "no objection": the command the guard could not
    judge then ran. Now such a call is refused (exit 2) and says so."""
    try:
        main()
    except Exception as e:  # the hook's outermost boundary
        import logging

        logging.getLogger("guard").exception("guard.hook_boundary_failure")
        print(
            f"BLOCKED by guard hook: the guard itself failed ({type(e).__name__}) and "
            "could not judge this call. Tell the user; if every call is refused, the "
            "way out is in ~/.claude/CLAUDE.md (Release).",
            file=sys.stderr,
        )
        sys.exit(2)


if __name__ == "__main__":
    run()
