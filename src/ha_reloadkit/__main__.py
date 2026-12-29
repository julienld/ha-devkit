"""Validate a logic directory without executing any of its Python."""

import argparse
import json
from pathlib import Path

from ._source import snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check"])
    parser.add_argument("root", type=Path, help="Path to the reloadable package")
    args = parser.parse_args()
    try:
        source = snapshot(args.root)
    except (OSError, SyntaxError, ValueError, OverflowError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, "revision": source.digest}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
