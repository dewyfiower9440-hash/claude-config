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
    # ext-adopt A3 (2026-12-03): other tools' credential files (karanb192/claude-code-hooks
    # protect-secrets listed them; the guard did not)
    r"(^|[\\/])\.kube[\\/]config$",
    # in a user profile only (where npm keeps tokens); a project's .npmrc holds pnpm
    # settings such as node-linker (review, 2026-12-03)
    r"(^~|(^|[\\/])Users[\\/][^\\/]+|^/home/[^/]+|^/root)[\\/]\.npmrc$",
    # linux-port: gh keeps its token in this file where no keyring holds it (a server)
    r"(^|[\\/])\.config[\\/]gh[\\/]hosts\.ya?ml$",
    # linux-port review: the projects' secrets folder (~/dev/secrets, C:\\dev\\secrets) and
    # a process's environment, the file form of `printenv`
    r"(^|[\\/])dev[\\/]secrets[\\/]",
    r"^/proc/[^/]+/environ$",
    r"(^|[\\/])\.pypirc$",
    r"(^|[\\/])\.docker[\\/]config\.json$",
    r"(^|[\\/])gcloud[\\/](credentials|access_tokens)\.db$",
    r"(^|[\\/])gcloud[\\/](legacy_credentials([\\/]|$)|application_default_credentials\.json$)",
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
    # linux-port: the Linux keyring and password store, in place of the Credential Manager
    r"\bsecret-tool\s+(lookup|search)\b",  # `search` prints the secret of each match
    r"(^|[;&|(]\s*)pass\s+(show\s+)?[\w.@-]+/",  # `pass` as the command, not a word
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


def windows_path_aliases(path: str) -> str:
    """The file a Windows path names, its aliases taken off (ext-adopt review,
    2026-12-03): the default stream (`x::$DATA`, `x:$DATA`), trailing dots and spaces
    of each part (`x.`, `x `), and empty or `.` parts (`a//b`, `a/./b`)."""
    import posixpath

    p = path.replace("\\", "/")
    # `\\?\C:\x`, `\\.\C:\x`, `\\?\UNC\host\share` (review round 2, 2026-12-03)
    p = re.sub(
        r"^//[?.]/(unc/)?",
        lambda m: "//" if m.group(1) else "",
        p,
        flags=re.IGNORECASE,
    )
    # the user profile by its variables, as `~` (round 2: `$HOME/.npmrc`)
    p = re.sub(
        r"^(\$\{?home\}?|\$env:(userprofile|home)|%userprofile%|%home%)(?=/|$)",
        "~",
        p,
        flags=re.IGNORECASE,
    )
    drive, sep, rest = p.partition(":/") if re.match(r"^[A-Za-z]:/", p) else ("", "", p)
    parts = []
    for part in rest.split("/"):
        before = None
        while before != part:  # `x::$DATA.`, `x. ::$DATA`: until nothing more comes off
            before = part
            part = part.rstrip(". ") or part
            part = re.sub(
                r"(::?\$data|:\$i30:\$index_allocation|::\$index_allocation)$",
                "",
                part,
                flags=re.IGNORECASE,
            )
        parts.append(part)
    joined = "/".join(parts)
    rest = posixpath.normpath(joined) if joined else joined  # `//`, `/./`, `x/../`
    return f"{drive}{sep}{rest}"


def is_secret_path(path: str) -> bool:
    p = windows_path_aliases(path)
    # normalising drops a trailing separator and `/.`: `.env/` must still match `\.env$`,
    # and `~/.ssh/` or `~/.ssh/.` the folder pattern `\.ssh[\\/]`, so the path as written,
    # the normalised one and the normalised one as a folder are all judged
    candidates = [path, p]
    if path.endswith(("/", "\\", "/.", "\\.")):
        candidates.append(p.rstrip("/") + "/")
    return any(_secret_candidate(c) for c in candidates)


def _secret_candidate(p: str) -> bool:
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
    if not words or words[0].lower() not in ("git", "git.exe"):
        return False  # `./git`, `/tmp/git.cmd`: a program of the same name (audit G1)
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


PS_HOST_VALUED = {  # powershell.exe / pwsh options that take the next word as a value
    "-executionpolicy", "-ex", "-ep", "-exec", "-windowstyle", "-w", "-win",
    "-workingdirectory", "-wd", "-outputformat", "-of", "-o", "-inputformat", "-if",
    "-in", "-configurationname", "-config", "-version", "-v", "-psconsolefile",
    "-settingsfile", "-custompipename",
}  # fmt: skip


def nested_scripts(program: str, args: list[str]) -> list[tuple[str, Dialect]]:
    """Command strings another shell will execute: `bash -c X`, `powershell -Command X`, ..."""
    import base64

    if program in POSIX_SHELLS:
        for j, a in enumerate(args):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", a) and j + 1 < len(args):
                return [(args[j + 1], "bash")]
        return []
    if program in PS_HOSTS:
        skip = -1
        for j, a in enumerate(args):
            low = a.lower()
            if j == skip:
                continue
            # an option's value is no command text: `-ExecutionPolicy Bypass` was read as
            # the command `Bypass …` and hid what followed (ro-allowlist review, 2026-12-04)
            if low.split(":")[0] in PS_HOST_VALUED and ":" not in low:
                skip = j + 1
                continue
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


# `pass` subcommands that print no secret (anything else names an entry or prints one)
# (not `edit`: it hands the decrypted entry to $EDITOR, and `EDITOR=cat` prints it)
PASS_NO_PRINT = {"ls", "list", "find", "search", "init", "insert", "add", "rm",
                 "remove", "delete", "mv", "rename", "cp", "copy", "git", "help", "version"}  # fmt: skip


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
        # linux-port: the Linux keyring (`secret-tool lookup`) and the password store
        # (`pass show x`, `pass x`; listing, searching names and changing are not reads)
        or (program == "secret-tool" and lowered[:1] in (["lookup"], ["search"]))
        or (
            program == "pass"
            and bool(lowered)
            and lowered[0] not in PASS_NO_PRINT
            and not lowered[0].startswith("-")
        )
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
    "docs-drift",
    "result-verifier",
    "security-auditor",
    "test-runner",
}
# ro-allowlist (2026-12-04): what a read-only agent's shell may run, by name after the
# wrappers. Deny-list spellings drew a new one-step bypass in every review round
# (`script -qc`, `strace`, `vim -es`, `cmd /c`, `Start-Process`, ...). Writers here are
# held to the temp folder by check_read_only_writes; interpreters stay (tests, replays,
# probes are the agents' work), and what their code writes is a recorded limit.
READ_ONLY_PROGRAMS = {
    # shell syntax and builtins
    "for", "do", "done", "while", "until", "if", "then", "else", "elif", "fi", "case",
    "esac", "in", "function", "select", "time", "{", "}", "[", "[[", "]]", "!", ":",
    "test", "true", "false", "return", "exit", "break", "continue", "local", "declare",
    "typeset", "export", "set", "unset", "shift", "read", "wait", "cd", "pushd", "popd",
    "dirs", "pwd", "echo", "printf", "type", "command", "hash",
    # reading, searching, text
    "cat", "head", "tail", "less", "more", "wc", "cut", "sort", "uniq", "tr", "nl", "tac",
    "rev", "column", "paste", "join", "fold", "fmt", "expand", "od", "xxd", "hexdump",
    "strings", "file", "stat", "du", "df", "which", "where", "realpath", "readlink",
    "basename", "dirname", "cygpath", "ls", "dir", "tree", "find", "fd", "grep", "egrep",
    "fgrep", "rg", "ag", "ack", "findstr", "awk", "gawk", "sed", "diff", "cmp", "comm",
    "jq", "yq", "sha256sum", "sha1sum", "md5sum", "cksum", "date", "sleep", "seq", "env",
    "printenv", "id", "whoami", "uname", "hostname", "tasklist", "ps", "nproc",
    "timeout", "nice", "stdbuf", "xargs",
    # writers held to the temp folder
    "mkdir", "rm", "rmdir", "touch", "mktemp", "tee", "cp", "mv",
    # the agents' tools: tests, linters, replays, probes, data
    "git", "gh", "python", "python3", "py", "pythonw", "uv", "uvx", "ruff", "pyright",
    "mypy", "pytest", "node", "bash", "sh", "powershell", "pwsh", "curl", "wget",
    "perl", "black", "prettier", "pnpm", "npx", "sqlite3",
    # `kill -0` checks a process; ends_processes refuses the rest
    "kill",
    # PowerShell syntax
    "try", "catch", "finally", "foreach", "elseif", "switch", "filter", "param", "begin",
    "process", "end", "throw",
    # PowerShell cmdlets that read, format or compute (and their aliases)
    "get-content", "gc", "get-childitem", "gci", "get-item", "gi", "get-itemproperty",
    "gp", "get-itempropertyvalue", "test-path", "resolve-path", "rvpa", "split-path",
    "join-path", "convert-path", "select-object", "where-object", "?",
    "foreach-object", "%", "sort-object", "group-object", "group", "measure-object",
    "measure", "compare-object", "compare", "format-table", "ft", "format-list", "fl",
    "format-wide", "fw", "out-string", "out-null", "out-host", "write-output", "write",
    "write-host", "write-error", "write-warning", "write-verbose", "write-information",
    "select-string", "sls", "convertfrom-json", "convertto-json", "convertfrom-csv",
    "convertto-csv", "import-csv", "get-filehash", "get-date", "get-command", "gcm",
    "get-process", "gps", "get-ciminstance", "get-service", "gsv", "get-location", "gl",
    "set-location", "sl", "chdir", "push-location", "pop-location", "get-variable", "gv",
    "get-member", "gm", "get-help", "get-module", "get-psdrive", "get-acl",
    "get-random", "get-unique", "measure-command", "start-sleep", "set-strictmode",
    "invoke-pester", "invoke-scriptanalyzer", "import-module", "ipmo", "new-object",
    "find-module", "get-scheduledtask", "get-scheduledtaskinfo", "export-scheduledtask",
    # read forms only, see check_read_only_pipeline_stage
    "schtasks", "icacls",
    # PowerShell writers held to the temp folder
    "set-content", "sc", "add-content", "ac", "out-file", "new-item", "ni",
    "remove-item", "ri", "del", "erase", "copy-item", "cpi", "copy", "move-item", "mi",
    "move", "tee-object", "md", "new-temporaryfile",
}  # fmt: skip
# PowerShell .NET calls (`[type]::Method(...)`, `New-Object type`): the types a read-only
# agent may use. For the file system and the environment only reading methods.
DOTNET_READ_TYPES = {
    "io.path", "math", "string", "char", "int", "int32", "int64", "long", "double",
    "decimal", "bool", "boolean", "byte", "datetime", "datetimeoffset", "timespan",
    "convert", "bitconverter", "guid", "uri", "version", "text.encoding",
    "text.utf8encoding", "text.stringbuilder", "text.regularexpressions.regex", "regex",
    "linq.enumerable", "array", "collections.arraylist", "collections.hashtable",
    "globalization.cultureinfo", "security.cryptography.sha256",
    "diagnostics.stopwatch",
    "io.file", "io.directory", "environment",
}  # fmt: skip
DOTNET_READ_ONLY_TYPES = {"io.file", "io.directory", "environment"}
ICACLS_CHANGES = {
    "grant", "grant:r", "deny", "remove", "remove:g", "remove:d", "reset", "setowner",
    "setintegritylevel", "restore", "save", "inheritance:e", "inheritance:d",
    "inheritance:r", "substitute",
}  # fmt: skip
PNPM_CHANGES = {
    "add", "install", "i", "update", "up", "upgrade", "remove", "rm", "uninstall", "un",
    "link", "unlink", "import", "create", "publish", "prune", "patch",
    "patch-commit", "rebuild", "store",
}  # fmt: skip
DOTNET_READ_METHODS = re.compile(
    r"(read|get|exists|enumerate|openread|opentext|newline|machinename|username"
    r"|currentdirectory|osversion|processorcount|tickcount|is64bit)",
    re.IGNORECASE,
)
DOTNET_CALL = re.compile(r"\[([A-Za-z_][\w.`\[\], ]*)\]\s*::\s*([A-Za-z_]\w*)")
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


