"""Run the platform as R17 asks: two API instances behind nginx, and the worker on its own, all on one database.

    python stack/serve.py start            start everything (ingests the fixtures first if the database is new)
    python stack/serve.py start --fresh    the same on a new, empty database
    python stack/serve.py start api-1      start one part again, for example after killing it
    python stack/serve.py kill api-1       end one part at once, the way a crash would
    python stack/serve.py stop             stop everything
    python stack/serve.py status           what runs, and what each instance's /api/ready says

The parts: api-1 (port 8001), api-2 (port 8002), worker, nginx (port 8080; the page and
the API). Logs and process ids go to stack/data/serve/, nginx's logs to stack/data/nginx/.
The database is stack/data/serve/platform.db unless --database names another file.

No model is ever called from here: the instances use the rules reasoner (a copy of
config/agent.yaml with the model switched off) and get no API key.

Standard library only, no Docker. nginx comes from `python stack/fetch.py` on Windows,
or from the PATH elsewhere.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
STATE_DIR = REPO / "stack" / "data" / "serve"
NGINX_DATA = REPO / "stack" / "data" / "nginx"
NGINX_CONF = REPO / "stack" / "lb" / "nginx.conf"
NGINX_WINDOWS = REPO / "stack" / "bin" / "nginx" / "nginx-1.27.2" / "nginx.exe"
DEFAULT_DATABASE = STATE_DIR / "platform.db"

# These ports must match the upstream and listen lines in stack/lb/nginx.conf.
API_PORTS = {"api-1": 8001, "api-2": 8002}
BALANCER_PORT = 8080
START_TIMEOUT_SECONDS = 60
IS_WINDOWS = os.name == "nt"


@dataclass(frozen=True)
class Part:
    name: str
    command: list[str]
    cwd: Path
    ready_url: str | None  # answers 200 once the part is up


def parts(database: Path) -> dict[str, Part]:
    """Every part, in the order they start. The worker goes first: it creates the tables."""
    python = sys.executable
    found = {"worker": Part("worker", [python, "-m", "chabagan.worker"], BACKEND, None)}
    for name, port in API_PORTS.items():
        command = [python, "-m", "uvicorn", "chabagan.adapters.api:app", "--host", "127.0.0.1", "--port", str(port)]
        found[name] = Part(name, command, BACKEND, f"http://127.0.0.1:{port}/api/health")
    nginx = [str(nginx_program()), "-p", f"{REPO.as_posix()}/", "-c", NGINX_CONF.as_posix(), "-e", "stack/data/nginx/error.log"]
    found["nginx"] = Part("nginx", nginx, REPO, f"http://127.0.0.1:{BALANCER_PORT}/healthz")
    return found


def nginx_program() -> Path:
    if IS_WINDOWS:
        return NGINX_WINDOWS
    return Path(shutil.which("nginx") or "nginx")


# ---- The environment every platform process gets ----

def platform_environment(database: Path, name: str) -> dict[str, str]:
    environment = dict(os.environ)
    environment.update({
        "CHABAGAN_DATABASE": str(database),
        "CHABAGAN_INLINE_WORKER": "0",  # R17: the worker runs as its own process
        "CHABAGAN_INSTANCE": name,
        "CHABAGAN_AGENT_CONFIG": str(rules_agent_config()),
        "LLM_API_KEY": "",  # set and empty: the project's .env cannot fill them in, so no paid call is possible
        "OPENAI_API_KEY": "",
        "PYTHONUNBUFFERED": "1",
    })
    return environment


def rules_agent_config() -> Path:
    """A copy of config/agent.yaml with the model switched off: the rules read the evidence and choose the agent's steps."""
    text = (REPO / "config" / "agent.yaml").read_text(encoding="utf-8")
    text = re.sub(r"^(\s*adapter:\s*)\w+", r"\1rules", text, flags=re.MULTILINE)
    text = re.sub(r"^(\s*policy:\s*)\w+", r"\1rules", text, flags=re.MULTILINE)
    path = STATE_DIR / "agent.rules.yaml"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def prepare_database(database: Path, fresh: bool) -> None:
    """A new database gets every fixture scenario, so a replay has something to read."""
    if fresh:
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(f"{database}{suffix}").unlink(missing_ok=True)
    if database.exists():
        return
    database.parent.mkdir(parents=True, exist_ok=True)
    print(f"ingesting the fixtures into {database} ...", flush=True)
    subprocess.run([sys.executable, "-m", "chabagan.ingest"], cwd=BACKEND, env=platform_environment(database, "ingest"),
                   check=True, stdout=subprocess.DEVNULL)


# ---- Starting and stopping one part ----

def start_part(part: Part, database: Path) -> int:
    running = running_pid(part.name)
    if running:
        print(f"{part.name}: already running (pid {running})")
        return running
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (NGINX_DATA / "temp").mkdir(parents=True, exist_ok=True)
    log = open(STATE_DIR / f"{part.name}.log", "a", encoding="utf-8")
    log.write(f"\n---- {part.name} started at {_now()} ----\n")
    log.flush()
    process = subprocess.Popen(part.command, cwd=part.cwd, env=platform_environment(database, part.name),
                               stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **_detached())
    log.close()
    _pid_file(part.name).write_text(json.dumps({"pid": process.pid, "started_at": _now(), "database": str(database)}), encoding="utf-8")
    _wait_until_up(part, process.pid)
    print(f"{part.name}: started (pid {process.pid})")
    return process.pid


