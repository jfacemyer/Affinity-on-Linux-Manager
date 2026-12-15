"""Start Affinity with a fresh profile, the old one kept aside (queue O10).

The old Ubuntu launcher did this by itself whenever Affinity ran without a
main window: it moved the whole profile (settings, brushes, workspaces, the
Canva sign-in's record) to a dated folder and started again. A slow first
start, OpenCL starting up or a sign-in dialog also has no main window yet,
so it could set aside a healthy profile. Here it is only offered, by Start
and check when Affinity is running and shows no window, and done on his yes.
Nothing is deleted: the old profile stays beside the new one.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import startcheck

SUFFIX = ".kept-"


def profile_dir(prefix) -> Path | None:
    """Affinity 3's profile folder in this prefix: the folder of its Log.txt."""
    log = startcheck.log_path(Path(prefix).expanduser())
    return log.parent if log is not None and log.parent.is_dir() else None


def set_aside(prefix, now=time.localtime) -> Path:
    """Move the profile to <name>.kept-<date-time> beside it, and leave an
    empty folder for Affinity to fill. Returns where the old one is."""
    profile = profile_dir(prefix)
    if profile is None:
        raise FileNotFoundError("This prefix has no Affinity profile to set aside.")
    kept = profile.with_name(profile.name + SUFFIX + time.strftime("%Y%m%d-%H%M%S", now()))
    n = 2
    while kept.exists():
        kept = kept.with_name(f"{kept.name.split('~')[0]}~{n}")
        n += 1
    profile.rename(kept)
    profile.mkdir()
    return kept
