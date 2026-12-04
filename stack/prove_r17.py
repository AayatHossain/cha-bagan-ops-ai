"""Prove R17 end to end and keep the raw results (statement R17, Section 14D).

    python stack/prove_r17.py                  writes docs/evidence/r17-run.md and r17-run.json
    python stack/prove_r17.py --keep-running   leaves the stack up afterwards, for the page

What it does, in order:
  1. starts the worker, two API instances and nginx on a new database (stack/serve.py)
  2. replays scenarios through the balancer until one incident has an approved fix
  3. sends steady traffic through the balancer: the page, the incident list, the incident
  4. kills api-1 in the middle of the incident and times how fast nginx stops using it
  5. sends the approved action twice with one idempotency key through the balancer
  6. starts api-1 again, times how fast it gets traffic back, and sends the key a third time straight to it
  7. stops everything

No model is called: stack/serve.py runs the instances on the rules reasoner with no API key.
"""
import argparse
import json
import platform as host
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import serve

sys.path.insert(0, str(serve.BACKEND))
from chabagan.core.planning.ladder import FALL_BACK, QUARANTINE, ROLL_BACK  # noqa: E402

BALANCER = f"http://127.0.0.1:{serve.BALANCER_PORT}"
INSTANCE_BY_ADDRESS = {f"127.0.0.1:{port}": name for name, port in serve.API_PORTS.items()}
KILLED = next(iter(serve.API_PORTS))  # api-1
PROOF_DATABASE = serve.STATE_DIR / "r17-proof.db"
PREFERRED_READING = "corrected"  # the Section 17 reading of the baseline scenarios is tried first
EXECUTED, REPLAYED = "action_executed", "action_replayed"  # the history event types of one key
FIXES = (FALL_BACK, ROLL_BACK, QUARANTINE)  # the ladder steps that change what failed
NEEDED_PERMISSIONS = ("replay", "confirm_cause", "propose_plan", "approve_action", "execute_action")
TRAFFIC_PAUSE_SECONDS = 0.1
BASELINE_SECONDS = 2
WORKER_WAIT_SECONDS = 30


@dataclass
class Sample:
    """One request sent through the balancer."""

    path: str
    method: str
    started: float  # seconds since the run began
    ended: float
    status: int | None  # None: nothing answered
    upstreams: list[str] = field(default_factory=list)  # every instance nginx sent it to, in order
    error: str | None = None


class Recorder:
    def __init__(self):
        self.origin = time.monotonic()
        self.samples: list[Sample] = []
        self._lock = threading.Lock()

    def clock(self) -> float:
        return round(time.monotonic() - self.origin, 3)

    def add(self, sample: Sample) -> None:
        with self._lock:
            self.samples.append(sample)


RECORDER = Recorder()


# ---- HTTP ----

