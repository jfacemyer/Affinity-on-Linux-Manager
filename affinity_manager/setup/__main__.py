"""python3 -m affinity_manager.setup <prefix> [--fix [KEY ...]] [--base DIR]
                                     [--installer FILE] [--yes]

Without --fix: the instant check, printed. Read-only.
With --fix: install, repair or update the named components (every one that
can, if none are named), then print the check again. Refuses while anything
runs in the prefix. --base puts the shared store somewhere other than the
manager's base folder, for trying it out. --installer installs Affinity from
that setup file instead of the current release. A question mid-install is
asked on the terminal; --yes answers yes, and with no terminal it is no.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import checks
from .engine import Context, InstallError, survey

MARKS = {"ok": "ok      ", "outdated": "update  ", "missing": "missing ",
         "broken": "BROKEN  ", "unknown": "unknown ", "off": "off     "}


def show(ctx: Context) -> None:
    for component, status in survey(checks.components(), ctx):
        extra = f" -> {status.available}" if status.available else ""
        print(f"{MARKS[status.state.value]}{component.title:<26} {status.detail}{extra}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m affinity_manager.setup")
    parser.add_argument("prefix", type=Path)
    parser.add_argument("--fix", nargs="*", metavar="KEY",
                        help="components to fix: " + ", ".join(c.key for c in checks.components()))
    parser.add_argument("--base", type=Path, help="where the shared store goes")
    parser.add_argument("--installer", type=Path, help="install Affinity from this setup file")
    parser.add_argument("--yes", action="store_true", help="answer yes to questions")
    args = parser.parse_args(argv)
    options: dict[str, object] = {}
    if args.base:
        options["base"] = args.base.expanduser().resolve()
    if args.installer:
        options["affinity_installer"] = args.installer.expanduser()

    def ask(title: str, text: str) -> bool:
        print(f"\n{title}\n{text}")
        if args.yes:
            print("(yes)")
            return True
        if not sys.stdin.isatty():
            print("(no terminal to answer on: no)")
            return False
        return input("[y/N] ").strip().lower() in ("y", "yes")

    ctx = Context(prefix=args.prefix.expanduser(), options=options, log=lambda s: print(f"  {s}"),
                  ask=ask)
    if args.fix is None:
        show(ctx)
        return 0
    try:
        done = checks.fix(ctx, args.fix or None)
    except InstallError as exc:
        print(f"Stopped: {exc}")
        show(ctx)
        return 1
    for comp, before, after in done:
        print(f"{comp.title}: {before.state.value} -> {after.state.value}")
    if not done:
        print("Nothing to do.")
    print()
    show(ctx)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
