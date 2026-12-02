# Implementer fast path

Use this instead of touring SKILL.md and sibling references during a fix job.

1. Run the named acceptance / failing test for this finding first.
2. Change only the owner file the failure names.
3. Re-run that same acceptance until green.
4. Stop. Do not open other skill docs unless the acceptance text names them.

Orchestrator briefs should point here when a measured run shows skill/doc thrash as the biggest avoidable cost.