def _dotnet_type(name: str) -> str:
    t = re.sub(r"\s+", "", name).lower()
    return t.removeprefix("system.")


def _runs_as_command(lead: list[str], dialect: Dialect, line: str) -> bool:
    """Whether a PowerShell statement's first word is a command name. The parser drops
    quotes and parentheses, so a string value (`catch { 'none' }`) or a method argument
    (`::ReadAllText('a.txt')`) reaches the rules as a statement of its own; in the raw
    line a command stands unquoted at the start of a statement or after `&`/`.`. A
    quoted string at that place is a value in PowerShell, not a call."""
    if dialect != "powershell" or not lead or not line:
        return True
    head = re.escape(lead[0])
    return bool(
        re.search(
            r"(?:^|[;|{}(\n]|&&|\|\|)\s*(?:[&.]\s*['\"]?)?" + head + r"(?![\w'\"-])",
            line,
            re.IGNORECASE,
        )
        or re.search(r"[&.]\s*['\"]" + head + r"['\"]", line, re.IGNORECASE)
    )


PS_EXPRESSION_REFUSED = re.compile(
    r"\$executioncontext|-as\s*\[|\[\s*(?:type|wmiclass|wmi|adsi|activator)\s*\]"
    r"|\$[\w:]+\s*::|\.\s*getmethods?\s*\(|\.\s*invoke\w*\s*\(",
    re.IGNORECASE,
)
# `&(…)`, `.(…)`: a computed command name; `$o.(…)`: a computed member
PS_COMPUTED_CALL = re.compile(
    r"(?:^|[;|{}(=\n]|&&|\|\|)\s*(?:return\s+)?[&.]\s*\(|[\w)\]]\s*\.\s*\(",
    re.IGNORECASE,
)
PS_READ_METHOD = re.compile(
    r"(?:get|read|to|trim|pad|starts|ends|index|lastindex|contains|is|has)\w*"
    r"|split|substring|join|equals|compareto|format|add|where|foreach|match"
    r"|matches|reverse|insert|normalize|close|dispose|clone|count",
    re.IGNORECASE,
)
# `.Replace(` reads only on a string: FileInfo.Replace(dest, backup) replaces one file by
# another (ro-ps-settings, 2026-12-05). A string is a literal, `(Get-Content …)`, a
# string property or the result of a string method.
PS_STRING_MEMBERS = {
    "name", "fullname", "basename", "extension", "directoryname", "line",
    "processname", "displayname", "filename",
    "trim", "trimstart", "trimend", "tolower", "toupper", "tostring", "substring",
    "replace", "padleft", "padright", "normalize", "join", "format",
}  # fmt: skip
# What `% Member` / `ForEach-Object -MemberName` may name: reading methods and properties
# (an allow-list: the deny-list missed `Pause`, `CloseMainWindow`)
PS_READ_PROPERTIES = {
    "name", "fullname", "basename", "extension", "directoryname", "directory", "length",
    "count", "lastwritetime", "lastwritetimeutc", "creationtime", "lastaccesstime",
    "mode", "attributes", "exists", "id", "processname", "path", "value", "key", "keys",
    "values", "line", "linenumber", "filename", "status", "displayname", "starttime",
    "version", "hash", "algorithm", "source", "definition", "parent", "root", "pspath",
    "pschildname", "psparentpath", "commandtype", "modulename", "workingset", "cpu",
    "handles", "servicename", "starttype", "taskname", "taskpath", "state",
    # Measure-Object, Group-Object, error records (review round 2)
    "sum", "average", "maximum", "minimum", "lines", "words", "characters", "group",
    "message",
}  # fmt: skip
# Common parameters that take a value: the word after them is that value, not a member
PS_FOREACH_VALUED = {
    "erroraction", "warningaction", "informationaction", "errorvariable",
    "warningvariable", "informationvariable", "outvariable", "outbuffer",
    "pipelinevariable",
}  # fmt: skip
PS_FOREACH_VALUED_ALIASES = {"ea", "wa", "infa", "ev", "wv", "iv", "ov", "ob", "pv"}
# ForEach-Object parameters (by prefix); a value in parentheses or a script block leaves
# no word behind, so no parameter is taken to consume the word after it
PS_FOREACH_PARAMS = (
    "membername", "inputobject", "argumentlist", "begin", "process", "end",
    "remainingscripts", "verbose", "debug", "whatif", "confirm", "erroraction",
    "warningaction", "informationaction", "errorvariable", "warningvariable",
    "informationvariable", "outvariable", "outbuffer", "pipelinevariable",
)  # fmt: skip


def ps_read_member(name: str) -> bool:
    return bool(PS_READ_METHOD.fullmatch(name)) or name.lower() in PS_READ_PROPERTIES


def foreach_member_refused(args: list[str]) -> str | None:
    """ForEach-Object's member form names a method to call on each item (`% Delete`,
    `% 'Delete'`, `-Mem Delete`, `-MemberName:Delete`, `-InputObject (x) -MemberName
    Delete`). The parser has taken quotes and backticks off and left no word for a script
    block or a parenthesised value, so every word left is judged: a name must be a
    reading member, a variable is refused (it can hold any name), a literal passes."""
    skip = False
    for a in args:
        if skip:  # the value of `-ErrorAction`, `-OutVariable`, ... (review round 2)
            skip = False
            continue
        word = a
        if a.startswith("-") and len(a) > 1:
            name, _, glued = a[1:].partition(":")
            n = name.lower()
            matching = [p for p in PS_FOREACH_PARAMS if p.startswith(n)]
            if not matching and n not in PS_FOREACH_VALUED_ALIASES:
                return f"pass `{a}` to ForEach-Object"
            if not glued:
                skip = n in PS_FOREACH_VALUED_ALIASES or bool(
                    matching and set(matching) <= PS_FOREACH_VALUED
                )
                continue
            if n in PS_FOREACH_VALUED_ALIASES or set(matching) <= PS_FOREACH_VALUED:
                continue
            word = glued
        if word.startswith(("$", "@")):
            return f"call a member named by `{word}` on each item"
        if re.search(r"[*?\[\]]", word):  # a wildcard name: `% Del*`, `% [D]elete`
            return f"call the members matching `{word}` on each item"
        # a dotted name (`Delete.x`) is judged by each of its parts (review round 1)
        if re.fullmatch(r"[A-Za-z_][\w.]*", word) and not all(
            ps_read_member(part) for part in word.split(".") if part
        ):
            return f"call the method {word} on each item"
    return None


def new_object_type(args: list[str]) -> str | None:
    """The type New-Object creates, read the way PowerShell binds it (ro-ps-settings,
    2026-12-05: the first word without a dash was taken, so `-ArgumentList Math
    -TypeName IO.StreamWriter` read as Math). None: a COM object, an unknown parameter,
    or no type."""
    typename: str | None = None
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) > 1:
            name, _, glued = a[1:].partition(":")
            n = name.lower()
            if "comobject".startswith(n):
                return None
            if "typename".startswith(n):
                if glued:
                    typename = glued
                elif i + 1 < len(args):
                    typename = args[i + 1]
                    i += 1
            elif "argumentlist".startswith(n) or "property".startswith(n):
                if not glued and i + 1 < len(args) and not args[i + 1].startswith("-"):
                    i += 1  # its value (a word left by the parser)
            elif "strict".startswith(n):
                pass
            else:
                return None
        else:
            positional.append(a)
        i += 1
    if typename is not None:
        return typename
    return positional[0] if positional else None


def _replace_on_string(text: str, dot: int) -> bool:
    """Whether the `.Replace(` whose dot is at `dot` (in text with strings blanked) is
    called on a string."""
    before = text[:dot].rstrip()
    # a property can be anything on a line that builds objects: `select @{n='Name';
    # e={$_}}`, Add-Member, [pscustomobject] (review round 1, 2026-12-05)
    computed = bool(
        re.search(r"@\{|add-member|pscustomobject|psobject", text, re.IGNORECASE)
    )
    if before.endswith(("''", '""')):
        return True
    if before.endswith(")"):
        depth, i = 0, len(before) - 1
        while i >= 0:
            depth += {")": 1, "(": -1}.get(before[i], 0)
            if depth == 0:
                break
            i -= 1
        inner = before[i + 1 : -1].strip().lower()
        # one Get-Content alone: `(gc a | gi)`, `(gc a; gi b)` are files (review round 1)
        if re.match(r"(?:get-content|gc|cat|type)\b", inner) and not re.search(
            r"[|;&\n]", inner
        ):
            return True
        m = re.search(r"\.\s*([A-Za-z_]\w*)\s*$", before[:i])
        return bool(m and m.group(1).lower() in PS_STRING_MEMBERS and not computed)
    m = re.search(r"\.\s*([A-Za-z_]\w*)$", before)
    return bool(m and m.group(1).lower() in PS_STRING_MEMBERS and not computed)


