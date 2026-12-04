"""Replay a Part II scenario into the running stack (R7): traces and logs through the Collector, counters into Prometheus.

    python stack/replay.py I                    # scenario I  (dataset advanced/I)
    python stack/replay.py --variant http2      # a variant   (dataset variant/http2)
    python stack/replay.py I --split            # R7 fault: alternate spans go to the second Collector

Every resource gets a `scenario` attribute (the dataset id), so the platform can ask the
backends for one dataset. The 72 hours of counters are backfilled with promtool, because
the Collector only sees live data; scrape-gap points are left out, as in the organizers' tool.

While the Collector is down, a batch is kept and sent again until it is accepted, so an
outage delays the data but never drops it. A batch is sent again only when it was refused,
so nothing is counted twice.
"""
import argparse
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

STACK = Path(__file__).resolve().parent
FIXTURES = STACK.parent / "fixtures" / "advanced"
PROMTOOL = STACK / "bin" / "prometheus" / "prometheus-2.54.1.windows-amd64" / "promtool.exe"
TSDB = STACK / "data" / "prometheus" / "tsdb"
GAUGE_LABEL = "metric_type"  # a backfilled series has no type, so gauges are marked; counters carry no mark
BATCH = 50  # spans or log records per request


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", nargs="?")
    parser.add_argument("--variant")
    parser.add_argument("--endpoint", default="http://127.0.0.1:4318")
    parser.add_argument("--endpoint-b", default="http://127.0.0.1:14318")
    parser.add_argument("--split", action="store_true")
    parser.add_argument("--skip-counters", action="store_true")
    parser.add_argument("--wait", type=float, default=600, help="how long to keep a refused batch before giving up (s)")
    parser.add_argument("--tag", help="send under another dataset id (a fault run that must not mix with the normal replay)")
    parser.add_argument("--batch", type=int, default=BATCH, help="spans or log records per request")
    parser.add_argument("--pace", type=float, default=0, help="seconds between requests, to spread a replay over time")
    given = parser.parse_args()
    if not (given.scenario or given.variant):
        parser.error("give a scenario (I..Q) or --variant NAME")
    path = FIXTURES / "variants" / f"{given.variant}.json" if given.variant else FIXTURES / f"scenario-{given.scenario}.json"
    if given.split:
        given.batch = 1  # one span per request, so consecutive spans of a trace go to different Collectors
    dataset = given.tag or (f"variant/{given.variant}" if given.variant else f"advanced/{given.scenario}")
    document = json.loads(path.read_text(encoding="utf-8"))

    sent = send_signals(document["otlp"], dataset, given)
    _flush_backends()
    print(f"{dataset}: sent {sent['spans']} spans and {sent['logs']} log records "
          f"({sent['retried']} batches waited for the Collector)")
    if not given.skip_counters:
        print(f"{dataset}: backfilled {backfill(document, dataset)} counter series into Prometheus")


# ---- traces and logs, through the Collector ----

def send_signals(otlp: dict, dataset: str, given) -> dict:
    counts = {"spans": 0, "logs": 0, "retried": 0}
    for index, batch in enumerate(_batches(otlp["traces"].get("resourceSpans", []), "scopeSpans", "spans", dataset, given.batch)):
        endpoint = given.endpoint_b if given.split and index % 2 else given.endpoint
        counts["retried"] += _post_until_accepted(f"{endpoint}/v1/traces", {"resourceSpans": batch}, given.wait)
        counts["spans"] += sum(len(scope["spans"]) for resource in batch for scope in resource["scopeSpans"])
        time.sleep(given.pace)
    for batch in _batches(otlp["logs"].get("resourceLogs", []), "scopeLogs", "logRecords", dataset, given.batch):
        counts["retried"] += _post_until_accepted(f"{given.endpoint}/v1/logs", {"resourceLogs": batch}, given.wait)
        counts["logs"] += sum(len(scope["logRecords"]) for resource in batch for scope in resource["scopeLogs"])
        time.sleep(given.pace)
    return counts


