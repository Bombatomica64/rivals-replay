"""List, summarize, and extract a Rivals Vision RVREC record. Used by ``dispatch``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .rvrec import RvrecError, extract, format_listing


def _explicit_out(argv: list[str]) -> bool:
    for a in argv:
        if a in ("-o", "--out") or a.startswith("--out="):
            return True
        if a.startswith("-o") and not a.startswith("--") and a != "-o":
            return True
    return False


def main(path: str | Path, argv: list[str] | None = None) -> int:
    argv = list(argv or [])
    ap = argparse.ArgumentParser(
        prog="rivals-replay",
        description="List or extract a Rivals Vision RVREC replay record.")
    ap.add_argument("source")
    ap.add_argument("-p", "--player", help=argparse.SUPPRESS)
    ap.add_argument("-o", "--out", default=None, help="extract decoded members into this directory")
    args, _unknown = ap.parse_known_args(argv)

    if args.player:
        print("error: per-player coaching reports currently run on RivalsData replays only. "
              "Pass the RVREC file with no --player to list members and print the manifest, "
              "or add -o DIR to extract the decoded files.", file=sys.stderr)
        return 2
    try:
        print(format_listing(path))
        if args.out and _explicit_out(argv):
            written = extract(path, args.out)
            print(f"extracted {len(written)} members to {args.out}/")
            for name, dest, n in written:
                print(f"  {dest}  ({n} bytes)")
    except (RvrecError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0
