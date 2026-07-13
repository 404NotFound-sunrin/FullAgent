#!/usr/bin/env python3
"""Stream labelled prompt inputs without expanding large files in the shell.

Values prefixed with ``literal:`` are emitted directly; all other values are
treated as file paths. Literal inputs are intended for short validated values
such as a revision fingerprint.
"""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 3 or len(sys.argv[1:]) % 2:
        print("usage: render_prompt.py LABEL FILE [LABEL FILE ...]", file=sys.stderr)
        return 2
    for label, filename in zip(sys.argv[1::2], sys.argv[2::2]):
        if filename.startswith("literal:"):
            text = filename.removeprefix("literal:")
        else:
            path = Path(filename)
            text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        try:
            print(f"\n\n{label}:\n{text}", end="")
        except BrokenPipeError:
            return 1
    try:
        print()
    except BrokenPipeError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
