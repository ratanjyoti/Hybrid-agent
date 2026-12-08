#!/usr/bin/env python3
"""Parse test reports into a structured summary (plan section 5.10).

Usage: testreport.py <report.xml> [...]   (JUnit XML from pytest --junitxml, vitest/jest junit reporters)
stdout JSON: {"ok": true, "found": bool, "passed": n, "failed": n, "errors": n, "skipped": n, "failing": ["id", ...]}
"""

from __future__ import annotations

import json
import os
import sys
import xml.etree.ElementTree as ET  # noqa: S405  (reports are produced locally by the test run)


def parse(paths: list[str]) -> dict[str, object]:
    summary: dict[str, object] = {"ok": True, "found": False, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    failing: list[str] = []
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    for path in paths:
        if not os.path.isfile(path):
            continue
        try:
            tree = ET.parse(path)  # noqa: S314
        except ET.ParseError:
            continue
        summary["found"] = True
        for case in tree.getroot().iter("testcase"):
            classname = case.get("classname") or ""
            name = case.get("name") or ""
            file_attr = case.get("file") or ""
            if classname and "." in classname and not file_attr:
                # pytest: classname "tests.test_x.TestY" -> tests/test_x.py::TestY::name
                parts = classname.split(".")
                mod = [p for p in parts if not p[:1].isupper()]
                cls = [p for p in parts if p[:1].isupper()]
                test_id = "/".join(mod) + ".py::" + "::".join([*cls, name])
            elif file_attr:
                test_id = f"{file_attr}::{name}"
            else:
                test_id = f"{classname} > {name}" if classname else name
            if case.find("failure") is not None:
                counts["failed"] += 1
                failing.append(test_id)
            elif case.find("error") is not None:
                counts["errors"] += 1
                failing.append(test_id)
            elif case.find("skipped") is not None:
                counts["skipped"] += 1
            else:
                counts["passed"] += 1
    summary.update(counts)
    summary["failing"] = sorted(set(failing))
    return summary


if __name__ == "__main__":
    print(json.dumps(parse(sys.argv[1:])))
