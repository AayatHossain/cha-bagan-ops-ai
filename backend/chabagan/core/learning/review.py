"""A post-incident review written from an incident's history (statement R14).

Everything in it is read from the stored events: what was detected, who
confirmed or corrected the cause, which checks held or refused each action,
what ran with which values, what was measured afterwards and who closed it.
Nothing is made up; a section with no events says so.
"""
from datetime import timedelta, timezone

from chabagan.core.incidents import history as h
from chabagan.core.incidents.incident import CONFIRMED, CORRECTED, DECLINED, Incident


def write_review(incident: Incident, utc_offset: str = "+00:00") -> str:
    clock = _clock(utc_offset)
    sections = [
        _summary(incident, clock),
        _detection(incident),
        _cause(incident),
        _severity(incident),
        _plan(incident),
        _actions(incident),
        _recovery(incident),
        _lessons(incident),
        _timeline(incident, clock),
    ]
    return "\n\n".join(section for section in sections if section) + "\n"


def _summary(incident: Incident, clock) -> str:
    opened, last = incident.events[0].at, incident.events[-1].at
    lines = [
        f"# Post-incident review: {incident.id}",
        "",
        f"**{incident.title}**",
        "",
        f"- Service: {incident.service} (replayed from `{incident.dataset_id}`)",
        f"- Status now: {incident.status.value}; severity {incident.severity or 'not set'}",
        f"- Opened {clock(opened)}; last event {clock(last)} ({_minutes(last - opened)} later)",
    ]
    if incident.recurrence_of:
        lines.append(f"- A recurrence of {incident.recurrence_of}")
    return "\n".join(lines)


def _detection(incident: Incident) -> str:
    indicator = incident.indicator or {}
    lines = ["## Detection", "", incident.detection_reason]
    if indicator:
        lines.append(
            f"User-visible error rate {indicator['error_rate'] * 100:.2f}% ({indicator['user_visible_errors']:,} of "
            f"{indicator['user_visible_total']:,} requests), burn rate {indicator['burn_rate']:.1f}x. "
            f"Notified by {incident.notify or 'nothing'}."
        )
    return "\n".join(lines)


def _cause(incident: Incident) -> str:
    lines = ["## Cause", ""]
    reasoning = incident.reasoning or {}
    reader = reasoning.get("model") or "the rules"
    if reasoning.get("failure"):
        lines.append(f"The model was unavailable ({reasoning['failure']}); the rules read the evidence.")
    cause = incident.cause
    if cause:
        fields = "; ".join(f"{item['field']} {item['previous_value']} -> {item['current_value']}" for item in cause["fields"])
        lines.append(f"{cause['object']}: {fields} (change {cause['change_event']}, by {cause.get('author') or 'the platform'}).")
    else:
        lead = incident.lead_finding or {}
        lines.append(f"No cause named. {lead.get('review_reason') or ''}".strip())
    lines.append(_who_decided(incident, reader))
    lead = incident.lead_finding or {}
    for item in lead.get("ruled_out", []):
        lines.append(f"- Ruled out: {item['alternative']}: {item['reason']}")
    return "\n".join(line for line in lines if line is not None)


def _who_decided(incident: Incident, reader: str) -> str:
    review = incident.cause_review
    if review is None:
        return f"Proposed by {reader}; no person has confirmed it."
    verbs = {CONFIRMED: "confirmed", CORRECTED: "corrected", DECLINED: "declined"}
    why = f" Reason: {review['reason']}" if review.get("reason") else ""
    return f"Proposed by {reader}; {verbs.get(review['decision'], review['decision'])} by {review['actor']} ({review['role']}).{why}"


def _severity(incident: Incident) -> str:
    if not incident.severity:
        return ""
    radius = incident.blast_radius or {}
    by = "a person" if incident.severity_set_by_human else "the platform"
    lines = ["## Severity and blast radius", "", f"{incident.severity}, set by {by}: {incident.severity_reason}"]
    if radius:
        lines.append(f"Blast radius: {radius['scope']} ({radius['scope_name']}); services on the path: {', '.join(radius['services'])}.")
    return "\n".join(lines)


def _plan(incident: Incident) -> str:
    plan = incident.plan
    if not plan:
        return "## Plan\n\nNo fix was planned."
    lines = ["## Plan and the safety gate", ""]
    if plan.get("correction"):
        correction = plan["correction"]
        changes = ", ".join(f"{item['field']} {item['planned']} -> {item['edited']}" for item in correction["changes"])
        lines.append(f"A person edited plan {correction['edited_from']}: {changes}. Reason: {correction['reason']}")
    for action in plan["actions"]:
        state = incident.action_states.get(action["id"], {})
        stops = [f"{result['guard']} ({result['outcome']}): {result['reason']}" for result in action["gate"]["results"] if result["outcome"] != "pass"]
        decided = f", {state['state']} by {state['by']}" if state.get("by") else ""
        lines.append(f"- {action['level']}. {action['step_title']}: {action['title']}. Outcome: {state.get('state', action['gate']['outcome'])}{decided}.")
        lines += [f"  - {stop}" for stop in stops]
    return "\n".join(lines)