def call(method: str, path: str, body: dict | None = None, base: str = BALANCER) -> tuple[int | None, dict | list]:
    """One request. Every request through the balancer is recorded with the instances that served it."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    started, status, headers, payload, error = RECORDER.clock(), None, {}, {}, None
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            status, headers, payload = answer.status, dict(answer.headers), answer.read()
    except urllib.error.HTTPError as answer:
        status, headers, payload = answer.code, dict(answer.headers), answer.read()
    except (urllib.error.URLError, OSError) as problem:
        error = f"{type(problem).__name__}: {problem}"
    if base == BALANCER:
        upstreams = [item.strip() for item in headers.get("X-Upstream", "").split(",") if item.strip() not in ("", "-")]
        RECORDER.add(Sample(path, method, started, RECORDER.clock(), status, upstreams, error))
    return status, _json(payload)


def _json(payload) -> dict | list:
    try:
        return json.loads(payload) if payload else {}
    except ValueError:
        return {"text": payload[:200].decode("utf-8", "replace")}


def expect(status: int | None, body, what: str) -> None:
    if status != 200:
        sys.exit(f"{what} failed: {status} {json.dumps(body)[:400]}")


# ---- Steady traffic, as the page would send it ----

class Traffic(threading.Thread):
    def __init__(self, incident_id: str):
        super().__init__(daemon=True)
        self.paths = ["/", "/api/incidents", f"/api/incidents/{incident_id}"]
        self.stopping = threading.Event()

    def run(self) -> None:
        turn = 0
        while not self.stopping.is_set():
            call("GET", self.paths[turn % len(self.paths)])
            turn += 1
            self.stopping.wait(TRAFFIC_PAUSE_SECONDS)


# ---- Getting an incident to an approved fix ----

def pick_operator() -> str:
    status, roles = call("GET", "/api/accounts")
    expect(status, roles, "reading the accounts")
    grants = roles["permissions"]
    for account in roles["accounts"]:
        if all(account["role"] in grants.get(permission, []) for permission in NEEDED_PERMISSIONS):
            return account["id"]
    sys.exit("no demo account may replay, confirm, plan, approve and run an action")


def find_approved_fix(operator: str) -> tuple[dict, dict, list[str]]:
    """Replay datasets until an incident has a fix that may run once approved; approve it."""
    status, datasets = call("GET", "/api/datasets")
    expect(status, datasets, "listing the datasets")
    tried = []
    for dataset in sorted(datasets, key=lambda item: (item["reading"] != PREFERRED_READING, item["id"])):
        tried.append(dataset["id"])
        status, decisions = call("POST", "/api/replays", {"dataset": dataset["id"], "actor": operator})
        expect(status, decisions, f"replaying {dataset['id']}")
        for decision in (item for item in decisions if item.get("opened")):
            found = _approve_a_fix(decision["incident_id"], operator)
            if found:
                return found[0], found[1], tried
    sys.exit(f"no replayed dataset reached an approvable fix; tried {tried}")


def _approve_a_fix(incident_id: str, operator: str) -> tuple[dict, dict] | None:
    status, incident = call("GET", f"/api/incidents/{incident_id}")
    if status != 200 or incident["status"] != "ATTRIBUTED":
        return None
    cause, first = incident["cause"], incident["cause"]["fields"][0]
    review = {"actor": operator, "object_kind": cause["object_kind"], "object_name": cause["object_name"], "field": first["field"],
              "previous_value": first["previous_value"], "current_value": first["current_value"], "change_event": cause["change_event"]}
    expect(*call("POST", f"/api/incidents/{incident_id}/attribution", review), "confirming the cause")
    status, incident = call("POST", f"/api/incidents/{incident_id}/plans", {"actor": operator})
    expect(status, incident, "planning the fix")
    states = incident["action_states"]
    runnable = [action for action in incident["plan"]["actions"] if action["step"] in FIXES and states[action["id"]]["state"] != "refused"]
    if incident["status"] == "ESCALATED" or not runnable:
        return None
    action = runnable[0]
    if states[action["id"]]["state"] == "held":
        decision = {"actor": operator, "decision": "approve", "action_id": action["id"], "reason": "R17 proof: approved after reading the hold reasons"}
        status, incident = call("POST", f"/api/incidents/{incident_id}/approvals", decision)
        expect(status, incident, "approving the fix")
    return incident, action


# ---- The idempotent action ----

def submit_action(incident: dict, action: dict, operator: str, key: str, base: str = BALANCER) -> dict:
    body = {"actor": operator, "plan_id": incident["plan"]["id"], "action_id": action["id"], "idempotency_key": key}
    status, answer = call("POST", f"/api/incidents/{incident['id']}/actions", body, base)
    expect(status, answer, f"sending the action with key {key}")
    return {"replayed": answer["replayed"], "outcome": answer["outcome"], "status": answer["incident"]["status"]}


def wait_for_execution(incident_id: str, key: str) -> dict:
    """The worker, a separate process, applies the queued action."""
    deadline = time.monotonic() + WORKER_WAIT_SECONDS
    while time.monotonic() < deadline:
        _, incident = call("GET", f"/api/incidents/{incident_id}")
        done = [item for item in incident.get("executions", []) if item["idempotency_key"] == key]
        if done:
            return done[0]
        time.sleep(0.3)
    sys.exit(f"the worker did not apply key {key} within {WORKER_WAIT_SECONDS}s")


def records_for_key(incident_id: str, key: str) -> dict:
    status, incident = call("GET", f"/api/incidents/{incident_id}")
    expect(status, incident, "reading the incident")
    events = [event for event in incident["history"] if (event["data"] or {}).get("idempotency_key") == key]
    return {
        "effects": len([item for item in incident["executions"] if item["idempotency_key"] == key]),
        "executed_records": len([event for event in events if event["event_type"] == EXECUTED]),
        "replayed_records": len([event for event in events if event["event_type"] == REPLAYED]),
        "records": [{"event_type": event["event_type"], "sequence": event["sequence"], "actor": event["actor"], "at": event["at"]} for event in events],
    }


# ---- Reading the samples ----

def balancer_settings() -> dict:
    """max_fails and fail_timeout as nginx.conf sets them for the killed instance."""
    text = serve.NGINX_CONF.read_text(encoding="utf-8")
    port = serve.API_PORTS[KILLED]
    line = re.search(rf"server 127\.0\.0\.1:{port}\s+max_fails=(\d+)\s+fail_timeout=(\d+)s", text)
    connect = re.search(r"proxy_connect_timeout (\d+)s", text)
    return {"max_fails": int(line.group(1)), "fail_timeout_seconds": int(line.group(2)), "proxy_connect_timeout_seconds": int(connect.group(1))}


def failover(samples: list[Sample], killed_at: float, restarted_at: float, settings: dict) -> dict:
    dead = f"127.0.0.1:{serve.API_PORTS[KILLED]}"
    while_down = [sample for sample in samples if killed_at <= sample.started < restarted_at]
    attempts = [sample for sample in while_down if dead in sample.upstreams]
    failed = [sample for sample in while_down if sample.status is None or sample.status >= 500]
    marked_down = attempts[settings["max_fails"] - 1] if len(attempts) >= settings["max_fails"] else None
    return {
        "requests_while_down": len(while_down),
        "requests_failed_while_down": len(failed),
        "failed_requests": [asdict(sample) for sample in failed],
        "attempts_on_dead_instance": [{"at_seconds_after_kill": round(sample.started - killed_at, 3), "path": sample.path,
                                       "upstreams": sample.upstreams, "status": sample.status,
                                       "seconds": round(sample.ended - sample.started, 3)} for sample in attempts],
        "seconds_until_balancer_stopped_routing": round(marked_down.ended - killed_at, 3) if marked_down else None,
        "slowest_request_while_down_seconds": max((round(sample.ended - sample.started, 3) for sample in while_down), default=None),
    }


def rejoin(samples: list[Sample], ready_at: float) -> dict:
    back = f"127.0.0.1:{serve.API_PORTS[KILLED]}"
    served = [sample for sample in samples if sample.started >= ready_at and sample.upstreams == [back] and sample.status == 200]
    return {"seconds_from_ready_to_first_request_served": round(served[0].ended - ready_at, 3) if served else None,
            "requests_served_after_rejoin": len(served)}


def wait_for_rejoin(ready_at: float, settings: dict) -> None:
    deadline = time.monotonic() + settings["fail_timeout_seconds"] + 10
    while time.monotonic() < deadline and rejoin(list(RECORDER.samples), ready_at)["requests_served_after_rejoin"] == 0:
        time.sleep(0.2)


def database_lock_errors(log_sizes: dict[str, int]) -> list[str]:
    """Lines saying "database is locked" written to any part's log during this run."""
    found = []
    for path in serve.STATE_DIR.glob("*.log"):
        with open(path, encoding="utf-8", errors="replace") as log:
            log.seek(log_sizes.get(path.name, 0))
            found += [f"{path.name}: {line.strip()}" for line in log if "database is locked" in line]
    return found


