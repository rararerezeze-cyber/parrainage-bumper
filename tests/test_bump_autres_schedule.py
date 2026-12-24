"""Tests for lib.bump_autres_schedule -- persisted, randomized 5-slots-
per-24h scheduling for bump_autres.yml. Pure functions + file I/O against
a monkeypatched SCHEDULE_PATH (never the real repo file). Network
functions (dispatch_workflow/fetch_last_run) are simple, well-understood
GitHub API calls exercised live by tools/bump_autres_scheduler.py, not
mocked here.
"""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta, timezone

import pytest

import lib.bump_autres_schedule as sched


@pytest.fixture(autouse=True)
def _isolate_schedule_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sched, "SCHEDULE_PATH", tmp_path / "bump-autres-schedule.json")
    monkeypatch.setattr(sched, "LEDGER_PATH", tmp_path / "bump-autres-dispatch-ledger.json")


MIDNIGHT = datetime(2026, 8, 31, 0, 0, 0, tzinfo=timezone.utc)


# --- generate_slots -------------------------------------------------------

def test_exactly_five_slots_generated_at_midnight():
    slots = sched.generate_slots(date(2026, 8, 31), now=MIDNIGHT, rng=random.Random(1))
    assert len(slots) == sched.SLOTS_PER_DAY == 5
    assert [s["status"] for s in slots] == ["planned"] * 5


def test_slots_are_unique_times():
    slots = sched.generate_slots(date(2026, 8, 31), now=MIDNIGHT, rng=random.Random(1))
    times = [s["planned_at"] for s in slots]
    assert len(set(times)) == 5


def test_all_slots_fall_within_the_target_paris_day():
    day = date(2026, 8, 31)
    slots = sched.generate_slots(day, now=MIDNIGHT, rng=random.Random(1))
    start, end = sched._day_bounds(day)
    for s in slots:
        dt = datetime.fromisoformat(s["planned_at"])
        assert start <= dt < end


def test_reasonable_spread_minimum_gap_guaranteed_by_bucket_margins():
    """The bucket-margin design guarantees a minimum gap of
    2*BUCKET_MARGIN_MINUTES between any two slots (worst case: one at the
    tail of a bucket, the next at the head of the following bucket) --
    assert the actual guarantee, across many seeds, not an aspirational
    bound the mechanism doesn't actually enforce."""
    min_guaranteed_minutes = 2 * sched.BUCKET_MARGIN_MINUTES
    for seed in range(50):
        slots = sched.generate_slots(date(2026, 8, 31), now=MIDNIGHT, rng=random.Random(seed))
        times = sorted(datetime.fromisoformat(s["planned_at"]) for s in slots)
        gaps_minutes = [(b - a).total_seconds() / 60.0 for a, b in zip(times, times[1:])]
        assert all(g >= min_guaranteed_minutes - 0.01 for g in gaps_minutes), (seed, gaps_minutes)


def test_spread_is_not_a_fixed_pattern_average_gap_matches_even_division():
    """Sanity check on the mechanism itself: over many seeds, gaps should
    average out to roughly the safe quota window divided by five -- the
    distribution remains spread throughout the available part of the day."""
    all_gaps = []
    for seed in range(50):
        slots = sched.generate_slots(date(2026, 8, 31), now=MIDNIGHT, rng=random.Random(seed))
        times = sorted(datetime.fromisoformat(s["planned_at"]) for s in slots)
        all_gaps.extend((b - a).total_seconds() / 3600.0 for a, b in zip(times, times[1:]))
    avg_gap = sum(all_gaps) / len(all_gaps)
    expected = (sched._day_bounds(date(2026, 8, 31))[1] - MIDNIGHT.replace(hour=sched.QUOTA_WINDOW_START_UTC_HOUR)).total_seconds() / (3600 * sched.SLOTS_PER_DAY)
    assert expected - 0.6 <= avg_gap <= expected + 0.6, avg_gap


def test_slots_differ_between_two_simulated_periods():
    """No fixed daily pattern: different days (or different random
    streams) must not produce the same times."""
    slots_day1 = sched.generate_slots(date(2026, 8, 31), now=MIDNIGHT, rng=random.Random(1))
    slots_day2 = sched.generate_slots(
        date(2026, 9, 1),
        now=datetime(2026, 9, 1, 0, 0, 0, tzinfo=timezone.utc),
        rng=random.Random(2),
    )
    times1 = {s["planned_at"][11:16] for s in slots_day1}  # HH:MM only
    times2 = {s["planned_at"][11:16] for s in slots_day2}
    assert times1 != times2


