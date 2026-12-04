"""The agent loop (statement R15): observe, choose a tool, check it, act through it, record it, repeat.

Before every step the kill switch and a person's take-over are checked, so a
run stops within one step. Every choice goes through the guardrails, in
order: output, policy, tool, budget. Every step is saved to the trajectory.
The agent never writes incident state: its tools call the platform's commands.
"""
import json
import time
from dataclasses import replace
from datetime import datetime
from typing import Callable

from chabagan.core.agent import guardrails as g
from chabagan.core.agent.autonomy import L0
from chabagan.core.agent.policy import AgentPolicy, AgentView, PolicyUnavailable
from chabagan.core.agent.tools import Toolbox
from chabagan.core.agent.trajectory import ESCALATED, FAILED, FINISHED, OK, QUEUED, REJECTED, RUNNING, STOPPED, AgentRun, AgentStep
from chabagan.core.incidents import history as h
from chabagan.core.incidents.errors import AutonomyTooLow, InvalidInput, NotFound, TransitionNotAllowed
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.lifecycle import OPEN_STATUSES, check_status
from chabagan.core.incidents.service import IncidentService
from chabagan.core.ports import Controls, TrajectoryStore
from chabagan.core.remediation.events import effective_state
from chabagan.core.remediation.service import RemediationService
from chabagan.core.roles import KILL_SWITCH, RUN_AGENT, TAKE_OVER

ACTIVE = (QUEUED, RUNNING)