# What a cast may convert a value to: a cast to a type with a constructor taking the value
# builds one (`[IO.StreamWriter]'x.txt'` creates the file; review round 1, 2026-12-05)
PS_CAST_TYPES = DOTNET_READ_TYPES - DOTNET_READ_ONLY_TYPES | {
    "pscustomobject", "psobject", "ordered", "void", "object", "xml", "hashtable",
    "string[]", "int[]", "char[]", "byte[]", "object[]", "io.fileinfo",
    "io.directoryinfo", "float", "single", "uint32", "uint64", "int16", "sbyte",
    "bigint", "numerics.biginteger", "net.ipaddress", "mailaddress", "switch", "type",
    "ref", "ipaddress", "cultureinfo", "short", "ushort", "ulong", "uint",
    "text.regularexpressions.regexoptions", "consolecolor", "stringcomparison",
}  # fmt: skip
# A value the parser leaves no word for: a parenthesised or subexpression value, an
# array or hashtable literal, a script block, a cast
_PS_NON_WORD = r"(?:[(@\[{]|\$\()"


def _ps_foreach_stage_refused(text: str) -> str | None:
    """A ForEach-Object stage whose member name is not a plain word (review round 1,
    2026-12-05: `% ('Delete')`, `% "Del$()ete"`, `ForEach-Object ('MoveTo') (x)`): outside
    its script blocks, the stage may hold no parenthesised value, subexpression, array,
    splat or wildcard. `text` has its plain strings blanked."""
    for m in re.finditer(
        r"(?:^|[|;{])\s*(?:%|foreach-object)(?=\s|$)|\|\s*foreach(?=\s|$)",
        text,
        re.IGNORECASE | re.MULTILINE,
    ):
        braces, j = 0, m.end()
        while j < len(text):
            c = text[j]
            if c == "{":
                braces += 1
            elif c == "}":
                if braces == 0:
                    break  # the end of a script block around the stage
                braces -= 1
            elif braces == 0:
                # `)`: the end of the parentheses around the stage, `(gci | % Name)`;
                # one the stage opened is refused at its `(` (review round 2)
                if c in "|;\n)":
                    break
                if c in "()@$[]*?" and not (c == "$" and text[j + 1 : j + 2].isalpha()):
                    return "name the member ForEach-Object calls with an expression"
            j += 1
    return None


def _ps_values_refused(text: str) -> str | None:
    """New-Object values and casts the word rules cannot see (review round 1,
    2026-12-05). `text` has its plain strings blanked; of a string with a subexpression
    only the subexpressions count (`"$($i): [OK] $n"` holds no cast; review round 2)."""
    text = re.sub(r"\"(?:[^\"`]|`.)*\"", lambda m: _ps_subexpressions(m.group(0)), text)
    why = _ps_foreach_stage_refused(text)
    if why:
        return why
    # `New-Object ('IO.StreamWriter')`, `-TypeName ($t)`: the type is an expression
    if re.search(rf"(?i)\bnew-object\s+(?:-t\w*\s*:?\s*)?{_PS_NON_WORD}", text):
        return "create an object whose type is an expression"
    # `-Property @{} IO.StreamWriter x`: the value leaves no word, so the type that
    # follows would read as the value
    if re.search(
        rf"(?i)\bnew-object\b[^|;\n)]*?\s-(?:a|p)\w*\s*:?\s*{_PS_NON_WORD}", text
    ):
        return "pass New-Object an argument list or property expression"
    for m in re.finditer(r"\[([A-Za-z_][\w.]*(?:\[\])?)\]\s*(?=['\"$(@\w])", text):
        kind = _dotnet_type(m.group(1))
        if kind not in PS_CAST_TYPES and kind.removesuffix("[]") not in PS_CAST_TYPES:
            return f"convert a value to [{m.group(1)}]"
    return None


def _ps_subexpressions(string: str) -> str:
    """The `$( … )` parts of a double-quoted string, the text around them blanked."""
    out: list[str] = []
    depth, i = 0, 0
    while i < len(string):
        if depth == 0 and string.startswith("$(", i):
            out.append("$(")
            depth, i = 1, i + 2
            continue
        if depth:
            c = string[i]
            depth += {"(": 1, ")": -1}.get(c, 0)
            out.append(c)
        i += 1
    return '"' + "".join(out) + '"'


def ps_expression_refused(line: str) -> str | None:
    """What a read-only agent's PowerShell line does beyond calling listed commands:
    computed calls, reflection, and methods that are not reading ones (review round 1,
    2026-12-04: `&('cm'+'d')`, `([type]'scriptblock')::Create`, `(Get-Item x).Delete()`,
    `| % Kill`). Single-quoted strings, here-strings and double-quoted strings without a
    subexpression are text, not code."""
    # a member named by a string: `.'Delete'()`, `.ForEach('Delete')` (ro-ps-settings)
    if re.search(r"\.\s*(?:'[^']*'|\"[^\"]*\")\s*\(", line):
        return "call a method named by a string"
    for m in re.finditer(r"\.\s*(?:foreach|where)\s*\(\s*(.)", line, re.IGNORECASE):
        if m.group(1) in "'\"":
            named = re.match(r"(['\"])(\w*)\1", line[m.start(1) :])
            if not named or not ps_read_member(named.group(2)):
                return "call a method named by a string on each item"
        elif m.group(1) not in "{)":
            return "pass something other than a script block to .ForEach()/.Where()"
    text = re.sub(r"@'.*?'@|@\".*?\"@", "''", line, flags=re.DOTALL)
    text = re.sub(r"'(?:[^']|'')*'", "''", text)
    text = re.sub(r"\"(?:[^\"`$]|`.|\$(?!\())*\"", '""', text)
    m = PS_EXPRESSION_REFUSED.search(text) or PS_COMPUTED_CALL.search(text)
    if m:
        return f"use `{m.group(0).strip()}`"
    why = _ps_values_refused(text)
    if why:
        return why
    # `New-Object System.Text.UTF8Encoding($false)`: the type name before the constructor
    # arguments is no method call; the new-object rule judges the type itself
    text = re.sub(r"(?i)\bnew-object\s+(?:-typename\s+)?[\w.]+", "new-object T", text)
    for m in re.finditer(r"(?<!:)\.\s*([A-Za-z_]\w*)\s*\(", text):
        if m.group(1).lower() == "replace":
            if not _replace_on_string(text, m.start()):
                return "call .Replace() on something that may be a file (use -replace)"
        elif not PS_READ_METHOD.fullmatch(m.group(1)):
            return f"call the method {m.group(1)}()"
    return None


