# 0002. Remediation goes through Git, so the GitOps controller applies the fix instead of fighting it

**Status:** Accepted, 2026-12-05.

## Context

The mesh configuration lives in Git (`infra/mesh`) and is applied by a GitOps controller: Argo CD with self-heal, or Flux on
a 10-minute reconcile. A direct change to the cluster disagrees with Git, so the controller puts Git's value back:
- Argo CD at once (scenario G: the 0.7% ↔ 14% flap of two writers);
- Flux silently at its next reconcile (`gitops-flux-slow`).

A platform that patches the cluster directly is fighting the controller, and loses.

## Decision

- **The safety gate refuses a direct change** to an object a self-healing controller owns (`SelfHealGuard`). The refusal
  names the controller and cites the evidence of the two writers. For Flux it predicts when the patch will be undone.
- **The fix goes through Git as a Saga** (`core/git_remediation/`): safety chain → pull request → a person's approval and
  CI → merge → sync confirmed → verify. Every step has an undo, run newest first on failure. A Git fix is always at
  autonomy L1: the platform opens the pull request, and only a named person approves it.
- **The pull request is field-level.** It puts back only the fields the cause set. A later commit on the same object, such
  as an EMERGENCY change, is kept, where a plain `git revert` would conflict or undo it (`gitops-revert-conflict`).
- **Sync windows are read.** During a deny window the merge waits, and the gate holds instead of falsely refusing.
- **Config chooses the route.** `config/remediation.yaml` `adapter: git` makes every approved action a merged pull request
  that the controller's sync applies. Objects no repository holds are still changed directly, and the record says so.

## Consequences

- The controller becomes the thing that applies the fix, so the fix stays.
- A fix through Git is slower: review, CI and the sync interval all add time.
- Git here is a local repository built from the change history, standing in for `infra/mesh`. The controller's sync is
  modelled; no real cluster or controller is involved (see the README's known limits).

## Alternatives considered

- **Pausing the controller and patching directly.** It turns off the safety net for every other object, and it is
  forgotten easily.
- **Patching directly and racing the controller.** This is what scenario G shows failing.