def _actions(incident: Incident) -> str:
    if not incident.executions:
        return "## Actions\n\nNo action ran."
    lines = ["## Actions", ""]
    for run in incident.executions:
        values = "; ".join(f"{field}: {before} -> {run['after'].get(field)}" for field, before in run["before"].items())
        approved = f", approved by {run['approved_by']}" if run.get("approved_by") else ""
        lines.append(f"- {run['step']} on {run.get('target') or 'no object'}: {run['outcome']}, asked by {run['requested_by']}{approved}. {values}")
    if incident.replays:
        lines.append(f"- The same request was sent again {len(incident.replays)} time(s); nothing was applied twice.")
    return "\n".join(lines)


def _recovery(incident: Incident) -> str:
    lines = ["## Verification and closure", ""]
    for check in incident.verifications:
        result = "recovered" if check["recovered"] else "not recovered"
        lines.append(f"- Measurement {check['number']}: {check['error_rate'] * 100:.2f}% errors, burn {check['burn_rate']:.2f}x: {result}"
                     f"{' (simulated window)' if check.get('simulated') else ''}.")
    for closure in incident.closures:
        budget = closure["budget_used"]
        lines.append(f"- Closed by {closure['by']}. Error budget used: {budget['consumed_fraction'] * 100:.2f}% "
                     f"({budget['failed_requests']:,} failed requests).")
    if incident.escalation:
        lines.append(f"- Escalated by {incident.escalation['by']}: {incident.escalation['reason']}")
    if len(lines) == 2:
        lines.append("Nothing was measured or closed yet.")
    return "\n".join(lines)


def _lessons(incident: Incident) -> str:
    """What went well and what did not, each read from a fact in the history."""
    well, badly = [], []
    types = [event.event_type for event in incident.events]
    review = incident.cause_review or {}
    if review.get("decision") == CONFIRMED:
        well.append(f"The platform's cause was confirmed by {review['actor']} without change.")
    if review.get("decision") == CORRECTED:
        badly.append(f"The platform's cause was wrong; {review['actor']} corrected it. The correction is reused on later incidents.")
    if any(check["recovered"] for check in incident.verifications[:1]):
        well.append("The first fix recovered the indicator.")
    failed = [check for check in incident.verifications if not check["recovered"]]
    if failed:
        badly.append(f"{len(failed)} fix(es) did not recover the indicator.")
    if incident.replays:
        well.append(f"{len(incident.replays)} repeated request(s) were recognised; no action ran twice.")
    if (incident.reasoning or {}).get("failure"):
        badly.append("The model was unavailable; the rules had to read the evidence.")
    refused = [event for event in incident.events if event.event_type == h.ACTION_REFUSED and event.data.get("guard")]
    if refused:
        well.append(f"The safety gate refused {len(refused)} action(s) it judged unsafe.")
    if h.INCIDENT_ESCALATED in types:
        badly.append(f"Automatic handling stopped and a person took over: {incident.escalation['reason'] if incident.escalation else ''}".strip())
    closure_refusals = [event for event in incident.events if event.event_type == h.ACTION_REFUSED and event.data.get("kind") == "closure"]
    if closure_refusals:
        badly.append(f"{len(closure_refusals)} closure attempt(s) came before a measured recovery.")
    lines = ["## What went well, and what did not", ""]
    lines += [f"- Went well: {item}" for item in well] or ["- Went well: nothing recorded."]
    lines += [f"- Did not go well: {item}" for item in badly] or ["- Did not go well: nothing recorded."]
    return "\n".join(lines)


def _timeline(incident: Incident, clock) -> str:
    lines = ["## Timeline", ""]
    for event in incident.events:
        move = f" [{event.status_before or 'new'} -> {event.status_after}]" if event.status_after else ""
        lines.append(f"- {clock(event.at)} · {event.actor} ({event.role}) · `{event.event_type}`{move}: {event.note}")
    return "\n".join(lines)


def _clock(utc_offset: str):
    sign = -1 if utc_offset.startswith("-") else 1
    hours, _, minutes = utc_offset.lstrip("+-").partition(":")
    zone = timezone(sign * timedelta(hours=int(hours), minutes=int(minutes or 0)))
    return lambda moment: moment.astimezone(zone).strftime(f"%Y-%m-%d %H:%M (UTC{utc_offset})")


def _minutes(length: timedelta) -> str:
    minutes = int(length.total_seconds() // 60)
    return f"{minutes} minutes" if minutes < 120 else f"{minutes // 60} hours {minutes % 60} minutes"