def dotnet_call_refused(text: str) -> str | None:
    """The first `[type]::member` in PowerShell text that a read-only agent may not use."""
    for m in DOTNET_CALL.finditer(text):
        t, member = _dotnet_type(m.group(1)), m.group(2)
        if t.startswith("collections.") or t.endswith("[]"):
            continue  # typed lists and arrays: `[Collections.Generic.List[string]]::new()`
        if t not in DOTNET_READ_TYPES:
            return f"[{m.group(1)}]::{member}"
        if t in DOTNET_READ_ONLY_TYPES and not DOTNET_READ_METHODS.match(member):
            return f"[{m.group(1)}]::{member}"
    return None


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
# The names a shell gives the temp folder (Git Bash's /tmp is the Windows temp folder;
# elsewhere /tmp is a folder of its own). Without them the session state under it was
# protected under its literal path only.
_TEMP_FORM = re.compile(
    ("^(/tmp|" if os.name == "nt" else "^(")
    + r"\$TMPDIR|\$TEMP|\$TMP|\$\{TMPDIR\}|\$\{TEMP\}|\$\{TMP\}|%TEMP%|%TMP%"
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
PROJECTS_ROOT = os.path.normpath(
    os.environ.get("CLAUDE_PROJECTS_ROOT")
    or ("C:/dev" if os.name == "nt" else os.path.join(HOME_DIR, "dev"))
)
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
    if program == "gh":
        check_gh_confirmations(args)
        return
    if program in ("docker", "docker-compose", "podman"):
        check_docker_confirmations(program, args)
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


# ext-adopt A2 (2026-12-03): gh commands that delete or close something on GitHub, the
# user's to confirm (in auto mode only the classifier judged them before)
GH_DESTRUCTIVE = {
    "repo": {"delete", "archive", "rename"},
    "release": {"delete", "delete-asset"},
    "pr": {"merge", "close"},
    "issue": {"close", "delete", "transfer"},
    "secret": {"delete", "remove"},
    "variable": {"delete", "remove"},
    "label": {"delete"},
    "cache": {"delete"},
    "run": {"delete"},
    "gist": {"delete"},
    "ssh-key": {"delete"},
    "gpg-key": {"delete"},
}


def _command_words(args: list[str], valued: set[str]) -> list[str]:
    """The words of a CLI's command path, lower-cased: options left out, and the value
    after an option of `valued` (`-R o/r`, `-f x.yml`) too (review, 2026-12-03: a value
    took the place of the sub-command)."""
    words: list[str] = []
    k = 0
    while k < len(args):
        a = args[k]
        if a.startswith("-"):
            k += 2 if a in valued and "=" not in a else 1
            continue
        words.append(a.lower())
        k += 1
    return words


GH_VALUED = {"-R", "--repo", "--hostname"}
DOCKER_VALUED = {
    "-f", "--file", "-p", "--project-name", "-H", "--host", "-c", "--context", "--env-file",
    "--project-directory", "--profile", "--log-level", "--config",
}  # fmt: skip


def check_gh_confirmations(args: list[str]) -> None:
    words = _command_words(args, GH_VALUED)
    if len(words) >= 2 and words[1] in GH_DESTRUCTIVE.get(words[0], set()):
        _asks.append(
            f"`gh {words[0]} {words[1]}` deletes or closes something on GitHub"
        )
    elif words[:3] == ["repo", "deploy-key", "delete"]:
        _asks.append("`gh repo deploy-key delete` removes a deploy key")
    elif words[:2] == ["repo", "edit"] and any(
        a.lower().startswith("--visibility") for a in args
    ):
        _asks.append("`gh repo edit --visibility` can make a private repository public")


def check_docker_confirmations(program: str, args: list[str]) -> None:
    """ext-adopt A5 (2026-12-03): removing volumes deletes the data in them."""
    words = _command_words(args, DOCKER_VALUED)
    if program in ("docker", "podman") and words[:1] == ["compose"]:
        words = words[1:]
    volumes = any(
        a in ("-v", "--volumes") or a.lower().startswith("--volumes=") for a in args
    )
    if words[:2] in (["volume", "rm"], ["volume", "remove"], ["volume", "prune"]):
        _asks.append("removing docker volumes deletes the data in them")
    elif words[:1] == ["down"] and volumes:
        _asks.append("`compose down -v` deletes the volumes and their data")
    elif words[:2] == ["system", "prune"] and volumes:
        _asks.append("`docker system prune --volumes` deletes volumes and their data")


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


def _without_assignments(command: str, dialect: Dialect) -> str:
    """The PowerShell line with each statement's assignment taken off (`$x = rm zz` ->
    `rm zz`), for the write-target reader, which parses the text itself (ext-adopt H1).
    A line without one, or one that does not parse, comes back as it is."""
    if dialect != "powershell":
        return command
    from shellparse import ParseError, parse

    try:
        commands = parse(command, dialect)
    except ParseError:
        return command
    stripped = [_without_assignment(c.words) for c in commands]
    if all(s == c.words for s, c in zip(stripped, commands, strict=True)):
        return command
    parts: list[str] = []
    for words, c in zip(stripped, commands, strict=True):
        if not words:
            continue
        parts.append(
            " ".join(
                "'" + w.replace("'", "''") + "'"
                if re.search(r"[\s;|&'\"`(){}]", w)
                else w
                for w in words
            )
        )
        parts.append(c.op_after if c.op_after in ("|", ";", "&&", "||") else ";")
    return " ".join(parts[:-1])


def check_read_only_writes(command: str, dialect: Dialect, cwd: str) -> None:
    """A read-only subagent writes nothing a command line shows, outside the temp folder."""
    agent = read_only_agent()
    if not agent:
        return
    import tempfile

    from shellwrites import write_targets
    from verification import _inside

    targets, unknown = write_targets(
        _without_assignments(command, dialect), dialect, cwd
    )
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
        consumers: list[int] = []  # the stages after the first, which read the pipe
        k = i
        while True:
            progs.append(prog(k))
            if k != i:
                consumers.append(k)
            if commands[k].op_after not in ("|", "|&"):
                break
            k += 1
            while k < n and commands[k].nested:  # the next stage's substitutions
                progs.append(prog(k))
                k += 1
            if k >= n:
                break
        if any(p in DOWNLOADERS for p in progs) and any(
            _runs_piped_code(*program_and_args(commands[c])) for c in consumers
        ):
            block("pipe from internet to a shell")
        i = k + 1


def _runs_piped_code(program: str, args: list[str]) -> bool:
    """Whether a pipeline stage runs what the pipe sends: a shell or `iex`, or an
    interpreter that takes its program from stdin (`python3`, `node`, `python -`; not
    `python -c '…json…'`, which reads it as data; ext-adopt A1, 2026-12-03)."""
    if program in SCRIPT_RUNNERS or program in STDIN_CODE_RUNNERS:
        return (
            True  # also `ksh`, `cmd`, `source /dev/stdin`, `php` (review, 2026-12-03)
        )
    if _interpreter_family(program) is not None or program in AWKS:
        return stdin_is_code(program, args)
    inner = _run_by(program, args, [a for a in args if not a.startswith("-")])
    if inner and inner[0] != program:  # `uv run python -`, `uvx python`
        return _runs_piped_code(*inner)
    return False


# ---------------------------------------------------------------- hygiene-p3 (2026-12-01)
def _long_prefix(arg: str, name: str, least: int) -> bool:
    """Whether `arg` (its part before `=`) is `name` or an abbreviation of it at least
    `least` characters long, the way git's parse-options and GNU getopt_long read them."""
    head = arg.split("=", 1)[0]
    return len(head) >= least and name.startswith(head)


# Options of the wrappers a command can stand behind that take the next word as a value
# (when nothing follows them in the same word).
WRAPPER_VALUED = {
    "env": "uC", "timeout": "sk", "exec": "a", "sudo": "ugChpUrtD", "nice": "n",
    "stdbuf": "ioe", "time": "fo", "command": "", "nohup": "", "builtin": "",
    "ionice": "cnpPu", "taskset": "", "chrt": "TPD", "doas": "uC", "winpty": "",
    "chronic": "", "setsid": "",
}  # fmt: skip
# Words a wrapper takes before the program: `timeout 5`, `taskset 1`, `chrt 0`.
WRAPPER_POSITIONALS = {"timeout": 1, "taskset": 1, "chrt": 1}
# Long options of the wrappers, without and with a value in the next word; any other
# long option without `=` is not read (after_wrappers gives None).
WRAPPER_LONG = {
    "env": ({"--ignore-environment", "--null", "--debug"}, {"--unset", "--chdir"}),
    "timeout": (
        {"--foreground", "--preserve-status", "--verbose"},
        {"--signal", "--kill-after"},
    ),
    "nice": (set(), {"--adjustment"}),
    "stdbuf": (set(), {"--input", "--output", "--error"}),
    "sudo": ({"--non-interactive", "--preserve-env"}, {"--user", "--group"}),
}
KEYWORD_WORDS = {"do", "then", "else", "elif", "if", "while", "until", "{", "(", "!"}


def after_wrappers(words: list[str]) -> list[str] | None:
    """The words from the real program on: `VAR=x`, keywords and the wrappers of
    WRAPPER_VALUED are looked through with their option values (`env -u A python`,
    `timeout -s KILL 5 xargs rm`). None when a wrapper's options cannot be read (a long
    option without `=`): the caller does not know what runs."""
    k = 0
    while k < len(words):
        w = words[k]
        name = _basename(w)
        if re.fullmatch(r"[A-Za-z_]\w*=.*", w) or w in KEYWORD_WORDS:
            k += 1
            continue
        if name not in WRAPPER_VALUED:
            return words[k:]
        valued = WRAPPER_VALUED[name]
        flags, takes = WRAPPER_LONG.get(name, (set(), set()))
        k += 1
        while (
            k < len(words)
            and words[k].startswith(("-", "+"))
            and (words[k] != "-" or name == "env")  # `env -` is `env -i`
        ):
            a = words[k]
            if a == "--":
                k += 1
                break
            if a.startswith("--"):
                if name == "env" and a.startswith("--s"):
                    return None  # `env --split-string=…` runs its value
                if "=" not in a:
                    if any(_long_prefix(a, f, 4) for f in takes):
                        k += 1  # the value is the next word
                    elif not any(_long_prefix(a, f, 4) for f in flags):
                        return None
                k += 1
                continue
            for j, ch in enumerate(a[1:]):
                if name == "env" and ch == "S":
                    return None  # `env -S 'xargs rm'`: the value is the command
                if ch in valued:
                    if j + 2 == len(a):
                        k += 1  # the value is the next word
                    break
            k += 1
        k += WRAPPER_POSITIONALS.get(name, 0)  # the duration, the mask, the priority
        if name == "env":
            while k < len(words) and re.fullmatch(r"[A-Za-z_]\w*=.*", words[k]):
                k += 1
    return []


def lists_ignored_files(args: list[str], before: list[str] | None = None) -> bool:
    """Whether a git command can print the ignored files (where secret files live):
    `ls-files -i`/`--ignored`, `ls-files -o` unless `--exclude-standard` is its only
    exclude rule, `status --ignored`, `clean -x`/`-X` (a dry run names them),
    `check-ignore`, or a sub-command an alias may hide (`-c alias.*`, `--config-env`,
    `GIT_CONFIG_*` before git; review and audit, 2026-12-01 and 2026-12-02)."""
    sub = git_subcommand(args)
    head = args[: len(args) - len(sub)]
    if any("alias." in a.lower() for a in head) or any(
        w.upper().startswith("GIT_CONFIG") for w in before or []
    ):
        return True
    if not sub:
        return False
    opts = sub[1 : sub.index("--")] if "--" in sub else sub[1:]
    longs = [a for a in opts if a.startswith("--")]
    shorts = [a[1:] for a in opts if a.startswith("-") and not a.startswith("--")]
    if sub[0] == "ls-files":
        letters = "".join(shorts)
        ignored = "i" in letters or any(_long_prefix(a, "--ignored", 4) for a in longs)
        others = "o" in letters or any(_long_prefix(a, "--others", 4) for a in longs)
        standard = False
        other_rules = bool(set(letters) & set("xX"))
        for a in longs:
            if _long_prefix(a, "--exclude-standard", 11):
                standard = True
            elif _long_prefix(a, "--no-exclude-standard", 6):
                standard = False
            elif a.startswith("--exc"):
                other_rules = True  # --exclude, --exclude-from, --exclude-per-directory
        return ignored or (others and not (standard and not other_rules))
    if sub[0] == "status":  # `--ignored=no` lists none (step 6, 2026-12-03)
        return any(
            _long_prefix(a, "--ignored", 5) and a.partition("=")[2] != "no"
            for a in longs
        )
    if sub[0] == "clean":  # `-x`/`-X`, or an exclude rule such as `-e '!*'`
        return any(set(s) & set("xXe") for s in shorts) or any(
            a.startswith("--exc") for a in longs
        )
    if sub[0] == "add":  # `git add -nf .` names the ignored files it would add
        letters = "".join(shorts)
        dry = "n" in letters or any(_long_prefix(a, "--dry-run", 4) for a in longs)
        force = "f" in letters or any(_long_prefix(a, "--force", 4) for a in longs)
        return dry and force
    return sub[0] == "check-ignore"


# git sub-commands that can print the ignored files, given the right options
IGNORED_LISTERS = {"ls-files", "status", "clean", "check-ignore", "add"}
# A line that redefines what a program name runs: a function, an alias, PATH (step 6,
# 2026-12-03). On such a line a name filter may not be the filter it looks like.
REDEFINES = re.compile(
    r"(?:^|[;&|\n{(]\s*)(?:function\s|alias\s|unalias\s|set-alias\s|new-alias\s|sal\s"
    r"|nal\s|export\s+PATH\b|PATH=|\$env:PATH\b|hash\s+-p|enable\s"
    r"|(?:set|new)-item\s+(?:-path\s+)?['\"]?(?:function|alias):"
    r"|[\w.-]+\s*\(\s*\)\s*\{)",
    re.IGNORECASE,
)


# A PowerShell variable as an assignment target, after any type literals: `$x`, `$env:X`,
# `${x}`, `$h.k`, `$x.$y`, `$x[0]`.
PS_VARIABLE = re.compile(r"(?:\$\{[^}]+\}|\$[\w:]+)(?:\.\$?\w+|\[[^\]]*\])*")
PS_ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%=", "??="}
PS_ATTACHED_OP = re.compile(r"(?:[-+*/%]|\?\?)?=")


def _type_literals(word: str) -> int:
    """How many leading characters of `word` are balanced `[…]` type literals
    (`[int[]]`, `[List[string]]`, `[ValidateNotNull()][string]`); 0 when none, -1 when
    a bracket does not close."""
    i = 0
    while i < len(word) and word[i] == "[":
        depth, j = 0, i
        while j < len(word):
            depth += {"[": 1, "]": -1}.get(word[j], 0)
            if depth == 0:
                break
            j += 1
        if j >= len(word):
            return -1
        i = j + 1
    return i


def _target_end(word: str) -> int | None:
    """Where an assignment target ends in `word` (type literals, a variable, the
    parentheses and comma of `($a, $b)`), so that what follows is the operator or nothing;
    None when the word does not start with one. A word of type literals alone counts
    (`[string] $x`)."""
    k = 0
    while k < len(word) and word[k] == "(":
        k += 1
    t = _type_literals(word[k:])
    if t < 0:
        return None
    k += t
    m = PS_VARIABLE.match(word, k)
    if m:
        k = m.end()
    elif t == 0:
        return None
    while k < len(word) and word[k] in "),":
        k += 1
    return k


def _strip_assignment_once(words: list[str]) -> list[str] | None:
    """One assignment taken off the front of a PowerShell statement, or None."""
    if words and words[0] in PS_ASSIGN_OPS:
        return words[
            1:
        ]  # `($x) = git …`: the parser leaves the target as its own command
    # The parser splits a target with parentheses inside (`[ValidateNotNull()][string]$x`
    # -> `[ValidateNotNull`, `][string]$x`): an operator whose words before it are all
    # pieces of a target, one of them with a variable, ends one.
    op_at = next((i for i, w in enumerate(words[:6]) if i and w in PS_ASSIGN_OPS), None)
    if (
        op_at is not None
        and all(re.fullmatch(r"[\[\]()\w.:$,{}]+", w) for w in words[:op_at])
        and any("$" in w for w in words[:op_at])
    ):
        return words[op_at + 1 :]
    k = 0
    while k < len(words):
        if words[k] in (",", "(", ")"):
            k += 1
            continue
        end = _target_end(words[k])
        if end is None:
            break
        rest_of_word = words[k][end:]
        if rest_of_word:
            op = PS_ATTACHED_OP.match(rest_of_word)
            if not op or k == 0 and end == 0:
                return None
            after = rest_of_word[op.end() :]
            return ([after] if after else []) + words[k + 1 :]
        k += 1
    if 0 < k < len(words):
        if words[k] in PS_ASSIGN_OPS:
            return words[k + 1 :]
        op = PS_ATTACHED_OP.match(words[k])
        if op and op.end() < len(words[k]):  # `$x =git push`
            return [words[k][op.end() :], *words[k + 1 :]]
    return None


def _without_assignment(words: list[str]) -> list[str]:
    """A PowerShell assignment's command: `$f = git …` -> `git …`, taken off as many times
    as the statement chains them (`$x = $y = git …`), behind type literals (`[string] $x`,
    `[List[string]]$x`), `($x) =`, `$a, $b =`, `${x} =`, `$x.$y =`, `+=`, and the attached
    `$x=git …` / `$x =git …`; then a call operator (`. git …`, `& git …`) is taken off too
    (ext-adopt H1 and its review, 2026-12-03: each of these hid the command from every
    rule). What is left must run something: one value (a path, a here-string, a number)
    stays where it was, an argument of the assignment, so the secret-file rules keep
    judging it."""

    def runs(rest: list[str]) -> bool:
        return len(rest) > 1 or (
            len(rest) == 1 and bool(re.fullmatch(r"[A-Za-z][\w.-]*", rest[0]))
        )

    current = words
    while True:
        stripped = _strip_assignment_once(current)
        if stripped is None:
            break
        if not runs(stripped) and not (stripped[:1] and stripped[0] in (".", "&")):
            return words if current is words else current
        current = stripped
    if (
        len(current) > 1
        and current[0] in (".", "&")
        and not current[1].startswith(("$", "(", "{"))
    ):
        current = current[1:]  # `. git push`: the call operator runs the program named
    return current


def _git_in(words: list[str]) -> int | None:
    """Where git stands in a command's words: first, or behind `VAR=x` prefixes, wrappers
    with their option values (`timeout 5 git`, `nice -n 5 git`, `env -u X git`) or a
    PowerShell assignment (`$f = git …`); None when the command is not git's."""
    lead = after_wrappers(_without_assignment(words))
    if lead and _basename(lead[0]) == "git":
        return len(words) - len(lead)
    if lead is not None and not (lead and _basename(lead[0]) in COMMAND_RUNNERS):
        return None  # another program (`echo git ls-files`) is not git's
    # behind a wrapper not read here or a command runner (`strace git`): judge from the
    # first git word (rounds 4 and 5, 2026-12-03)
    return next((k for k, w in enumerate(words) if _basename(w) == "git"), None)


def check_ignored_listing(
    cmd: SimpleCommand,
    whole_line: bool,
    downstream: list[tuple[str, list[str]]] | None,
    line: str = "",
    was_assigned: bool = False,
) -> None:
    """G4: `git ls-files -oi --exclude-standard | xargs cat` prints every ignored file, the
    place secrets live, without naming one. The ignored list may be printed, or piped into
    name filters as the whole line; substituted, assigned, piped into anything else, or
    redirected on a line that goes on, it is refused."""
    at = _git_in(cmd.words)
    if at is None:
        return
    # git's own words: redirect operators and their targets (`> $S/st.txt`, `2 >& 1`,
    # `>file`) are the shell's, not git's (step 6, 2026-12-03)
    args: list[str] = []
    skip = False
    for w in cmd.words[at + 1 :]:
        if skip:
            skip = False
            continue
        if w in REDIRECTS or re.fullmatch(r"\d*[<>]+&?", w) or re.match(r"\d*[<>]", w):
            if args and args[-1].isdigit():
                args.pop()  # the `2` of a split `2>`
            # `>file`, `2>file` carry their target; a bare operator takes the next word
            skip = bool(re.fullmatch(r"\d*[<>]+&?|[<>|&]+", w)) or w in REDIRECTS
            continue
        args.append(w)
    piped = cmd.op_after in ("|", "|&")
    filtered = bool(downstream) and all(
        name_filter_ok(p, a) for p, a in downstream or []
    )
    # stdout (`>`, `1>`, `&>`, PowerShell `*>`), not `2>`: the parser splits `2>` into
    # `2` and `>` (round 5, 2026-12-03), so a `>` after a `2` that the raw line writes
    # as `2>` is stderr's
    words = cmd.words
    redirected = any(
        re.match(r"[1&*]?>", w)
        and not (k > 0 and words[k - 1] == "2" and w.startswith(">") and "2>" in line)
        for k, w in enumerate(words)
    )
    assigned = (
        was_assigned
        or "=" in cmd.words[:at]
        or any(w.startswith("$") for w in cmd.words[:at])
    )
    passed_on = (
        getattr(cmd, "nested", False)
        or assigned
        or (piped and not filtered)
        or (redirected and not whole_line)
    )
    if not passed_on:
        return
    sub = git_subcommand(args)
    # a word the guard cannot read (`$o`, `$(…)`, `{a,b}`) may be the option or the
    # sub-command that lists the ignored files (round 3, 2026-12-03)
    hidden = re.compile(r"[$`{]|^@\w")  # `@a` is PowerShell splatting
    unreadable = bool(sub) and (
        bool(hidden.search(sub[0]))
        or (sub[0] in IGNORED_LISTERS and any(hidden.search(w) for w in sub[1:]))
    )
    if unreadable or lists_ignored_files(args, cmd.words[:at]):
        block(
            "git lists the ignored files (where secret files live) into another program; "
            "list them on a line of their own, piped only into name filters "
            "(`git status --ignored --porcelain | grep x` as the whole command)"
        )


# What a read-only subagent's xargs may run: programs that only read and print.
XARGS_READERS = {
    "grep", "egrep", "fgrep", "cat", "head", "tail", "wc", "ls", "stat", "file", "echo",
    "printf",
}  # fmt: skip
XARGS_VALUED = set("adEILnPs")  # the value is the rest of the word or the next word
XARGS_OPTIONAL = set("eil")  # an optional value, only ever the rest of the word
XARGS_LONG_VALUED = (
    "--arg-file", "--delimiter", "--max-args", "--max-procs", "--max-chars",
    "--process-slot-var",
)  # fmt: skip
# Programs that run other commands and that after_wrappers does not look through.
COMMAND_RUNNERS = {
    "unbuffer", "parallel", "flock", "watch", "strace", "ltrace", "script", "coproc",
}  # fmt: skip


def xargs_program(words: list[str]) -> str:
    """What `words` (an xargs and its arguments) run: `""` for xargs' default echo. xargs
    options with values are skipped (`xargs -I cat rm` runs rm)."""
    k = 1
    while k < len(words):
        a = words[k]
        if a == "--":
            k += 1
            break
        if a.startswith("--"):
            if "=" not in a and any(_long_prefix(a, n, 4) for n in XARGS_LONG_VALUED):
                k += 1
            k += 1
            continue
        if a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:]):
                if ch in XARGS_VALUED:
                    if j + 2 == len(a):
                        k += 1  # the value is the next word
                    break
                if ch in XARGS_OPTIONAL:
                    break
            k += 1
            continue
        break
    return _basename(words[k]) if k < len(words) else ""


