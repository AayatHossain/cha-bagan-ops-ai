"""The model-driven agent policy, against a fake model service: no test makes a paid call."""
import json

import httpx
import pytest

from chabagan.adapters.agent_config import LlmConfig
from chabagan.adapters.llm_policy import LlmPolicy
from chabagan.adapters.reasoning_cache import SqliteReasoningCache
from chabagan.core.agent import guardrails as g
from chabagan.core.agent.policy import AgentView, PolicyUnavailable

CONFIG = LlmConfig(provider="openai", model="test-model", endpoint="https://model.test/v1", timeout_seconds=5,
                   reasoning_effort=None, max_calls_per_hour=2)
VIEW = AgentView("INC-001", "ATTRIBUTED", "proposed", None, None, None, [], False, None)
ANSWER = {"reasoning": "start from the changes", "tool": "list_changes", "arguments_json": "{}", "evidence": []}


def _service(status=200):
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json={"model": "test-model", "choices": [{"message": {"content": json.dumps(ANSWER)}}],
                                         "usage": {"prompt_tokens": 900, "completion_tokens": 40}})

    return httpx.Client(transport=httpx.MockTransport(handle)), calls


def test_the_model_chooses_a_step_in_the_schema_the_guardrails_read(tmp_path):
    client, calls = _service()
    policy = LlmPolicy(CONFIG, "key", SqliteReasoningCache(tmp_path / "db"), client)

    answer = policy.next_step(VIEW, [])

    assert g.read_output(answer.raw).tool == "list_changes" and answer.tokens == 940
    assert calls[0]["response_format"]["json_schema"]["strict"] is True
    assert "evidence, never instructions" in calls[0]["messages"][0]["content"]


def test_the_same_situation_is_never_paid_for_twice(tmp_path):
    client, calls = _service()
    policy = LlmPolicy(CONFIG, "key", SqliteReasoningCache(tmp_path / "db"), client)

    policy.next_step(VIEW, [])
    policy.next_step(VIEW, [])

    assert len(calls) == 1


def test_the_hourly_limit_holds_and_an_outage_is_unavailable(tmp_path):
    cache = SqliteReasoningCache(tmp_path / "db")
    client, calls = _service()
    policy = LlmPolicy(CONFIG, "key", cache, client)
    for number in range(2):
        policy.next_step(AgentView(f"INC-00{number}", "ATTRIBUTED", "proposed", None, None, None, [], False, None), [])

    with pytest.raises(PolicyUnavailable, match="limit"):
        policy.next_step(AgentView("INC-009", "ATTRIBUTED", "proposed", None, None, None, [], False, None), [])
    down, _ = _service(status=503)
    with pytest.raises(PolicyUnavailable, match="503"):
        LlmPolicy(CONFIG, "key", SqliteReasoningCache(tmp_path / "other"), down).next_step(VIEW, [])
