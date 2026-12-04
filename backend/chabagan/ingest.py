"""Replay fixture scenarios into the platform's store.

    python -m chabagan.ingest                 every scenario: Part I in both readings, Part II (I to Q) and the variants
    python -m chabagan.ingest A corrected/B   only the scenarios named (also advanced/I, variant/http2)

Replaying a scenario again replaces its stored copy.
"""
import sys

from chabagan.adapters.advanced_fixtures import ADVANCED, VARIANT, available_advanced, read_advanced
from chabagan.adapters.fixtures import PART1, READINGS, available_scenarios, read_scenario
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.settings import Settings


def main(arguments: list[str]) -> None:
    settings = Settings.from_env()
    store = SqliteMetricsStore(settings.database_path)
    evidence = SqliteEvidenceStore(settings.database_path)

    if arguments:
        targets = [_parse_target(argument) for argument in arguments]
    else:
        targets = [
            (reading, scenario)
            for reading in READINGS
            for scenario in available_scenarios(settings.fixtures_dir, reading)
        ] + available_advanced(settings.fixtures_dir)

    for reading, scenario in targets:
        contents = _read(settings.fixtures_dir, reading, scenario)
        store.replace_dataset(contents)
        evidence.replace_evidence(contents)
        dataset = contents.dataset
        print(
            f"{dataset.id:<12} {len(contents.requests):>6} requests "
            f"{len(contents.metric_series):>3} metric series {len(contents.log_lines):>2} logs "
            f"{len(contents.trace_spans):>2} spans {len(contents.config_revisions):>2} revisions "
            f"{len(contents.counter_series):>2} counters {len(contents.change_records):>2} changes  {dataset.title}"
        )
    print(f"Stored in {settings.database_path}")


def _read(fixtures_dir, reading: str, scenario: str):
    if reading in (ADVANCED, VARIANT):
        return read_advanced(fixtures_dir, reading, scenario)
    return read_scenario(fixtures_dir, reading, scenario)


def _parse_target(argument: str) -> tuple[str, str]:
    """'A' is the Part I reading of scenario A; 'corrected/A' names the reading."""
    reading, _, scenario = argument.rpartition("/")
    return (reading or PART1, scenario)


if __name__ == "__main__":
    main(sys.argv[1:])
