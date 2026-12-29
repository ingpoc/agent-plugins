#!/usr/bin/env python3
"""Every field a schema-table method's decoder reads must be declared in its table.

Scans MethodRouter.swift handler bodies for req.param*/pinnedWindowID reads and
compares them with the tables in PlanArgumentValidation.swift. Also checks the
decoder itself refuses undeclared keys.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "service" / "Sources" / "CUAService"


def tables():
    text = (SRC / "PlanArgumentValidation.swift").read_text()
    body = text[text.index("static let tables"):text.index("static let stepEnvelope")]
    common = set(re.findall(r'Field\("([^"]+)"', text[text.index("static let common"):text.index("static let stepCommon")]))
    step_common = set(re.findall(r'Field\("([^"]+)"', text[text.index("static let stepCommon"):text.index("static let tables")]))
    out = {}
    current = None
    for line in body.splitlines():
        m = re.match(r'\s+"(\w+)": \[(.*)', line)
        if m:
            current = m.group(1)
            out[current] = set()
        if current:
            out[current] |= set(re.findall(r'Field\("([^"]+)"', line))
        if current and line.rstrip().endswith("],"):
            current = None
    methods = set(re.findall(r'"(\w+)"', text[text.index("static let methods"):text.index("static let directions")]))
    for m, fields in out.items():
        fields |= common
        if m in methods and m != "get_app_state":
            fields |= step_common
    return out, methods


def handler_reads():
    text = (SRC / "MethodRouter.swift").read_text()
    route = text[text.index("case \"voice_control\""):]
    cases = [(m.start(), m.group(1)) for m in re.finditer(r'case "(\w+)":', route)]
    reads = {}
    for i, (pos, name) in enumerate(cases):
        end = cases[i + 1][0] if i + 1 < len(cases) else len(route)
        chunk = route[pos:end]
        keys = set(re.findall(r'req\.param\w*\(\s*"([^"]+)"', chunk))
        for grp in re.findall(r'req\.paramCGWindowID\(([^)]*)\)', chunk):
            keys |= set(re.findall(r'"([^"]+)"', grp))
        if "pinnedWindowID(req)" in chunk:
            keys |= {"windowId", "window_id"}
        reads[name] = keys
    # Handlers factored into functions: map method -> handler function body.
    for m in re.finditer(r'case "(\w+)":\s*\n\s*return try await (handle\w+)\(', route):
        fn = m.group(2)
        start = text.index(f"func {fn}(")
        nxt = text.find("\n    private func ", start + 1)
        nxt2 = text.find("\n    func ", start + 1)
        end = min(x for x in (nxt, nxt2, len(text)) if x != -1)
        body = text[start:end]
        keys = set(re.findall(r'req\.param\w*\(\s*"([^"]+)"', body))
        for grp in re.findall(r'req\.paramCGWindowID\(([^)]*)\)', body):
            keys |= set(re.findall(r'"([^"]+)"', grp))
        if "pinnedWindowID(req)" in body:
            keys |= {"windowId", "window_id"}
        reads.setdefault(m.group(1), set()).update(keys)
    # dispatch reads allow_unlanded for every request.
    return reads


class SchemaTableReads(unittest.TestCase):
    def test_every_method_has_a_table(self):
        t, methods = tables()
        self.assertEqual(set(t), methods | {"execute_plan"})

    def test_decoder_reads_only_declared_fields(self):
        t, methods = tables()
        reads = handler_reads()
        checked = 0
        for method in sorted(methods | {"execute_plan"}):
            with self.subTest(method=method):
                self.assertIn(method, reads, f"no handler found for {method}")
                undeclared = reads[method] - t[method] - {"allow_unlanded"}
                self.assertFalse(undeclared, f"{method} reads undeclared fields {sorted(undeclared)}")
                checked += 1
        self.assertGreaterEqual(checked, 12)

    def test_decoder_gates_reads_on_the_table(self):
        codec = (SRC / "JSONRPCCodec.swift").read_text()
        self.assertEqual(codec.count("PlanArgumentValidation.declares(method, key)"), 2)


if __name__ == "__main__":
    unittest.main()
