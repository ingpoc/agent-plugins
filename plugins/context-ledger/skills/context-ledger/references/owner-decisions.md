# Owner preferences and decisions

Before a decision point, `find` with exact `scope` and `rule`, apply the active value, then `append_event` `applied`. Scope is `tool:<site-or-app>`, `project:<task>`, or `fleet` for a cross-cutting choice.

An owner preference passes the capture gate even on a simple task. Save `user_decision` with scope, rule, and entities. A changed choice supersedes; the receipt lists `superseded_ids`. Never store one-offs, temporary authorizations, or secrets. For applied outcomes, helpful is required; success alone is not helpful.