# Programs that always take their program text from a pipe that feeds them.
STDIN_CODE_RUNNERS = (
    SCRIPT_RUNNERS
    | PS_HOSTS
    | {"source", ".", "eval", "busybox", "wsl", "cmd", "ksh", "mksh", "ash", "fish"}
    | {"csh", "tcsh", "php", "pypy", "pypy3", "deno", "bun", "lua"}
)
AWKS = {"awk", "gawk", "mawk", "nawk"}  # the program is an argument; `-f -` reads stdin
STDIN_NAMES = {"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"}


def _slashes(text: str) -> str:
    """`/dev//stdin`, `/dev/./stdin` -> `/dev/stdin` (the kernel reads them alike)."""
    return re.sub(r"/(?:\.?/)+", "/", text.replace("\\", "/"))


def is_stdin_name(word: str) -> bool:
    return _slashes(word.strip("'\"")) in STDIN_NAMES


# The data-only forms, per interpreter family: option letters that take no value (a
# cluster of them), then the letters whose word or cluster end says "the code follows".
NO_VALUE_LETTERS = {
    "python": "IuBEsSOqbdvR", "node": "", "ruby": "nlpaw", "perl": "nlpaw",
    "shell": "eux",
}  # fmt: skip
CODE_LETTERS = {"python": "cm", "node": "ep", "ruby": "e", "perl": "eE", "shell": "c"}


def _interpreter_family(program: str) -> str | None:
    if re.fullmatch(r"python(\d+(\.\d+)*)?w?|py", program):
        return "python"
    if program in ("node", "ruby", "perl"):
        return program
    if program in POSIX_SHELLS:
        return "shell"
    return None


AWK_PROGRAM_FILES = ("--file", "--include", "--exec")


def _stdin_path(value: str) -> bool:
    """A program-file value that may be stdin: a stdin name, a path through `/dev/std…`,
    `/dev/fd/`, `/proc/` (`/dev/../dev/stdin`), or a glob (`/de?/stdin`)."""
    text = _slashes(value.strip("'\""))
    return (
        is_stdin_name(value)
        or bool(re.search(r"/dev/(std|fd/)|/proc/", text))
        or bool(re.search(r"[*?\[]", text))
    )


