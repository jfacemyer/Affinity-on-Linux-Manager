"""What the window looked like last time: sizes, column widths, the selected
prefix, the folder each file picker was last in, and a few harmless choices.

All of it lives under one key in the manager's settings file, so "Reset
window layout" is a single delete and cannot touch a real setting.

Only harmless things are remembered. A choice whose default is the careful
one -- keep the current install, do not replace settings -- starts at that
default every time, however it was answered before; remembering it would turn
yesterday's decision about one prefix into today's default for another.

Window position is restored where the platform allows it. Under Wayland an
application cannot place its own window, so there only the size comes back.
"""

from __future__ import annotations

from pathlib import Path

from . import settings

KEY = "ui_state"


def _all() -> dict:
    data = settings.get(KEY) or {}
    return data if isinstance(data, dict) else {}


def get(name: str, default=None):
    return _all().get(name, default)


def put(name: str, value) -> None:
    data = _all()
    if data.get(name) == value:
        return
    data[name] = value
    settings.set(KEY, data)


def reset() -> None:
    settings.set(KEY, {})


# ── Qt state blobs (saveGeometry / header saveState) ─────────────────────────

def put_bytes(name: str, blob) -> None:
    put(name, bytes(blob).hex())


def get_bytes(name: str) -> bytes | None:
    raw = get(name)
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return bytes.fromhex(raw)
    except ValueError:
        return None


# ── the folder each file picker was last in ──────────────────────────────────

def start_dir(picker: str, fallback: str | Path) -> str:
    """Where a picker opens: the folder it was last in, if that still exists."""
    last = get(f"dir:{picker}")
    if isinstance(last, str) and last and Path(last).is_dir():
        return last
    return str(fallback)


def remember_dir(picker: str, chosen: str | Path) -> None:
    """After a pick: remember the folder (a file's own folder, for a file)."""
    if not chosen:
        return
    path = Path(chosen)
    folder = path if path.is_dir() else path.parent
    put(f"dir:{picker}", str(folder))


# ── a dialog's size, once the user has changed it ────────────────────────────

def dialog_size(name: str) -> tuple[int, int] | None:
    raw = get(f"size:{name}")
    if (isinstance(raw, list) and len(raw) == 2
            and all(isinstance(v, int) and v > 0 for v in raw)):
        return raw[0], raw[1]
    return None


def put_dialog_size(name: str, width: int, height: int) -> None:
    put(f"size:{name}", [int(width), int(height)])


def clamp(width: int, height: int, avail_width: int, avail_height: int) -> tuple[int, int]:
    """A remembered size, made to fit the screen it opens on now -- the last
    one may have been bigger."""
    return min(width, avail_width), min(height, avail_height)