def test_late_in_day_generation_only_covers_remaining_buckets():
    """Real 2026-08-31 concern: generating a fresh schedule mid-afternoon
    must not retroactively plan (and then immediately treat as 'due')
    several already-elapsed buckets -- that would flood real site bumps.
    Already-elapsed buckets get skipped_period_already_elapsed instead."""
    late_now = datetime(2026, 8, 31, 22, 0, 0, tzinfo=timezone.utc)  # 22:00 UTC
    slots = sched.generate_slots(date(2026, 8, 31), now=late_now, rng=random.Random(1))
    planned = [s for s in slots if s["status"] == "planned"]
    skipped = [s for s in slots if s["status"] == "skipped_period_already_elapsed"]
    assert len(skipped) >= 3  # buckets 0-3 (0h-19.2h) are long gone by 22:00
    assert len(planned) <= 2
    for s in planned:
        assert datetime.fromisoformat(s["planned_at"]) >= late_now


def test_generation_exactly_at_bucket_tail_never_raises():
    """Degenerate case: `now` lands inside the last few minutes of a
    bucket (window_end <= window_start after the margin) -- must still
    produce a valid immediate slot, never crash or produce a negative
    span."""
    tail_now = datetime(2026, 8, 31, 4, 47, 55, tzinfo=timezone.utc)  # near end of bucket 0 (~4.8h)
    slots = sched.generate_slots(date(2026, 8, 31), now=tail_now, rng=random.Random(1))
    for s in slots:
        if s["status"] == "planned":
            dt = datetime.fromisoformat(s["planned_at"])
            assert dt >= tail_now


# --- ensure_schedule_for: persistence / no reroll --------------------------

def test_persists_after_restart_same_period_returns_identical_slots():
    """Simulates a process restart: a second, independent call for the
    same Paris day must return byte-identical planned_at values -- never a
    reroll."""
    first = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    # New RNG instance (simulating a fresh process) -- must be irrelevant
    # once a period already has a persisted schedule.
    second = sched.ensure_schedule_for(
        MIDNIGHT + timedelta(hours=3), rng=random.Random(999)
    )
    assert first["slots"] == second["slots"]
    assert first["period_date"] == second["period_date"]


def test_new_period_after_midnight_generates_a_fresh_schedule():
    day1 = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    day2_now = datetime(2026, 9, 1, 0, 5, 0, tzinfo=timezone.utc)
    day2 = sched.ensure_schedule_for(day2_now, rng=random.Random(1))
    assert day1["period_date"] != day2["period_date"]
    assert day2["period_date"] == "2026-09-01"


def test_stale_prior_day_slots_never_leak_into_a_new_periods_due_list():
    """Midnight crossing: any slot left 'planned' from a prior day (e.g. a
    catastrophic multi-day scheduler outage) must not silently appear in
    the NEW day's due list -- a fresh ensure_schedule_for() replaces the
    whole schedule object, not merges into it."""
    sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    next_day_now = datetime(2026, 9, 1, 0, 1, 0, tzinfo=timezone.utc)
    new_schedule = sched.ensure_schedule_for(next_day_now, rng=random.Random(1))
    assert new_schedule["period_date"] == "2026-09-01"
    for s in new_schedule["slots"]:
        assert datetime.fromisoformat(s["planned_at"]) >= datetime(2026, 9, 1, tzinfo=timezone.utc)


# --- due_undispatched_slots / mark_dispatched: catch-up + no double-dispatch

def test_missed_slot_is_due_before_the_paris_cutoff():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    much_later = MIDNIGHT + timedelta(hours=20, minutes=45)
    due = sched.due_undispatched_slots(schedule, much_later)
    # every slot whose time has passed before cutoff is due -- a slot missed
    # by hours is caught exactly like one missed by seconds.
    assert len(due) == sum(
        1 for s in schedule["slots"]
        if s["status"] == "planned" and datetime.fromisoformat(s["planned_at"]) <= much_later
    )
    assert len(due) >= 1


def test_marking_dispatched_removes_it_from_the_due_list():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    later = MIDNIGHT + timedelta(hours=20, minutes=45)
    due = sched.due_undispatched_slots(schedule, later)
    assert due
    slot = due[0]
    schedule = sched.mark_dispatched(schedule, slot["index"], now=later)
    due_again = sched.due_undispatched_slots(schedule, later)
    assert slot["index"] not in {s["index"] for s in due_again}


