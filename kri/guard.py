"""Shell command denylist.

`check_command` looks at a command *before* it is offered for approval and
returns a refusal reason, or None. It applies even when approvals are off
(`/auto`).

This is a guardrail against mistakes, NOT a sandbox. A program that does
damage from inside (`python -c "..."`, a script the model just wrote, an
encoded string) is not visible here. The approval prompt is still the real
control.
"""

from __future__ import annotations

import fnmatch
import platform
import posixpath
import re
import shlex
from pathlib import Path

from .redact import is_secret_file

_SEPARATORS = set(";&|()")
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "cmd", "powershell", "pwsh"}
_WRAPPERS = {
    "env", "nohup", "time", "nice", "command", "exec", "call", "start",
    "xargs", "timeout", "stdbuf", "setsid", "builtin",
}
_KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "{", "!"}
_ELEVATION = {"sudo", "su", "doas", "runas"}
_SYSTEM = {
    "format", "mkfs", "fdisk", "parted", "diskpart", "shutdown", "reboot",
    "halt", "poweroff", "vssadmin", "bcdedit", "format-volume", "clear-disk",
    "stop-computer", "restart-computer",
}
# First non-option argument of these is a pattern, not a path.
_PATTERN_FIRST = {"grep", "egrep", "fgrep", "rg", "sed", "awk"}
_NULL_DEVICES = {"/dev/null", "/dev/stdout", "/dev/stderr", "nul"}
_HOME_VARS = re.compile(
    r"^(\$\{?home\b|\$env:|%(userprofile|homepath|homedrive|appdata|"
    r"localappdata|systemroot|systemdrive|windir|programfiles|programdata|"
    r"temp|tmp)%)",
    re.IGNORECASE,
)


def check_command(command: str, root: Path, windows: bool | None = None) -> str | None:
    """Return why `command` is refused, or None if it may be offered."""
    if windows is None:
        windows = platform.system() == "Windows"
    if re.search(r":\(\)\s*\{.*\|.*&", command):
        return "fork bomb"
    return _check(command, root.resolve(), windows, 0)


def _tokenize(command: str, windows: bool) -> list[str]:
    text = command
    if windows:
        text = text.replace("^", "").replace("\\", "/")
        # cmd allows `del/s` and `rd/s/q` with no space.
        text = re.sub(
            r"(?i)(^|[\s;&|(])(del|erase|rd|rmdir|format)(?=/)", r"\1\2 ", text
        )
    else:
        text = text.replace("\\\n", " ")
    text = text.replace("$(", " ; ").replace("`", " ; ").replace("\n", " ; ")
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes, e.g. an apostrophe on cmd.exe
        tokens = re.sub(r"[\"']", "", text).split()

    if not windows:
        return tokens
    out: list[str] = []
    for tok in tokens:
        if re.fullmatch(r"(/[A-Za-z?](:[^/]*)?){2,}", tok):  # /s/q
            out.extend("/" + part for part in tok.split("/") if part)
        else:
            out.append(tok)
    return out


def _segments(tokens: list[str]) -> list[tuple[str, list[str]]]:
    """Split into (preceding operator, words) pairs."""
    result: list[tuple[str, list[str]]] = []
    op, words = "", []
    for tok in tokens:
        if tok and set(tok) <= _SEPARATORS:
            if words:
                result.append((op, words))
            op, words = tok, []
        else:
            words.append(tok)
    if words:
        result.append((op, words))
    return result


def _program(word: str) -> str:
    name = word.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat|com)$", "", name.lstrip("@"))


def _check(command: str, root: Path, windows: bool, depth: int) -> str | None:
    if depth > 3:
        return "shells nested too deeply to inspect"
    for op, words in _segments(_tokenize(command, windows)):
        reason = _check_segment(op, words, root, windows, depth)
        if reason:
            return reason
    return None


