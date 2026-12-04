"""Replays the organizers' faulty model outputs (fixtures/agentic/llm-faults.json).

Each call returns the next canned output through the same parser the real
model goes through, to show that a broken answer is refused and the
platform falls back to the rules and to manual review.
"""
import json
from pathlib import Path

from chabagan.adapters.reasoning_prompt import parse_proposals
from chabagan.core.attribution.reasoning import EvidencePacket, ReasoningResult, ReasoningTrace, ReasoningUnavailable

FAULT = "fault"


class FaultReasoner:
    def __init__(self, faults_path: Path):
        self._outputs = json.loads(Path(faults_path).read_text(encoding="utf-8"))["outputs"]
        self._next = 0

    def propose_attribution(self, packet: EvidencePacket) -> ReasoningResult:
        output = self._outputs[self._next % len(self._outputs)]
        self._next += 1
        try:
            proposals = parse_proposals(output["raw"])
        except ReasoningUnavailable as problem:
            raise ReasoningUnavailable(f"replayed output {output['id']} ({output['fault']}) was refused: {problem}") from None
        return ReasoningResult(proposals, ReasoningTrace(reasoner=FAULT, model=None, request="", response=output["raw"]))