# ---- The run ----

def run(keep_running: bool) -> dict:
    serve.stop([])  # the proof owns the ports while it runs
    log_sizes = {path.name: path.stat().st_size for path in serve.STATE_DIR.glob("*.log")}
    steps: list[dict] = []

    def step(text: str) -> None:
        steps.append({"at_seconds": RECORDER.clock(), "step": text})
        print(f"[{RECORDER.clock():7.2f}s] {text}", flush=True)

    step(f"start the worker, {', '.join(serve.API_PORTS)} and nginx on a new database")
    serve.start([], PROOF_DATABASE.resolve(), fresh=True)
    _wait_for_worker_heartbeat()
    settings = balancer_settings()

    operator = pick_operator()
    incident, action, tried = find_approved_fix(operator)
    step(f"{incident['id']} ({incident['dataset_id']}): cause confirmed, {action['id']} ({action['step']}) approved by {operator}")

    traffic = Traffic(incident["id"])
    traffic.start()
    time.sleep(BASELINE_SECONDS)

    step(f"kill {KILLED} in the middle of {incident['id']}")
    kill_sent_at = RECORDER.clock()
    serve.stop_part(KILLED, hard=True)
    killed_at = RECORDER.clock()  # the process is gone: from here on every attempt on it fails
    ready_through_balancer = call("GET", "/api/ready")

    key = f"r17-{incident['id']}-{action['id']}-{int(time.time())}"
    step(f"send {action['id']} through the balancer with idempotency key {key}")
    first = submit_action(incident, action, operator, key)
    execution = wait_for_execution(incident["id"], key)
    step("the worker applied it; send the same key again through the balancer")
    second = submit_action(incident, action, operator, key)
    after_two = records_for_key(incident["id"], key)

    time.sleep(max(0.0, killed_at + settings["fail_timeout_seconds"] + 3 - RECORDER.clock()))  # past one re-probe of the dead instance
    step(f"start {KILLED} again")
    restarted_at = RECORDER.clock()
    serve.start([KILLED], PROOF_DATABASE.resolve(), fresh=False)
    ready_at = RECORDER.clock()
    wait_for_rejoin(ready_at, settings)
    step(f"send the same key a third time, straight to {KILLED}")
    third = submit_action(incident, action, operator, key, base=f"http://127.0.0.1:{serve.API_PORTS[KILLED]}")
    after_three = records_for_key(incident["id"], key)
    time.sleep(1)
    traffic.stopping.set()
    traffic.join()
    step("stop the traffic")

    samples = list(RECORDER.samples)
    result = {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": _commit(),
        "environment": {"python": sys.version.split()[0], "system": host.platform(), "nginx": _nginx_version()},
        "database": str(PROOF_DATABASE),
        "balancer": settings,
        "operator": operator,
        "datasets_tried": tried,
        "incident": {"id": incident["id"], "dataset_id": incident["dataset_id"], "action": action["id"], "step": action["step"]},
        "steps": steps,
        "killed_instance": KILLED,
        "kill_sent_at_seconds": kill_sent_at,
        "killed_at_seconds": killed_at,
        "readiness_through_balancer_after_kill": {"status": ready_through_balancer[0], "body": ready_through_balancer[1]},
        "failover": failover(samples, killed_at, restarted_at, settings),
        "idempotency": {
            "key": key,
            "first_submission": first,
            "execution": {name: execution.get(name) for name in ("step", "outcome", "before", "after", "requested_by", "approved_by")},
            "second_submission": second,
            "after_two_submissions": after_two,
            "third_submission_straight_to_restarted_instance": third,
            "after_three_submissions": after_three,
        },
        "rejoin": {"restarted_at_seconds": restarted_at, "ready_at_seconds": ready_at, **rejoin(samples, ready_at)},
        "requests_through_balancer": len(samples),
        "served_by": _served_by(samples),
        "database_lock_errors": database_lock_errors(log_sizes),
        "paid_model_calls": _paid_model_calls(PROOF_DATABASE),
        "samples": [asdict(sample) for sample in samples],
    }
    if not keep_running:
        serve.stop([])
    return result