def _check_segment(
    op: str, words: list[str], root: Path, windows: bool, depth: int
) -> str | None:
    original = words
    start = 0
    while start < len(words) and re.match(r"^[A-Za-z_]\w*=", words[start]):
        start += 1
    words = words[start:]
    while words and _program(words[0]) in _WRAPPERS | _KEYWORDS:
        wrapper, words = _program(words[0]), words[1:]
        if wrapper == "timeout":  # options may take values; skip to duration
            for i, word in enumerate(words):
                if re.fullmatch(r"\d+(\.\d+)?[smhd]?", word):
                    words = words[i + 1:]
                    break
        while words and (
            words[0].startswith("-")
            or re.match(r"^[A-Za-z_]\w*=", words[0])
            or re.fullmatch(r"\d+[smhd]?", words[0])
        ):
            words = words[1:]

    # Every word is checked for protected and outside paths. The program
    # itself may live outside the project (/usr/bin/python).
    command_at = len(original) - len(words)
    pattern_at = _pattern_index(words)
    if pattern_at is not None:
        pattern_at += command_at
    for i, word in enumerate(original):
        if i == pattern_at:
            continue
        reason = _check_path(
            word, root, windows, is_program=i in (start, command_at)
        )
        if reason:
            return reason
    if not words:
        return None

    prog, args = _program(words[0]), words[1:]
    low = [a.lower() for a in args]

    if prog in _ELEVATION:
        return f"'{prog}' (privilege elevation)"
    if prog in _SYSTEM or prog.startswith("mkfs."):
        return f"'{prog}' (disk or system command)"
    if prog == "dd" and any(a.startswith("of=/dev/") for a in low):
        return "dd writing to a device"
    if prog == "reg" and low[:1] == ["delete"]:
        return "registry deletion"
    if prog == "cipher" and any(a.startswith("/w") for a in low):
        return "disk wipe"
    if prog in ("iex", "invoke-expression"):
        return "Invoke-Expression"

    if prog in _SHELLS:
        if op in ("|", "|&") and not any(not a.startswith(("-", "/")) for a in args):
            return "piping text into a shell"
        if prog in ("powershell", "pwsh") and any(a.startswith("-e") and "-encodedcommand".startswith(a) for a in low):
            return "encoded PowerShell command"
        for i, a in enumerate(low):
            if a in ("-c", "-lc", "/c", "/k", "-command"):
                return _check(" ".join(args[i + 1:]), root, windows, depth + 1)
        if prog in ("powershell", "pwsh"):
            return _check(" ".join(args), root, windows, depth + 1) if args else None
        return None
    if prog == "eval":
        return _check(" ".join(args), root, windows, depth + 1)

    if prog in ("del", "erase", "rd", "rmdir") and "/s" in low:
        return f"'{prog} /s' (recursive delete)"
    if prog in ("remove-item", "ri", "rm", "rmdir", "del", "rd") and any(
        a.startswith("-r") and "-recurse".startswith(a) for a in low
    ) and prog != "rm":
        return "recursive Remove-Item"
    if prog == "rm":
        recursive = any(
            a == "--recursive" or re.fullmatch(r"-[a-z]*r[a-z]*", a) for a in low
        )
        if recursive:
            targets = [a for a in args if not a.startswith("-")]
            if not targets:
                return "recursive delete with targets supplied at run time"
            for target in targets:
                reason = _check_delete_target(target, root)
                if reason:
                    return reason
    if prog == "find" and (
        "-delete" in low
        or any(_program(a) in ("rm", "shred") for a in args)
    ):
        return "find that deletes files"

    if prog == "git":
        return _check_git(args)
    return None


def _pattern_index(words: list[str]) -> int | None:
    if not words or _program(words[0]) not in _PATTERN_FIRST:
        return None
    for word in words[1:]:
        if re.match(r"^-[A-Za-z]*[ef]|^--(regexp|file|files)\b", word):
            return None  # the pattern comes from an option, or there is none
    for i, word in enumerate(words[1:], 1):
        if not word.startswith("-"):
            return i
    return None


def _check_delete_target(target: str, root: Path) -> str | None:
    clean = target.replace("\\", "/")
    while clean.startswith("./"):
        clean = clean[2:]
    first = clean.split("/", 1)[0]
    if "$" in clean or "%" in clean:
        return f"recursive delete of an unexpanded variable ({target})"
    if any(c in first for c in "*?[{"):
        return f"recursive delete with a top-level wildcard ({target})"
    resolved = (root / (clean or ".")).resolve()
    if resolved == root or root not in resolved.parents:
        return f"recursive delete of the project root or outside it ({target})"
    return None


