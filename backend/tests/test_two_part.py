"""Step 20: "cause removed" and "symptom resolved" are separate facts (statement R12, scenario M)."""
from datetime import datetime, timedelta, timezone

import pytest

from chabagan.adapters.advanced_fixtures import ADVANCED, VARIANT, read_advanced
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.counter_slo.series import MinuteCounts
from chabagan.core.incidents import history as h
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.model import ChangeRecord
from chabagan.core.planning.ladder import RETRY, ROLL_BACK, SHED_LOAD
from chabagan.core.verification.removal import find_removal
from chabagan.core.verification.symptom import HOLDING, NO_DATA, PERSISTS, RESOLVED, check_symptom
from chabagan.settings import shipped_config

from conftest import FIXTURES_DIR
from fakes import FixedClock
from incident_setup import SRE, WALL_START, confirm_cause, incident_service

CONFIG = load_slo_config(shipped_config("slo.yaml"))
START = datetime(2026, 12, 2, 19, 0, tzinfo=timezone.utc)
CAUSE = {"object": "DestinationRule/upstream", "change_event": "c1", "committed_at": (START + timedelta(minutes=5)).isoformat(),
         "repository": "infra/mesh", "fields": [{"field": "trafficPolicy.connectionPool.tcp.maxConnections", "previous_value": "200", "current_value": "20"}]}


@pytest.fixture
def replayed(tmp_path):
    database = tmp_path / "two-part.db"
    for reading, name in ((ADVANCED, "M"), (VARIANT, "gitops-flux-slow"), (ADVANCED, "I")):
        contents = read_advanced(FIXTURES_DIR, reading, name)
        SqliteMetricsStore(database).replace_dataset(contents)
        SqliteEvidenceStore(database).replace_evidence(contents)
    return incident_service(database, CONFIG, clock=FixedClock(WALL_START))


def _opened(service, dataset_id):
    (decision,) = service.replay(dataset_id, SRE)
    return service.incident(decision.incident_id)


# ---- scenario M: the revert worked, the failures did not stop ----

def test_m_records_cause_removed_and_symptom_persisting_as_two_events(replayed):
    incident = _opened(replayed, "advanced/M")

    types = [event.event_type for event in incident.events]
    assert types.index(h.CAUSE_REMOVAL_CHECKED) < types.index(h.SYMPTOM_CHECKED)
    removal, symptom = incident.cause_removal, incident.symptom
    assert removal["removed"] and removal["by"] != removal["cause"] and removal["synced_at"] > removal["removed_at"]
    assert removal["by_actor"] != removal["merged_by"]  # the bot authored the revert, a person merged it
    assert symptom["state"] == PERSISTS and symptom["failed_since"] > 0 and symptom["burn_now"] > symptom["threshold"]
    assert incident.two_part["verdict"] == "metastable"
    assert any(item["after_fix"] == 0 for item in incident.two_part["mechanism_after_fix"])  # the overflow stopped


def test_m_gets_a_held_load_shedding_step_not_another_roll_back(replayed):
    incident = _opened(replayed, "advanced/M")
    confirm_cause(replayed, incident.id)

    planned = replayed.propose_plan(incident.id, SRE)

    steps = {action["step"]: action for action in planned.plan["actions"]}
    assert SHED_LOAD in steps and ROLL_BACK not in steps and RETRY not in steps
    assert steps[SHED_LOAD]["gate"]["outcome"] == "held"
    assert planned.status is Status.AWAITING_APPROVAL  # waits for a person; no loop, no escalation by itself
    assert any("already removed" in note for note in planned.plan["notes"])


def test_a_direct_fix_that_gitops_puts_back_does_not_remove_the_cause(replayed):
    incident = _opened(replayed, "variant/gitops-flux-slow")

    assert incident.cause_removal["removed"] is False and incident.cause_removal["undone_by"]
    assert incident.two_part["verdict"] == "cause_present"
    confirm_cause(replayed, incident.id)
    assert ROLL_BACK in {action["step"] for action in replayed.propose_plan(incident.id, SRE).plan["actions"]}


def test_a_cause_nothing_undid_records_no_two_part_check_at_replay(replayed):
    incident = _opened(replayed, "advanced/I")

    assert incident.cause_removal is None and incident.symptom is None


def test_a_person_can_run_the_check_again_and_it_is_recorded_with_their_name(replayed):
    incident = _opened(replayed, "advanced/M")

    checked = replayed.check_cause_and_symptom(incident.id, SRE)

    latest = [event for event in checked.events if event.event_type == h.SYMPTOM_CHECKED][-1]
    assert latest.actor == SRE and len(checked.events) == len(incident.events) + 2


# ---- the two checks on their own ----

def _change(change_id, source, minutes, current=None, field=None, target=None, **details):
    return ChangeRecord(change_id, source, START + timedelta(minutes=minutes), "someone", target, field, None, current, "", details)


def test_a_revert_in_git_counts_only_once_a_controller_synced_it():
    revert = _change("c2abcdef", "git", 10, "200", CAUSE["fields"][0]["field"], CAUSE["object"], repo="infra/mesh")
    sync = _change("SYNC-1", "gitops", 12, "c2abcde", target="app/infra-mesh", event="sync")

    assert not find_removal(CAUSE, [revert]).removed
    removed = find_removal(CAUSE, [revert, sync])
    assert removed.removed and removed.synced_at == START + timedelta(minutes=12)


def _counts(bad_per_minute):
    minutes = len(bad_per_minute)
    return MinuteCounts(None, (100.0,) * minutes, tuple(float(bad) for bad in bad_per_minute), (False,) * minutes, 0, ())


def _symptom(bad_per_minute, hold_minutes=10):
    sli = next(item for item in CONFIG.counter_slos.slis if item.id == "payments-availability")
    return check_symptom(sli, _counts(bad_per_minute), CONFIG.counter_slos, START, 60, START + timedelta(minutes=5),
                         timedelta(minutes=5), timedelta(minutes=hold_minutes), 1.0)


def test_the_symptom_resolves_only_after_the_hold_period():
    failing_then_clean = [20] * 5 + [0] * 25

    assert _symptom(failing_then_clean).state == RESOLVED
    assert _symptom(failing_then_clean[:15]).state == HOLDING  # clean, but not for 10 minutes yet
    assert _symptom([20] * 30).state == PERSISTS


def test_a_scrape_gap_is_neither_a_recovery_nor_a_failure():
    counts = _counts([20] * 5 + [0] * 25)
    gap = MinuteCounts(None, counts.total, counts.bad, tuple(minute >= 25 for minute in range(30)), 0, ())
    sli = next(item for item in CONFIG.counter_slos.slis if item.id == "payments-availability")

    checked = check_symptom(sli, gap, CONFIG.counter_slos, START, 60, START + timedelta(minutes=5), timedelta(minutes=5), timedelta(minutes=10), 1.0)

    assert checked.state == NO_DATA and checked.minutes_held == 0
