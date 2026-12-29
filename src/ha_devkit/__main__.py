"""Build and verify a Home Assistant integration without importing its logic."""

import argparse
import json
from pathlib import Path

from ._source import snapshot
from ._vendor import vendor
from ._version import __version__


def main() -> int:
    parser = argparse.ArgumentParser(prog="ha-devkit", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("check", help="Compile logic and print its revision")
    check.add_argument("root", type=Path, help="Path to the reloadable package")
    bundle = commands.add_parser("vendor", help="Bundle this CLI's private runtime")
    bundle.add_argument(
        "root",
        type=Path,
        nargs="?",
        default=Path.cwd(),
        help="Integration directory containing manifest.json (default: current directory)",
    )
    mode = bundle.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Compare without writing")
    mode.add_argument(
        "--upgrade",
        action="store_true",
        help="Replace a clean managed copy with this CLI's version",
    )
    args = parser.parse_args()
    try:
        if args.action == "vendor":
            result = vendor(args.root, check=args.check, upgrade=args.upgrade)
        else:
            result = {"ok": True, "revision": snapshot(args.root).digest}
    except (OSError, SyntaxError, ValueError, OverflowError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