def _wait_for_worker_heartbeat() -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if serve.http_get(f"{BALANCER}/api/ready")[0] == 200:
            return
        time.sleep(0.3)
    sys.exit("the instances did not become ready (no worker heartbeat?)")


def _paid_model_calls(database: Path) -> int:
    """The platform logs every model call in its database; the proof expects none."""
    with closing(sqlite3.connect(database)) as connection:
        try:
            return connection.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0]
        except sqlite3.OperationalError:  # no model call was ever made on this database
            return 0


def _served_by(samples: list[Sample]) -> dict:
    counts: dict[str, int] = {}
    for sample in samples:
        if sample.upstreams and sample.status == 200:
            name = INSTANCE_BY_ADDRESS.get(sample.upstreams[-1], sample.upstreams[-1])
            counts[name] = counts.get(name, 0) + 1
    return counts


def _commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=serve.REPO, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _nginx_version() -> str:
    try:
        return subprocess.run([str(serve.nginx_program()), "-v"], capture_output=True, text=True).stderr.strip()
    except OSError:
        return "unknown"


# ---- The report ----

def summary(result: dict) -> str:
    down, ids, balancer = result["failover"], result["idempotency"], result["balancer"]
    two = ids["after_two_submissions"]
    three = ids["after_three_submissions"]
    lines = [
        "# R17 run: two API instances behind nginx, one killed mid-incident",
        "",
        f"Generated by `python stack/prove_r17.py` at {result['run_at']} on commit `{result['commit']}`. "
        f"{result['environment']['nginx']}, Python {result['environment']['python']}, {result['environment']['system']}. "
        f"Rules reasoner, {result['paid_model_calls']} paid model calls. Raw results: [r17-run.json](r17-run.json).",
        "",
        f"Balancer settings (stack/lb/nginx.conf): max_fails={balancer['max_fails']}, fail_timeout={balancer['fail_timeout_seconds']}s, "
        f"proxy_connect_timeout={balancer['proxy_connect_timeout_seconds']}s, proxy_next_upstream error timeout http_502 http_503.",
        "",
        "## Steps",
        "",
        *[f"- {item['at_seconds']:.2f}s: {item['step']}" for item in result["steps"]],
        "",
        "## Results (all measured)",
        "",
        "| Check | Expected | Observed |",
        "|---|---|---|",
        f"| Requests through the balancer that failed after {result['killed_instance']} was killed | 0 | "
        f"{down['requests_failed_while_down']} of {down['requests_while_down']} |",
        f"| Time from the kill (process gone) until nginx stopped routing to {result['killed_instance']} | within the first {balancer['max_fails']} attempts on it | "
        f"{down['seconds_until_balancer_stopped_routing']}s after the kill |",
        f"| Attempts nginx made on the dead instance while it was down (each resent to the other instance) | {balancer['max_fails']}, "
        f"then one probe every {balancer['fail_timeout_seconds']}s | {len(down['attempts_on_dead_instance'])} at "
        f"{', '.join(str(item['at_seconds_after_kill']) + 's' for item in down['attempts_on_dead_instance'])} after the kill |",
        f"| Slowest request while it was down | about proxy_connect_timeout ({balancer['proxy_connect_timeout_seconds']}s) | "
        f"{down['slowest_request_while_down_seconds']}s |",
        f"| /api/ready through the balancer after the kill | 200 from the live instance | "
        f"{result['readiness_through_balancer_after_kill']['status']} from {result['readiness_through_balancer_after_kill']['body'].get('instance')} |",
        f"| Same action sent twice with one idempotency key, through the balancer | one effect, two records "
        f"(one {EXECUTED}, one {REPLAYED}) | {two['effects']} effect; {two['executed_records']} {EXECUTED}, "
        f"{two['replayed_records']} {REPLAYED} |",
        f"| The same key a third time, straight to the restarted {result['killed_instance']} | still one effect, one more {REPLAYED} | "
        f"{three['effects']} effect; {three['executed_records']} {EXECUTED}, {three['replayed_records']} {REPLAYED} |",
        f"| {result['killed_instance']} back in the pool after it was started again | within fail_timeout ({balancer['fail_timeout_seconds']}s) | "
        f"first request served {result['rejoin']['seconds_from_ready_to_first_request_served']}s after it was ready |",
        f"| \"database is locked\" in any log | none | {len(result['database_lock_errors'])} |",
        "",
        f"Requests through the balancer: {result['requests_through_balancer']}, served by {result['served_by']}.",
        f"The incident: {result['incident']['id']} from {result['incident']['dataset_id']}, action {result['incident']['action']} "
        f"({result['incident']['step']}): {ids['execution']['outcome']}, {ids['execution']['before']} -> {ids['execution']['after']}.",
        f"History events carrying the key after the third send: {', '.join(item['event_type'] for item in three['records'])} "
        f"(status_changed is the event that queued it for the worker).",
        "",
        "## Limits",
        "",
        "- Open-source nginx has no active health checks. A dead instance is found by the requests sent to it: each one is "
        "resent to the other instance (the caller still gets an answer, only slower), and after max_fails the instance is skipped "
        "for fail_timeout. /api/ready reports the dependencies, but nginx does not poll it.",
        "- A request that was already inside the killed instance when it died is not resent if it was a POST (nginx never "
        "resends a non-idempotent request after sending it). The caller gets a 502 and may send it again with the same idempotency key.",
        "- One machine, one SQLite file. The instances share the file, not a network database.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Prove R17: kill one API instance mid-incident.")
    parser.add_argument("--out", type=Path, default=serve.REPO / "docs" / "evidence")
    parser.add_argument("--keep-running", action="store_true")
    arguments = parser.parse_args()
    result = run(arguments.keep_running)
    arguments.out.mkdir(parents=True, exist_ok=True)
    (arguments.out / "r17-run.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    (arguments.out / "r17-run.md").write_text(summary(result), encoding="utf-8")
    print(f"Wrote {arguments.out / 'r17-run.md'} and r17-run.json")


if __name__ == "__main__":
    main()