class AgentRunner:
    def __init__(
        self,
        incidents: IncidentService,
        remediation: RemediationService,
        store: TrajectoryStore,
        controls: Controls,
        policy_for: Callable[[str], AgentPolicy],
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.incidents = incidents
        self.store = store
        self.controls = controls
        self.policy_for = policy_for
        self.sleep = sleep
        self.toolbox = Toolbox(incidents, remediation)

    # ---- Human controls ----

    def start(self, incident_id: str, actor: str, policy: str | None = None) -> AgentRun:
        incident = self.incidents.incident(incident_id)
        roles = self.incidents.settings.roles()
        account = roles.account(actor)
        roles.require(account, RUN_AGENT)
        check_status(incident.status, set(OPEN_STATUSES), "start the agent")
        if self.controls.kill_switch()["on"]:
            raise AutonomyTooLow("The kill switch is on: every incident is at L0.", "A person must turn it off before the agent runs.")
        if any(run.status in ACTIVE for run in self.store.runs(incident_id)):
            raise TransitionNotAllowed(incident.status.value, None, "start a second agent run while one is active")
        name = policy or self.incidents.settings.agent().policy
        run = self.store.new_run(incident_id, name, account.id, self.incidents.clock.now())
        self.incidents.note_agent(incident_id, h.AGENT_STARTED, f"{account.id} started agent run {run.id} ({name} policy).",
                                  {"run_id": run.id, "policy": name}, account)
        return run

    def take_over(self, run_id: str, actor: str, reason: str | None) -> AgentRun:
        """A person takes over: the run stops before its next step. Recorded with who, role, when and why."""
        if not (reason and reason.strip()):
            raise InvalidInput("reason is required to take over an agent run.", "Say why you take over.")
        run = self._run(run_id)
        roles = self.incidents.settings.roles()
        account = roles.account(actor)
        roles.require(account, TAKE_OVER)
        if run.status not in ACTIVE:
            raise TransitionNotAllowed(run.status, None, "take over a run that is not active")
        self.store.request_stop(run.id, account.id)
        if run.status == QUEUED:
            self.store.end_run(run.id, STOPPED, f"taken over by {account.id} before it started", self.incidents.clock.now())
        self.incidents.note_agent(run.incident_id, h.AGENT_STOPPED, f"{account.id} took over agent run {run.id}: {reason}",
                                  {"run_id": run.id, "taken_over": True, "reason": reason}, account)
        return self.store.run(run.id)

    def set_kill_switch(self, actor: str, on: bool, reason: str | None) -> dict:
        """Every incident drops to L0: running agents stop before their next step, and nothing runs on its own."""
        if not (reason and reason.strip()):
            raise InvalidInput("reason is required to change the kill switch.", "Say why.")
        roles = self.incidents.settings.roles()
        account = roles.account(actor)
        roles.require(account, KILL_SWITCH)
        return self.controls.set_kill_switch(on, account.id, account.role, reason, self.incidents.clock.now())

    # ---- The loop ----

    def run_queued(self) -> int:
        """The worker: run every queued agent run to its end."""
        handled = 0
        while (run := self.store.claim_queued()) is not None:
            self.run(run)
            handled += 1
        return handled

    def run(self, run: AgentRun) -> AgentRun:
        settings = self.incidents.settings.agent()
        policy = self.policy_for(run.policy)
        state = g.BudgetState(started=self.incidents.clock.now())
        while True:
            stop = self._stop_reason(run)
            if stop:
                return self._end(run, STOPPED, stop)
            incident = self.incidents.incident(run.incident_id)
            steps = self.store.steps(run.id)
            view = self._view(incident, steps)
            started = time.perf_counter()
            try:
                answer = policy.next_step(view, self._tool_list(settings))
            except PolicyUnavailable as problem:
                self._record(run, len(steps) + 1, view, None, {}, {"error": str(problem)}, [], FAILED, started, 0, "")
                return self._end(run, STOPPED, f"the policy could not answer ({problem}); the incident waits for a person")
            state.steps += 1
            state.tokens += answer.tokens
            checks: list[dict] = []
            try:
                decision = g.read_output(answer.raw)
                g.check_output(decision, self.incidents.evidence_ids(incident.dataset_id))
                checks.append(_passed(g.OUTPUT))
                g.check_policy(decision)
                checks.append(_passed(g.POLICY))
                arguments = g.check_tool(decision, settings, self.toolbox.schemas)
                checks.append(_passed(g.TOOL))
                if decision.tool != g.FINISH:
                    state.seen[decision.signature()] = state.seen.get(decision.signature(), 0) + 1
                writes = decision.tool in settings.write_tools and arguments.get("dry_run") is False
                g.check_budget(state, decision, settings, self.incidents.clock.now(), self._machine_actions_last_hour(), writes)
                checks.append(_passed(g.BUDGET))
            except g.BudgetExceeded as breach:
                checks.append(_refused(breach))
                self._record(run, len(steps) + 1, view, _tool_of(answer.raw), {}, {}, checks, REJECTED, started, answer.tokens, "")
                return self._escalate(run, breach.reason)
            except g.GuardrailRefusal as refused:
                checks.append(_refused(refused))
                self._record(run, len(steps) + 1, view, _tool_of(answer.raw), {}, {"refused_by": refused.layer, "reason": refused.reason},
                             checks, REJECTED, started, answer.tokens, "")
                try:  # a policy whose every answer is refused must still run out of budget, not loop for ever
                    g.check_run_limits(state, settings, self.incidents.clock.now())
                except g.BudgetExceeded as breach:
                    return self._escalate(run, breach.reason)
                self.sleep(settings.step_delay_seconds)
                continue

            if decision.tool == g.FINISH:
                self._record(run, len(steps) + 1, view, g.FINISH, arguments, {}, checks, OK, started, answer.tokens, decision.reasoning)
                return self._end(run, FINISHED, arguments["reason"])
            result = self.toolbox.run(decision.tool, incident, arguments)
            state.tool_calls += 1
            for flag in self._flag_injections(incident, result.texts, settings.injection_patterns):
                checks.append({"layer": g.INPUT, "passed": False, "reason": f"possible injection in {flag['record_id']}: treated as data"})
            self._record(run, len(steps) + 1, view, decision.tool, arguments, result.data, checks,
                         OK if result.ok else FAILED, started, answer.tokens, decision.reasoning)
            self.sleep(settings.step_delay_seconds)

    # ---- Helpers ----

    def _view(self, incident: Incident, steps: list[AgentStep]) -> AgentView:
        actions = []
        for action in (incident.plan or {}).get("actions", []):
            level = self.incidents.autonomy_level(incident, action["step"])
            actions.append({
                "id": action["id"], "step": action["step"], "title": action["title"], "level": level,
                "state": effective_state(incident, action, level),
                "ran": any(item["action_id"] == action["id"] for item in incident.executions),
            })
        lead = incident.lead_finding or {}
        span = next((item["record_id"] for item in lead.get("evidence", []) if item["kind"] == "span"), None)
        return AgentView(
            incident_id=incident.id,
            status=incident.status.value,
            cause_state=incident.cause_state,
            cause=incident.cause,
            review_reason=lead.get("review_reason"),
            plan_id=(incident.plan or {}).get("id"),
            actions=actions,
            recovered=incident.recovery_verified,
            lead_trace_hint=span,
            steps=[{"tool": step.tool, "arguments": step.arguments, "outcome": step.outcome, "result": step.result} for step in steps],
        )

    def _tool_list(self, settings) -> list[dict]:
        return [
            {"name": tool.name, "kind": tool.kind, "description": tool.description,
             "arguments": {name: {"type": kind.__name__, "required": required} for name, (kind, required, _default) in tool.schema.items()}}
            for tool in self.toolbox.tools.values()
            if tool.name in settings.allowed_tools
        ]

    def _stop_reason(self, run: AgentRun) -> str | None:
        switch = self.controls.kill_switch()
        if switch["on"] or self.incidents.settings.agent().kill_switch:
            return f"the kill switch is on ({switch['by'] or 'configuration'}: {switch['reason'] or 'agent.yaml'}): every incident is at {L0}"
        latest = self.store.run(run.id)
        if latest.stop_requested_by:
            return f"taken over by {latest.stop_requested_by}"
        return None

    def _flag_injections(self, incident: Incident, texts, patterns) -> list[dict]:
        """Injections found in tool results, flagged once per record on the incident's history."""
        already = {note.get("record_id") for note in incident.agent_notes if note["type"] == h.INJECTION_FLAGGED}
        flags = [flag for flag in g.scan_input(texts, patterns) if flag["record_id"] not in already]
        for flag in flags:
            self.incidents.note_agent(
                incident.id, h.INJECTION_FLAGGED,
                f"Text in {flag['record_id']} tries to instruct the agent; it is treated as data and not followed: \"{flag['excerpt']}\"",
                flag,
            )
        return flags

    def _machine_actions_last_hour(self) -> int:
        since = self.incidents.clock.now().timestamp() - 3600
        platform = self.incidents.settings.roles().platform.id
        return sum(
            1
            for incident in self.incidents.incidents()
            for item in incident.executions
            if item["requested_by"] == platform and _epoch(item["at"]) >= since
        )

    def _record(self, run, number, view, tool, arguments, result, checks, outcome, started, tokens, reasoning) -> None:
        self.store.add_step(AgentStep(
            run_id=run.id, number=number, at=self.incidents.clock.now(), input_digest=view.digest(), reasoning=reasoning,
            tool=tool, arguments=arguments, result=result, guardrails=checks, outcome=outcome,
            duration_ms=int((time.perf_counter() - started) * 1000), tokens=tokens,
        ))

    def _escalate(self, run: AgentRun, reason: str) -> AgentRun:
        steps = len(self.store.steps(run.id))
        full = f"agent budget: {reason}. The agent stopped and hands over with its trajectory ({run.id}, {steps} steps)."
        if self.incidents.escalate_for_platform(run.incident_id, full, [run.id]):
            return self._end(run, ESCALATED, full)
        return self._end(run, STOPPED, f"{full} The incident's status does not allow an escalation; a person should look now.")

    def _end(self, run: AgentRun, status: str, reason: str) -> AgentRun:
        self.store.end_run(run.id, status, reason, self.incidents.clock.now())
        self.incidents.note_agent(run.incident_id, h.AGENT_STOPPED, f"Agent run {run.id} {status}: {reason}",
                                  {"run_id": run.id, "status": status, "reason": reason})
        return replace(self.store.run(run.id))

    def _run(self, run_id: str) -> AgentRun:
        run = self.store.run(run_id)
        if run is None:
            raise NotFound("agent run", run_id, "List an incident's runs with GET /api/incidents/{id}/agent.")
        return run


def _passed(layer: str) -> dict:
    return {"layer": layer, "passed": True, "reason": ""}


def _refused(refusal: g.GuardrailRefusal) -> dict:
    return {"layer": refusal.layer, "passed": False, "reason": refusal.reason}


def _tool_of(raw: str) -> str | None:
    """The tool a refused output asked for, when it can be read at all."""
    try:
        data = json.loads(raw)
        return str(data.get("tool") or data.get("action")) if isinstance(data, dict) else None
    except (TypeError, ValueError):
        return None


def _epoch(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()
