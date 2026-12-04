"""Start and stop the telemetry stack as plain programs (no Docker): Collector, Prometheus, Loki, Tempo.

    python stack/telemetry.py start            # everything, waits until each answers its ready check
    python stack/telemetry.py status
    python stack/telemetry.py stop
    python stack/telemetry.py outage 90        # R7 fault: the Collector is down for 90 seconds, then back
    python stack/telemetry.py split on|off     # R7 fault: a second Collector (14317/14318) for the split tail sampler

Programs come from stack/bin (python stack/fetch.py). Configs are templates in stack/config;
the filled-in copies, the data, the logs and the process ids live in stack/data.
"""
import os
import signal
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

STACK = Path(__file__).resolve().parent
BIN, CONFIG, DATA = STACK / "bin", STACK / "config", STACK / "data"


@dataclass(frozen=True)
class Service:
    name: str
    program: str  # relative to stack/bin
    template: str  # relative to stack/config
    arguments: tuple[str, ...]  # {config} and {data} are filled in
    ready_url: str
    values: tuple[tuple[str, str], ...] = ()  # template placeholders for this service


def _collector(name: str, grpc: int, http: int, metrics: int, health: int, self_metrics: int) -> Service:
    return Service(name, "otelcol/otelcol-contrib.exe", "otel-collector.yaml", ("--config={config}",), f"http://127.0.0.1:{health}",
                   (("GRPC_PORT", str(grpc)), ("HTTP_PORT", str(http)), ("METRICS_PORT", str(metrics)),
                    ("HEALTH_PORT", str(health)), ("SELF_METRICS_PORT", str(self_metrics))))


SERVICES = (
    Service("tempo", "tempo/tempo.exe", "tempo.yaml", ("-config.file={config}",), "http://127.0.0.1:3200/ready"),
    Service("loki", "loki/loki-windows-amd64.exe", "loki.yaml", ("-config.file={config}",), "http://127.0.0.1:3100/ready"),
    Service("prometheus", "prometheus/prometheus-2.54.1.windows-amd64/prometheus.exe", "prometheus.yml",
            ("--config.file={config}", "--storage.tsdb.path={data}/tsdb", "--storage.tsdb.retention.time=3650d",
             "--web.listen-address=127.0.0.1:9090", "--web.enable-remote-write-receiver", "--web.enable-lifecycle"),
            "http://127.0.0.1:9090/-/ready"),
    _collector("collector", 4317, 4318, 8889, 13133, 8888),
)
SECOND_COLLECTOR = _collector("collector-b", 14317, 14318, 18889, 13134, 18888)
BY_NAME = {service.name: service for service in (*SERVICES, SECOND_COLLECTOR)}


def start(service: Service) -> None:
    if running(service):
        print(f"{service.name}: already running (pid {_pid(service)})")
        return
    folder = DATA / service.name
    folder.mkdir(parents=True, exist_ok=True)
    config = _render(service, folder)
    arguments = [part.format(config=config, data=folder.as_posix()) for part in service.arguments]
    log = open(folder / "process.log", "ab")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen([str(BIN / service.program), *arguments], cwd=folder, stdout=log, stderr=subprocess.STDOUT,
                               creationflags=flags)
    (folder / "pid").write_text(str(process.pid))
    print(f"{service.name}: started (pid {process.pid}), log {folder / 'process.log'}")


def stop(service: Service) -> None:
    pid = _pid(service)
    if pid is None or not running(service):
        print(f"{service.name}: not running")
    elif os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        print(f"{service.name}: stopped")
    else:
        os.kill(pid, signal.SIGTERM)
        print(f"{service.name}: stopped")
    (DATA / service.name / "pid").unlink(missing_ok=True)


def wait_ready(service: Service, seconds: float = 60) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ready(service):
            print(f"{service.name}: ready")
            return True
        time.sleep(1)
    print(f"{service.name}: NOT ready after {seconds:g} s; see {DATA / service.name / 'process.log'}")
    return False


def ready(service: Service) -> bool:
    try:
        with urllib.request.urlopen(service.ready_url, timeout=2) as response:
            return response.status == 200
    except OSError:
        return False


def running(service: Service) -> bool:
    pid = _pid(service)
    if pid is None:
        return False
    if os.name == "nt":
        found = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in found
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _pid(service: Service) -> int | None:
    path = DATA / service.name / "pid"
    return int(path.read_text()) if path.exists() else None


def _render(service: Service, folder: Path) -> Path:
    """Fill the template's placeholders and write the copy the program reads."""
    text = (CONFIG / service.template).read_text(encoding="utf-8")
    for key, value in (("DATA", folder.as_posix()), ("STACK", STACK.as_posix()), *service.values):
        text = text.replace("${" + key + "}", value)
    target = folder / service.template
    target.write_text(text, encoding="utf-8")
    return target


def outage(seconds: float) -> None:
    """Stop the Collector, keep it down, then bring it back (the R7 outage fault)."""
    collector = BY_NAME["collector"]
    began = time.time()
    stop(collector)
    print(f"collector: down for {seconds:g} s (since {time.strftime('%H:%M:%S', time.localtime(began))})", flush=True)
    time.sleep(seconds)
    start(collector)
    wait_ready(collector)


def main(arguments: list[str]) -> None:
    command = arguments[0] if arguments else "status"
    if command == "start":
        for service in SERVICES:
            start(service)
            wait_ready(service)
    elif command == "stop":
        for service in reversed((*SERVICES, SECOND_COLLECTOR)):
            stop(service)
    elif command == "status":
        for service in (*SERVICES, SECOND_COLLECTOR):
            state = "ready" if ready(service) else ("starting or failing" if running(service) else "stopped")
            print(f"{service.name:12} {state}")
    elif command == "outage":
        outage(float(arguments[1]) if len(arguments) > 1 else 90)
    elif command == "split":
        (start if arguments[1:] == ["on"] else stop)(SECOND_COLLECTOR)
        if arguments[1:] == ["on"]:
            wait_ready(SECOND_COLLECTOR)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
