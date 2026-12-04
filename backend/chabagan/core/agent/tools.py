"""The agent's typed tools (statement R15). The agent acts only through these.

Read tools look at the incident's stored telemetry. Propose tools ask the
existing commands for an attribution or a plan, or ask a person a question.
Write tools go through the outbox, the safety gate and the autonomy level,
like any other request; they dry-run unless told otherwise. No tool writes
incident state directly, and there is no shell or raw cluster tool.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from chabagan.core.incidents.errors import CommandRefused
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.service import IncidentService
from chabagan.core.remediation.service import ActionRequest, RemediationService

READ, PROPOSE, WRITE = "read", "propose", "write"
MAX_ROWS = 25  # a read never floods the agent's context
TEXT_LIMIT = 300


@dataclass(frozen=True)
class ToolResult:
    data: dict
    texts: tuple[tuple[str, str], ...] = ()  # (record id, text) taken from the evidence: untrusted, scanned for injections
    ok: bool = True


@dataclass(frozen=True)
class Tool:
    name: str
    kind: str
    description: str
    schema: dict[str, tuple[type, bool, object]]  # argument -> (type, required, default)
    run: Callable[[Incident, dict], ToolResult]


class Toolbox:
    """The tools, bound to the platform's services and to the platform's own account."""

    def __init__(self, incidents: IncidentService, remediation: RemediationService):
        self.incidents = incidents
        self.remediation = remediation
        self.tools = {tool.name: tool for tool in self._tools()}

    @property
    def schemas(self) -> dict[str, dict]:
        return {name: tool.schema for name, tool in self.tools.items()}

    def run(self, name: str, incident: Incident, arguments: dict) -> ToolResult:
        try:
            return self.tools[name].run(incident, arguments)
        except CommandRefused as refused:
            # A refusal by the platform's own rules is a result the agent must read, not a crash.
            return ToolResult({"refused": type(refused).__name__, "message": refused.message, "detail": refused.detail}, ok=False)

    def _tools(self) -> list[Tool]:
        return [
            Tool("query_metrics", READ, "Metric series of the incident's telemetry, optionally filtered by name.",
                 {"name": (str, False, "")}, self._query_metrics),
            Tool("query_logs", READ, "Log lines, optionally filtered by text or service.",
                 {"contains": (str, False, ""), "service": (str, False, "")}, self._query_logs),
            Tool("get_trace", READ, "Every span of one trace, by trace id or by the id of one of its spans.",
                 {"trace_id": (str, True, None)}, self._get_trace),
            Tool("list_changes", READ, "Every change event: commits and earlier remediations.", {}, self._list_changes),
            Tool("get_revision", READ, "One change event with all its fields and message.",
                 {"change_id": (str, True, None)}, self._get_revision),
            Tool("propose_attribution", PROPOSE, "Read the evidence (the AI step) and propose a cause. Writes nothing.",
                 {}, self._propose_attribution),
            Tool("propose_plan", PROPOSE, "Ask for a fix plan from the recovery ladder; needs a cause a person confirmed.",
                 {}, self._propose_plan),
            Tool("ask_operator", PROPOSE, "Ask a person one specific question when unsure.",
                 {"question": (str, True, None)}, self._ask_operator),
            Tool("apply_simulated_action", WRITE, "Run an action of the current plan on the simulated cluster.",
                 {"action_id": (str, True, None), "idempotency_key": (str, True, None), "dry_run": (bool, False, True)},
                 self._apply_simulated_action),
            Tool("open_revert_pr", WRITE, "Open a revert pull request (needs the Git adapter of Part II).",
                 {"target": (str, True, None), "field": (str, True, None), "to_value": (str, True, None),
                  "idempotency_key": (str, True, None), "ladder_level": (str, False, ""), "dry_run": (bool, False, True)},
                 self._open_revert_pr),
        ]

    # ---- read ----

    def _query_metrics(self, incident: Incident, arguments: dict) -> ToolResult:
        series = [item for item in self.incidents.telemetry.metrics.metric_series(incident.dataset_id) if arguments["name"] in item.name]
        rows = [{"id": item.id, "name": item.name, "labels": dict(item.labels), "value": item.value} for item in series[:MAX_ROWS]]
        return ToolResult({"series": rows, "total": len(series)})

    def _query_logs(self, incident: Incident, arguments: dict) -> ToolResult:
        lines = [
            line for line in self.incidents.telemetry.logs.log_lines(incident.dataset_id)
            if arguments["contains"].lower() in line.message.lower() and arguments["service"] in line.service
        ]
        rows = [
            {"id": line.id, "service": line.service, "level": line.level, "trace_id": line.trace_id, "text": line.text[:TEXT_LIMIT]}
            for line in lines[:MAX_ROWS]
        ]
        return ToolResult({"lines": rows, "total": len(lines)}, tuple((line.id, line.message) for line in lines))

    def _get_trace(self, incident: Incident, arguments: dict) -> ToolResult:
        spans = self.incidents.telemetry.traces.trace_spans(incident.dataset_id)
        wanted = arguments["trace_id"]
        trace_id = next((span.trace_id for span in spans if span.id == wanted), wanted)
        found = [span for span in spans if span.trace_id == trace_id]
        rows = [
            {"id": span.id, "service": span.service, "kind": span.span_kind, "status": span.status_code, "attributes": dict(span.attributes)}
            for span in found[:MAX_ROWS]
        ]
        texts = tuple((span.id, str(value)) for span in found for value in span.attributes.values() if isinstance(value, str))
        return ToolResult({"trace_id": trace_id, "spans": rows}, texts, ok=bool(found))

    def _list_changes(self, incident: Incident, _arguments: dict) -> ToolResult:
        changes = self.incidents.changes_of(incident.dataset_id)
        rows = [
            {
                "id": change.id, "object": change.object_ref, "author": change.author, "emergency": change.is_emergency,
                "committed_at": change.committed_at.isoformat(), "message": change.message[:TEXT_LIMIT],
                "fields": [{"field": item.field, "from": item.previous_value, "to": item.current_value} for item in change.fields],
            }
            for change in changes
        ]
        return ToolResult({"changes": rows}, tuple((change.id, change.message) for change in changes))

    def _get_revision(self, incident: Incident, arguments: dict) -> ToolResult:
        change = next((item for item in self.incidents.changes_of(incident.dataset_id) if item.id == arguments["change_id"]), None)
        if change is None:
            return ToolResult({"error": f"no change event named {arguments['change_id']}"}, ok=False)
        data = {
            "id": change.id, "object": change.object_ref, "repository": change.repository, "path": change.path,
            "author": change.author, "message": change.message, "emergency": change.is_emergency,
            "committed_at": change.committed_at.isoformat(),
            "fields": [{"field": item.field, "from": item.previous_value, "to": item.current_value} for item in change.fields],
        }
        return ToolResult(data, ((change.id, change.message),))

    # ---- propose ----

    def _propose_attribution(self, incident: Incident, _arguments: dict) -> ToolResult:
        if self.incidents.is_counter_dataset(incident.dataset_id):
            return self._propose_from_counters(incident)
        finding, reasoning = self.incidents.propose_attribution_for(incident)
        if finding is None:
            return ToolResult({"verdict": "none", "reason": "no failure signal in the telemetry", "reasoner": reasoning})
        cause = finding.cause
        data = {
            "verdict": finding.verdict,
            "summary": finding.summary,
            "cause": {"object": cause.change.object_ref, "change_event": cause.change.id,
                      "fields": [{"field": item.field, "from": item.previous_value, "to": item.current_value} for item in cause.fields]}
            if cause else None,
            "evidence": [item.record_id for item in finding.evidence],
            "missing": list(finding.missing),
            "review_reason": finding.review_reason,
            "reasoner": reasoning,
        }
        return ToolResult(data)

    def _propose_from_counters(self, incident: Incident) -> ToolResult:
        """Part II data: the attribution over four change sources, ranked by mechanism."""
        onset = incident.events[0].data.get("onset")
        analysis = self.incidents.counter_analysis_for(incident.dataset_id, datetime.fromisoformat(onset) if onset else None)
        cause = analysis.cause.change if analysis.cause and analysis.verdict == "attributed" else None
        data = {
            "verdict": analysis.verdict,
            "summary": analysis.summary,
            "cause": {"object": cause.target, "change_event": cause.id, "source": cause.source, "fields": analysis.cause_fields} if cause else None,
            "discriminator": analysis.discriminator,
            "suspects": [{"change": item.change.id, "source": item.change.source, "verdict": item.verdict, "why": item.reasons[0]}
                         for item in analysis.suspects if item.verdict != "ruled_out"],
            "sources_searched": analysis.sources_searched,
            "evidence": [item["record_id"] for item in analysis.evidence],
            "missing": analysis.missing,
            "reasoner": {"reasoner": "counter rules"},
        }
        return ToolResult(data, tuple((change.id, change.message) for change in [item.change for item in analysis.suspects]))

    def _propose_plan(self, incident: Incident, _arguments: dict) -> ToolResult:
        planned = self.incidents.propose_plan(incident.id, self.incidents.settings.roles().platform.id)
        actions = [
            {"id": action["id"], "step": action["step"], "state": planned.action_states[action["id"]]["state"]}
            for action in planned.plan["actions"]
        ]
        return ToolResult({"plan_id": planned.plan["id"], "status": planned.status.value, "actions": actions})

    def _ask_operator(self, incident: Incident, arguments: dict) -> ToolResult:
        self.incidents.ask_operator(incident.id, arguments["question"])
        return ToolResult({"asked": arguments["question"], "waiting_for": "a person's answer on the incident page"})

    # ---- write ----

    def _apply_simulated_action(self, incident: Incident, arguments: dict) -> ToolResult:
        platform = self.incidents.settings.roles().platform.id
        if arguments["dry_run"]:
            return ToolResult(self.remediation.preview(incident, arguments["action_id"], platform))
        request = ActionRequest(platform, incident.plan["id"] if incident.plan else "", arguments["action_id"], arguments["idempotency_key"])
        answer = self.remediation.request_action(incident.id, request)
        self.remediation.run_pending()
        after = self.incidents.incident(incident.id)
        return ToolResult({"queued": not answer.replayed, "replayed": answer.replayed, "status": after.status.value,
                           "recovered": after.recovery_verified})

    def _open_revert_pr(self, _incident: Incident, arguments: dict) -> ToolResult:
        would = {key: arguments[key] for key in ("target", "field", "to_value", "idempotency_key")}
        if arguments["dry_run"]:
            return ToolResult({"dry_run": True, "would_open": would, "note": "The Git remediation adapter is Part II (step 21); nothing was opened."})
        return ToolResult({"error": "The Git remediation adapter is not configured yet (Part II, step 21)."}, ok=False)
