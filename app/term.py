"""Terminal output helpers for the CLI: colour (only on a TTY), symbols, tables."""
from __future__ import annotations

import os
import sys

COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None and os.name != "nt"
_C = {"ok": "32", "warn": "33", "bad": "31", "accent": "36", "title": "1;35", "head": "1;34",
      "dim": "2", "b": "1"}


def c(text: str, style: str) -> str:
    return f"\033[{_C[style]}m{text}\033[0m" if COLOR and style in _C else text


OK, BAD, WARN = (c("✓", "ok"), c("✗", "bad"), c("!", "warn")) if COLOR else ("[ok]", "[!!]", "[--]")


def out(sym: str, msg: str) -> None:
    print(f"  {sym} {msg}")


def result(r: dict) -> int:
    """Print an {ok, msg} manager result; return a process exit code."""
    out(OK if r.get("ok") else BAD, str(r.get("msg", "")))
    return 0 if r.get("ok") else 1


def header(title: str, sub: str = "") -> None:
    print(c(f"\n {title}", "head") + (c(f"  {sub}", "dim") if sub else ""))


def table(rows: list[list], heads: list[str] | None = None, indent: int = 2) -> None:
    rows = [[str(x) for x in r] for r in rows]
    allr = ([heads] if heads else []) + rows
    if not allr:
        return
    w = [max(len(r[i]) for r in allr) for i in range(len(allr[0]))]
    if heads:
        print(" " * indent + c("  ".join(h.ljust(w[i]) for i, h in enumerate(heads)), "dim"))
    for r in rows:
        print(" " * indent + "  ".join(x.ljust(w[i]) for i, x in enumerate(r)).rstrip())
