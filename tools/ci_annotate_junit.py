#!/usr/bin/env python3
"""Turn a pytest JUnit report into one GitHub Actions annotation.

CI logs are only readable in the browser, but annotations are also exposed by
the REST API, so a failing suite on a runner nobody can reproduce locally
(Windows) can still be diagnosed from a script. One annotation, listing every
failing test with the first line of its error.

    python -m pytest tests --junitxml=pytest.xml
    python tools/ci_annotate_junit.py pytest.xml
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET

MAX_LINES = 150


def _escape(text: str) -> str:
    # GitHub workflow-command escaping for the message part.
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(path: str) -> int:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = sum(int(s.get("tests", 0)) for s in suites)
    lines: list[str] = []
    for case in root.iter("testcase"):
        for kind in ("failure", "error"):
            el = case.find(kind)
            if el is None:
                continue
            text = (el.get("message") or el.text or "").strip()
            first = text.splitlines()[0][:220] if text else ""
            lines.append(f"{case.get('classname')}::{case.get('name')} -> {first}")
    skipped = [
        f"{c.get('classname')}::{c.get('name')}" for c in root.iter("testcase") if c.find("skipped") is not None
    ]
    if not lines:
        # "N tests passed" would count skips as passes; say how many really ran,
        # and name the skips - a silently skipped suite is how coverage rots.
        ran = total - len(skipped)
        note = f"{ran} passed, {len(skipped)} skipped"
        if skipped:
            note += ":\n" + "\n".join(skipped[:15])
        print(f"::notice title=pytest::{_escape(note)}")
        return 0
    shown = lines[:MAX_LINES]
    if len(lines) > MAX_LINES:
        shown.append(f"... and {len(lines) - MAX_LINES} more")
    print(f"::error title=pytest: {len(lines)} of {total} failed::{_escape(chr(10).join(shown))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