def test_double_poll_of_the_same_slot_dispatches_only_once():
    """The core anti-double-dispatch guarantee: two polls landing close
    together (or a re-run against the same persisted state) must not both
    treat the same slot as due once the first has marked it dispatched."""
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    now = MIDNIGHT + timedelta(hours=20, minutes=45)
    due_first_poll = sched.due_undispatched_slots(schedule, now)
    assert due_first_poll
    for slot in due_first_poll:
        schedule = sched.mark_dispatched(schedule, slot["index"], now=now)
    # Second poll, same schedule object (as if reloaded from disk), same "now"
    due_second_poll = sched.due_undispatched_slots(schedule, now)
    assert due_second_poll == []


def test_catchup_flag_set_only_when_dispatched_meaningfully_late():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    slot = schedule["slots"][0]
    planned_at = datetime.fromisoformat(slot["planned_at"])

    on_time = planned_at + timedelta(minutes=1)
    s1 = sched.mark_dispatched({"slots": [dict(slot)]}, slot["index"], now=on_time)
    assert s1["slots"][0]["catchup"] is False

    late = planned_at + timedelta(minutes=sched.CATCHUP_TOLERANCE_MINUTES + 5)
    s2 = sched.mark_dispatched({"slots": [dict(slot)]}, slot["index"], now=late)
    assert s2["slots"][0]["catchup"] is True


def test_no_due_slots_when_all_are_in_the_future():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    assert sched.due_undispatched_slots(schedule, MIDNIGHT) == []


# --- summarize / format_bump_status_fr -------------------------------------

def test_summarize_reports_planned_and_done_counts():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    now = MIDNIGHT + timedelta(hours=20, minutes=45)
    due = sched.due_undispatched_slots(schedule, now)
    for slot in due:
        schedule = sched.mark_dispatched(schedule, slot["index"], now=now)
    summary = sched.summarize(schedule, now=now)
    assert summary["cycles_planned"] == 5
    assert summary["cycles_done"] == len(due)


def test_summarize_next_planned_is_the_earliest_remaining_slot():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    summary = sched.summarize(schedule, now=MIDNIGHT)
    assert summary["next_planned_at"] == schedule["slots"][0]["planned_at"]


def test_format_bump_status_fr_never_claims_run_plus_five_hours():
    """The exact regression this session must not repeat: the previous
    (rejected) status text implied 'last run + 5h' cadence. The new
    format must be schedule-driven and never phrase it that way."""
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    summary = sched.summarize(schedule, now=MIDNIGHT)
    text = sched.format_bump_status_fr(summary, last_run=None)
    assert "planning aléatoire" in text or "aléatoire" in text
    assert "+5" not in text and "+ 5" not in text
    assert "cycles prévus" in text
    assert "cycles déclenchés" in text
    assert "pas une preuve de bump" in text


def test_format_bump_status_fr_surfaces_catchup_and_errors():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    now = MIDNIGHT + timedelta(hours=20, minutes=45)
    due = sched.due_undispatched_slots(schedule, now)
    for slot in due:
        schedule = sched.mark_dispatched(schedule, slot["index"], now=now)
    summary = sched.summarize(schedule, now=now)
    text = sched.format_bump_status_fr(summary, last_run={"conclusion": "failure"})
    assert "rattrapage : oui" in text or "rattrapage : non" in text
    assert "erreur" in text.lower()


# --- timezone independence (UTC only, no Europe/Paris local logic) --------

def test_everything_is_timezone_aware_utc_never_naive():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    for s in schedule["slots"]:
        if s["planned_at"]:
            dt = datetime.fromisoformat(s["planned_at"])
            assert dt.tzinfo is not None
            assert dt.utcoffset() == timedelta(0)


# --- exactly-once dispatch ledger (2026-08-31 crash-window fix) -----------


def test_slot_id_is_deterministic_and_derived_from_persisted_data_only():
    """No new randomness/timing: purely a function of already-persisted
    period_date + index."""
    assert sched.slot_id("2026-08-31", 2) == "2026-08-31:2"
    assert sched.slot_id("2026-08-31", 2) == sched.slot_id("2026-08-31", 2)
    assert sched.slot_id("2026-08-31", 2) != sched.slot_id("2026-08-31", 3)
    assert sched.slot_id("2026-08-31", 2) != sched.slot_id("2026-09-01", 2)


