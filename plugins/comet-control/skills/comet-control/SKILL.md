---
name: comet-control
description: "Use when an agent must control or verify web apps in an isolated visible Comet window without touching the bundled Chrome extension or Chrome profiles."
---

# Comet Control

Editing this skill? Read [principles.md](principles.md) first so edits pass it.

One leased visible Comet window per agent. No Chrome, shared-window, or headless control. API-first for known JSON or file data. Never expose lease tokens because they authorize control. Form fills use `scripts/form_plan.py`; verify final values before submit; secrets stay gated. Closeout once and require `verified_absent: true`.

| Step | When | Load | Run |
|---|---|---|---|
| Choose and prepare | Choosing API-first, probing, installing, or starting a lease | — | `scripts/durable_lease_controller.py`; `scripts/lease_driver.py` |
| Operate | Acting, observing, recovering locators, or advanced browser controls | — | `scripts/form_plan.py`; `scripts/browser_use_cdp_bridge.py` |
| Handoff | OS sheets, OAuth, another window, or another agent owns control | `$macos-cua` | — |
| Close out | Closing a lease or checking its Dynamic Island row | — | require `verified_absent: true` |