def _check_path(word: str, root: Path, windows: bool, is_program: bool) -> str | None:
    value = word.replace("\\", "/")
    if value.lower().startswith("file:"):
        return "file: URL"
    if "://" in value:
        return None
    if value.startswith("-"):
        attached = re.match(r"^-[A-Za-z](?=[/~]|\.\.)", value)
        if "=" in value:
            value = value.split("=", 1)[1]
        elif attached:
            value = value[attached.end():]
    elif re.match(r"^[A-Za-z_]\w*=", value):
        value = value.split("=", 1)[1]
    if not value:
        return None

    parts = [p.lower() for p in value.split("/")]
    # Windows ignores trailing dots and spaces in names.
    if any((p.rstrip(". ") if windows else p) == ".git" for p in parts):
        return "access to .git/"
    if is_secret_file(parts[-1]):
        return "access to a .env file"
    last = parts[-1]
    if last.startswith(".") and any(c in last for c in "*?["):
        if any(fnmatch.fnmatch(n, last) for n in (".env", ".env.local", ".git")):
            return "wildcard that matches .env or .git"

    if is_program or value.lower() in _NULL_DEVICES:
        return None
    if _HOME_VARS.match(value):
        return f"path outside the project root ({word})"
    if windows and re.fullmatch(r"/[A-Za-z?\-]{1,4}(:[^/]*)?", value):
        return None  # a cmd switch such as /b or /i, not a path
    looks_outside = (
        value.startswith(("/", "~"))
        or ".." in parts
        or (windows and re.match(r"^[A-Za-z]:", value))
    )
    if not looks_outside:
        return None
    if value.startswith("~"):
        return f"path outside the project root ({word})"
    if windows and re.match(r"^[A-Za-z]:", value):
        # Compared as text, so the rule behaves the same on every platform.
        target = posixpath.normpath(value).lower()
        base = root.as_posix().lower().rstrip("/")
        if target != base and not target.startswith(base + "/"):
            return f"path outside the project root ({word})"
        return None
    try:
        resolved = (root / value).resolve()
    except (OSError, ValueError):
        return f"unreadable path ({word})"
    if resolved != root and root not in resolved.parents:
        return f"path outside the project root ({word})"
    return None


def _check_git(args: list[str]) -> str | None:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-c" and i + 1 < len(args) and args[i + 1].lower().startswith("alias."):
            return "inline git alias"
        i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
    if i >= len(args):
        return None
    sub, rest = args[i].lower(), args[i + 1:]

    def flag(short: str, *longs: str) -> bool:
        return any(
            a.split("=", 1)[0] in longs
            or (short and re.fullmatch(rf"-[A-Za-z]*{short}[A-Za-z]*", a))
            for a in rest
        )

    bad = (
        sub in ("rebase", "filter-branch", "filter-repo", "update-ref", "replace")
        or (sub == "push" and (
            flag("f", "--force", "--force-with-lease", "--mirror", "--delete", "--prune")
            or flag("d")
            or any(a.startswith(("+", ":")) for a in rest)
        ))
        or (sub == "reset" and (
            flag("", "--hard", "--merge", "--keep")
            or any(re.search(r"[~^]|@\{|^[0-9a-f]{7,40}$", a) for a in rest)
        ))
        or (sub == "commit" and flag("", "--amend"))
        or (sub == "clean" and flag("f", "--force"))
        or (sub == "branch" and (flag("D", "--force") or flag("f") or flag("M")))
        or (sub == "tag" and flag("d", "--delete", "--force"))
        or (sub == "tag" and flag("f"))
        or (sub == "stash" and rest[:1] in (["drop"], ["clear"]))
        or (sub == "reflog" and rest[:1] in (["expire"], ["delete"]))
        or (sub == "gc" and flag("", "--prune"))
        or (sub in ("checkout", "restore") and "." in rest)
    )
    if bad:
        return f"'git {sub}' that rewrites history or discards work"
    if sub == "config" and flag("", "--global", "--system"):
        return "changing git config outside the project"
    return None
