"""Prove the 14B alerts and the dead-man's switch fire and clear in the real Prometheus (statement R13, 14B).

    python stack/prove_alerts.py             writes docs/evidence/alerts-run.md and alerts-run.json

Needs the telemetry stack running (python stack/telemetry.py start): the platform's own metrics go by OTLP to
the Collector, Prometheus scrapes them and evaluates stack/rules/platform.yml. The script starts its own API
instance and worker on a temporary database, under its own platform name, so the demo data and the demo API's
alerts are untouched. It uses the rules reasoner: no model call is made. Settings: alert_proof in
config/telemetry.yaml.

What it drives, in order:
  1. replay a scenario whose indicator burns past the page threshold   -> IndicatorPageBurn fires
  2. stop the worker and queue an approved action                       -> WorkerStalledOrQueueOld fires
  3. start the worker: it applies the action and measures the recovery  -> both clear
  4. a stand-in self-healing controller puts Git's value back           -> ControllerRevertedPlatformAction fires
     the fix lands in Git (simulated) and the controller applies it     -> it clears
  5. stop the API                                                       -> PlatformDeadMansSwitch fires
     start it again                                                     -> it clears
"""
import argparse
import json
import os
import platform as host
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND = PROJECT_ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from chabagan.adapters.self_telemetry_config import load_self_telemetry_config  # noqa: E402

FIX_STEPS = ("fall_back", "roll_back", "quarantine")  # the ladder steps that change what failed
POLL_SECONDS = 5
WAIT_SECONDS = 420


