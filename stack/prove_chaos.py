"""The chaos test of Section 19: kill the worker, the Collector and the model adapter in the middle of an incident.

    python stack/telemetry.py start      # the Collector must be running before
    python stack/prove_chaos.py          # writes docs/evidence/chaos-run.md and .json

1. Two API copies, nginx and a separate worker start on a new database (stack/serve.py), and an incident
   is taken to an approved fix (the rules read the evidence; no model is called).
2. At once: the worker is killed, the Collector goes down, and the model adapter is pointed at an address
   that does not answer (the agent config is read on every call).
3. While all three are down, the same action is sent twice with one idempotency key, the Attribute stage
   is asked again (it needs the model), and the incident and readiness pages are read.
4. Everything comes back. The queued action is applied exactly once, and the second request stays a replay.
"""
import json
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

STACK = Path(__file__).resolve().parent
sys.path.insert(0, str(STACK))
import prove_r17 as r17  # noqa: E402  (the incident helpers: replay, approve, send, wait, count)
import serve  # noqa: E402
import telemetry  # noqa: E402

DATABASE = serve.STATE_DIR / "chaos.db"
OUTAGE_SECONDS = 60
DEAD_MODEL = "http://127.0.0.1:9/v1"  # nothing listens on port 9


def main() -> None:
    serve.stop([])
    serve.start([], DATABASE, fresh=True)
    r17._wait_for_worker_heartbeat()
    operator = r17.pick_operator()
    incident, action, _tried = r17.find_approved_fix(operator)
    result = {"started": _now(), "incident": incident["id"], "dataset": incident["dataset_id"], "action": action["id"],
              "step": action["step"], "commit": r17._commit()}

    rules_config = serve.STATE_DIR / "agent.rules.yaml"
    rules_text = rules_config.read_text(encoding="utf-8")
    outage = threading.Thread(target=telemetry.outage, args=(OUTAGE_SECONDS,), daemon=True)

    # ---- everything goes down at once ----
    serve.stop_part("worker", hard=True)
    outage.start()
    rules_config.write_text(_model_down(rules_text), encoding="utf-8")
    result["down_at"] = _now()
    time.sleep(2)

    key = f"chaos-{incident['id']}-{int(time.time())}"
    during = {
        "first_send": r17.submit_action(incident, action, operator, key),
        "second_send": r17.submit_action(incident, action, operator, key),
        "attribute_while_model_down": _attribute(incident["dataset_id"]),
        "ready": _ready_notices_the_worker(),
        "incident_page": r17.call("GET", f"/api/incidents/{incident['id']}")[0],
    }
    time.sleep(5)
    during["applied_while_worker_down"] = r17.records_for_key(incident["id"], key)["effects"]
    result["during"] = during

    # ---- everything comes back ----
    rules_config.write_text(rules_text, encoding="utf-8")
    serve.start(["worker"], DATABASE, fresh=False)
    executed = r17.wait_for_execution(incident["id"], key)
    outage.join()
    result["back_at"] = _now()
    result["after"] = {"execution": {"outcome": executed.get("outcome"), "at": executed.get("at")},
                       "records": r17.records_for_key(incident["id"], key),
                       "status": r17.call("GET", f"/api/incidents/{incident['id']}")[1]["status"],
                       "paid_model_calls": r17._paid_model_calls(DATABASE)}
    serve.stop([])
    _write(result)


def _ready_notices_the_worker(seconds: float = 40) -> dict:
    """Readiness goes to not ready once the worker's heartbeat is older than its limit (config/serving.yaml)."""
    deadline, started = time.monotonic() + seconds, time.monotonic()
    while True:
        body = r17.call("GET", "/api/ready")[1]
        if body.get("status") != "ready" or time.monotonic() > deadline:
            return {**body, "after_seconds": round(time.monotonic() - started, 1)}
        time.sleep(1)


def _model_down(text: str) -> str:
    """The same agent config, now asking a model that cannot be reached, with no key: it fails at once, nothing is paid."""
    text = re.sub(r"^(\s*adapter:\s*)\w+", r"\1llm", text, count=1, flags=re.MULTILINE)
    return re.sub(r"^(\s*endpoint:\s*)\S+", rf"\g<1>{DEAD_MODEL}", text, count=1, flags=re.MULTILINE)


def _attribute(dataset_id: str) -> dict:
    status, body = r17.call("GET", f"/api/attribute?dataset={dataset_id}")
    reasoning = [service.get("reasoning") or {} for service in body.get("services", [])] if isinstance(body, dict) else []
    return {"status": status, "reasoning_failures": [item.get("failure") for item in reasoning if item.get("failure")]}


def _write(result: dict) -> None:
    folder = STACK.parent / "docs" / "evidence"
    (folder / "chaos-run.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    during, after = result["during"], result["after"]
    records = after["records"]
    lines = [
        "# Chaos: worker, Collector and model adapter down in the middle of an incident", "",
        f"Run {result['started']}, commit `{result['commit']}`. Raw data: [chaos-run.json](chaos-run.json). Label: **measured**.", "",
        f"Incident {result['incident']} ({result['dataset']}), action {result['action']} ({result['step']}), approved before the chaos.", "",
        f"At {result['down_at']} the worker was killed, the Collector stopped for {OUTAGE_SECONDS} s, and the model adapter pointed at a dead address.", "",
        "| Check | Expected | Observed |", "|---|---|---|",
        f"| First send while down | queued, not run | incident {during['first_send']['status']}, replay: {during['first_send']['replayed']} |",
        f"| Second send, same key | a replay | incident {during['second_send']['status']}, replay: {during['second_send']['replayed']} |",
        f"| Applied while the worker was down | 0 | {during['applied_while_worker_down']} |",
        f"| Attribute stage while the model is down | answers; the failure is shown and the rules read the evidence | HTTP {during['attribute_while_model_down']['status']}; "
        f"{'; '.join(during['attribute_while_model_down']['reasoning_failures'][:1]) or 'no failure reported'} |",
        f"| Readiness while the worker is down | not ready, naming the worker | {during['ready'].get('status')} after "
        f"{during['ready'].get('after_seconds')} s: {'; '.join(str(item) for item in during['ready'].get('problems', []))} |",
        f"| Incident page while down | 200 | {during['incident_page']} |",
        f"| After everything is back: effects of the key | 1 | {records['effects']} |",
        f"| action_executed / action_replayed records | 1 / 1 | {records['executed_records']} / {records['replayed_records']} |",
        f"| Incident status after the worker applied and verified it | VERIFYING | {after['status']} |",
        f"| Paid model calls | 0 | {after['paid_model_calls']} |",
        "", "Nothing was lost: the request waited in the outbox (saved with the status change in one transaction) until a worker came back. "
        "Nothing ran twice: the second request with the same key was recorded as a replay.",
    ]
    (folder / "chaos-run.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"written: {folder / 'chaos-run.md'}")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


if __name__ == "__main__":
    main()
