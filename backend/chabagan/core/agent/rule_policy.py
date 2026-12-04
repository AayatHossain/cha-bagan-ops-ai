"""The rules policy: a fixed playbook, no model call. The AI reads the evidence inside propose_attribution.

Read the changes, the logs, the metrics and a trace; propose an attribution;
ask a person when unsure or when the cause waits for confirmation; plan once
a person confirmed; dry-run, then run, the least invasive fix the gate and the
autonomy level allow; stop when there is nothing more the platform may do alone.
"""
import json

from chabagan.core.agent.guardrails import FINISH
from chabagan.core.agent.policy import AgentView, PolicyAnswer

FIX_STEPS = ("refresh", "circuit_break", "fall_back", "roll_back", "quarantine")  # actions that change what failed
RUNNABLE = ("allowed", "approved")


class RulePolicy:
    name = "rules"

    def next_step(self, view: AgentView, tools: list[dict]) -> PolicyAnswer:
        tool, arguments, why = self._choose(view)
        return PolicyAnswer(json.dumps({"tool": tool, "arguments": arguments, "reasoning": why, "evidence": []}))

    def _choose(self, view: AgentView) -> tuple[str, dict, str]:
        for tool, why in (
            ("list_changes", "Start from what changed."),
            ("query_logs", "Read what the proxies and services logged."),
            ("query_metrics", "Read the counters."),
        ):
            if not view.used(tool):
                return tool, {}, why
        if view.lead_trace_hint and not view.used("get_trace"):
            return "get_trace", {"trace_id": view.lead_trace_hint}, "Follow one failing request through its trace."
        if not view.used("propose_attribution"):
            return "propose_attribution", {}, "Read the evidence and propose a cause."
        return self._decide(view)

    def _decide(self, view: AgentView) -> tuple[str, dict, str]:
        if view.status in ("RESOLVED", "ESCALATED"):
            return FINISH, {"reason": f"The incident is {view.status}."}, "A person owns it now."
        if view.status == "NEEDS_REVIEW" or view.cause_state in ("none", "declined"):
            return self._ask_or_wait(view, f"The evidence does not support a cause ({view.review_reason}). "
                                           "Which change or component should be investigated?")
        if view.cause_state == "proposed":
            cause = view.cause
            first = cause["fields"][0]
            question = (f"Is the cause {cause['object']} {first['field']} {first['previous_value']} -> {first['current_value']} "
                        f"(change {cause['change_event']})? Please confirm or correct it.")
            return self._ask_or_wait(view, question)
        if view.status == "ATTRIBUTED" and view.plan_id is None:
            return "propose_plan", {}, "The cause is confirmed: plan a fix from the recovery ladder."
        if view.status in ("PLANNING", "AWAITING_APPROVAL"):
            return self._act(view)
        if view.status == "VERIFYING" and view.recovered:
            return FINISH, {"reason": "Recovered. A person closes the incident."}, "Closing is a person's decision."
        return FINISH, {"reason": f"Nothing more to do while the incident is {view.status}."}, "Wait."

    def _act(self, view: AgentView) -> tuple[str, dict, str]:
        candidates = [action for action in view.actions if action["step"] in FIX_STEPS and not action["ran"]]
        runnable = [action for action in candidates if action["state"] in RUNNABLE]
        if not runnable:
            held = ", ".join(f"{action['step']} ({action['state']}, {action['level']})" for action in candidates) or "none"
            return FINISH, {"reason": f"Waiting for a person: no fix may run on its own now ({held})."}, "Stay within the gate."
        action = runnable[0]
        key = f"{view.incident_id}-{action['id']}-agent"
        tried = [step for step in view.steps if step["tool"] == "apply_simulated_action" and step["arguments"].get("action_id") == action["id"]]
        if not tried:
            return "apply_simulated_action", {"action_id": action["id"], "idempotency_key": key, "dry_run": True}, "Dry-run first."
        last = tried[-1]
        if not last["arguments"].get("dry_run", True) or not last["result"].get("would_run"):
            why = last["result"].get("why") or last["result"].get("message") or "it was already tried in this run"
            return FINISH, {"reason": f"{action['step']} will not run now: {why}"}, "Do not repeat a refused action."
        return "apply_simulated_action", {"action_id": action["id"], "idempotency_key": key, "dry_run": False}, "The dry run passed: run it."

    def _ask_or_wait(self, view: AgentView, question: str) -> tuple[str, dict, str]:
        if not view.used("ask_operator"):
            return "ask_operator", {"question": question}, "Unsure: ask one specific question instead of guessing."
        return FINISH, {"reason": "Waiting for the operator's answer."}, "A person decides next."
