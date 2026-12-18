"""Is there a newer release of the manager, and moving to it.

The launcher (affinity-on-linux-manager.py) tells the manager which release it is (AFFINITY_MANAGER_RELEASE) and
where the kept launcher is (AFFINITY_MANAGER_LAUNCHER). A manager started any
other way -- from a clone, or from a branch for testing -- has no release, and
is never offered an update: there is nothing sensible to compare it with.

The check is one small request with a short timeout, made off the UI thread
by the caller. Any failure is silence. Being offline is normal, and a manager
that complains about it at every start would be worse than one that never
checks.

Updating is never done without being asked. "Update and restart" runs the
kept launcher without --cached, which downloads the latest release and starts
it in place of this process.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import settings

TIMEOUT = 5                      # seconds; a slow answer is no answer
SKIP_KEY = "skipped_manager_release"
DEFAULT_REPO = "https://github.com/jfacemyer/Affinity-on-Linux-Manager"

# As the launcher reads them: "v1.3.0", "v1.0", or "v1.0-rc1" before "v1.0".
_TAG = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:-rc(\d+))?")
_FINAL = 1 << 30


def version_of(tag: str) -> tuple[int, int, int, int] | None:
    m = _TAG.fullmatch((tag or "").strip())
    return ((int(m[1]), int(m[2]), int(m[3] or 0),
             int(m[4]) if m[4] else _FINAL) if m else None)


@dataclass(frozen=True)
class Release:
    tag: str
    notes: str          # the release's own text, Markdown
    url: str            # its page, for "What's new" in a browser


def current() -> str | None:
    """The release this manager is, or None if it was not started as one."""
    tag = os.environ.get("AFFINITY_MANAGER_RELEASE", "").strip()
    return tag if version_of(tag) else None


def launcher() -> Path | None:
    raw = os.environ.get("AFFINITY_MANAGER_LAUNCHER", "").strip()
    path = Path(raw) if raw else None
    return path if path is not None and path.is_file() else None


def repo() -> str:
    return (os.environ.get("AFFINITY_MANAGER_SELF_REPO", "").strip().rstrip("/")
            or DEFAULT_REPO)


def api_url(repo_url: str) -> str:
    if repo_url.startswith("https://github.com/"):
        return ("https://api.github.com/repos/"
                + repo_url.removeprefix("https://github.com/") + "/releases/latest")
    scheme, _, rest = repo_url.partition("://")
    host, _, owner_name = rest.partition("/")
    return f"{scheme}://{host}/api/v1/repos/{owner_name}/releases/latest"


def fetch_latest(repo_url: str | None = None, timeout: float = TIMEOUT) -> Release | None:
    """The latest release, or None for any failure at all."""
    request = urllib.request.Request(api_url(repo_url or repo()),
                                     headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except (OSError, ValueError):
        return None
    tag = str(data.get("tag_name", ""))
    if version_of(tag) is None:
        return None
    return Release(tag=tag, notes=str(data.get("body") or ""),
                   url=str(data.get("html_url") or ""))


def worth_offering(latest: Release | None, running: str | None = None) -> bool:
    """Offer it if it is newer than what runs and the user has not skipped it."""
    running = current() if running is None else running
    if latest is None or running is None:
        return False
    new, old = version_of(latest.tag), version_of(running)
    if new is None or old is None or new <= old:
        return False
    return settings.get(SKIP_KEY) != latest.tag


def skip(release: Release) -> None:
    """Not this one. A later release is offered again."""
    settings.set(SKIP_KEY, release.tag)


def fetch_failed(environ: dict[str, str] | None = None) -> str:
    """Why the launcher started an older copy than the newest release, or ""
    (AFFINITY_MANAGER_FETCH_FAILED, which it sets when a download failed)."""
    env = os.environ if environ is None else environ
    return env.get("AFFINITY_MANAGER_FETCH_FAILED", "").strip()


def restart_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for the relaunched launcher.

    A branch name handed to the launcher would make it start that branch
    instead of the latest release, and the restarted manager would never be
    offered an update again. So: the manager's own repository, and no branch."""
    env = dict(os.environ if environ is None else environ)
    env["AFFINITY_MANAGER_REPO"] = repo()
    env.pop("AFFINITY_MANAGER_BRANCH", None)
    env.pop("AFFINITY_MANAGER_FROM_URL", None)
    env.pop("AFFINITY_MANAGER_FETCH_FAILED", None)
    return env


def restart_command(argv: list[str] | None = None) -> list[str] | None:
    """The command that downloads the latest release and starts it, or None
    when there is no kept launcher to run."""
    path = launcher()
    if path is None:
        return None
    args = [a for a in (sys.argv[1:] if argv is None else argv) if a != "--cached"]
    return [sys.executable, str(path), *args]
