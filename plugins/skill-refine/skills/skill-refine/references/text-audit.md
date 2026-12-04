# Text audit

Every refine inventories agent-facing lines. One row per claim.

| Class | Action |
| --- | --- |
| restates-code | delete |
| enforceable | test/lint then delete |
| judgement | keep |

A claim restates code when a backticked name is a `def` or `class` in the skill. A claim is enforceable when it states a check (`must`, `never`, `at most`, `at least`, `exactly`) and the code does not already name it. Anything else is judgement, including the shared principles template.
