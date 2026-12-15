"""The install and update log: what each run did to a prefix, step by step,
and how long each step took.

The text log (prefixlog) has every line a run wrote; this keeps the shape of
each run -- which pieces were installed or updated, in what order, how long
each took, and how it ended -- so it can be shown as a table rather than
read out of thousands of lines. One file per prefix, beside its text log,
newest run last, the last MAX_RUNS kept.

A Recorder is filled from the worker thread (its step() is the fix's
on_step) and finished on the UI thread once the worker has returned, so the
two never touch it at once.
"""

from __future__ import annotations

import contextlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path

from . import prefixlog, registry

MAX_RUNS = 50
DONE, CANCELLED, FAILED, PAUSED = "done", "cancelled", "failed", "paused"
# An optional step that failed and was left out; the run carried on (R56).
SKIPPED = "skipped"


def path_for(prefix_name: str) -> Path:
    return prefixlog.logs_dir() / f"{registry.dir_name(prefix_name)}.runs.json"


def runs(prefix_name: str) -> list[dict]:
    """The prefix's runs, oldest first; [] when it has none or the file is unreadable."""
    try:
        data = json.loads(path_for(prefix_name).read_text())
    except (OSError, ValueError):
        return []
    return [r for r in data.get("runs", []) if isinstance(r, dict)] if isinstance(data, dict) else []


def has_runs(prefix_name: str) -> bool:
    return bool(runs(prefix_name))


def _save(prefix_name: str, all_runs: list[dict]) -> None:
    path = path_for(prefix_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"format": 1, "runs": all_runs[-MAX_RUNS:]}, indent=1) + "\n")
    tmp.replace(path)


def rename(old: str, new: str) -> None:
    """Carry the log over a prefix rename."""
    src, dst = path_for(old), path_for(new)
    if src.is_file() and not dst.exists():
        src.replace(dst)


def remove(prefix_name: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        path_for(prefix_name).unlink()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def duration(seconds: float | None) -> str:
    """"45s", "3m 05s", "1h 02m": short, for a column."""
    if seconds is None:
        return ""
    s = round(seconds)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


class Recorder:
    """One run, as it happens. step() is given to checks.fix / install_new
    as on_step (or called from one); finish() writes it to the log."""

    def __init__(self, prefix_name: str, operation: str, *, clock=time.monotonic):
        self.name = prefix_name
        self.operation = operation
        self._clock = clock
        self._t0 = clock()
        self.started = _now()
        self.steps: list[dict] = []
        self._open: dict | None = None

    def step(self, comp, what: str) -> None:
        """on_step(component, "start" | "check" | "done" | "skipped")."""
        if what == "start":
            self._close(FAILED)          # a step that never said done did not finish
            self._open = {"key": getattr(comp, "key", ""), "title": getattr(comp, "title", str(comp)),
                          "started": _now(), "_t": self._clock(), "result": ""}
            self.steps.append(self._open)
        elif what == "done":
            self._close(DONE)
        elif what == "skipped":
            self._close(SKIPPED)

    def _close(self, result: str) -> None:
        step = self._open
        if step is None:
            return
        step["seconds"] = round(self._clock() - step.pop("_t"), 1)
        step["result"] = result
        self._open = None

    def outcome(self, done) -> None:
        """What each finished step changed, from fix()'s [(comp, before, after)]."""
        if not isinstance(done, list):
            return
        by_key = {s["key"]: s for s in self.steps}
        for item in done:
            with contextlib.suppress(TypeError, ValueError, AttributeError):
                comp, before, after = item
                step = by_key.get(comp.key)
                if step is not None:
                    step["before"] = before.state.value
                    step["after"] = after.state.value
                    step["detail"] = after.detail

    def finish(self, result: str, error: str | None = None) -> dict:
        """Close the run and append it to the prefix's log. A step still open
        when the run stopped gets the run's result."""
        self._close(result if result in (CANCELLED, PAUSED) else FAILED)
        run = {"operation": self.operation, "started": self.started, "finished": _now(),
               "seconds": round(self._clock() - self._t0, 1), "result": result,
               "steps": self.steps}
        if error:
            run["error"] = str(error)
        with contextlib.suppress(OSError):
            _save(self.name, runs(self.name) + [run])
        return run
