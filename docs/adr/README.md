# Architecture decision records

Each record states one decision: what forced it, what we chose, what it costs, and what we turned down.

| # | Decision | Status |
|---|---|---|
| [0001](0001-hexagonal-core.md) | A core with no outside code, behind ten ports | Accepted |
| [0002](0002-remediation-through-gitops.md) | Remediation goes through Git, so the GitOps controller applies the fix instead of fighting it | Accepted |
| [0003](0003-guardrails-outside-the-model.md) | Guardrails are code outside the model | Accepted |
| [0004](0004-event-sourcing-and-outbox.md) | History as events, and actions through a transactional outbox | Accepted |
| [0005](0005-model-proposes-rules-decide.md) | The model proposes, the rules decide, a person confirms | Accepted |
| [0006](0006-native-telemetry-stack.md) | The telemetry stack runs as plain programs, not in Docker | Accepted |
