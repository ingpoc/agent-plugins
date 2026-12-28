---
name: comet-control
description: "Use when an agent must control or verify web apps in an isolated visible Comet window without touching the bundled Chrome extension or Chrome profiles."
---

# Comet Control

Editing this skill? Read [principles.md](principles.md) first so edits pass it.

One leased visible Comet window per agent. No Chrome, shared-window, or headless control. API-first for known JSON or file data. Never expose lease tokens (control credentials). Form fills use `scripts/form_plan.py`; verify final values before submit; secrets stay gated. Closeout once and require `verified_absent: true`.

Load on demand.

| Step | When | Load | Run |
|---|---|---|---|
| Choose and prepare | API/probe/install/start | [route](references/api-first.md) | `scripts/durable_lease_controller.py`; `scripts/lease_driver.py` |
| Operate | Action/observe/miss/advanced | [operate](references/operate.md) | `scripts/form_plan.py`; `scripts/browser_use_cdp_bridge.py` |
| Handoff | OS sheet/OAuth/window/ownership | [handoff](references/native-coexistence.md) | — |
| Close out | Closeout / Island row | [lease status](references/island.md) | require `verified_absent: true` |
