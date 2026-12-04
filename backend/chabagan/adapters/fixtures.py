"""Reads the organizers' compact fixture files (statement Appendix A.2)."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from chabagan.core.model import Dataset, DatasetContents, MetricSeries, RequestObservation, ServiceEntry

PART1 = "part1"  # the statement as written
CORRECTED = "corrected"  # the Section 17 corrected readings
READINGS = (PART1, CORRECTED)


def dataset_id(reading: str, scenario: str) -> str:
    return f"{reading}/{scenario}"


def available_scenarios(fixtures_dir: Path, reading: str) -> list[str]:
    """Scenario ids listed for a reading; none if that reading was not generated."""
    index_path = _folder(fixtures_dir, reading) / "index.json"
    if not index_path.exists():
        return []
    index = json.loads(index_path.read_text(encoding="utf-8"))
    return [scenario["id"] for scenario in index["scenarios"]]


def read_scenario(fixtures_dir: Path, reading: str, scenario: str) -> DatasetContents:
    """Load one scenario: its requests, metric series and service directory."""
    path = _folder(fixtures_dir, reading) / f"scenario-{scenario}.compact.json"
    data = json.loads(path.read_text(encoding="utf-8"))

    window_start = datetime.fromisoformat(data["window"]["start"]).astimezone(timezone.utc)
    window_end = datetime.fromisoformat(data["window"]["end"]).astimezone(timezone.utc)
    dataset = Dataset(
        id=dataset_id(reading, scenario),
        scenario=scenario,
        reading=reading,
        title=data["title"],
        window_start=window_start,
        window_end=window_end,
    )
    return DatasetContents(
        dataset=dataset,
        requests=_requests(data["request_observations"], window_start),
        metric_series=[_metric_series(record) for record in data.get("metric_series", [])],
        services=[
            ServiceEntry(id=entry["id"], owner=entry["owner"], edge_path=entry["edge_path"])
            for entry in data.get("context", {}).get("services", [])
        ],
    )


def _requests(observations: dict, window_start: datetime) -> list[RequestObservation]:
    """Expand the compact request rows into records.

    Column names are declared once; each row is an array in that order.
    A row's id is its one-based position, and its timestamp is a number of
    seconds after the window start.
    """
    columns = observations["columns"]
    requests = []
    for position, row in enumerate(observations["rows"], start=1):
        record = dict(zip(columns, row))
        requests.append(
            RequestObservation(
                id=f"REQ-{position:05d}",
                timestamp=window_start + timedelta(seconds=record["timestamp"]),
                route=record["route"],
                service=record["service"],
                outcome=record["outcome"],
                attempt_number=record["attempt_number"],
                is_canary=record["is_canary"],
                mesh_rejected=record["mesh_rejected"],
                latency_ms=record["latency_ms"],
            )
        )
    return requests


def _metric_series(record: dict) -> MetricSeries:
    return MetricSeries(
        id=record["id"],
        name=record["name"],
        labels={name: str(value) for name, value in record["labels"].items()},
        window_start=datetime.fromisoformat(record["window_start"]).astimezone(timezone.utc),
        window_end=datetime.fromisoformat(record["window_end"]).astimezone(timezone.utc),
        value=record["value"],
    )


def _folder(fixtures_dir: Path, reading: str) -> Path:
    if reading not in READINGS:
        raise ValueError(f"unknown reading '{reading}', expected one of {', '.join(READINGS)}")
    return fixtures_dir / "corrected" if reading == CORRECTED else fixtures_dir
