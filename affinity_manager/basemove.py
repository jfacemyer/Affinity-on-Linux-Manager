"""Changing the base folder (Settings): the manager's own data goes with it.

Everything the manager keeps about its prefixes lives in <base>/Manager: the
list of prefixes, their logs, settings snapshots, the backups index, the
sign-in router and its routes, the manager's settings. Saving a new base and
leaving that folder behind emptied the list, and the affinity:// entry was
pointed at a router with no routes, so every Canva sign-in failed (R44). The
prefixes themselves stay where they are: the list holds their full paths.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import registry


class CannotChangeBase(RuntimeError):
    """The new base folder cannot take the manager's data; nothing was changed."""


def plan_text(old_base: Path, new_base: Path) -> str:
    """What changing the base does, in a sentence or two, for the question."""
    return (f"The manager's own data (the list of prefixes, their logs, settings "
            f"snapshots, the Canva sign-in router) moves from {old_base / registry.MANAGER_SUBDIR} "
            f"to {new_base / registry.MANAGER_SUBDIR}. New prefixes are made in {new_base}. "
            "Prefixes already managed stay where they are.")


def change_base(new_base, *, old_base: Path | None = None) -> list[str]:
    """Move <old>/Manager to <new>/Manager and make <new> the base.

    Refuses, changing nothing, when the new folder already holds a manager's
    list (another manager's data, or this one's from before), or when the
    move fails. The backups made so far stay where they are, and stay the
    default place for new ones unless one was chosen."""
    old_base = Path(old_base) if old_base is not None else registry.base_dir()
    new_base = Path(new_base).expanduser().resolve()
    if new_base == old_base.expanduser().resolve():
        return []
    old_meta = old_base / registry.MANAGER_SUBDIR
    new_meta = new_base / registry.MANAGER_SUBDIR
    if (new_meta / "prefixes.json").exists():
        raise CannotChangeBase(
            f"{new_meta} already holds a list of prefixes. Choose another folder, or "
            "move that one aside first.")
    if new_meta.exists() and any(new_meta.iterdir()):
        raise CannotChangeBase(f"{new_meta} is not empty. Choose another folder.")
    notes: list[str] = []
    try:
        new_base.mkdir(parents=True, exist_ok=True)
        if new_meta.exists():
            new_meta.rmdir()                    # empty, checked above
        if old_meta.is_dir():
            shutil.move(str(old_meta), str(new_meta))
            notes.append(f"Moved the manager's data to {new_meta}.")
        else:
            new_meta.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CannotChangeBase(f"Could not move {old_meta} to {new_meta}: {exc}") from exc
    _repoint_logs(new_meta / "prefixes.json", old_meta, new_meta)
    _keep_backups_where_they_are(old_base, new_meta)
    try:
        registry.set_base_dir(new_base)
    except OSError as exc:
        try:                                    # put it back: nothing changed
            shutil.move(str(new_meta), str(old_meta))
        except OSError:
            pass
        raise CannotChangeBase(f"Could not save the new base folder: {exc}") from exc
    return notes


def _repoint_logs(listing: Path, old_meta: Path, new_meta: Path) -> None:
    """Entries record their log's full path; follow the move."""
    try:
        data = json.loads(listing.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    changed = False
    for entry in data.get("prefixes", []) if isinstance(data, dict) else []:
        log = entry.get("log") if isinstance(entry, dict) else None
        if isinstance(log, str) and Path(log).is_relative_to(old_meta):
            entry["log"] = str(new_meta / Path(log).relative_to(old_meta))
            changed = True
    if changed:
        tmp = listing.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(listing)


def _keep_backups_where_they_are(old_base: Path, new_meta: Path) -> None:
    """The default backup folder is <base>/Backups unless one was chosen.
    Where backups were made there, keep it the default, so new ones go beside
    them rather than into a second Backups under the new base."""
    old_backups = old_base / "Backups"
    settings_file = new_meta / "settings.json"
    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        return
    from .backups import SETTING_DEFAULT_LOCATION
    if data.get(SETTING_DEFAULT_LOCATION) or not old_backups.is_dir():
        return
    data[SETTING_DEFAULT_LOCATION] = str(old_backups)
    try:
        settings_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