def test_slot_not_processed_by_default():
    assert sched.is_slot_already_processed("2026-08-31:2") is False


def test_empty_slot_id_is_never_considered_processed():
    """Manual/test dispatches carry no slot_id and must never be treated
    as ledger hits."""
    assert sched.is_slot_already_processed("") is False
    assert sched.is_slot_already_processed(None) is False


def test_record_then_check_round_trips():
    sid = "2026-08-31:2"
    assert sched.is_slot_already_processed(sid) is False
    sched.record_slot_processed(sid)
    assert sched.is_slot_already_processed(sid) is True


def test_recording_the_same_slot_twice_is_idempotent_no_duplicate_entries():
    sid = "2026-08-31:2"
    sched.record_slot_processed(sid)
    sched.record_slot_processed(sid)
    data = sched._load_ledger()
    assert data["dispatched_slot_ids"].count(sid) == 1


def test_ledger_persists_across_reload_simulating_a_fresh_process():
    sid = "2026-08-31:2"
    sched.record_slot_processed(sid)
    # A second, independent check (as a fresh bump_autres.yml run would do)
    # must see the same durable state.
    assert sched.is_slot_already_processed(sid) is True


def test_ledger_is_bounded_oldest_entries_pruned():
    for i in range(sched.LEDGER_MAX_ENTRIES + 10):
        sched.record_slot_processed(f"2026-01-01:{i}")
    data = sched._load_ledger()
    assert len(data["dispatched_slot_ids"]) == sched.LEDGER_MAX_ENTRIES
    # newest entries survive, oldest pruned
    assert f"2026-01-01:{sched.LEDGER_MAX_ENTRIES + 9}" in data["dispatched_slot_ids"]
    assert "2026-01-01:0" not in data["dispatched_slot_ids"]


def test_corrupted_ledger_file_blocks_checks_and_recording(tmp_path):
    import pytest
    sched.LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    sched.LEDGER_PATH.write_text("not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="ledger"):
        sched.is_slot_already_processed("2026-08-31:2")
    with pytest.raises(RuntimeError, match="ledger"):
        sched.record_slot_processed("2026-08-31:2")
    assert sched.LEDGER_PATH.read_text(encoding="utf-8") == "not json"


def test_dispatch_workflow_includes_slot_id_as_workflow_input(monkeypatch):
    """The actual crash-window fix depends on this reaching GitHub as a
    real workflow_dispatch input -- assert the request body shape, not
    just that the function runs."""
    captured = {}

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=30):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    monkeypatch.setattr(sched.urllib.request, "urlopen", _fake_urlopen)
    sched.dispatch_workflow("fake-token", slot_id="2026-08-31:2")
    assert captured["body"]["inputs"] == {"slot_id": "2026-08-31:2"}


def test_dispatch_workflow_omits_inputs_when_no_slot_id(monkeypatch):
    captured = {}

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=30):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    monkeypatch.setattr(sched.urllib.request, "urlopen", _fake_urlopen)
    sched.dispatch_workflow("fake-token")
    assert "inputs" not in captured["body"]


def test_first_slot_attempt_targets_both_sites():
    assert sched.sites_for_slot_attempt("2026-08-31:0") == ["code", "parrainage"]


def test_partial_success_skips_completed_site_on_recovery():
    sid = "2026-08-31:0"
    sched.record_site_outcomes(
        sid,
        completed_sites=["parrainage"],
        retryable_sites=["code"],
    )
    assert sched.completed_sites_for_slot(sid) == {"parrainage"}
    assert sched.retryable_sites_for_slot(sid) == {"code"}
    assert sched.sites_for_slot_attempt(sid) == ["code"]
    assert sched.is_slot_already_processed(sid) is False


def test_full_site_completion_promotes_to_legacy_full_slot_guard():
    sid = "2026-08-31:0"
    sched.record_site_outcomes(
        sid,
        completed_sites=["parrainage"],
        retryable_sites=["code"],
    )
    sched.record_site_outcomes(
        sid,
        completed_sites=["code"],
        retryable_sites=[],
    )
    assert sched.completed_sites_for_slot(sid) == {"code", "parrainage"}
    assert sched.is_slot_already_processed(sid) is True
    assert sched.sites_for_slot_attempt(sid) == []


