"""The worker: applies queued actions from the outbox, runs queued agent runs, and escalates approvals no one answered.

    python -m chabagan.worker

The API runs one inside itself by default. Set CHABAGAN_INLINE_WORKER=0 on the
API to run this as a separate process instead. Either way, each action is
claimed by one worker only and applied once.
"""
import threading
import time

from chabagan.adapters.self_instrument import instrument
from chabagan.settings import Settings
from chabagan.wiring import Platform, build_platform

POLL_SECONDS = 1.0


def run_forever(platform: Platform, stop: threading.Event, poll_seconds: float = POLL_SECONDS) -> None:
    """Drain the outbox, then wait a little. A failure is printed and the loop goes on."""
    while not stop.is_set():
        try:
            platform.remediation.run_pending()
            platform.agent.run_queued()
            platform.incidents.escalate_unanswered_approvals(platform.incidents.clock.now())
        except Exception as problem:  # the worker must outlive one bad entry; the entry is retried when stale
            print(f"worker: {type(problem).__name__}: {problem}", flush=True)
        stop.wait(poll_seconds)


def start_in_background(platform: Platform) -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=run_forever, args=(platform, stop), name="outbox-worker", daemon=True).start()
    return stop


if __name__ == "__main__":
    settings = Settings.from_env()
    print(f"worker: watching the outbox in {settings.database_path}", flush=True)
    stop_signal = threading.Event()
    try:
        platform = build_platform(settings)
        instrument(platform, None, settings, watch_gauges=False)  # R13: the worker's own spans and its heartbeat
        run_forever(platform, stop_signal)
    except KeyboardInterrupt:
        stop_signal.set()
        time.sleep(0)
