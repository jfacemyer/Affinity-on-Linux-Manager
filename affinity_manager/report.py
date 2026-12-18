"""Report a problem: the logs that help, in one file, safe to attach.

A GitHub link can fill in an issue's title and text, never attach a file,
and uploading one from here would need the user's GitHub login. So the
report is one plain-text file, written where the browser's file picker
looks first (the Downloads folder), shown selected in the file manager, and
dragged into the issue by the user, who can read every line of it first.

What goes in: the system (distribution, desktop, the manager and where it
came from, the kernel, processor, memory and graphics cards with their
drivers), and for a prefix its Wine and Affinity, what is running in it,
the manager's log of it, its last install's steps, its last Start and
check, the end of Wine's output (aolm-wine.log), of Affinity's Log.txt and
of the loader's log, and the sign-in router's log. Each is cut to its last part: the end is where the
problem is.

What comes out: the home folder (as ~), the user name, the computer's name,
email addresses, and anything shaped like a sign-in code or token. Nothing
from the registry and no credentials are read at all.
"""

from __future__ import annotations

import getpass
import json
import os
import platform
import re
import socket
import time
from pathlib import Path

from . import gpus, installlog, liveness, prefixlog, probe, registry, startcheck

TAIL = 256 * 1024          # bytes kept from the end of each log
REPORT_PREFIX = "affinity-on-linux-report-"

MANAGER_REPO = "jfacemyer/Affinity-on-Linux-Manager"
TESTING_REPO = "jfacemyer/Affinity-on-Linux-Manager-Testing"
# Its name before 2026-12-18; a manager installed from there still says so.
OLD_TESTING_REPO = "jfacemyer/Affinity-on-Linux-Testing"

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
# A sign-in code or token is long; an exit code is not, and stays. The key
# may be quoted, as in JSON: "access_token": "...".
_SECRET = re.compile(r"(?i)\b(code|exchangeId|token|access_token|refresh_token|id_token|"
                     r"password|secret)(\"?\s*[=:]\s*)(\"?)[^\s&\"',;]{16,}")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}")
_JWT = re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}")


def redact(text: str, *, home: str | None = None, user: str | None = None,
           host: str | None = None) -> str:
    """The text with nothing that names the user or could sign in as him."""
    home = home if home is not None else str(Path.home())
    user = user if user is not None else getpass.getuser()
    host = host if host is not None else socket.gethostname()
    if home and home != "/":
        text = text.replace(home, "~")
    text = _JWT.sub("<token>", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} <removed>", text)
    text = _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}<removed>", text)
    text = _EMAIL.sub("<email>", text)
    for word, stand_in in ((user, "<user>"), (host, "<computer>")):
        if word and len(word) >= 3:
            text = re.sub(rf"(?<![\w-]){re.escape(word)}(?![\w-])", stand_in, text,
                          flags=re.IGNORECASE)
    return text


def tail(path: Path, limit: int = TAIL) -> str:
    """The end of a file, from a line start; "" when it is not there."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            data = f.read()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace")
    if size > limit:
        text = "[... the start is left out ...]\n" + text.split("\n", 1)[-1]
    return text


def _user_file(prefix: Path, rel: str) -> Path | None:
    """A file under the prefix's Windows user. Not the first folder in
    drive_c/users: every prefix has a "Default" there, which sorts first."""
    users = prefix / "drive_c" / "users"
    for name in (probe.windows_user(prefix), getpass.getuser()):
        if name and (users / name / rel).is_file():
            return users / name / rel
    found = [p for p in users.glob("*/" + rel)
             if p.is_file() and p.relative_to(users).parts[0] not in ("Default", "Public")]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def sources(prefix: Path) -> list[tuple[str, Path]]:
    """The prefix's log files worth reading, (title, path)."""
    found = [("Wine's output (aolm-wine.log)", prefix / "aolm-wine.log"),
             ("Affinity's MSI install log", prefix / "affinity-msi.log"),
             ("Affinity's Log.txt", _user_file(prefix, "AppData/Roaming/Affinity/Affinity/3.0/Log.txt")),
             ("The loader's log", _user_file(prefix, "AppData/Local/AffinityOnLinux/affinity-on-linux.log"))]
    return [(title, path) for title, path in found if path is not None and path.is_file()]