def test_unsafe_partial_failure_is_never_replayed_automatically():
    sid = "2026-08-31:0"
    sched.record_site_outcomes(
        sid,
        completed_sites=["parrainage"],
        retryable_sites=[],
    )
    assert sched.sites_for_slot_attempt(sid) == []


def test_retryable_incomplete_slot_gets_only_one_delayed_recovery():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    slot = schedule["slots"][0]
    planned = datetime.fromisoformat(slot["planned_at"])
    dispatched = planned + timedelta(minutes=1)
    schedule = sched.mark_dispatched(schedule, slot["index"], now=dispatched)
    sid = sched.slot_id(schedule["period_date"], slot["index"])
    sched.record_site_outcomes(
        sid,
        completed_sites=["parrainage"],
        retryable_sites=["code"],
    )

    too_early = dispatched + timedelta(minutes=sched.RECOVERY_DELAY_MINUTES - 1)
    assert sched.retryable_incomplete_slots(schedule, too_early) == []

    later = dispatched + timedelta(minutes=sched.RECOVERY_DELAY_MINUTES + 1)
    due = sched.retryable_incomplete_slots(schedule, later)
    assert [s["index"] for s in due] == [slot["index"]]

    schedule = sched.mark_recovery_dispatched(schedule, slot["index"], now=later)
    assert sched.retryable_incomplete_slots(
        schedule, later + timedelta(hours=1)
    ) == []


def test_summary_distinguishes_dispatch_from_real_per_site_completion():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    slot = schedule["slots"][0]
    when = datetime.fromisoformat(slot["planned_at"]) + timedelta(minutes=1)
    schedule = sched.mark_dispatched(schedule, slot["index"], now=when)
    sid = sched.slot_id(schedule["period_date"], slot["index"])
    sched.record_site_outcomes(
        sid,
        completed_sites=["parrainage"],
        retryable_sites=[],
    )
    summary = sched.summarize(schedule, now=when)
    assert summary["cycles_done"] == 1
    assert summary["cycles_completed"] == 0
    assert summary["partial_cycles"] == 1
    assert summary["per_site_completed"]["parrainage"] == 1
    assert summary["per_site_completed"]["code"] == 0


def test_outage_backlog_skips_old_slots_without_claiming_completed_bumps():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    now = MIDNIGHT + timedelta(hours=20, minutes=45)
    due = sched.due_undispatched_slots(schedule, now)
    assert len(due) >= 3

    schedule, skipped = sched.skip_overdue_backlog(schedule, now=now)
    assert skipped == [slot["index"] for slot in due[:-1]]
    remaining = sched.due_undispatched_slots(schedule, now)
    assert [s["index"] for s in remaining] == [due[-1]["index"]]
    for slot in schedule["slots"]:
        if slot["index"] in skipped:
            assert slot["status"] == sched.STATUS_SKIPPED_BACKLOG
            assert slot["skipped_at"] == now.isoformat()
            assert slot["dispatched_at"] is None
    assert not (set(skipped) & {slot["index"] for slot in remaining})


def test_single_due_slot_is_not_skipped_as_backlog():
    schedule = sched.ensure_schedule_for(MIDNIGHT, rng=random.Random(1))
    due_time = datetime.fromisoformat(schedule["slots"][0]["planned_at"]) + timedelta(minutes=1)
    schedule, skipped = sched.skip_overdue_backlog(schedule, now=due_time)
    assert skipped == []
    assert schedule["slots"][0]["status"] == "planned"


def test_scheduler_dispatches_only_one_latest_due_slot_after_long_outage(monkeypatch):
    from tools import bump_autres_scheduler as worker

    now = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", FrozenDateTime)
    schedule = {
        "version": 1, "period_date": now.date().isoformat(),
        "generated_at": now.isoformat(),
        "slots": [
            {
                "index": i,
                "planned_at": (now - timedelta(hours=6 - i)).isoformat(),
                "status": "planned", "dispatched_at": None, "catchup": False,
            }
            for i in range(3)
        ],
    }
    dispatched = []
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-no-network")
    monkeypatch.setattr(worker, "ensure_schedule_for", lambda _now: schedule)
    monkeypatch.setattr(worker, "dispatch_workflow", lambda _token, *, slot_id: dispatched.append(slot_id))
    monkeypatch.setattr(worker, "retryable_incomplete_slots", lambda _s, _n: [])
    monkeypatch.setattr(worker, "emit", lambda *_a, **_kw: None)

    assert worker.main() == 0
    assert dispatched == [f"{now.date().isoformat()}:2"]
    assert [s["status"] for s in schedule["slots"]] == [
        sched.STATUS_SKIPPED_BACKLOG, sched.STATUS_SKIPPED_BACKLOG, "dispatched"
    ]