class Proof:
    def __init__(self, app: str, pythonpath: str | None):
        self.config = load_self_telemetry_config()
        self.settings = self.config.alert_proof
        # A name of its own per run, so nothing left from an earlier run (the Collector keeps a series 5 minutes) is read.
        self.name = f"{self.settings['platform_name']}-{datetime.now(timezone.utc):%H%M%S}"
        self.base = f"http://127.0.0.1:{self.settings['api_port']}"
        self.prometheus = self.config.prometheus
        self.app, self.pythonpath = app, pythonpath
        self.folder = Path(tempfile.mkdtemp(prefix="chabagan-alerts-"))
        self.env = self._environment()
        self.http = httpx.Client(timeout=30)
        self.api = self.worker = None
        self.timeline: list[dict] = []
        self.alerts: list[dict] = []

    # ---- processes ----

    def _environment(self) -> dict:
        agent = yaml.safe_load((PROJECT_ROOT / "config" / "agent.yaml").read_text(encoding="utf-8"))
        agent["reasoning"] = {"adapter": "rules"}  # no paid model call in the proof
        agent_file = self.folder / "agent.yaml"
        agent_file.write_text(yaml.safe_dump(agent), encoding="utf-8")
        env = {**os.environ, "CHABAGAN_DATABASE": str(self.folder / "platform.db"), "CHABAGAN_AGENT_CONFIG": str(agent_file),
               "CHABAGAN_INLINE_WORKER": "0", "CHABAGAN_SELF_SERVICE_NAME": self.name, "CHABAGAN_SELF_TELEMETRY": "1"}
        if self.pythonpath:
            env["PYTHONPATH"] = self.pythonpath + os.pathsep + env.get("PYTHONPATH", "")
        return env

    def _start(self, *args: str, log: str) -> subprocess.Popen:
        output = open(self.folder / log, "ab")
        return subprocess.Popen([sys.executable, *args], cwd=BACKEND, env=self.env, stdout=output, stderr=subprocess.STDOUT)

    def start_api(self) -> None:
        self.api = self._start("-m", "uvicorn", self.app, "--port", str(self.settings["api_port"]), log="api.log")
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                answer = self.http.get(f"{self.base}/api/platform/dashboard")
                if answer.status_code == 404:
                    raise SystemExit("GET /api/platform/dashboard is missing: add the platform router to api.py (see the README).")
                if answer.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
        raise SystemExit(f"The API did not start; see {self.folder / 'api.log'}")

    def start_worker(self) -> None:
        self.worker = self._start("-m", "chabagan.worker", log="worker.log")

    @staticmethod
    def stop(process: subprocess.Popen | None) -> None:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(10)

    # ---- the platform's API ----

    def post(self, path: str, body: dict) -> dict:
        answer = self.http.post(f"{self.base}{path}", json=body)
        if answer.status_code >= 400:
            raise SystemExit(f"POST {path} answered {answer.status_code}: {answer.text}")
        return answer.json()

    def note(self, step: str, detail: str = "") -> None:
        entry = {"at": _now(), "step": step, "detail": detail}
        self.timeline.append(entry)
        print(f"{entry['at']}  {step}  {detail}", flush=True)

    # ---- Prometheus ----

    def active(self, alert: str) -> list[dict]:
        """This platform's instances of one alert (the Watchdog has no platform label)."""
        alerts = self.http.get(f"{self.prometheus}/api/v1/alerts").json()["data"]["alerts"]
        return [item for item in alerts if item["labels"]["alertname"] == alert
                and item["labels"].get("platform", self.name) == self.name]

    def wait_firing(self, alert: str, label: str, real: str, trigger: str) -> dict:
        record = {"alert": alert, "label": label, "real_or_simulated": real, "fire_trigger": trigger, "fire_triggered_at": _now()}
        firing = self._wait(lambda: [item for item in self.active(alert) if item["state"] == "firing"], f"{alert} to fire")
        record.update(fired_at=_now(), prometheus_active_at=firing[0]["activeAt"], firing_labels=[item["labels"] for item in firing],
                      firing_value=[item["value"] for item in firing], summary=[item["annotations"].get("summary") for item in firing])
        self.alerts.append(record)
        self.note(f"{alert} firing", "; ".join(record["summary"]))
        return record

    def wait_cleared(self, *pending: tuple[dict, str]) -> None:
        """Wait until every given alert has cleared, keeping the moment each one was first seen cleared."""
        for record, trigger in pending:
            record.update(clear_trigger=trigger, clear_triggered_at=_now())

        def all_cleared() -> bool:
            for record, _trigger in pending:
                if "cleared_at" not in record and not self.active(record["alert"]):
                    record["cleared_at"] = _now()
                    self.note(f"{record['alert']} cleared")
            return all("cleared_at" in record for record, _trigger in pending)

        self._wait(all_cleared, " and ".join(record["alert"] for record, _trigger in pending) + " to clear")

    def _wait(self, condition, what: str):
        deadline = time.time() + WAIT_SECONDS
        while time.time() < deadline:
            try:
                found = condition()
                if found:
                    return found
            except (httpx.HTTPError, KeyError, ValueError):
                pass
            time.sleep(POLL_SECONDS)
        raise SystemExit(f"Gave up waiting for {what} after {WAIT_SECONDS}s.")

    # ---- the run ----

    def run(self) -> dict:
        dataset, operator, controller = self.settings["dataset"], self.settings["operator"], self.settings["controller"]
        subprocess.run([sys.executable, "-m", "chabagan.ingest", dataset], cwd=BACKEND, env=self.env, check=True, capture_output=True)
        self.start_api()
        self.start_worker()
        self.note("api and worker started", f"{self.base}, database {self.env['CHABAGAN_DATABASE']}")
        self._wait(lambda: [item for item in self.active("PlatformWatchdog") if item["state"] == "firing"], "the Watchdog")
        self._wait(lambda: self._heartbeat_seen(), "the platform's first heartbeat in Prometheus")
        self.note("baseline", "Watchdog firing; this platform's heartbeat is in Prometheus")

        # 1. The indicator crosses the page threshold.
        (decision,) = [item for item in self.post("/api/replays", {"dataset": dataset, "actor": operator}) if item["opened"]][:1]
        incident_id = decision["incident_id"]
        self.note("replayed", f"{dataset}: {incident_id} opened ({decision['reason']})")
        burn = self.wait_firing("IndicatorPageBurn", "14B alert 1", "real: Prometheus on the platform's own measurement of replayed telemetry",
                                f"replay of {dataset}")
        incident = self._confirm_and_plan(incident_id, operator)

        # 2. The worker stalls and the action waits.
        self.stop(self.worker)
        self.note("worker stopped", "killed the worker process")
        action = self._approve_and_queue(incident, operator)
        stall = self.wait_firing("WorkerStalledOrQueueOld", "14B alert 2", "real: the worker process was killed",
                                 f"worker killed; {action} queued and waiting")

        # 3. The worker comes back, applies the action and measures the recovery.
        self.start_worker()
        self.note("worker started", "it applies the waiting action and measures the window after it")
        self.wait_cleared((stall, "worker restarted; the queue drained"),
                          (burn, "the fix was applied and the window after it measured (that window is simulated telemetry)"))

        # 4. A self-healing controller puts Git's value back over the platform's action.
        self.post("/api/platform/controller-standin/reconcile", {"actor": operator, "incident_id": incident_id, "controller": controller})
        revert = self.wait_firing("ControllerRevertedPlatformAction", "14B alert 3",
                                  "the controller is a simulated stand-in; the detection, metric and alert are real",
                                  f"{controller} put Git's value back over the platform's action")
        self.post("/api/platform/controller-standin/reconcile",
                  {"actor": operator, "incident_id": incident_id, "controller": controller, "desired": "fixed_in_git"})
        self.wait_cleared((revert, "the fix landed in Git (simulated) and the controller applied it"))
        self.post(f"/api/incidents/{incident_id}/closure", {"actor": operator, "reason": "closed after the measured recovery"})
        self.note("closed", incident_id)

        # 5. The dead-man's switch: the platform stops reporting.
        self.stop(self.api)
        self.note("api stopped", "killed the API process; the platform sends no more heartbeats")
        dead = self.wait_firing("PlatformDeadMansSwitch", "R13 dead-man's switch", "real: the API process was killed", "API killed")
        self.start_api()
        self.wait_cleared((dead, "API restarted; heartbeats arrive again"))
        return {"incident_id": incident_id, "dataset": dataset}

    def _heartbeat_seen(self) -> bool:
        query = f'chabagan_platform_heartbeat_timestamp_seconds{{platform="{self.name}"}}'
        return bool(self.http.get(f"{self.prometheus}/api/v1/query", params={"query": query}).json()["data"]["result"])

    def _confirm_and_plan(self, incident_id: str, operator: str) -> dict:
        incident = self.http.get(f"{self.base}/api/incidents/{incident_id}").json()
        cause, first = incident["cause"], incident["cause"]["fields"][0]
        self.post(f"/api/incidents/{incident_id}/attribution", {
            "actor": operator, "object_kind": cause["object_kind"], "object_name": cause["object_name"], "field": first["field"],
            "previous_value": first["previous_value"], "current_value": first["current_value"], "change_event": cause["change_event"]})
        incident = self.post(f"/api/incidents/{incident_id}/plans", {"actor": operator})
        self.note("cause confirmed and fix planned", incident["status"])
        return incident

    def _approve_and_queue(self, incident: dict, operator: str) -> str:
        states = incident["action_states"]
        action = next(item for item in incident["plan"]["actions"] if item["step"] in FIX_STEPS and states[item["id"]]["state"] != "refused")
        if states[action["id"]]["state"] == "held":
            self.post(f"/api/incidents/{incident['id']}/approvals",
                      {"actor": operator, "decision": "approve", "action_id": action["id"], "reason": "approved for the alert proof"})
        self.post(f"/api/incidents/{incident['id']}/actions", {"actor": operator, "plan_id": incident["plan"]["id"],
                                                                "action_id": action["id"], "idempotency_key": f"alert-proof-{action['id']}"})
        self.note("action queued", f"{action['id']} ({action['step']}) approved and queued while the worker is down")
        return action["id"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _summary(result: dict) -> str:
    lines = [
        "# The platform's alerts: fired and cleared in Prometheus",
        "",
        f"Generated by `python stack/prove_alerts.py` from {result['started_at']} to {result['finished_at']} on commit "
        f"`{result['commit']}` (with this step's uncommitted changes), platform name `{result['platform']}`, "
        f"Prometheus {result['prometheus']}, rules `stack/rules/platform.yml`. Reasoner: rules (no model call). "
        f"Raw results: [alerts-run.json](alerts-run.json). API started as `uvicorn {result['app']}`.",
        "",
        "\"Fired (seen)\" and \"Cleared (seen)\" are when the script's 5-second poll of Prometheus first saw the change; "
        "\"Prometheus active since\" is when the condition first held (the alert fires after its `for` hold).",
        "",
        "Path of every metric: the platform's API instance, by OTLP/HTTP to the OpenTelemetry Collector, its Prometheus "
        "exporter, scraped by Prometheus every 15 s; the rules are evaluated every 15 s.",
        "",
        "| Alert | What made it fire | Fired (seen) | Prometheus active since | What made it clear | Cleared (seen) | Real or simulated |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in result["alerts"]:
        lines.append(f"| {item['alert']} ({item['label']}) | {item['fire_trigger']} at {item['fire_triggered_at']} | {item['fired_at']} | "
                     f"{item['prometheus_active_at']} | {item.get('clear_trigger', '')} at {item.get('clear_triggered_at', '')} | "
                     f"{item.get('cleared_at', 'not cleared')} | {item['real_or_simulated']} |")
    lines += ["", "## Timeline", ""] + [f"- {entry['at']} **{entry['step']}** {entry['detail']}" for entry in result["timeline"]]
    lines += ["", "## Alert summaries when firing", ""] + [f"- {item['alert']}: {'; '.join(item['summary'])}" for item in result["alerts"]]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", default="chabagan.adapters.api:app", help="the uvicorn app to start")
    parser.add_argument("--pythonpath", default=None, help="an extra import folder for --app")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "docs" / "evidence"))
    arguments = parser.parse_args()

    proof = Proof(arguments.app, arguments.pythonpath)
    started = _now()
    try:
        scenario = proof.run()
    finally:
        proof.stop(proof.api)
        proof.stop(proof.worker)
    result = {
        "started_at": started, "finished_at": _now(), "commit": _commit(), "platform": proof.name, "prometheus": proof.prometheus,
        "environment": {"python": sys.version.split()[0], "system": host.platform()}, "app": arguments.app, **scenario,
        "alerts": proof.alerts, "timeline": proof.timeline,
    }
    out = Path(arguments.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "alerts-run.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (out / "alerts-run.md").write_text(_summary(result), encoding="utf-8")
    print(f"Wrote {out / 'alerts-run.md'} and alerts-run.json")


if __name__ == "__main__":
    main()