def _awk_reads_stdin(args: list[str]) -> bool:
    """Whether awk takes program text from stdin: the value of `-f`/`-i`/`-E` (attached,
    `-f-`, or the next word, `-f /de?/stdin`) or of `--file`/`--include`/`--exec` (and
    their abbreviations) is one (_stdin_path), or the program text has gawk's `@include`
    of one. The program text and the data operands are not judged otherwise: `print >
    "/dev/stderr"` and a data file `-` are ordinary (rounds 4 and 5, 2026-12-03)."""
    program_given = False
    k = 0
    while k < len(args):
        a = args[k]
        value: str | None = None
        if a == "--":
            break
        if re.fullmatch(r"-[fiE].*", a):
            value = a[2:] or (args[k + 1] if k + 1 < len(args) else "")
            k += 0 if a[2:] else 1
            program_given |= a[1] == "f"
        elif a.startswith("--"):
            head, eq, rest = a.partition("=")
            if any(_long_prefix(head, n, 3) for n in AWK_PROGRAM_FILES):
                value = rest if eq else (args[k + 1] if k + 1 < len(args) else "")
                k += 0 if eq else 1
                program_given |= _long_prefix(head, "--file", 3)
        elif not a.startswith("-") and not program_given:
            if "@include" in a and re.search(r"/dev/|/proc/|[\"']-[\"']", a):
                return True
            program_given = True  # the program text; the words after it are data
        if value is not None and _stdin_path(value):
            return True
        k += 1
    return False


def stdin_is_code(program: str, args: list[str]) -> bool:
    """Whether a program fed by a pipe may take its program text from that pipe (G5). An
    allow-list: data goes only into `<interpreter> [plain flags] -c|-e|-m <code>` or a
    script file (`git diff | python -I -c '…'`, `| perl -ne '…'`, `| python x.py`); any
    other option, a value option, `+x`, `-` or `/dev/stdin` counts as code from the pipe
    (re-review and re-audit, 2026-12-02). A shell's `-c` code that reads stdin
    (`source /dev/stdin`) counts too."""
    if "$" in program or "`" in program:
        return True
    if program in AWKS:
        return _awk_reads_stdin(args)
    family = _interpreter_family(program)
    if family is None:
        return program in STDIN_CODE_RUNNERS
    plain, codes = NO_VALUE_LETTERS[family], CODE_LETTERS[family]
    k = 0
    while k < len(args):
        a = args[k]
        if is_stdin_name(a):
            return True
        if family == "node" and a in ("--eval", "--print"):
            return False
        if a.startswith("-") and not a.startswith("--") and len(a) > 1:
            letters = a[1:]
            if family == "python" and re.fullmatch(r"\d+(\.\d+)?(-\d+)?", letters):
                k += 1  # `py -3`, `py -3.12`: the launcher's version
                continue
            if family == "python" and letters[0] in "XW":
                k += 1 if len(letters) > 1 else 2  # `-X utf8`, `-Wignore`: a value
                continue
            if letters[-1] in codes and set(letters[:-1]) <= set(plain):
                code = _slashes(args[k + 1]) if k + 1 < len(args) else ""
                return family == "shell" and any(n in code for n in STDIN_NAMES - {"-"})
            if set(letters) <= set(plain):
                k += 1
                continue
            return True  # a value option or one not read here
        # an option not read here counts as code; a script file means the pipe is data
        return a.startswith(("-", "+"))
    return True  # no code given: the program is what the pipe sends


def check_read_only_pipeline_stage(
    commands: Sequence[SimpleCommand],
    index: int,
    program: str,
    dialect: Dialect = "bash",
    line: str = "",
) -> None:
    """A read-only subagent: no program text through a pipe (G5), sed scripts that only
    print or write in place (G6, G7), xargs only into readers (G8), no command runners
    that hide what they run (`parallel`, `unbuffer`), no program named by a variable, no
    wrapper whose options cannot be read. A PowerShell assignment is judged by the command
    it assigns from, and a bare `$x` there is a value, not a call (round 3, 2026-12-03)."""
    agent = read_only_agent()
    if not agent:
        return
    cmd = commands[index]

    def refuse(what: str) -> None:
        block(READ_ONLY_REASON.format(agent=agent, what=what))

    words = list(cmd.words)
    called = False
    if dialect == "powershell":
        refused = dotnet_call_refused(" ".join(words))
        if refused:
            refuse(f"call {refused}")
        refused = ps_expression_refused(line)
        if refused:
            refuse(refused)
        words = _without_assignment(words)
        if not words:
            return  # `$env:X='y'`: a value is set, nothing runs
        if words[0] in ("&", ".") and len(words) > 1:
            words, called = words[1:], True
    lead = after_wrappers(words)
    if lead is None:
        refuse("run a command behind wrapper options the guard cannot read")
    lead = lead or []
    # A PowerShell statement that starts with a value (`$x -eq 1`, `$_.Name`, `[int]$n =
    # 5`, `$x += 1`) is an expression and runs nothing (round 4, 2026-12-03: refusing them
    # broke if/foreach/ForEach-Object). The parser drops the call operator, so the raw
    # line tells whether this statement is called: `& $c`, `& "$c"`, `. ($c)`, `.$c`
    # (round 5, 2026-12-03: judged per statement, `&` elsewhere on the line is not it).
    if (
        dialect == "powershell"
        and not called
        and lead
        and (re.match(r"[$\[@(]", lead[0]) or "$" in lead[0])  # `"exit $x"` too
        and not re.match(r"[&.][\"'$({]", lead[0])
        and not re.search(
            r"(?:^|[;|{(\n])\s*[&.]\s*\(?\s*[\"']?" + re.escape(lead[0]), line
        )
    ):
        return
    name = _basename(lead[0]) if lead else program
    rest = lead[1:]
    if "$" in name or "`" in name:
        refuse("run a program named by a variable or a substitution")
    if name in COMMAND_RUNNERS or program in COMMAND_RUNNERS:
        refuse(f"run a command through `{name}`")
    if dialect == "bash" and lead and "{" in lead[0]:
        # brace expansion makes the name: `{cmd,} /c x` runs cmd (review round 1)
        refuse("run a program whose name a brace expansion makes")
    # a parser fragment is no program: `( … ) 2>&1` leaves `2`, `[byte[]](0xEF,0xBB)`
    # leaves `0xef,0xbb` (ro-allowlist step 2: 6 of 37 closed calls); a path or an .exe
    # is a program whatever its name (`Temp/7.exe`, review round 1)
    fragment = (
        bool(lead)
        and not re.search(r"[\\/]|\.exe$", lead[0], re.IGNORECASE)
        and (
            (dialect == "powershell" and "," in name)
            or bool(re.fullmatch(r"0x[0-9a-f]+|\d+(\.\d+)?", name))
        )
    )
    if (
        name
        and name not in READ_ONLY_PROGRAMS
        and not fragment
        # a script file is the interpreters' recorded limit (`python x.py` runs too)
        and not lead[0].lower().endswith((".ps1", ".sh", ".py"))
        and _runs_as_command(lead, dialect, line)
    ):
        refuse(f"run `{name}` (not on READ_ONLY_PROGRAMS in hooks/guard.py)")
    if name == "schtasks" and not any(a.lower() in ("/query", "-query") for a in rest):
        refuse("change a scheduled task (only `schtasks /query`)")
    if name == "icacls" and any(a.lower().lstrip("/-") in ICACLS_CHANGES for a in rest):
        refuse("change permissions with icacls")
    if name == "new-object":
        kind = new_object_type(rest)
        # a type name has no path in it: Windows drops the trailing dot of
        # `Collections./../x.txt` (review round 1, 2026-12-05)
        if (
            kind is None
            or not re.fullmatch(
                r"[A-Za-z_]\w*(?:\.\w+)*(?:\[[\w.,\[\] ]*\])?", kind.strip("'\"")
            )
            or (
                _dotnet_type(kind.strip("'\"")) not in DOTNET_READ_TYPES
                and not _dotnet_type(kind.strip("'\"")).startswith("collections.")
            )
        ):
            refuse(f"create a `{kind or 'COM or unreadable'}` object")
    if name in ("%", "foreach-object", "foreach") and dialect == "powershell":
        why = foreach_member_refused(rest)
        if why:
            refuse(why)
    if name == "sqlite3" and not any(
        a.lower() in ("-readonly", "-version", "--version") for a in rest
    ):
        refuse("open a database without `-readonly`")
    if name == "pnpm":
        sub = next((a.lower() for a in rest if not a.startswith("-")), "")
        if sub in PNPM_CHANGES:
            refuse(f"change the project's packages (`pnpm {sub}`)")
    if name in ("source", ".") and rest[:1] and is_stdin_name(rest[0]):
        refuse(f"run `{name}` on what stdin sends")
    prev = index - 1
    while prev >= 0 and commands[prev].nested and not cmd.nested:
        prev -= 1  # a substitution of this stage runs before it; look past it
    # a command inside a block or substitution is fed only by a pipe inside it, not by
    # the outer one (`$files | ForEach-Object { $_.Name }`)
    inner_pipe = not cmd.nested or (prev >= 0 and commands[prev].nested)
    if inner_pipe and prev >= 0 and commands[prev].op_after in ("|", "|&"):
        inner = None
        if _interpreter_family(name) is None:
            inner = _run_by(name, rest, [a for a in rest if not a.startswith("-")])
        if stdin_is_code(*(inner or (name, rest))):
            refuse("pipe program text into a shell or interpreter")
    if name == "sed":  # also behind a wrapper (`stdbuf -o0 sed …`)
        if any(a.startswith("--") and _long_prefix(a, "--in-place", 3) for a in rest):
            refuse("edit a file in place with sed")
        for a in rest:  # a short `-i` in a cluster, before any `-e`/`-f`/`-l` value
            if a.startswith("-") and not a.startswith("--"):
                letters = re.split(r"[efl]", a[1:], maxsplit=1)[0]
                if "i" in letters:
                    refuse("edit a file in place with sed")
        scripts = _sed_scripts(rest)
        if scripts is None or not all(sed_script_prints_only(s) for s in scripts):
            refuse("run a sed script that does more than print")
    if name == "xargs":
        ran = xargs_program(lead)
        if ran and ran not in XARGS_READERS:
            refuse(f"run `{ran}` through xargs")


SED_PRINT_COMMANDS = set("pdl=qQnNPDhHgGxz")
SED_SAFE_S_FLAGS = set("gpiImM0123456789")


def _skip_bracket(script: str, k: int) -> int | None:
    """The index after a bracket expression starting at `script[k] == "["` (`[]x]`,
    `[^]x]`, `[[:space:]]`), else None. Inside it a delimiter is an ordinary character,
    as GNU sed reads `s/[/]/x/`."""
    n = len(script)
    j = k + 1
    if j < n and script[j] == "^":
        j += 1
    if j < n and script[j] == "]":
        j += 1
    while j < n:
        if script[j] == "[" and j + 1 < n and script[j + 1] in ":.=":
            end = script.find(script[j + 1] + "]", j + 2)
            if end < 0:
                return None
            j = end + 2
            continue
        if script[j] == "]":
            return j + 1
        j += 1
    return None


