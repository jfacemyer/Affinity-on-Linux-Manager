"""python3 -m affinity_manager.setup <prefix>: the instant check, printed.

Read-only: it reads the prefix's files and registry and changes nothing.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from . import checks
from .engine import Context, survey

MARKS = {"ok": "ok      ", "outdated": "update  ", "missing": "missing ",
         "broken": "BROKEN  ", "unknown": "unknown "}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m affinity_manager.setup")
    parser.add_argument("prefix", type=Path)
    args = parser.parse_args(argv)
    ctx = Context(prefix=args.prefix.expanduser())
    for component, status in survey(checks.components(), ctx):
        extra = f"  ->  {status.available}" if status.available else ""
        print(f"{MARKS[status.state.value]}{component.title:<26} {status.detail}{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
