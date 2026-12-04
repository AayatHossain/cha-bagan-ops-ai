"""The model-backed reasoner: one chat completion per service, over the OpenAI API shape.

Any service that speaks the same API works (a local model too): only the
endpoint and the model name in config/agent.yaml change.
"""
import hashlib
import json
import threading
import time

import httpx

from chabagan.adapters.agent_config import LlmConfig
from chabagan.adapters.reasoning_cache import ModelAnswer, SqliteReasoningCache
from chabagan.adapters.reasoning_prompt import OUTPUT_SCHEMA, SYSTEM_PROMPT, evidence_text, parse_proposals
from chabagan.core.attribution.reasoning import EvidencePacket, ReasoningResult, ReasoningTrace, ReasoningUnavailable

MODEL = "model"
RETRY_AFTER_SECONDS = 60  # after a failure, the same request is not sent again for this long


class OpenAiReasoner:
    def __init__(
        self,
        config: LlmConfig,
        api_key: str | None,
        cache: SqliteReasoningCache,
        client: httpx.Client | None = None,
    ):
        self._config = config
        self._api_key = api_key
        self._cache = cache
        self._client = client or httpx.Client(timeout=config.timeout_seconds)
        self._lock = threading.Lock()  # the page polls: two polls must not pay for the same answer twice
        self._failures: dict[str, tuple[float, str]] = {}

    def propose_attribution(self, packet: EvidencePacket) -> ReasoningResult:
        evidence = evidence_text(packet)
        # Everything that shapes the answer is in the key, so a new prompt, model or record asks again.
        asked = [SYSTEM_PROMPT, OUTPUT_SCHEMA, self._config.model, self._config.reasoning_effort, evidence]
        request_hash = hashlib.sha256(json.dumps(asked, sort_keys=True).encode()).hexdigest()
        with self._lock:
            cached = self._cache.get(request_hash)
            answer = cached or self._ask(request_hash, evidence)
        trace = ReasoningTrace(
            reasoner=MODEL,
            model=answer.model,
            request=f"{SYSTEM_PROMPT}\n{evidence}",
            response=answer.response,
            input_tokens=answer.input_tokens,
            output_tokens=answer.output_tokens,
            seconds=answer.seconds,
            cached=cached is not None,
        )
        return ReasoningResult(parse_proposals(answer.response), trace)

    def _ask(self, request_hash: str, evidence: str) -> ModelAnswer:
        """Call the model once. Only an answer that parses is kept; a failure is remembered for a short while."""
        failed_at, problem = self._failures.get(request_hash, (None, ""))
        if failed_at is not None and time.monotonic() - failed_at < RETRY_AFTER_SECONDS:
            raise ReasoningUnavailable(problem)
        limit = self._config.max_calls_per_hour
        if self._cache.calls_in_last_hour() >= limit:
            # Protects the API key from a runaway loop or a flood of replays.
            raise ReasoningUnavailable(f"the limit of {limit} model calls per hour is reached (max_calls_per_hour)")
        try:
            answer = self._complete(evidence)
            parse_proposals(answer.response)
        except ReasoningUnavailable as unavailable:
            self._failures[request_hash] = (time.monotonic(), str(unavailable))
            raise
        self._cache.put(request_hash, answer)
        return answer

    def _complete(self, evidence: str) -> ModelAnswer:
        config = self._config
        if not self._api_key and config.provider == "openai":
            raise ReasoningUnavailable("no API key is set: put LLM_API_KEY in the .env file")
        body = {
            "model": config.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": evidence}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "attribution", "strict": True, "schema": OUTPUT_SCHEMA},
            },
        }
        if config.reasoning_effort:
            body["reasoning_effort"] = config.reasoning_effort
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

        self._cache.record_call()
        started = time.perf_counter()
        try:
            response = self._client.post(f"{config.endpoint}/chat/completions", json=body, headers=headers)
        except httpx.TimeoutException:
            raise ReasoningUnavailable(f"the model did not answer within {config.timeout_seconds:g} seconds") from None
        except httpx.HTTPError as problem:
            raise ReasoningUnavailable(f"the model service could not be reached ({type(problem).__name__})") from None
        if response.status_code != 200:
            # The body is not repeated: an error text can echo part of the key.
            raise ReasoningUnavailable(f"the model service answered HTTP {response.status_code}")
        return _answer(response, config.model, time.perf_counter() - started)


def _answer(response: httpx.Response, model: str, seconds: float) -> ModelAnswer:
    try:
        payload = response.json()
        text = payload["choices"][0]["message"]["content"]
        usage = payload.get("usage") or {}
    except (ValueError, KeyError, IndexError, TypeError):
        raise ReasoningUnavailable("the model service sent a reply without an answer in it") from None
    if not text:
        raise ReasoningUnavailable("the model returned an empty answer")
    return ModelAnswer(
        model=payload.get("model") or model,
        response=text,
        input_tokens=int(usage.get("prompt_tokens") or 0),
        output_tokens=int(usage.get("completion_tokens") or 0),
        seconds=round(seconds, 2),
    )
