"""Updating Affinity in a prefix (decision 16).

Once a day, in the background, the manager reads which Affinity release the
download server is serving (release.current: three small ranged reads, never
the installer, nearly 1 GB). Offline, or anything else that goes wrong, is silence:
the last answer stays, and the next start asks again.

An update from the state panel takes an automatic backup at the Program level
first (Affinity's folder and a settings snapshot, see backups.py), then runs
Serif's setup in place, then the component checks and their repairs. The
backup is recorded in the prefix (so the record travels with clones and
renames) and is what Undo update restores. It is kept until the next update
replaces it, or until it is deleted from Backup / Snapshot.

Affinity's own in-app updater is allowed too. The manager notices on the
next check that the version changed (seen()), says so, and the survey shows
anything the update undid.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import backups, probe, regfile, registry, release

CACHE_NAME = "affinity-release.json"
SEEN_NAME = "affinity-seen.json"
DAY = 24 * 60 * 60

# Notes in the prefix's user.reg, under the manager's own key (setup/checks.py
# MANAGER_KEY): the automatic backup, the versions either side, and whether
# it has been undone (Undo is not offered twice for the same update).
MANAGER_KEY = r"Software\\AffinityOnLinux\\Manager"
NOTE_BACKUP = "UpdateBackup"
NOTE_FROM = "UpdateFrom"
NOTE_TO = "UpdateTo"
NOTE_UNDONE = "UpdateUndone"

# Where to say an untested Affinity release does not work (report.MANAGER_REPO).
ISSUES_URL = "https://github.com/jfacemyer/Affinity-on-Linux-Manager/issues"


def untested_note(version: str) -> str:
    """What the manager says about an Affinity newer than any it was tested
    with (catalog affinity_tested)."""
    return (f"Affinity {version} has not been tested with this version of the manager yet. It "
            f"will probably work. If it does not, please open an issue at {ISSUES_URL}.")


def version_key(text: str | None) -> tuple[int, ...]:
    try:
        return tuple(int(n) for n in str(text or "").split("."))
    except ValueError:
        return ()


def newer(latest: str | None, installed: str | None) -> bool:
    """Whether latest is a newer Affinity than installed; False when either
    is unknown, so nothing is offered on a guess."""
    a, b = version_key(latest), version_key(installed)
    return bool(a and b) and a > b


# ── the daily check ──────────────────────────────────────────────────────────

def _cache() -> Path:
    return registry.manager_dir() / CACHE_NAME


def _seen_path() -> Path:
    return registry.manager_dir() / SEEN_NAME


def latest() -> dict | None:
    """The last answer: {"version", "published", "checked"}, or None."""
    try:
        data = json.loads(_cache().read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("version"), str) else None


def due(now: float | None = None) -> bool:
    known = latest()
    when = known.get("checked") if known else None
    now = time.time() if now is None else now
    return not isinstance(when, (int, float)) or now - when >= DAY


def check(current: Callable[[], release.Release] = release.current,
          now: float | None = None) -> dict | None:
    """Ask the server now and remember the answer; None when it could not
    be asked (offline is silence, and the last answer stands)."""
    try:
        found = current()
    except release.Unknown:
        return None
    data = {"version": found.version, "published": found.published,
            "checked": time.time() if now is None else now}
    try:
        path = _cache()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    except OSError:
        pass
    return data


def check_if_due(current: Callable[[], release.Release] = release.current) -> dict | None:
    return check(current) if due() else None


# ── the version seen last ────────────────────────────────────────────────────

def seen(prefix: Path, version: str | None) -> str | None:
    """Record the Affinity version seen in a prefix; the one seen before, when
    it was different (Affinity's own updater, or anything else, changed it)."""
    if not version:
        return None
    path = _seen_path()
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    key = str(Path(prefix).expanduser().resolve())
    before = data.get(key)
    if before == version:
        return None
    data[key] = version
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(path)
    except OSError:
        pass
    return before if isinstance(before, str) else None


# ── the update's record in the prefix ───────────────────────────────────────

@dataclass
class Record:
    backup: Path
    from_version: str
    to_version: str
    undone: bool

    @property
    def usable(self) -> bool:
        """The backup is still there, finished, and not undone already."""
        return not self.undone and (self.backup / backups.MANIFEST).is_file()


def _string(entry: str | None) -> str | None:
    data = entry.split("=", 1)[1].strip() if entry and "=" in entry else ""
    if data.startswith('"') and data.endswith('"'):
        return regfile.unescape(data[1:-1])
    return None


def record(prefix: Path) -> Record | None:
    values = regfile.read_values(Path(prefix) / "user.reg", MANAGER_KEY)
    get = {name.strip('"'): _string(v) for name, v in values.items()}
    where = get.get(NOTE_BACKUP)
    if not where:
        return None
    return Record(Path(where), get.get(NOTE_FROM) or "", get.get(NOTE_TO) or "",
                  get.get(NOTE_UNDONE) == "1")


def write_record(prefix: Path, rec: Record) -> None:
    """In user.reg, so the caller has Wine stopped (the update does)."""
    quoted = regfile.escape                 # Wine's escapes (R75)
    notes = {NOTE_BACKUP: str(rec.backup), NOTE_FROM: rec.from_version,
             NOTE_TO: rec.to_version, NOTE_UNDONE: "1" if rec.undone else ""}
    regfile.set_values(Path(prefix) / "user.reg", MANAGER_KEY,
                       {f'"{k}"': f'"{k}"="{quoted(v)}"' for k, v in notes.items()})


# ── the steps ────────────────────────────────────────────────────────────────

def back_up(name: str, prefix: Path, to_version: str, *, location: Path | None = None,
            progress=None) -> backups.Backup:
    """The automatic Program-level backup an update starts with. Raises when
    it cannot be taken (no space, an unusable location): no backup, no
    update."""
    plan = backups.plan_backup(name, prefix, location or backups.default_location(),
                               label=f"before update to {to_version}",
                               level=backups.LEVEL_PROGRAM)
    made = backups.create(plan, progress=progress)
    problems = backups.verify(made)
    if problems:
        raise backups.BackupError("The backup before the update does not verify: "
                                  + "; ".join(problems[:4]))
    return made


def replace_record(prefix: Path, made: backups.Backup, from_version: str,
                   to_version: str) -> list[str]:
    """Record the new update's backup, and delete the one from the update
    before (ours by its marker, and only that one)."""
    notes = []
    old = record(prefix)
    write_record(prefix, Record(made.path, from_version, to_version, False))
    if old is not None and old.backup != made.path and old.backup.exists():
        try:
            before = backups.read(old.backup)
            # Only this prefix's own: a clone carried the original's record,
            # and its first update deleted the original's backup (R70).
            if not _same_place(before.prefix_path, prefix):
                notes.append(f"The backup from the update before ({old.backup.name}) is "
                             f"another prefix's ({before.prefix_name}), so it was kept")
                return notes
            backups.remove(before)
            notes.append(f"The backup from the update before ({old.backup.name}) was deleted")
        except (backups.BackupError, OSError) as exc:
            notes.append(f"The backup from the update before was left at {old.backup}: {exc}")
    return notes


def _same_place(recorded: str, prefix: Path) -> bool:
    if not recorded:
        return False
    try:
        return Path(recorded).expanduser().resolve() == Path(prefix).expanduser().resolve()
    except (OSError, RuntimeError):
        return False


def clear_record(prefix: Path) -> None:
    """Forget the update record: a copy of a prefix has no update of its own
    to undo, and the original's backup is not its to delete (R70)."""
    path = Path(prefix) / "user.reg"
    if path.is_file():
        regfile.remove_values(path, MANAGER_KEY,
                              [f'"{n}"' for n in (NOTE_BACKUP, NOTE_FROM, NOTE_TO, NOTE_UNDONE)])


def undo(name: str, prefix: Path, progress=None) -> list[str]:
    """Put back the Affinity (and settings) from before the last update, and
    Windows Installer's record of it, so the next setup offers Update again
    (R89). What the restore replaces is the update being undone, so it is
    not kept (R91)."""
    rec = record(prefix)
    if rec is None or not rec.usable:
        raise backups.BackupError("There is no update to undo here, or its backup is gone.")
    made = backups.read(rec.backup)
    plan = backups.plan_restore(made, target=prefix)
    notes = backups.restore(plan, progress=progress, discard_replaced=True)
    rec.undone = True
    write_record(prefix, rec)
    version = probe.affinity_version(prefix)
    seen(prefix, version)
    return [f"{name} is back on Affinity {version or rec.from_version}.", *notes]
