---
name: comet-control
description: "Use when an agent must control or verify web apps in an isolated visible Comet window without touching the bundled Chrome extension or Chrome profiles."
---

# Comet Control

Edit? Read [principles.md](principles.md).

One leased visible Comet window per agent. No Chrome, shared-window, or headless control. API-first for known JSON/file data ([route](references/api-first.md)). Never expose lease tokens (control credentials). Form fills use `scripts/form_plan.py`; verify final values before submit; secrets stay gated. Closeout once and require `verified_absent: true`.

Load on demand.

| Step | When | Load | Run |
|---|---|---|---|
| Start / send | Browser lease | [CLI quickstart](references/fast-path.md) | `scripts/durable_lease_controller.py` |
| Operate | Action/observe/miss/advanced | [operate](references/operate.md) | `scripts/form_plan.py`; `scripts/browser_use_cdp_bridge.py` |
| Handoff | OS sheet/OAuth/window/ownership | [handoff](references/native-coexistence.md) | — |
| Close out | Closeout / Island row | [CLI quickstart](references/fast-path.md) | require `verified_absent: true` |