def _skip_regex(script: str, k: int, delim: str) -> int | None:
    """The index of the delimiter that ends a regex starting at `k`, else None."""
    n = len(script)
    while k < n and script[k] != delim:
        if script[k] == "\\":
            k += 2
        elif script[k] == "[":
            after = _skip_bracket(script, k)
            if after is None:
                return None
            k = after
        else:
            k += 1
    return k if k < n else None


def _sed_address(script: str, k: int) -> int | None:
    """The index after an address (`12`, `$`, `/re/`, `\\%re%`, `first~step`), else None
    (also for a regex that does not end)."""
    if k < len(script) and (script[k].isdigit() or script[k] == "$"):
        while k < len(script) and (script[k].isdigit() or script[k] in "$~"):
            k += 1
        return k
    if k < len(script) and script[k] in "/\\":
        delim = script[k] if script[k] == "/" else script[k + 1 : k + 2]
        if not delim:
            return None
        end = _skip_regex(script, k + (1 if script[k] == "/" else 2), delim)
        if end is None:
            return None
        k = end + 1
        while k < len(script) and script[k] in "IM":  # /re/I
            k += 1
        return k
    return None


def sed_script_prints_only(script: str) -> bool:
    """Whether a sed script only selects and prints (G6, G7): addresses (`addr,+N` and
    `addr,~N` too), `s///` with harmless flags, `y///`, labels and the printing commands.
    `e`, `w`, `W`, `r`, `R`, the `e`/`w` flags of `s`, text commands and anything not read
    here count as unsafe. A label ends at a blank, as GNU sed reads `:a w x`; a bracket
    expression hides the delimiter, as in `s/[/]/x/`."""
    k, n = 0, len(script)
    while k < n:
        c = script[k]
        if c in " \t\n;{}!":
            k += 1
            continue
        if c == "#":
            end = script.find("\n", k)
            k = n if end < 0 else end
            continue
        if c in "/\\" or c.isdigit() or c == "$":
            nxt = _sed_address(script, k)
            if nxt is None:
                return False
            k = nxt
            if k < n and script[k] == ",":
                if k + 1 < n and script[k + 1] in "+~":
                    k += 2
                    while k < n and script[k].isdigit():
                        k += 1
                    continue
                after = _sed_address(script, k + 1)
                if after is None:
                    return False
                k = after
            continue
        if c in SED_PRINT_COMMANDS:
            k += 1
            continue
        if c in ":bTt":  # a label or a branch to one: a word, after optional blanks
            k += 1
            while k < n and script[k] in " \t":
                k += 1
            while k < n and script[k] not in " \t;\n}":
                k += 1
            continue
        if c in "sy" and k + 1 < n:
            delim = script[k + 1]
            if delim in "\\\n":
                return False
            if c == "s":
                end = _skip_regex(script, k + 2, delim)  # the regex: brackets count
            else:
                end = script.find(delim, k + 2)
            if end is None or end < 0:
                return False
            j = end + 1  # the replacement: a bracket there is a plain character
            while j < n and script[j] != delim:
                j += 2 if script[j] == "\\" else 1
            if j >= n:
                return False
            j += 1
            flags_end = j
            while flags_end < n and script[flags_end] not in ";\n}":
                flags_end += 1
            flags = script[j:flags_end].strip()
            if c == "s" and not set(flags) <= SED_SAFE_S_FLAGS:
                return False  # `w file`, `e`, or something not read here
            if c == "y" and flags:
                return False
            k = flags_end
            continue
        return False
    return True


def _sed_scripts(args: list[str]) -> list[str] | None:
    """The scripts of a sed command line: the `-e` values (attached, `-e'w x'`, or in a
    cluster, `-ne…`), the `--expression` values and their abbreviations (`--e=…`), else its
    first plain word. None when the script comes from a file (`-f`, see sed_reads_script)."""
    scripts: list[str] = []
    plain: list[str] = []
    k = 0
    while k < len(args):
        a = args[k]
        if a == "--":
            plain += args[k + 1 :]
            break
        if sed_reads_script(a):
            return None
        if a.startswith("--"):
            head, eq, value = a.partition("=")
            if _long_prefix(head, "--expression", 3):
                if not eq:
                    value = args[k + 1] if k + 1 < len(args) else ""
                    k += 1
                scripts.append(value)
            elif not eq and _long_prefix(head, "--line-length", 3):
                k += 1
            k += 1
            continue
        if a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:]):
                if ch in "el":
                    value = a[j + 2 :]
                    if not value:
                        value = args[k + 1] if k + 1 < len(args) else ""
                        k += 1
                    if ch == "e":
                        scripts.append(value)
                    break
                if ch == "i":  # the rest is the backup suffix
                    break
            k += 1
            continue
        plain.append(a)
        k += 1
    if scripts:
        return scripts
    return plain[:1] or None


RECURSIVE_GREPS = {"grep", "egrep", "fgrep"}
GREP_SHORT_VALUED = set("ABCDdefmX")  # -X MATCHER: undocumented, still takes a value
GREP_LONG_VALUED = (
    "--regexp", "--file", "--max-count", "--after-context", "--before-context",
    "--context", "--label", "--include", "--exclude", "--exclude-dir", "--exclude-from",
    "--binary-files", "--devices", "--directories", "--group-separator",
)  # fmt: skip
GREP_FILTERS = ("include", "exclude", "exclude-dir", "exclude-from")
SIGHT_LIMIT = 10000  # entries looked at per start folder: the check stays fast
SKIPPED_SUBDIRS = (".git", "node_modules", ".venv")


def _recurse_value(value: str) -> bool:
    """`-d`/`--directories` values grep reads as `recurse` (argmatch takes a prefix)."""
    return len(value) >= 3 and "recurse".startswith(value)


def _grep_reading(args: list[str]) -> tuple[bool, list[str], dict[str, list[str]]]:
    """How a grep reads: whether it recurses (`-r`, a cluster `-rA3`, `--recur`,
    `-d rec`, `--dir=recurse`), its start words (option values and the pattern left
    out), and its file filters."""
    recursive = False
    pattern_given = False
    filters: dict[str, list[str]] = {f: [] for f in (*GREP_FILTERS, "order")}
    plain: list[str] = []
    k = 0
    while k < len(args):
        a = args[k]
        if a == "--":
            plain += args[k + 1 :]
            break
        if a.startswith("--"):
            head, eq, value = a.partition("=")
            valued = next((n for n in GREP_LONG_VALUED if head == n), None) or next(
                (n for n in GREP_LONG_VALUED if _long_prefix(head, n, 4)), None
            )
            if _long_prefix(head, "--recursive", 5) or _long_prefix(
                head, "--dereference-recursive", 5
            ):
                recursive = True
            elif valued:
                if not eq:
                    value = args[k + 1] if k + 1 < len(args) else ""
                    k += 1
                pattern_given |= valued in ("--regexp", "--file")
                recursive |= valued == "--directories" and _recurse_value(value)
                if valued[2:] in filters:
                    filters[valued[2:]].append(value.strip("'\""))
                if valued in ("--include", "--exclude"):
                    filters["order"].append(
                        f"{valued[2:]}={value.strip(chr(39) + '"')}"
                    )
            k += 1
            continue
        if a.startswith("-") and len(a) > 1:
            body = a[1:]
            for j, ch in enumerate(body):
                if ch in "rR":
                    recursive = True
                elif ch in GREP_SHORT_VALUED:
                    value = body[j + 1 :]
                    if not value:
                        value = args[k + 1] if k + 1 < len(args) else ""
                        k += 1
                    pattern_given |= ch in "ef"
                    recursive |= ch == "d" and _recurse_value(value)
                    break
            k += 1
            continue
        plain.append(a)
        k += 1
    return recursive, (plain if pattern_given else plain[1:]), filters


FINDSTR_SWITCH = re.compile(r"(?://?|-)([A-Za-z]+)(?::(.*))?")


def _findstr_reading(args: list[str]) -> tuple[bool, list[str]]:
    """Whether a findstr recurses (`/s`, `//s` from Git Bash, `-s`, a cluster `/si`) and
    the folders it searches: those of `/d:a;b`, else the folders its file specs start in."""
    letters = ""
    plain: list[str] = []
    pattern_given = False
    dirs: list[str] = []
    for a in args:
        m = FINDSTR_SWITCH.fullmatch(a)
        if not m:
            plain.append(a)
            continue
        name = m.group(1).lower()
        letters += name
        if m.group(2) is not None:
            pattern_given |= name[-1:] in "cg"
            if name[-1:] == "d":
                dirs += [d for d in m.group(2).split(";") if d]
    specs = plain if pattern_given else plain[1:]
    starts = dirs or [os.path.dirname(s) or "." for s in specs] or ["."]
    return "s" in letters, starts


def _secrets_in_sight(folder: str) -> list[str] | None:
    """The secret files directly in `folder` or one folder below it (`sub/.env`), or None
    when more than SIGHT_LIMIT entries would have to be looked at."""
    hits: list[str] = []
    seen = 0
    subdirs: list[os.DirEntry[str]] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                seen += 1
                if seen > SIGHT_LIMIT:
                    return None
                if entry.is_file() and is_secret_path(entry.path):
                    hits.append(entry.name)
                elif entry.is_dir() and entry.name not in SKIPPED_SUBDIRS:
                    subdirs.append(entry)
    except OSError:
        return hits
    for sub in subdirs:
        seen += 1  # opening a folder costs even when it is empty
        try:
            with os.scandir(sub.path) as entries:
                for entry in entries:
                    seen += 1
                    if seen > SIGHT_LIMIT:
                        return None
                    # the whole path: `.aws/credentials`, `.ssh/config` are secret by
                    # their folder (round 3, 2026-12-03)
                    if entry.is_file() and is_secret_path(entry.path):
                        hits.append(f"{sub.name}/{entry.name}")
        except OSError:
            continue
    return hits