def stop_part(name: str, hard: bool = False) -> bool:
    """End one part and its child processes. hard: at once, the way a crash would."""
    pid = running_pid(name)
    _pid_file(name).unlink(missing_ok=True)
    if pid is None:
        print(f"{name}: not running")
        return False
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        os.killpg(pid, signal.SIGKILL if hard else signal.SIGTERM)
    _wait_until_gone(pid)
    print(f"{name}: {'killed' if hard else 'stopped'} (pid {pid})")
    return True


def running_pid(name: str) -> int | None:
    path = _pid_file(name)
    if not path.exists():
        return None
    pid = json.loads(path.read_text(encoding="utf-8"))["pid"]
    return pid if process_alive(pid) else None


def process_alive(pid: int) -> bool:
    if IS_WINDOWS:
        return _windows_process_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _windows_process_alive(pid: int) -> bool:
    # On Windows os.kill(pid, 0) would end the process, so ask the system instead.
    import ctypes
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    try:
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def _detached() -> dict:
    """Options that let a started part outlive this script."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _wait_until_up(part: Part, pid: int) -> None:
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if not process_alive(pid):
            sys.exit(f"{part.name} exited at start; see {STATE_DIR / (part.name + '.log')}")
        if part.ready_url is None or http_get(part.ready_url)[0] == 200:
            return
        time.sleep(0.3)
    sys.exit(f"{part.name} did not answer within {START_TIMEOUT_SECONDS}s; see {STATE_DIR / (part.name + '.log')}")


def _wait_until_gone(pid: int) -> None:
    deadline = time.monotonic() + 10
    while process_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)


def _pid_file(name: str) -> Path:
    return STATE_DIR / f"{name}.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ---- HTTP, for the readiness checks ----

def http_get(url: str, timeout: float = 5) -> tuple[int | None, dict]:
    """The status and the JSON body; (None, {}) when nothing answers."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as answer:
            return answer.status, _json(answer.read())
    except urllib.error.HTTPError as answer:
        return answer.code, _json(answer.read())
    except (urllib.error.URLError, OSError):
        return None, {}


def _json(raw: bytes) -> dict:
    try:
        return json.loads(raw)
    except ValueError:
        return {"text": raw.decode("utf-8", "replace").strip()}


# ---- The commands ----

def start(names: list[str], database: Path, fresh: bool) -> None:
    if not nginx_program().exists() and shutil.which(str(nginx_program())) is None:
        sys.exit("nginx is missing: run  python stack/fetch.py  first")
    if not (REPO / "frontend" / "dist" / "index.html").exists():
        print("note: the page is not built, so http://127.0.0.1:8080 serves only the API. Build it with: cd frontend && npm run build")
    prepare_database(database, fresh)
    every = parts(database)
    for name in names or list(every):
        start_part(every[name], database)
    if not names:
        print(f"ready: open http://127.0.0.1:{BALANCER_PORT}  (database {database})")


def stop(names: list[str]) -> None:
    for name in names or ["nginx", *API_PORTS, "worker"]:
        stop_part(name)


def status() -> None:
    for name in ["worker", *API_PORTS, "nginx"]:
        pid = running_pid(name)
        line = f"{name:<7} {'running, pid ' + str(pid) if pid else 'not running'}"
        if name in API_PORTS:
            code, body = http_get(f"http://127.0.0.1:{API_PORTS[name]}/api/ready")
            line += f"   /api/ready: {code or 'no answer'} {body.get('status', '')}"
            line += "".join(f"\n          - {problem}" for problem in body.get("problems", []))
        if name == "nginx":
            code, _ = http_get(f"http://127.0.0.1:{BALANCER_PORT}/healthz")
            line += f"   /healthz: {code or 'no answer'}"
        print(line)


def main() -> None:
    parser = argparse.ArgumentParser(description="Two API instances, one worker and nginx on one database (R17).")
    parser.add_argument("command", choices=["start", "stop", "kill", "status"])
    parser.add_argument("parts", nargs="*", help="api-1, api-2, worker or nginx; all when left out")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE, help="the shared SQLite file")
    parser.add_argument("--fresh", action="store_true", help="start on a new database")
    arguments = parser.parse_args()
    unknown = set(arguments.parts) - {"worker", "nginx", *API_PORTS}
    if unknown:
        parser.error(f"unknown part(s): {', '.join(sorted(unknown))}")

    if arguments.command == "start":
        start(arguments.parts, arguments.database.resolve(), arguments.fresh)
    elif arguments.command == "stop":
        stop(arguments.parts)
    elif arguments.command == "kill":
        if len(arguments.parts) != 1:
            parser.error("kill takes one part, for example: kill api-1")
        stop_part(arguments.parts[0], hard=True)
    else:
        status()


if __name__ == "__main__":
    main()
