# 0005. The model proposes, the rules decide, a person confirms

**Status:** Accepted, 2026-12-03.

## Context

The statement wants AI in the chain, not beside it. A model reads logs, traces, metrics and commit messages well. But it can
name a change that does not exist, cite evidence it invented, or follow an instruction hidden in a log line. A wrong cause
leads to a wrong rollback.

## Decision

- **The model proposes** (`adapters/openai_reasoner.py`): the failure type, the call path, the change that caused it, why
  that change was probably made (mistake or deliberate mitigation), and a short account for the engineer.
- **The rules decide** (`core/attribution/`, `core/counter_attribution/`). A cause is named only when:
  - the cited records exist;
  - the change is in the history with those values;
  - that change can produce this failure mode;
  - a metric, a log line and a trace back it;
  - another explanation is ruled out.
  Otherwise the finding is "needs review", and the missing evidence is named.
- **A person confirms.** A generated cause is a proposal until someone confirms or corrects it; a correction is saved and
  reused on later incidents (R14).
- **When the model is unavailable,** the observations are kept, the failure is shown, and the rules read the evidence; the
  incident waits for a person. Paid calls are cached and capped per hour (`config/agent.yaml`).

## Consequences

- Declining is a correct answer: P answers "insufficient evidence" and lists what is missing.
- Calibration is measured against an expectations file: 100% on A to Q with the rules (`GET /api/learning/calibration`).
- The model's reading of intent is shown as evidence; the safety gate still decides whether a rollback may run.

## Alternatives considered

- **Taking the model's answer as the cause.** It fails on the faulty outputs of scenario R and on the injection of Q.
- **Rules only.** It works, but the statement asks to demonstrate the AI component, and the model's reading of intent and
  its account for the engineer add value the rules do not.
