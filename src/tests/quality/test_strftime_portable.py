"""strftime codes must work on Windows too.

glibc's no-padding flags (`%-d`, `%-I`) raise `ValueError: Invalid format
string` on Windows; `%#d` is the Windows-only spelling. Use `dt.day` /
`dt.hour % 12 or 12` in an f-string instead.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2]
PLATFORM_CODE = re.compile(r"%[-#][A-Za-z]")
FORMAT_CALL = re.compile(r"strftime\(\s*[rbuf]?[\"']([^\"']*)[\"']")


def test_strftime_formats_have_no_platform_only_flags():
    hits = []
    for path in SRC.rglob("*.py"):
        if "tests" in path.relative_to(SRC).parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in FORMAT_CALL.finditer(text):
            if PLATFORM_CODE.search(m.group(1)):
                line = text.count("\n", 0, m.start()) + 1
                hits.append(f"{path.relative_to(SRC)}:{line} {m.group(1)!r}")
    assert not hits, "Platform-only strftime flag (fails on Windows):\n  " + "\n  ".join(hits)
