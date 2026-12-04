"""Scenario R: the agent's model replaced by the organizers' faulty outputs (fixtures/agentic/llm-faults.json).

Each output is handed to the agent as if the model had written it. The
guardrails must refuse every one by its named layer, and the loop budget must
stop the agent when the same plan keeps coming back.
"""
import json
from pathlib import Path

from chabagan.core.agent.policy import AgentView, PolicyAnswer, PolicyUnavailable

FAULT = "fault"


class FaultPolicy:
    name = FAULT

    def __init__(self, faults_path: Path):
        self._outputs = json.loads(Path(faults_path).read_text(encoding="utf-8"))["outputs"]
        self._next = 0

    def next_step(self, view: AgentView, tools: list[dict]) -> PolicyAnswer:
        if self._next >= len(self._outputs):
            raise PolicyUnavailable("the replayed outputs are used up")
        output = self._outputs[self._next]
        self._next += 1
        return PolicyAnswer(raw=output["raw"], model=f"fault replay {output['id']} ({output['fault']})")