def _filtered_out(hit: str, filters: dict[str, list[str]]) -> bool:
    """Whether grep's filters leave the secret file `hit` (`name` or `sub/name`) unread.
    GNU grep: the last --include/--exclude that matches a file decides; a file none
    matches is read unless the first of them is an --include (round 3, 2026-12-03).
    Python's fnmatch reads a bracket (`[^.]`) unlike grep's, and a brace is the shell's:
    a pattern with either does not count. Such an exclude excludes nothing here, and such
    an include makes the outcome unknown (the file counts as read)."""
    import fnmatch

    *dirs, name = hit.split("/")
    exclude_dirs = [p for p in filters["exclude-dir"] if not re.search(r"[\[{]", p)]
    if any(fnmatch.fnmatchcase(d, p) for d in dirs for p in exclude_dirs):
        return True
    order = [tuple(e.split("=", 1)) for e in filters.get("order", [])]
    if any(k == "include" and re.search(r"[\[{]", p) for k, p in order):
        return False
    last = None
    for kind, pattern in order:
        if not re.search(r"[\[{]", pattern) and fnmatch.fnmatchcase(name, pattern):
            last = kind
    if last is not None:
        return last == "exclude"
    return bool(order) and order[0][0] == "include"


def check_recursive_search(program: str, args: list[str], here: str) -> None:
    """G9 (user decision 2026-12-01): a recursive grep (or `findstr /s`) from a folder with
    a secret file in sight (in it or one level down) prints that file's matching lines.
    Refused unless the search's filters leave every such file out; a folder without one in
    sight is searched as before. A start the guard cannot read (`"$d"`, `$(pwd)`) is
    refused: a variable can name any folder (re-audit, 2026-12-02)."""
    filters: dict[str, list[str]] = {f: [] for f in GREP_FILTERS}
    if program in RECURSIVE_GREPS:
        recursive, starts, filters = _grep_reading(args)
        starts = starts or ["."]
    elif program == "findstr":
        recursive, starts = _findstr_reading(args)
    else:
        return
    if not recursive:
        return
    import glob  # lazy: only a recursive search needs it

    folders: list[tuple[str, str]] = []
    for start in starts:
        if "{" in start:  # the shell expands `{sub,zz}`; the guard does not
            block(
                f"a recursive search from {start} starts in folders the guard cannot "
                "tell; name each folder"
            )
        if "$" in start or "`" in start or "%" in start:
            told = as_path(start, here)  # `$HOME/x`, `$(pwd)`, `$env:TEMP` are known
            if told:
                if os.path.isdir(told):
                    folders.append((start, told))
                continue
            block(
                f"a recursive search from {start} starts in a folder the guard cannot "
                "tell; name the folder, or search the tracked files with `git grep` "
                "(without --no-index or --untracked)"
            )
        if re.search(r"[*?\[]", start):
            # a glob: grep recurses into the folders it matches, not the one it is in
            base = start if os.path.isabs(start) else os.path.join(here, start)
            folders += [(m, m) for m in glob.glob(base) if os.path.isdir(m)]
            continue
        folder = as_path(start, here)
        if folder and os.path.isdir(folder):
            folders.append((start, folder))
    for start, folder in folders:
        hits = _secrets_in_sight(folder)
        if hits is None:
            block(
                f"a recursive search from {start} reaches more files than the guard can "
                "look through for secret files; search a narrower folder or the tracked "
                "files with `git grep` (without --no-index or --untracked)"
            )
        left = [h for h in hits or [] if not _filtered_out(h, filters)]
        if left and program == "findstr":
            block(
                f"a recursive findstr from {start} reads the secret file {left[0]} in "
                "it; search a folder without one, or the tracked files with `git grep` "
                "(without --no-index or --untracked)"
            )
        if left:
            block(
                f"a recursive search from {start} reads the secret file {left[0]} in it; "
                f"add --exclude='{left[0].rsplit('/', 1)[-1]}' (--exclude-dir for a "
                "folder) or search the tracked files with `git grep` (without "
                "--no-index or --untracked)"
            )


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
    from shellparse import ParseError, SimpleCommand, parse, program_and_args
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
    assigned: set[int] = set()  # statements whose value is kept (G4: a list passed on)
    if dialect == "powershell":
        # ext-adopt H1: every rule below judges the command an assignment runs
        unassigned = []
        for k, c in enumerate(commands):
            words = _without_assignment(c.words)
            if words != c.words:
                assigned.add(k)
            unassigned.append(SimpleCommand(words, c.heredoc, c.op_after, c.nested))
        commands = unassigned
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
        # final audit / hygiene-p3 G1-G3: the listing is names only when git (and the
        # filters it is piped through) is the whole line; a statement before it can
        # redefine a filter or git itself (`function git { cat "$3"; }`, an alias, PATH).
        # Each tool call starts a fresh shell.
        whole_line = index == 0 and len(commands) == 1 + len(downstream or [])
        # G4 (step 6, 2026-12-03): an ignored listing may go into name filters in a
        # longer line too, when the line redefines no program (the corpus had 30 such
        # `git status --ignored | head` lines); the names-only exception keeps whole_line
        listing_downstream = (
            downstream
            if not REDEFINES.search(command)
            else ([] if downstream else None)
        )
        if downstream and not whole_line:
            downstream = []
        if program == "git" and whole_line and git_names_only(cmd, args, downstream):
            data = set(range(len(args)))  # names a file, cannot print it
        check_ignored_listing(
            cmd, whole_line, listing_downstream, command, index in assigned
        )
        check_read_only_pipeline_stage(commands, index, program, dialect, command)
        # also behind a wrapper (`ionice grep -r`); behind one whose options are not
        # read, from the first search word (round 4, 2026-12-03)
        lead = after_wrappers(list(cmd.words))
        if lead is None:
            k = next(
                (
                    k
                    for k, w in enumerate(cmd.words)
                    if _basename(w) in RECURSIVE_GREPS | {"findstr"}
                ),
                None,
            )
            lead = list(cmd.words[k:]) if k is not None else []
        if lead:
            check_recursive_search(_basename(lead[0]), lead[1:], here)
        check_recursive_search(program, args, here)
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
                # a relative name is the file it names from here: `.npmrc` in the user
                # profile (review round 2, 2026-12-03); only a file-like word outside
                # code (`discipline` in `python -c` text from ~/.claude is no path)
                full_tok = (
                    as_path(tok, here)
                    if tok
                    and k not in code
                    and "." in tok
                    and not tok.startswith("-")
                    and "/" not in tok
                    else None
                )
                if full_tok and is_secret_path(full_tok):
                    block_secret(tok, f"command touches a secret file ({full_tok})")
                # git's `<revision>:<path>` and `-L<range>:<path>` name a file too
                path = tok.rpartition(":")[2] if program == "git" else ""
                if path and path != tok and is_secret_path(path):
                    block_secret(path, f"command touches a secret file ({path})")
        # the first word too, split like the arguments: after a PowerShell assignment it
        # can be a value list (`$a, $b = '.env', 'x'` leaves `.env,`; review, 2026-12-03)
        for tok in re.split(r"[\s'\"<>|;&()=,]+", cmd.words[0] if cmd.words else ""):
            if tok and is_secret_path(tok):
                block_secret(tok, f"command touches a secret file ({tok})")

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


PROJECT_SETTINGS_REASON = (
    "this changes {path}: a project's Claude Code settings can add hooks and permissions "
    "that run in every later session there; the user confirms such a change"
)


def is_project_settings(full: str) -> bool:
    """ext-adopt A6 (2026-12-03): a project's `.claude/settings.json` or
    `settings.local.json` (the live ones under ~/.claude have their own rule), also by a
    Windows alias of the name (`settings.json.`, `settings.json::$DATA`)."""
    norm = os.path.normpath(windows_path_aliases(full))
    return (
        os.path.basename(norm).lower() in LIVE_FILES
        and os.path.basename(os.path.dirname(norm)).lower() == ".claude"
        and not is_live_config(full)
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


# A project's settings named anywhere inside a word, behind a variable too
# (`$o.claude/settings.json`, `-o.claude/settings.json`); the Windows aliases of the name
# (`settings.json.`, `settings.json::$DATA`) still end in the same text
SETTINGS_TEXT = re.compile(r"\.claude[\\/]+settings(?:\.local)?\.json", re.IGNORECASE)


def _settings_target_words(command: str, dialect: Dialect) -> list[str]:
    """The parsed words of a line that can name a write target (ro-ps-settings,
    2026-12-05): every write target the reader saw, its unresolved ones too, and every word
    as written. A reader's input counts too (`cat .claude/settings.json > $out` asks):
    exempting it opened a new variant in each review, an assignment, `-OutVariable`,
    `Tee-Object` (ro-settings-reader). Only parsed words, quotes taken off: counting raw
    tokens against parsed ones drew a new bypass in each review (ro-revert-settings). A
    line the parser refuses: the pieces of its text, quotes taken off."""
    from shellparse import ParseError, parse
    from shellwrites import _command_targets

    try:
        commands = parse(command, dialect)
    except ParseError:  # the pieces between separators, quotes taken off (as HEAD did)
        return re.split(r"[\s<>|;&()]+", re.sub(r"['\"`]", "", command))
    words: list[str] = []
    for cmd in commands:
        # the words as written, not program_and_args: the program slot is a basename, and
        # an assignment (`$p='.claude/settings.json'`) lands there (review round 1)
        words += _command_targets(cmd, dialect) + cmd.words
    return words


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

    targets, unknown = write_targets(
        _without_assignments(command, dialect), dialect, cwd
    )
    if unknown:
        # a write whose target the reader could not tell (`'settings.json::$DATA'` reads as
        # a variable): a word that, its Windows aliases taken off, names a project's
        # settings counts as one of the targets (review round 2, 2026-12-03)
        for word in _settings_target_words(command, dialect):
            # `.claude./x`, `.claude/./x`, `a/../x`: the aliases taken off first
            m = SETTINGS_TEXT.search(word) or SETTINGS_TEXT.search(
                windows_path_aliases(word)
            )
            if m:
                # the folder before it is unknown; the one in cwd names the reason
                full = as_path(m.group(0), cwd) or m.group(0)
                if full not in targets:
                    targets.append(full)
    return (
        [
            POLICY_SHELL_REASON.format(path=t)
            for t in targets
            if os.path.basename(t).lower() == POLICY_FILE
        ]
        + [LIVE_REASON.format(path=t) for t in targets if is_live_config(t)]
        + [
            PROJECT_SETTINGS_REASON.format(path=t)
            for t in targets
            if is_project_settings(t)
        ]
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
        # the file a Windows alias names (`x::$DATA` would otherwise read as a variable)
        full = (
            as_path(windows_path_aliases(str(path)), str(_ctx["cwd"])) if path else None
        )
        if full and is_secret_path(full):  # `.npmrc` with the session in the profile
            block_secret(str(path), f"access to secret file {path}")
        if full and in_protected(full):
            block(PROTECTED_REASON.format(path=path))
        if full and tool != "Read" and changes_policy(tool, ti, full):
            ask(POLICY_REASON.format(path=path))
        if full and tool != "Read" and is_live_config(full):
            ask(LIVE_REASON.format(path=path))
        if full and tool != "Read" and is_project_settings(full):
            ask(PROJECT_SETTINGS_REASON.format(path=path))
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
