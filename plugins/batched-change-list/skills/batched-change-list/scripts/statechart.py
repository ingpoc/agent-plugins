#!/usr/bin/env python3
"""Generate the BCL workflow and skill loading chart."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from workflow_definition import _lane_contract  # noqa: E402  one lane table for the page and this chart

ROOT = Path(__file__).resolve().parents[1]
SKILL, OUTPUT = ROOT / "SKILL.md", ROOT / "statechart.html"


def source_fingerprint(skill_content=None):
    h = hashlib.sha256()
    h.update(b"SKILL.md\n")
    h.update(SKILL.read_bytes() if skill_content is None else skill_content)
    for path in sorted((ROOT / "references").glob("*.md")):
        h.update(path.name.encode() + b"\n" + path.read_bytes())
    return h.hexdigest()


def router(skill_text):
    rows = []
    in_router = False
    for line in skill_text.splitlines():
        if re.match(r"^\|\s*:?-{3,}", line):
            continue
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if [cell.lower() for cell in cells] == ["step", "when", "load", "run"]:
                in_router = True
                continue
            if not in_router or len(cells) != 4:
                continue
            match = re.search(r"`?(references/[\w.-]+\.md)`?", cells[2])
            run = cells[3].strip()
            if len(run) >= 2 and run[0] == run[-1] == "`" and run.count("`") == 2:
                run = run[1:-1]
            rows.append({"step": cells[0], "trigger": cells[1], "path": match.group(1).split("/", 1)[1] if match else "", "run": run})
        else:
            in_router = False
    return rows


def side_references(skill_text):
    rows = []
    in_table = False
    for line in skill_text.splitlines():
        if re.match(r"^\|\s*:?-{3,}", line):
            continue
        if not line.startswith("|"):
            in_table = False
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if [cell.lower() for cell in cells] == ["when", "load"]:
            in_table = True
            continue
        if in_table and len(cells) == 2:
            match = re.search(r"`?(references/[\w.-]+\.md)`?", cells[1])
            if match:
                rows.append({"trigger": cells[0], "path": match.group(1).split("/", 1)[1], "run": ""})
    return rows


def definition(path=None):
    data = json.loads((path or ROOT / "scripts/workflow_definition.json").read_text(encoding="utf8"))
    if "after_flow" in data:
        data["after_flow"].setdefault("nodes", data["entry"] + data["loop"] + data["exit"])
    baseline = data.get("baseline")
    if isinstance(baseline, dict):
        for key in ("entry", "loop", "exit"):
            if key in baseline:
                data[key] = baseline[key]
    return data


def plain(value):
    return html.escape(re.sub(r"[`*]", "", str(value)))


def edge_crosses_box(points, box):
    x, y, width, height = box[:4]
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        if ax == bx and x <= ax <= x + width and min(ay, by) <= y + height and max(ay, by) >= y:
            return True
        if ay == by and y <= ay <= y + height and min(ax, bx) <= x + width and max(ax, bx) >= x:
            return True
        if ax != bx and ay != by:
            raise ValueError("chart edge must be orthogonal")
    return False


def chart_svg(data, refs, verdicts, view):
    positions = {step["id"]: (40 + index * 240, 210) for index, step in enumerate(data["entry"])}
    positions.update({step["id"]: (40 + index * 240, 430) for index, step in enumerate(data["loop"])})
    exit_x = 40 + len(data["loop"]) * 240
    positions.update({step["id"]: (exit_x, 430 if index == 0 else 660) for index, step in enumerate(data["exit"])})
    bloat_nodes = (data.get("bloat_notes") or {}).get("nodes", {})
    boxes, labels, edges, parts = [], [], [], []
    def assert_fits(value, width, char_width=9):
        if len(value) * char_width > width:
            raise ValueError(f"chart label overflows node: {value!r}")
    def label(value, x, y, width, height=28, klass="edge-label", owner=None, target=None, lines_override=None):
        if lines_override is not None:
            lines = [plain(line) for line in lines_override]
            value = ", ".join(lines)
        else:
            value = plain(value)
            lines = value.split(", ") if klass == "command" else [value]
        if klass == "command" and len(lines) > 1:
            height = max(height, 16 + 14 * len(lines))
        if target:
            for line in lines: assert_fits(line, width, 7.2 if klass == "command" else 9)
        else:
            width = max(width, max(len(html.unescape(line)) for line in lines) * 7.2)
        boxes.append((x-width/2, y-height/2, width, height, value))
        labels.append(boxes[-1])
        attrs = f'data-box="{x-width/2},{y-height/2},{width},{height}"'
        if target:
            parts.append(f'<g role="button" tabindex="0" class="selectable" data-id="{plain(target)}" data-owner="{plain(owner or "")}" aria-label="{value}"><rect class="hit" x="{x-width/2}" y="{y-height/2}" width="{width}" height="{height}"/>')
        if len(lines) > 1:
            start_y = y - height / 2 + 16
            content = "".join(f'<tspan x="{x}" dy="{14 if i else 0}">{line}</tspan>' for i, line in enumerate(lines))
            parts.append(f'<text class="{klass}" text-anchor="middle" {attrs} x="{x}" y="{start_y}">{content}</text>')
        else:
            parts.append(f'<text class="{klass}" text-anchor="middle" {attrs} x="{x}" y="{y+5}">{value}</text>')
        if target: parts.append("</g>")
    parts.append('<defs><marker id="arrow" markerWidth="10" markerHeight="10" refX="8" refY="3" orient="auto"><path d="M0,0 L0,6 L9,3 z" fill="#57616d"/></marker></defs>')
    def edge(points, source="", target=""):
        edges.append(points)
        path = f"M{points[0][0]} {points[0][1]}" + ''.join(f" {'H'+str(bx) if ay == by else 'V'+str(by)}" for (ax, ay), (bx, by) in zip(points, points[1:]))
        parts.append(f'<path class="edge" data-from="{source}" data-to="{target}" d="{path}" marker-end="url(#arrow)"/>')
    for left, right in zip(data["entry"], data["entry"][1:]):
        x, y = positions[left["id"]]; nx, ny = positions[right["id"]]; edge([(x+220,y+40),(nx,ny+40)])
    first = data["loop"][0]
    x, y = positions[data["entry"][-1]["id"]]; nx, ny = positions[first["id"]]; edge([(x+110,y),(x+110,y-30),(20,y-30),(20,ny+40),(nx,ny+40)])
    for left, right in zip(data["loop"], data["loop"][1:]):
        x, y = positions[left["id"]]; nx, ny = positions[right["id"]]; edge([(x+220,y+40),(nx,ny+40)])
    gate = next(row for row in data["loop"] if row["id"] == "gate")
    gx, gy = positions[gate["id"]]
    edge([(gx+220,gy+40),(gx+230,gy+40),(gx+230,750),(20,750),(20,470),(40,470)], "gate", "plan_fix")
    report = next(row for row in data["exit"] if row["id"] == "report_rollover")
    rx, ry = positions[report["id"]]
    edge([(gx+220,gy+40),(gx+220,340),(rx+110,340),(rx+110,ry)], "gate", "report_rollover")
    parts.append(f'<!-- {re.sub(r"[`*]", "", data["gate"]["loop_label"])} -->')
    parts.append(f'<!-- {re.sub(r"[`*]", "", data["gate"]["exit_label"])} · {re.sub(r"[`*]", "", data["gate"]["merge_label"])} -->')
    label(data["gate"]["loop_label"].format(threshold=data["gate"]["default_threshold"]), gx-310, 720, 360)
    label(data["gate"]["exit_label"].format(threshold=data["gate"]["default_threshold"]), rx-35, 320, 180)
    merge_from = data["transitions"]["merged"][0]
    exit_steps = {row["id"]: row for row in data["exit"]}
    merge_source, merge_target = exit_steps[merge_from], exit_steps["merged"]
    x, y = positions[merge_source["id"]]; nx, ny = positions[merge_target["id"]]
    edge([(x+220,y+40),(x+350,y+40),(x+350,ny+40),(nx+220,ny+40)], merge_from, "merged")
    for left, right in zip(data["exit"], data["exit"][1:]):
        if right["id"] == "merged": continue
        x, y = positions[left["id"]]; nx, ny = positions[right["id"]]; edge([(x+220,y+40),(x+250,y+40),(x+250,ny+40),(nx+220,ny+40)])
    label(data["gate"]["merge_label"].format(threshold=data["gate"]["merge_previous_pr_threshold"]), positions[merge_source["id"]][0]+350, 445, 250)
    nodes = data["entry"] + data["loop"] + data["exit"]
    for step in nodes:
        x, y = positions[step["id"]]
        boxes.append((x, y, 220, 80, step["label"]))
        title = plain(step["label"])
        verdict = verdicts.get(step["id"], "keep")
        assert_fits(title, 220)
        parts.append(f'<g class="node selectable" role="button" tabindex="0" aria-label="{title}" id="{view}-{step["id"]}" data-id="{step["id"]}" data-verdict="{plain(verdict)}"><rect x="{x}" y="{y}" width="220" height="80" rx="12"/><text class="node-label" text-anchor="middle" x="{x+110}" y="{y+30}">{title}</text><text class="badge verdict" text-anchor="middle" x="{x+110}" y="{y+56}">{plain(verdict)}</text></g>')
        if step["id"] == "merged":
            label("report-rollover.md", x+110, y+98, 220, klass="detail", owner=step["id"], target="report-rollover.md")
        for index, activity in enumerate(step.get("activities", [])):
            label(activity, x+110, y+98+index*32, 220, klass="detail", owner=step["id"], target=step["id"]+f"-activity-{index}")
        for ref in refs:
            if plain(ref.get("step", "")) == title:
                activity_offset = 32 * len(step.get("activities", []))
                if ref["path"]:
                    label(ref["path"], x+110, y+98+activity_offset, 220, klass="detail", owner=step["id"], target=ref["path"])
                cmds = (bloat_nodes.get(step["id"]) or {}).get("commands") if view == "current" and bloat_nodes else None
                if cmds:
                    cmd_h = 16 + 14 * len(cmds)
                    cmd_cy = y + 124 + activity_offset + cmd_h / 2
                    label(", ".join(cmds), x+110, cmd_cy, 220, cmd_h, klass="command", owner=step["id"], target=step["id"]+"-run", lines_override=cmds)
                elif ref.get("run"):
                    run_lines = plain(ref["run"]).split(", ")
                    cmd_h = max(36, 16 + 14 * len(run_lines))
                    cmd_cy = y + 124 + activity_offset + cmd_h / 2
                    label(ref["run"], x+110, cmd_cy, 220, cmd_h, klass="command", owner=step["id"], target=step["id"]+"-run")
    for i, a in enumerate(boxes):
        for b in boxes[i+1:]:
            if a[0] < b[0]+b[2] and b[0] < a[0]+a[2] and a[1] < b[1]+b[3] and b[1] < a[1]+a[3]:
                raise ValueError(f"chart labels overlap: {a[4]!r} and {b[4]!r}")
    for points in edges:
        for box in labels:
            if edge_crosses_box(points, box):
                raise ValueError(f"chart edge crosses label: {box[4]!r}")
    return '<svg class="chart" viewBox="0 0 2050 920" role="img" aria-label="Batched Change List workflow">' + ''.join(parts) + '</svg>'


def after_svg(data, view="after"):
    flow = data.get("after_flow") or {}
    nodes = flow.get("nodes") or []
    if not nodes:
        return chart_svg(data, [], {}, "after")
    parts = [f'<defs><marker id="{view}-arrow" markerWidth="10" markerHeight="10" refX="8" refY="3" orient="auto"><path d="M0,0 L0,6 L9,3 z" fill="#17804b"/></marker></defs>']
    nw, nh, gap, mx, y = 260, 80, 50, 40, 1180
    for index, step in enumerate(nodes):
        x = mx + index * (nw + gap)
        if index:
            px = x - nw - gap
            parts.append(f'<path class="edge after-edge" data-from="{plain(nodes[index-1]["id"])}" data-to="{plain(step["id"])}" d="M{px+nw} {y+nh/2} H{x}" marker-end="url(#{view}-arrow)"/>')
        title = plain(step["label"])
        parts.append(f'<g class="node after-node" data-id="{plain(step["id"])}" role="group" aria-label="{title}"><rect x="{x}" y="{y}" width="{nw}" height="{nh}" rx="12"/><text class="node-label" text-anchor="middle" x="{x+nw/2}" y="{y+32}">{title}</text><text class="badge after-badge" text-anchor="middle" x="{x+nw/2}" y="{y+58}">{plain(step["badge"])}</text></g>')
        parts.append(f'<text class="detail" text-anchor="middle" x="{x+nw/2}" y="{y+102}">{plain(step["ref"])}</text>')
        for ci, cmd in enumerate(step.get("commands", [])):
            parts.append(f'<text class="command" text-anchor="middle" x="{x+nw/2}" y="{y+128+ci*16}">{plain(cmd)}</text>')
    vx = mx + 2 * (nw + gap) + nw / 2
    fx = mx + 1 * (nw + gap) + nw / 2
    parts.append(f'<path class="edge after-edge" data-from="verify" data-to="plan_fix" d="M{vx} {y} V1146 H{fx} V{y}" marker-end="url(#{view}-arrow)"/>')
    parts.append(f'<text class="edge-label" text-anchor="middle" x="{(vx+fx)/2}" y="1138">under threshold · repeat</text>')
    opt = flow.get("optional")
    if opt:
        ox = mx + 2 * (nw + gap)
        oy = 1360
        parts.append(f'<path class="edge after-edge dashed" data-from="verify" data-to="introspect" d="M{ox+nw/2} {y+155} V{oy}" marker-end="url(#{view}-arrow)"/>')
        parts.append(f'<g class="node after-optional" role="group" aria-label="{plain(opt["label"])}"><rect x="{ox}" y="{oy}" width="{nw}" height="74" rx="12"/><text class="node-label" text-anchor="middle" x="{ox+nw/2}" y="{oy+30}">{plain(opt["label"])}</text><text class="badge after-badge" text-anchor="middle" x="{ox+nw/2}" y="{oy+54}">{plain(opt["badge"])}</text></g>')
        parts.append(f'<text class="command" text-anchor="middle" x="{ox+nw/2}" y="{oy+96}">{plain(", ".join(opt.get("commands", [])))}</text>')
    width = mx * 2 + len(nodes) * nw + max(0, len(nodes) - 1) * gap
    return f'<svg class="chart after-chart" viewBox="0 1120 {width} 360" role="img" aria-label="{view.title()} Batched Change List workflow">' + ''.join(parts) + '</svg>'


def current_bloat_html(data, verdicts):
    bloat = data.get("bloat_notes") or {}
    if not bloat:
        return "", ""
    counts = {key: 0 for key in ("delete", "simplify", "automate", "optimize", "keep")}
    nodes = data["entry"] + data["loop"] + data["exit"]
    for step in nodes:
        v = verdicts.get(step["id"], "keep")
        counts[v] = counts.get(v, 0) + 1
    pills = "".join(f'<span class="vchip" data-verdict="{k}">{k.upper()} · {counts[k]}</span>' for k in ("delete", "simplify", "automate", "optimize", "keep") if counts[k])
    status = "".join(f'<li><strong>{plain(label)}</strong> — {plain(detail)}</li>'
                     for label, detail in bloat.get("implementation_status", {}).items())
    progress = f'<h3>Implementation status</h3><ul>{status}</ul>' if status else ""
    banner = f'<div class="bloat-banner">{progress}<div class="vchips">{pills}</div><p class="bloat-summary">{plain(bloat.get("summary", ""))}</p></div>'
    order = {"delete": 0, "simplify": 1, "automate": 2, "optimize": 3, "keep": 4}
    node_notes = bloat.get("nodes", {})
    sorted_nodes = sorted(nodes, key=lambda s: (order.get(verdicts.get(s["id"], "keep"), 9), s["label"]))
    cards = []
    for step in sorted_nodes:
        sid = step["id"]
        v = verdicts.get(sid, "keep")
        info = node_notes.get(sid, {})
        cmds = "".join(f'<code>{plain(c)}</code>' for c in info.get("commands", []))
        cards.append(f'<article class="bcard" data-verdict="{plain(v)}" data-owner="{plain(sid)}"><div class="bhead"><strong>{plain(step["label"])}</strong><span class="vtag">{plain(v).upper()}</span></div><div class="bcmds">{cmds}</div><p><b>Why bloat:</b> {plain(info.get("why", ""))}</p><p><b>Observed cost:</b> {plain(info.get("cost", ""))}</p><p><b>Fix:</b> {plain(info.get("fix", ""))}</p></article>')
    outside = []
    for row in bloat.get("outside_chart", []):
        cmds = "".join(f'<code>{plain(c)}</code>' for c in row.get("commands", []))
        outside.append(f'<article class="bcard outside"><div class="bhead"><strong>{plain(row["title"])}</strong><span class="vtag">EXTERNAL</span></div><div class="bcmds">{cmds}</div><p>{plain(row["detail"])}</p></article>')
    panel = f'<section class="bloat-panel"><h3>Where the bloat sits (Current nodes &amp; exact commands)</h3><div class="bgrid">{"".join(cards)}</div><h3>Process bloat running outside the BCL nodes</h3><div class="bgrid">{"".join(outside)}</div></section>'
    return banner, panel


def after_delta_html(data):
    deltas = (data.get("after_flow") or {}).get("deltas") or []
    if not deltas:
        return ""
    rows = "".join(f'<tr><th>{plain(d["metric"])}</th><td class="before">{plain(d["before"])}</td><td class="after">{plain(d["after"])}</td></tr>' for d in deltas)
    return f'<section class="bloat-panel"><h3>Suggested simplification (Current vs After)</h3><table class="dtable"><thead><tr><th>Dimension</th><th>Current (bloated)</th><th>After (suggested)</th></tr></thead><tbody>{rows}</tbody></table></section>'


def hotfix_svg(route):
    nodes = route["nodes"]
    node_width, node_height, gap, margin, y = 280, 170, 25, 20, 872
    view_width = margin * 2 + len(nodes) * node_width + max(0, len(nodes) - 1) * gap
    parts = ['<defs><marker id="hotfix-arrow" markerWidth="10" markerHeight="10" refX="8" refY="3" orient="auto"><path d="M0,0 L0,6 L9,3 z" fill="#57616d"/></marker></defs>']
    for index, step in enumerate(nodes):
        x = margin + index * (node_width + gap)
        if index:
            previous_x = x - node_width - gap
            parts.append(f'<path class="edge" data-from="{plain(nodes[index-1]["id"])}" data-to="{plain(step["id"])}" d="M{previous_x+node_width} {y+node_height/2} H{x}" marker-end="url(#hotfix-arrow)"/>')
        title = plain(step["label"])
        details = step.get("details", [])
        if len(title) * 9 > node_width - 16 or len(details) > 3 or any(len(line) * 7.2 > node_width - 16 for line in details):
            raise ValueError(f"hotfix chart label overflows node: {step['id']}")
        parts.append(f'<g class="node hotfix-node" role="group" aria-label="{title}"><rect x="{x}" y="{y}" width="{node_width}" height="{node_height}" rx="12"/><text class="node-label" text-anchor="middle" x="{x+node_width/2}" y="{y+38}">{title}</text>')
        for line_index, detail in enumerate(details):
            parts.append(f'<text class="detail" text-anchor="middle" x="{x+node_width/2}" y="{y+82+line_index*30}">{plain(detail)}</text>')
        parts.append('</g>')
    return f'<svg class="chart hotfix-chart" viewBox="0 800 {view_width} 290" role="img" aria-label="Direct hotfix route">' + ''.join(parts) + '</svg>'


def render(skill_content=None, suggested_verdicts=None, definition_path=None):
    skill = (SKILL.read_bytes() if skill_content is None else skill_content).decode()
    data = definition(definition_path)
    verdicts = data.get("suggested_verdicts", {}) if suggested_verdicts is None else suggested_verdicts
    allowed = {"delete", "simplify", "optimize", "automate", "keep"}
    if not isinstance(verdicts, dict) or any(value not in allowed for value in verdicts.values()):
        raise ValueError("suggested verdicts must map node IDs to supported verdicts")
    refs = router(skill) + side_references(skill)
    definition_hash = hashlib.sha256((definition_path or ROOT / "scripts/workflow_definition.json").read_bytes()).hexdigest()
    fingerprint = source_fingerprint(skill.encode())
    lane = _lane_contract(data["lane"])
    lane_html = "; ".join(f'{plain(lane["status_labels"][status])} can move to {plain(", ".join(lane["status_labels"][target] for target in lane["statuses"] if target in lane["moves"][status]) or "none")}'
                           for status in lane["statuses"])
    svg = chart_svg(data, (data.get("baseline") or {}).get("router", refs), verdicts, "current")
    current_chart = after_svg(data, "current")
    after_chart = after_svg(data)
    banner_html, panel_html = current_bloat_html(data, verdicts)
    after_panel = after_delta_html(data)
    hotfix = data["hotfix_route"]
    hotfix_svg_html = hotfix_svg(hotfix)
    refs_html = "".join(f'<button class="side-ref selectable" data-id="{plain(r["path"])}">{plain(r["path"])} · {plain(r["trigger"])}</button>' for r in refs if r["path"] in ("tracker.md", "viewer.md", "principles.md"))
    return f'''<!doctype html><html lang="en" data-source-hash="{fingerprint}" data-definition-hash="{definition_hash}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Batched Change List workflow statechart</title>
<style>:root{{font:15px/1.45 system-ui,sans-serif;color:#20242b;background:#f7f8fa}}body{{margin:2rem auto;padding:0 1rem;max-width:1280px}}h1{{margin-bottom:.25rem}}.tabs{{display:flex;gap:.5rem;margin:1rem 0}}button{{font:inherit;padding:.45rem .8rem;border:1px solid #9aa3ad;border-radius:.5rem;background:white;cursor:pointer}}button[aria-selected=true]{{background:#26364b;color:white}}.chart{{width:100%;min-width:1100px}}.stage{{display:inline-block;border:2px solid #17804b;background:#e3f5ea;border-radius:.7rem;padding:.65rem}}.selectable{{cursor:pointer}}.hit{{fill:transparent;stroke:transparent}}.selectable.selected rect{{stroke:#e3a320;stroke-width:4}}.selectable:focus-visible{{outline:3px solid #e3a320}}.side-ref{{display:block;margin:.5rem 0}}.side-ref.selected{{outline:3px solid #e3a320}}.edge{{fill:none;stroke:#57616d;stroke-width:2}}.after-edge{{stroke:#17804b}}.after-edge.dashed{{stroke-dasharray:6 5}}.node rect{{fill:white;stroke:#66717d;stroke-width:2}}.node[data-verdict="delete"] rect{{fill:#fdeceb;stroke:#b42318;stroke-width:2.5}}.node[data-verdict="delete"] .verdict{{fill:#b42318;font-weight:700}}.node[data-verdict="simplify"] rect{{fill:#fef4e6;stroke:#b54708;stroke-width:2.5}}.node[data-verdict="simplify"] .verdict{{fill:#b54708;font-weight:700}}.node[data-verdict="automate"] rect{{fill:#eaf2ff;stroke:#175cd3;stroke-width:2.5}}.node[data-verdict="automate"] .verdict{{fill:#175cd3;font-weight:700}}.node[data-verdict="optimize"] rect{{fill:#f4ebff;stroke:#6941c6;stroke-width:2.5}}.node[data-verdict="optimize"] .verdict{{fill:#6941c6;font-weight:700}}.node[data-verdict="keep"] rect{{fill:#eefaf3;stroke:#17804b;stroke-width:2}}.node[data-verdict="keep"] .verdict{{fill:#17804b;font-weight:700}}.after-node rect{{fill:#eefaf3;stroke:#17804b;stroke-width:2.2}}.after-optional rect{{fill:#f8f9fb;stroke:#57616d;stroke-width:2;stroke-dasharray:6 4}}.after-badge{{fill:#17804b;font-weight:700}}.node-label,.badge,.edge-label,.detail,.command{{text-anchor:middle;font-family:system-ui,sans-serif}}.node-label{{font-weight:650;font-size:17px}}.badge{{font-size:12px;fill:#485362;text-transform:uppercase}}.edge-label{{font-weight:600;font-size:14px;fill:#303843}}.edge-label.start{{text-anchor:start}}.detail{{font-size:12px;fill:#7542a8}}.command{{font:12px ui-monospace,monospace;fill:#59636e}}.side{{border:1px solid #c7cdd3;border-radius:1rem;padding:1rem;margin-top:1.5rem;background:#fff}}.bloat-banner{{border:1px solid #d5dbe2;border-radius:.85rem;padding:.75rem 1rem;margin:1rem 0 .5rem;background:#fff}}.vchips{{display:flex;flex-wrap:wrap;gap:.5rem;margin-bottom:.4rem}}.vchip,.vtag{{font-size:12px;font-weight:700;padding:.2rem .55rem;border-radius:999px;display:inline-block}}.vchip[data-verdict="delete"],.bcard[data-verdict="delete"] .vtag{{background:#fdeceb;color:#b42318;border:1px solid #f5c2be}}.vchip[data-verdict="simplify"],.bcard[data-verdict="simplify"] .vtag{{background:#fef4e6;color:#b54708;border:1px solid #f7d5a8}}.vchip[data-verdict="automate"],.bcard[data-verdict="automate"] .vtag{{background:#eaf2ff;color:#175cd3;border:1px solid #bfd5ff}}.vchip[data-verdict="optimize"],.bcard[data-verdict="optimize"] .vtag{{background:#f4ebff;color:#6941c6;border:1px solid #dbc6ff}}.vchip[data-verdict="keep"],.bcard[data-verdict="keep"] .vtag{{background:#eefaf3;color:#17804b;border:1px solid #b6e3c9}}.bcard.outside .vtag{{background:#f2f4f7;color:#344054;border:1px solid #d0d5dd}}.bloat-summary{{margin:.25rem 0 0;color:#475467;font-size:14px}}.bloat-panel{{margin-top:1rem}}.bgrid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:.85rem}}.bcard{{border:1px solid #d0d5dd;border-radius:.85rem;padding:.85rem 1rem;background:#fff;transition:box-shadow .15s}}.bcard.selected{{outline:3px solid #e3a320}}.bhead{{display:flex;justify-content:space-between;align-items:center;gap:.5rem;margin-bottom:.45rem}}.bcmds{{display:flex;flex-wrap:wrap;gap:.35rem;margin-bottom:.5rem}}.bcmds code{{font:12px ui-monospace,monospace;background:#f2f4f7;border:1px solid #e4e7ec;border-radius:.35rem;padding:.12rem .4rem}}.bcard p{{margin:.25rem 0;font-size:13.5px;color:#344054}}.dtable{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #d0d5dd;border-radius:.75rem;overflow:hidden}}.dtable th,.dtable td{{border-bottom:1px solid #eaecf0;padding:.65rem .8rem;text-align:left;font-size:14px}}.dtable th{{background:#f9fafb;font-weight:600}}.dtable td.before{{color:#b42318}}.dtable td.after{{color:#17804b;font-weight:600}}small{{color:#59636e}}.view[hidden]{{display:none}}@media(max-width:700px){{body{{overflow-x:auto}}}}</style><body>
<h1>Batched Change List</h1><p>Current shows the workflow in this checkout. After compares it with the earlier flow.</p><div class="tabs" role="tablist"><button role="tab" aria-selected="true" data-view="current">Current</button><button role="tab" aria-selected="false" data-view="after">After</button><button role="tab" aria-selected="false" data-view="hotfix">Hotfix</button></div>
<div class="stage always" id="skill"><b>SKILL.md</b><br><small>Always loaded rules and router</small></div><main id="flow"><section class="view current">{banner_html}{current_chart}<details><summary>Original workflow and review notes</summary>{svg}{panel_html}</details></section><section class="view after" hidden>{after_chart}{after_panel}</section><section class="view hotfix" hidden><h2>Direct hotfix · separate from normal round and gate credit</h2>{hotfix_svg_html}<p class="hotfix-note">{plain(hotfix["note"])}</p></section></main><section class="side"><strong>Side references</strong><div id="side">{refs_html}</div></section><section class="side"><strong>Lane states and moves</strong><div id="lane-states">{lane_html}</div></section><small>Definition SHA-256: {definition_hash} · Source SHA-256: {fingerprint}</small>
<script>function select(el){{document.querySelectorAll('.selected').forEach(x=>x.classList.remove('selected'));el.classList.add('selected');if(el.dataset.id)document.querySelectorAll('[data-owner]').forEach(x=>{{if(x.dataset.owner===el.dataset.id)x.classList.add('selected')}})}}document.querySelectorAll('.selectable').forEach(el=>{{el.addEventListener('click',()=>select(el));if(el.tagName.toLowerCase()!=='button')el.addEventListener('keydown',e=>{{if(e.key==='Enter'||e.key===' '){{e.preventDefault();select(el)}}}})}});document.querySelectorAll('[role=tab]').forEach(b=>b.onclick=()=>{{document.querySelectorAll('[role=tab]').forEach(x=>x.setAttribute('aria-selected',x===b));document.querySelectorAll('.view').forEach(x=>x.hidden=!x.classList.contains(b.dataset.view))}});</script></body></html>'''


def is_current(path=OUTPUT, expected=None):
    return path.is_file() and path.read_text(encoding="utf8") == (render() if expected is None else expected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        if not is_current():
            print(f"stale or missing: {OUTPUT}", file=sys.stderr)
            return 1
    else:
        OUTPUT.write_text(render(), encoding="utf8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