def _batches(resources: list, scope_key: str, item_key: str, dataset: str, size: int):
    """Small batches of single items, each resource tagged with the dataset. One span per batch item, so --split alternates spans."""
    batch = []
    for resource in resources:
        tagged = copy.deepcopy(resource.get("resource") or {})
        tagged.setdefault("attributes", []).append({"key": "scenario", "value": {"stringValue": dataset}})
        for scope in resource.get(scope_key, []):
            for item in scope.get(item_key, []):
                batch.append({"resource": tagged, scope_key: [{"scope": scope.get("scope", {}), item_key: [item]}]})
                if len(batch) == size:
                    yield batch
                    batch = []
    if batch:
        yield batch


def _post_until_accepted(url: str, body: dict, wait_seconds: float) -> int:
    """Send once; if the Collector is unreachable, keep the batch and try again. Returns 1 if it had to wait."""
    data = json.dumps(body).encode()
    deadline, waited = time.monotonic() + wait_seconds, 0
    while True:
        try:
            request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(request, timeout=10):
                return waited
        except urllib.error.HTTPError as refused:  # the Collector answered and refused: sending again would not help
            sys.exit(f"{url}: refused with {refused.code}: {refused.read()[:300]!r}")
        except OSError:
            if time.monotonic() > deadline:
                sys.exit(f"{url}: unreachable for {wait_seconds:g} s; stopping")
            if not waited:
                print(f"{url}: Collector unreachable; holding the batch and retrying", flush=True)
            waited = 1
            time.sleep(2)


def _flush_backends() -> None:
    """Replayed data is dated in the past; Loki and Tempo search the past only in what they saved. Ask them to save now."""
    time.sleep(12)  # the Collector's tail sampler waits 10 s before it decides on a trace
    for url in ("http://127.0.0.1:3100/flush", "http://127.0.0.1:3200/flush"):
        try:
            urllib.request.urlopen(urllib.request.Request(url, method="POST"), timeout=30)
        except OSError as problem:
            print(f"{url}: flush failed ({problem}); the data appears once the backend saves it")


# ---- counters, backfilled into Prometheus ----

def backfill(document: dict, dataset: str) -> int:
    with tempfile.TemporaryDirectory() as work:
        text_file, blocks = Path(work) / "counters.om", Path(work) / "blocks"
        series = _openmetrics(document, dataset, text_file)
        made = subprocess.run([str(PROMTOOL), "tsdb", "create-blocks-from", "openmetrics", str(text_file), str(blocks)],
                              capture_output=True, text=True)
        if made.returncode:
            sys.exit(f"promtool could not build the blocks: {made.stderr.strip()[-500:]}")
        TSDB.mkdir(parents=True, exist_ok=True)
        for block in blocks.iterdir():
            shutil.move(str(block), TSDB / block.name)
    _reload_prometheus()
    return series


def _openmetrics(document: dict, dataset: str, target: Path) -> int:
    """The organizers' conversion, plus the dataset label and a mark on gauges. Null points (scrape gaps) are left out."""
    window = document["window"]
    from datetime import datetime
    start, step = datetime.fromisoformat(window["start"]).timestamp(), window["step_seconds"]
    lines, typed = [], set()
    for item in sorted(document["counters"], key=lambda entry: entry["name"]):
        name, labels = item["name"], {**item["labels"], "scenario": dataset}
        if item.get("type") == "gauge":
            labels[GAUGE_LABEL] = "gauge"
            if name not in typed:
                lines.append(f"# TYPE {name} gauge")
                typed.add(name)
        rendered = ",".join(f'{key}="{_escape(str(value))}"' for key, value in sorted(labels.items()))
        lines += [f"{name}{{{rendered}}} {value} {int(start + index * step)}" for index, value in enumerate(item["values"]) if value is not None]
    target.write_bytes(("\n".join([*lines, "# EOF"]) + "\n").encode("utf-8"))  # OpenMetrics needs LF, also on Windows
    return len(document["counters"])


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _reload_prometheus() -> None:
    """Ask Prometheus to look at its data folder again, so the new blocks are queryable."""
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:9090/-/reload", method="POST"), timeout=10)
    except OSError as problem:
        print(f"prometheus: reload failed ({problem}); the blocks load at its next start")


if __name__ == "__main__":
    main()