def _first_line(path: str, key: str = "") -> str:
    try:
        for line in Path(path).read_text(errors="replace").splitlines():
            if line.startswith(key):
                return line.split(":", 1)[1].strip() if key else line.strip()
    except OSError:
        pass
    return ""


def _memory() -> str:
    kb = _first_line("/proc/meminfo", "MemTotal").split()
    return f"{int(kb[0]) / 1048576:.0f} GiB" if kb and kb[0].isdigit() else ""


def hardware() -> dict:
    """What a graphics or start-up problem is usually about: the kernel, the
    processor, the memory and each graphics card with its driver."""
    facts = {"Kernel": platform.release(),
             "Processor": " ".join(filter(None, (_first_line("/proc/cpuinfo", "model name"),
                                                 f"({os.cpu_count()} threads)"))),
             "Memory": _memory()}
    try:
        for n, gpu in enumerate(gpus.listing(), 1):
            facts[f"Graphics {n}"] = f"{gpu.label} [{gpu.vendor}:{gpu.device}]"
    except OSError:
        pass
    nvidia = _first_line("/proc/driver/nvidia/version")
    if nvidia:
        facts["NVIDIA driver"] = nvidia
    return facts


def _last_check(prefix: Path) -> str:
    try:
        found = startcheck.saved(prefix, registry.manager_dir() / "startchecks")
    except OSError:
        return ""
    return json.dumps(found[-1][1], indent=1, default=str) if found else ""


def _install_steps(name: str) -> str:
    runs = installlog.runs(name)
    if not runs:
        return ""
    return json.dumps(runs[-1], indent=1, default=str)


def facts_text(facts: dict) -> str:
    return "\n".join(f"{k}: {v}" for k, v in facts.items() if v)


def gather(facts: dict, prefix: Path | None = None, name: str | None = None,
           *, what: str = "") -> str:
    """The whole report, redacted."""
    parts = [f"Affinity on Linux report, {time.strftime('%Y-%m-%d %H:%M')}",
             "", facts_text(facts), facts_text(hardware())]
    if what:
        parts += ["", f"What happened: {what}"]
    if prefix is not None:
        parts += ["", f"== Prefix {name or prefix.name} =="]
        try:
            parts.append(liveness.scan(prefix).summary())
        except OSError:
            pass
        if name:
            log = prefixlog.path_for(name)
            if log.is_file():
                parts += ["", "== The manager's log of this prefix ==", tail(log)]
            steps = _install_steps(name)
            if steps:
                parts += ["", "== Its last install or update, step by step ==", steps]
        check = _last_check(prefix)
        if check:
            parts += ["", "== Its last Start and check ==", check]
        for title, path in sources(prefix):
            parts += ["", f"== {title} ==", tail(path)]
    router_log = registry.manager_dir() / "sign-in" / "sign-in.log"
    if router_log.is_file():
        parts += ["", "== The sign-in handler's log ==", tail(router_log, 32 * 1024)]
    return redact("\n".join(parts).rstrip() + "\n")


def downloads_dir() -> Path:
    """Where the browser's file picker looks first: XDG's Downloads folder."""
    config = Path(os.environ.get("XDG_CONFIG_HOME", "") or Path.home() / ".config")
    try:
        for line in (config / "user-dirs.dirs").read_text().splitlines():
            if line.startswith("XDG_DOWNLOAD_DIR="):
                value = line.split("=", 1)[1].strip().strip('"')
                path = Path(value.replace("$HOME", str(Path.home())))
                if path.is_dir():
                    return path
    except OSError:
        pass
    default = Path.home() / "Downloads"
    return default if default.is_dir() else Path.home()


def write(text: str, folder: Path | None = None) -> Path:
    folder = folder or downloads_dir()
    path = folder / f"{REPORT_PREFIX}{time.strftime('%Y-%m-%d-%H%M%S')}.txt"
    path.write_text(text, encoding="utf-8")
    return path


def manager_repo(self_repo: str) -> str:
    """Where a problem with this manager goes: the testing repository when
    it runs from there (the build being tested is its business)."""
    here = self_repo.rstrip("/")
    if any(here.endswith("/" + repo) for repo in (TESTING_REPO, OLD_TESTING_REPO)):
        return TESTING_REPO
    return MANAGER_REPO
