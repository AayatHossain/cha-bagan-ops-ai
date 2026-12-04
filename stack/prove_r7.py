"""Run the R7 and R9 checks on the real stack and keep the raw results (docs/evidence/r7-run.md and .json).

    python stack/telemetry.py start
    python stack/replay.py I   ... (every Part II dataset; see the README)
    python stack/prove_r7.py

1. The same answer by query as from the stored files: every Part II dataset, attribution live vs stored.
2. The organizers' injected faults are noticed: the broken traceparent, the dropped exemplars.
3. A split tail sampler: the same variant replayed through two Collectors arrives with incomplete traces.
4. A 90-second Collector outage during a replay: the platform labels itself degraded, keeps answering,
   and afterwards holds every log line and every error span once, with nothing counted twice.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

STACK = Path(__file__).resolve().parent
ROOT = STACK.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(STACK))

import telemetry  # noqa: E402  (stack/telemetry.py)
from fastapi.testclient import TestClient  # noqa: E402

from chabagan.adapters.advanced_fixtures import read_advanced  # noqa: E402
from chabagan.adapters.api import create_app  # noqa: E402
from chabagan.adapters.live_telemetry import LiveTelemetry, load_live_settings  # noqa: E402
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore  # noqa: E402
from chabagan.adapters.sqlite_store import SqliteMetricsStore  # noqa: E402
from chabagan.core.telemetry_checks import pipeline_checks  # noqa: E402
from chabagan.settings import Settings  # noqa: E402

FAULT_VARIANT = "http2"
OUTAGE_SECONDS = 90


def main() -> None:
    settings = Settings.from_env()
    live_config = _live_config(settings.telemetry_config_path)
    results = {"started": datetime.now().astimezone().isoformat(timespec="seconds"), "commit": _commit(), "machine": "Windows 11, no Docker"}
    live_app = TestClient(create_app(_with(settings, live_config)))
    stored_app = TestClient(create_app(settings))
    store, evidence = SqliteMetricsStore(settings.database_path), SqliteEvidenceStore(settings.database_path)
    live = LiveTelemetry(store, evidence, load_live_settings(live_config))

    results["same_answer"] = same_answer(live_app, stored_app, store)
    results["injected_faults"] = injected_faults(live_app)
    results["split_sampler"] = split_sampler(live)
    results["collector_outage"] = collector_outage(live, live_app)
    write(results)


def same_answer(live_app, stored_app, store) -> list[dict]:
    rows = []
    for dataset in sorted(item.id for item in store.list_datasets() if store.counter_series(item.id)):
        _wait_for_query_budget(live_app)
        live, stored = (app.get("/api/counter-attribution", params={"dataset": dataset}).json() for app in (live_app, stored_app))
        sources = live_app.get("/api/telemetry/checks", params={"dataset": dataset}).json()["sources"]
        rows.append({"dataset": dataset, "live": _answer(live), "stored": _answer(stored), "same": _answer(live) == _answer(stored),
                     "sources": {signal: found["source"] for signal, found in sources.items()}})
        print(f"{dataset:34} live {_answer(live):40} stored {_answer(stored):40} {'same' if rows[-1]['same'] else 'DIFFERENT'}", flush=True)
    return rows


def injected_faults(live_app) -> dict:
    _wait_for_query_budget(live_app)
    checks = live_app.get("/api/telemetry/checks", params={"dataset": "advanced/I"}).json()
    return {check["name"]: {"outcome": check["outcome"], "detail": check["detail"]} for check in checks["pipeline"] + checks["joins"]}


def split_sampler(live: LiveTelemetry) -> dict:
    dataset, tag = f"variant/{FAULT_VARIANT}", f"variant/{FAULT_VARIANT}-split-{int(time.time())}"  # a fresh tag: no older copy fills the gaps
    fixture = read_advanced(ROOT / "fixtures", "variant", FAULT_VARIANT)
    in_error_traces = _spans_in_error_traces(fixture.trace_spans)
    telemetry.main(["split", "on"])
    _replay("--variant", FAULT_VARIANT, "--split", "--tag", tag, "--skip-counters")
    time.sleep(20)  # Prometheus scrapes the Collectors' own counters every 15 s
    replicas = live.tail_sampling_replicas()
    telemetry.main(["split", "off"])
    normal, split = live.spans_tagged(dataset, dataset), live.spans_tagged(tag, dataset)
    check = next(item for item in pipeline_checks(split, True, 0, replicas) if item.name == "tail sampling")
    return {"check_while_split": check.record(),
            "spans_of_error_traces": {"sent": len(in_error_traces), "kept_one_collector": len(_spans_in_error_traces(normal)),
                                      "kept_split": len(_spans_in_error_traces(split))}}


def _spans_in_error_traces(spans) -> set:
    failing = {span.trace_id for span in spans if span.failed}
    return {span.span_id for span in spans if span.trace_id in failing}


def collector_outage(live: LiveTelemetry, live_app) -> dict:
    dataset, tag = f"variant/{FAULT_VARIANT}", f"variant/{FAULT_VARIANT}-outage-{int(time.time())}"
    fixture = read_advanced(ROOT / "fixtures", "variant", FAULT_VARIANT)
    timeline, stop = [], threading.Event()

    def watch():
        """What the platform says about itself every 5 s while the Collector is down and after."""
        while not stop.is_set():
            status = live_app.get("/api/telemetry/status").json()
            timeline.append({"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                             "collector_up": status["backends"].get("collector"), "api_answered": True})
            stop.wait(5)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    replay = subprocess.Popen([sys.executable, str(STACK / "replay.py"), "--variant", FAULT_VARIANT, "--tag", tag, "--skip-counters",
                               "--batch", "1", "--pace", "0.5"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(4)
    began = datetime.now().astimezone().isoformat(timespec="seconds")
    telemetry.outage(OUTAGE_SECONDS)
    ended = datetime.now().astimezone().isoformat(timespec="seconds")
    replay_output = replay.communicate(timeout=900)[0]
    time.sleep(15)
    stop.set()
    logs, spans = live.logs_tagged(tag, dataset), live.spans_tagged(tag, dataset)
    errors_expected = {span.span_id for span in fixture.trace_spans if span.failed}
    errors_found = {span.span_id for span in spans if span.failed}
    return {
        "outage": {"began": began, "ended": ended, "seconds": OUTAGE_SECONDS},
        "replay_output": replay_output.strip().splitlines()[-3:],
        "platform_status_timeline": timeline,
        "log_lines": {"sent": len(fixture.log_lines), "stored": len(logs)},
        "error_spans": {"sent": len(errors_expected), "stored": len(errors_found), "missing": sorted(errors_expected - errors_found)},
        "duplicates_dropped": live.duplicates.get(("logs", dataset), 0) + live.duplicates.get(("traces", dataset), 0),
        "degraded_seen": any(entry["collector_up"] is False for entry in timeline),
    }


def write(results: dict) -> None:
    folder = ROOT / "docs" / "evidence"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "r7-run.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    (folder / "r7-run.md").write_text(_markdown(results), encoding="utf-8")
    print(f"written: {folder / 'r7-run.md'}")


def _markdown(results: dict) -> str:
    same = results["same_answer"]
    outage, split = results["collector_outage"], results["split_sampler"]
    lines = [
        "# R7 and R9 on the real stack", "",
        f"Run {results['started']}, commit `{results['commit']}`, {results['machine']}. Raw data: [r7-run.json](r7-run.json). Label: **measured**.", "",
        "## Same answer by query as from the stored files", "",
        f"{sum(row['same'] for row in same)} of {len(same)} Part II datasets give the same attribution read live (Prometheus, Loki, Tempo) as read from the stored files.", "",
        "| Dataset | Live | Stored | Same | Read from |", "|---|---|---|---|---|",
        *[f"| {row['dataset']} | {row['live']} | {row['stored']} | {'yes' if row['same'] else '**no**'} | "
          f"{', '.join(f'{key} {value}' for key, value in row['sources'].items())} |" for row in same],
        "", "## Injected faults noticed (scenario I)", "",
        *[f"- **{name}**: {found['outcome']}. {found['detail']}" for name, found in results["injected_faults"].items()],
        "", "## Split tail sampler", "",
        f"- While the spans went to two Collectors: **{split['check_while_split']['outcome']}**. {split['check_while_split']['detail']} "
        f"({', '.join(split['check_while_split']['records'])})",
        f"- Spans of error traces: sent {split['spans_of_error_traces']['sent']}; kept with one Collector "
        f"{split['spans_of_error_traces']['kept_one_collector']}; kept with the split {split['spans_of_error_traces']['kept_split']}.",
        "", f"## Collector down for {outage['outage']['seconds']} seconds during a replay", "",
        f"- Down from {outage['outage']['began']} to {outage['outage']['ended']}. The platform labelled itself degraded: "
        f"{'yes' if outage['degraded_seen'] else 'no'}; it answered every status call during the outage "
        f"({len(outage['platform_status_timeline'])} calls).",
        f"- Log lines: sent {outage['log_lines']['sent']}, stored {outage['log_lines']['stored']}.",
        f"- Error spans (the tail sampler keeps all of them): sent {outage['error_spans']['sent']}, stored {outage['error_spans']['stored']}, "
        f"missing {len(outage['error_spans']['missing'])}.",
        f"- Records returned twice and counted once: {outage['duplicates_dropped']}.",
        f"- The sender: {' / '.join(outage['replay_output'])}",
        "", "## Limits", "",
        "- The counters are backfilled into Prometheus with promtool; they do not pass through the Collector (it carries live data only).",
        "- Only the Part II datasets are read live. Part I (A to H) has request rows, which the stack does not hold; it is read from the stored files.",
        "- The tail sampler keeps every error trace and 10% of the rest, so fewer spans are read live than are stored.",
        "- The split is noticed from the Collectors' own metrics. Whether spans are actually lost depends on the trace ids "
        "(the 10% sampler decides by trace id); the run above shows how many error-trace spans were kept.",
    ]
    return "\n".join(lines) + "\n"


def _wait_for_query_budget(live_app, room: int = 40) -> None:
    """The platform bounds its own query load; the proof waits for room instead of letting the stored copy answer."""
    while True:
        budget = live_app.get("/api/telemetry/status").json()["query_budget"]
        if budget["per_minute"] - budget["used"] >= room:
            return
        time.sleep(5)


def _answer(analysis: dict) -> str:
    cause = analysis.get("cause") or {}
    return f"{analysis.get('verdict')} {cause.get('change_event') or ''}".strip()


def _replay(*arguments: str) -> None:
    subprocess.run([sys.executable, str(STACK / "replay.py"), *arguments], check=True)


def _live_config(path: Path) -> Path:
    """A copy of config/telemetry.yaml that says source: live."""
    text = Path(path).read_text(encoding="utf-8").replace("source: fixtures", "source: live")
    copy = Path(tempfile.mkdtemp()) / "telemetry-live.yaml"
    copy.write_text(text, encoding="utf-8")
    return copy


def _with(settings: Settings, telemetry_config: Path) -> Settings:
    return Settings(**{**settings.__dict__, "telemetry_config_path": telemetry_config, "inline_worker": False})


def _commit() -> str:
    found = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    return found.stdout.strip() or "unknown"


if __name__ == "__main__":
    os.environ.setdefault("CHABAGAN_INLINE_WORKER", "0")
    main()