def test_scheduler_safe_recovery_is_one_dispatch_per_poll(monkeypatch):
    from tools import bump_autres_scheduler as worker

    now = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", FrozenDateTime)
    slot_0 = {
        "index": 0, "planned_at": (now - timedelta(hours=5)).isoformat(),
        "status": "dispatched", "dispatched_at": (now - timedelta(hours=5)).isoformat(),
    }
    slot_1 = {
        "index": 1, "planned_at": (now - timedelta(hours=3)).isoformat(),
        "status": "dispatched", "dispatched_at": (now - timedelta(hours=3)).isoformat(),
    }
    schedule = {
        "version": 1, "period_date": now.date().isoformat(),
        "generated_at": now.isoformat(),
        "slots": [slot_0, slot_1],
    }
    calls = []
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-no-network")
    monkeypatch.setattr(worker, "ensure_schedule_for", lambda _now: schedule)
    monkeypatch.setattr(worker, "retryable_incomplete_slots", lambda _s, _n: [slot_0, slot_1])
    monkeypatch.setattr(worker, "dispatch_workflow", lambda _token, *, slot_id: calls.append(slot_id))
    monkeypatch.setattr(worker, "emit", lambda *_a, **_kw: None)

    assert worker.main() == 0
    assert calls == [f"{now.date().isoformat()}:0"]
    assert schedule["slots"][0]["recovery_count"] == 1
    assert schedule["slots"][1].get("recovery_count", 0) == 0


@pytest.mark.parametrize(("day", "hours"), [
    (date(2026, 12, 17), 24), (date(2026, 3, 29), 23),
    (date(2026, 10, 25), 25),
])
def test_local_day_has_five_slots_even_at_dst_transition(day, hours):
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Paris")
    start = datetime.combine(day, datetime.min.time(), tz).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tz).astimezone(timezone.utc)
    assert end - start == timedelta(hours=hours)
    schedule = sched.ensure_schedule_for(start, rng=random.Random(3))
    assert schedule["period_date"] == day.isoformat()
    times = [datetime.fromisoformat(s["planned_at"]) for s in schedule["slots"]]
    assert len(times) == 5 and times == sorted(times)
    assert all(start <= t < end - timedelta(minutes=45) for t in times)


def test_same_date_legacy_plan_and_dispatched_identity_are_preserved():
    now = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)
    saved = {"version": 1, "period_date": "2026-12-16", "slots": [
        {"index": 0, "planned_at": "2026-12-16T04:12:00+00:00",
         "status": "dispatched", "dispatched_at": "2026-12-16T04:20:00+00:00"}]}
    sched.save_schedule(saved)
    assert sched.ensure_schedule_for(now) == saved
    assert sched.due_undispatched_slots(saved, now) == []


def test_scheduled_run_cannot_start_late_or_after_local_rollover():
    assert sched.slot_can_start("2026-12-16:4", datetime(2026, 12, 16, 22, 29, tzinfo=timezone.utc))
    assert not sched.slot_can_start("2026-12-16:4", datetime(2026, 12, 16, 22, 30, tzinfo=timezone.utc))
    assert not sched.slot_can_start("2026-12-16:4", datetime(2026, 12, 16, 23, 1, tzinfo=timezone.utc))
    assert sched.slot_can_start("2026-12-17:0", datetime(2026, 12, 16, 23, 1, tzinfo=timezone.utc))


def test_late_poll_cannot_dispatch_or_recover_old_slots():
    schedule = {"period_date": "2026-12-16", "slots": [
        {"index": 0, "status": "planned", "planned_at": "2026-12-16T20:00:00+00:00"},
        {"index": 1, "status": "dispatched", "dispatched_at": "2026-12-16T20:00:00+00:00"},
    ]}
    sched.record_site_outcomes("2026-12-16:1", completed_sites=["code"], retryable_sites=["parrainage"])
    for now in [datetime(2026, 12, 16, 22, 15, tzinfo=timezone.utc),
                datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)]:
        assert sched.due_undispatched_slots(schedule, now) == []
        assert sched.retryable_incomplete_slots(schedule, now) == []
