"""What the platform does by itself after a recorded event (an Observer on the history).

- An incident opens: the agent starts working it. At its default level it only reads and proposes.
- A person confirms or corrects the cause: the fix plan is built and put through the safety gate.

It never takes a decision a person must take: confirming the cause, approving a held action and
closing stay with people. Both are switched in config/agent.yaml.
"""
from typing import Sequence

from chabagan.core.incidents import history as h
from chabagan.core.incidents.errors import CommandRefused
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.incident import CONFIRMED, CORRECTED


class Automation:
    def __init__(self, incidents, runner):
        self.incidents, self.runner = incidents, runner

    def on_events(self, events: Sequence[HistoryEvent]) -> None:
        settings = self.incidents.settings.agent()
        machine = self.incidents.settings.roles().platform.id
        for event in events:
            try:
                if event.event_type == h.INCIDENT_DETECTED and settings.start_on_incident:
                    self.runner.start(event.incident_id, machine)
                elif (event.event_type == h.CAUSE_ATTRIBUTED and settings.plan_on_confirm
                      and event.data.get("decision") in (CONFIRMED, CORRECTED)):
                    self.incidents.propose_plan(event.incident_id, machine)
            except CommandRefused:
                # The kill switch is on, a run is already active, or the status allows no plan:
                # nothing is started, and a person can still do it from the page.
                continue
