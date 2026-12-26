"""CLI entry point that keeps the original RivalsData command and adds RVREC files.

``rivals_replay.cli:main`` is unchanged. This wrapper only intercepts a local file
whose first bytes are the Rivals Vision ``RVREC`` magic; every other source is
handed to the existing parser CLI.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .cli import main as rivalsdata_main
from .rvrec import is_rvrec
from .rvrec_cli import main as rvrec_main


def _rvrec_source(argv: list[str]) -> str | None:
    for arg in argv:
        if arg.startswith("-"):
            continue
        if Path(arg).is_file() and is_rvrec(arg):
            return arg
    return None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    path = _rvrec_source(args)
    if path is not None:
        return rvrec_main(path, args)
    return rivalsdata_main(argv)
