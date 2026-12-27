from __future__ import annotations

import json
import pytest
from datetime import datetime, timedelta, timezone

from tools.slack_daily_status import build_dashboard_data, build_payload, monitor_health
from tools.slack_daily_status import filter_actionable_candidates


def _state(now: datetime):
    schedule = {
        "period_date": now.date().isoformat(),
        "slots": [
            {"index": 0, "planned_at": "2026-09-15T08:00:00+00:00"},
            {"index": 1, "planned_at": "2026-09-15T17:00:00+00:00"},
            {"index": 2, "planned_at": "2026-09-15T20:00:00+00:00"},
        ],
    }
    ledger = {
        "site_completions": {
            "2026-09-15:0": ["code", "parrainage"],
            "2026-09-15:1": ["code", "parrainage"],
        }
    }
    return schedule, ledger


def test_dashboard_counts_due_successes_without_treating_future_slots_as_failures():
    now = datetime(2026, 9, 15, 18, 45, tzinfo=timezone.utc)
    schedule, ledger = _state(now)
    data = build_dashboard_data(
        now=now,
        schedule=schedule,
        ledger=ledger,
        candidates=[],
        monitor_info={"health": "healthy"},
        super_info={
            "eligible": False,
            "last_at": "2026-09-14T16:00:00+00:00",
            "next_at": "2026-09-15T19:00:00+00:00",
            "jitter_minutes": 180,
        },
    )
    assert data["sites"]["code"] == {
        "done_due": 2,
        "due": 2,
        "future": 1,
        "overdue_missing": 0,
    }
    assert data["sites"]["parrainage"]["done_due"] == 2
    assert data["action_required"] is False


def test_dashboard_flags_overdue_missing_site_completion():
    now = datetime(2026, 9, 15, 18, 45, tzinfo=timezone.utc)
    schedule, ledger = _state(now)
    ledger["site_completions"]["2026-09-15:1"] = ["parrainage"]
    data = build_dashboard_data(
        now=now,
        schedule=schedule,
        ledger=ledger,
        candidates=[],
        super_info={
            "eligible": False,
            "last_at": "2026-09-14T16:00:00+00:00",
            "next_at": "2026-09-15T19:00:00+00:00",
        },
    )
    assert data["sites"]["code"]["overdue_missing"] == 1
    assert data["sites"]["parrainage"]["overdue_missing"] == 0
    assert data["action_required"] is True


def test_daily_payload_is_click_first_and_has_referralcode_shortcut():
    now = datetime(2026, 9, 15, 18, 45, tzinfo=timezone.utc)
    schedule, ledger = _state(now)
    data = build_dashboard_data(
        now=now,
        schedule=schedule,
        ledger=ledger,
        candidates=[
            {"program": "igraal", "field": "referee_reward", "canonical": "5 €", "observed": "3 €"},
            {"program": "totalenergies", "field": "referee_reward", "canonical": "20 €", "observed": "50 €"},
        ],
        super_info={
            "eligible": True,
            "last_at": "2026-09-14T16:00:00+00:00",
            "next_at": "2026-09-15T18:30:00+00:00",
        },
    )
    payload = build_payload(data, "C_TEST")
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "Code-Parrainage" in dumped
    assert "Parrainage.co" in dumped
    assert "Super-Parrain" in dumped
    assert "ReferralCode.tv" in dumped
    assert "iGraal" not in dumped and "TotalEnergies" not in dumped

    actions = [
        e
        for b in payload["blocks"]
        if b.get("type") == "actions"
        for e in b.get("elements", [])
    ]
    ids = [a.get("action_id") for a in actions]
    assert "autofresh_open_rctv" in ids
    assert ids.count("autofresh_command") == 1
    assert ids.count("autofresh_command_menu") == 1
    manual = next(a for a in actions if a.get("action_id") == "autofresh_open_rctv")
    assert manual["url"].endswith("/my-account/?tab=listings")
    expected_shortcuts = {
        "autofresh_open_code_parrainage": "https://code-parrainage.net/login",
        "autofresh_open_referraldrop": "https://referraldrop.com/en/user/TheSuperPenguins",
        "autofresh_open_1parrainage": "https://www.1parrainage.com/espace_parrain/",
        "autofresh_open_super_parrain": "https://www.super-parrain.com/users/adrien-b-8",
        "autofresh_open_parrainage_co": "https://parrainage.co/account/offers",
        "autofresh_open_referralcodes": "https://referralcodes.com/profile",
    }
    for action_id, url in expected_shortcuts.items():
        shortcut = next(a for a in actions if a.get("action_id") == action_id)
        assert shortcut["url"] == url
        assert shortcut["text"]["text"] in {"ReferralDrop", "1Parrainage", "Super-Parrain", "Parrainage.co", "ReferralCodes", "Code parrainage"}
        assert "value" not in shortcut
    assert len(expected_shortcuts) == 6
    code_shortcut = next(a for a in actions if a.get("action_id") == "autofresh_open_code_parrainage")
    assert code_shortcut["text"]["text"] == "Code parrainage"
    assert ids.count("autofresh_open_code_parrainage") == 1
    for block in payload["blocks"]:
        if block.get("type") == "actions":
            assert len(block["elements"]) <= 5
    commands = [
        json.loads(a["value"])["command"]
        for a in actions
        if a.get("action_id") == "autofresh_command"
    ]
    assert commands == ["Autofresh bump"]
    assert len([b for b in payload["blocks"] if b.get("type") == "actions"]) == 2
    assert not any(a["text"]["text"].startswith("Voir iGraal") for a in actions)
    assert not any(a["text"]["text"].startswith("Voir TotalEnergies") for a in actions)
    assert "signalements non confirmé" not in dumped
    assert len(data["candidates"]) == 2
    assert "iGraal — gain filleul" not in dumped
    assert "TotalEnergies — gain filleul" not in dumped

    for block in payload["blocks"]:
        if block.get("type") != "actions":
            continue
        block_ids = [e.get("action_id") for e in block.get("elements", [])]
        assert len(block_ids) == len(set(block_ids))


def test_unconfirmed_public_offer_does_not_create_urgent_button():
    now = datetime(2026, 9, 15, 18, 45, tzinfo=timezone.utc)
    schedule, ledger = _state(now)
    data = build_dashboard_data(
        now=now,
        schedule=schedule,
        ledger=ledger,
        candidates=[{"program": "nrjmobile", "field": "referee_reward", "canonical": "10 €", "observed": "4,99 €"}],
        super_info={"eligible": False, "last_at": now.isoformat(), "next_at": now.isoformat()},
        monitor_info={"health": "healthy"},
    )
    # Public observation is not proof that the member listing needs editing.
    assert data["action_required"] is False
    payload = build_payload(data, "C_TEST")
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "NRJ Mobile — gain filleul" not in dumped
    assert "Voir NRJ Mobile" not in dumped
    assert "signalement non confirmé" not in dumped
    assert len(data["candidates"]) == 1
    assert "en retard" not in dumped


def test_super_parrain_long_overdue_becomes_actionable():
    now = datetime(2026, 9, 15, 18, 45, tzinfo=timezone.utc)
    schedule, ledger = _state(now)
    data = build_dashboard_data(
        now=now,
        schedule=schedule,
        ledger=ledger,
        candidates=[],
        super_info={
            "eligible": True,
            "last_at": "2026-09-13T12:00:00+00:00",
            "next_at": "2026-09-15T10:00:00+00:00",
        },
    )
    assert data["super"]["health"] == "late"
    assert data["action_required"] is True


def _monitor_fixture():
    now = datetime(2026, 10, 7, 18, 45, tzinfo=timezone.utc)
    report = {"generated_at": "2026-10-07T08:20:00Z", "run_id": "42", "by_status": {"ERROR": 0}}
    batch = {"run_id": "42", "ok": True, "failed_writes": 0}
    run = {"id": 42, "created_at": "2026-10-07T08:17:00Z", "status": "completed", "conclusion": "success"}
    return now, report, batch, run


def test_fresh_successful_monitor_can_report_no_pending_changes():
    now, report, batch, run = _monitor_fixture()
    health = monitor_health(now, report, batch, run)
    assert health["health"] == "healthy"
    payload = build_payload({"generated_at": now.isoformat(), "monitor": health}, "C_TEST")
    assert "*Offres*" not in json.dumps(payload, ensure_ascii=False)


def test_failed_writers_and_failed_workflow_never_show_stale_no_changes():
    now, report, batch, run = _monitor_fixture()
    batch.update(ok=False, failed_writes=6)
    run["conclusion"] = "failure"
    health = monitor_health(now, report, batch, run)
    text = json.dumps(build_payload({"monitor": health}, "C_TEST"), ensure_ascii=False)
    assert "6 mises à jour en échec" not in text
    assert health["failed_writes"] == 6
    assert "aucun changement confirmé en attente" not in text
    assert "Rien d'urgent" not in text


def test_fresh_workflow_does_not_make_old_observations_healthy():
    now, report, batch, run = _monitor_fixture()
    report["generated_at"] = "2026-09-21T08:20:00Z"
    report["run_id"] = "old"
    health = monitor_health(now, report, batch, run)
    assert health["health"] == "degraded"
    assert any("périmées" in reason for reason in health["reasons"])
    assert any("non persistées" in reason for reason in health["reasons"])


def test_missing_health_api_or_batch_fails_closed():
    now, report, batch, run = _monitor_fixture()
    for missing in [monitor_health(now, report, batch, None), monitor_health(now, report, {}, run)]:
        assert missing["health"] == "degraded"
    assert monitor_health(now, {}, {}, None)["health"] == "degraded"
@pytest.mark.parametrize("platform", [None, "super-parrain"])
def test_operator_locked_public_observation_is_not_an_actionable_replacement(tmp_path, monkeypatch, platform):
    from lib import operator_overrides
    store = operator_overrides.OperatorOverrideStore(tmp_path / "overrides.json")
    store.upsert("igraal", "referee_reward", "3 €", platform=platform)
    monkeypatch.setattr(operator_overrides, "OperatorOverrideStore", lambda: store)
    candidate = {"program": "igraal", "field": "referee_reward", "canonical": "3 €", "observed": "15 €"}
    assert filter_actionable_candidates([candidate]) == []
    assert store.load()[0].value == "3 €"
    assert candidate["observed"] == "15 €"


def test_unlocked_unreconciled_observation_stays_actionable(tmp_path, monkeypatch):
    from lib import operator_overrides
    store = operator_overrides.OperatorOverrideStore(tmp_path / "overrides.json")
    monkeypatch.setattr(operator_overrides, "OperatorOverrideStore", lambda: store)
    monkeypatch.setattr(operator_overrides, "load_accepted_monitor_fields", lambda: {})
    candidate = {"program": "igraal", "field": "referee_reward", "canonical": "3 €", "observed": "15 €"}
    assert filter_actionable_candidates([candidate]) == [candidate]



def test_daily_script_starts_as_plain_python_from_repo_root(tmp_path):
    """Regression: GitHub invokes python tools/slack_daily_status.py, not -m."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    project = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.pop("GITHUB_TOKEN", None)
    env.pop("GITHUB_REPOSITORY", None)
    env["AUTOFRESH_SLACK_CHANNEL"] = ""
    run = subprocess.run(
        [sys.executable, "tools/slack_daily_status.py", "--dry-run"],
        cwd=project, env=env, capture_output=True, text=True, timeout=20,
    )
    assert run.returncode == 0, run.stderr[-1200:]
    assert "AutoFresh" in run.stdout



def test_antibot_sources_are_visible_as_partial_not_actionable_emergency():
    now, report, batch, run = _monitor_fixture()
    report["by_status"]["ERROR"] = 4
    report["by_failure_code"] = {"403_ANTIBOT": 4}
    batch["reason"] = "no_verified_candidate"
    health = monitor_health(now, report, batch, run)
    assert health["health"] == "partial"
    assert any("anti-bot 403" in reason for reason in health["reasons"])

    data = build_dashboard_data(
        now=now,
        schedule={"period_date": now.date().isoformat(), "slots": [{
            "index": 0,
            "planned_at": (now + timedelta(hours=2)).isoformat(),
            "status": "planned",
        }]},
        ledger={"site_completions": {}},
        candidates=[],
        super_info={
            "eligible": False,
            "last_at": now.isoformat(),
            "next_at": (now + timedelta(hours=1)).isoformat(),
        },
        monitor_info=health,
    )
    assert data["action_required"] is False
    text = json.dumps(build_payload(data, "C_TEST"), ensure_ascii=False)
    assert "4 sources non vérifiées" not in text
    assert health["source_errors"] == 4
    assert "anti-bot 403" not in text
    assert "Vérifier le suivi AutoFresh" not in text


def test_unexpected_monitor_error_remains_actionable_and_degraded():
    now, report, batch, run = _monitor_fixture()
    report["by_status"]["ERROR"] = 4
    report["by_failure_code"] = {"403_ANTIBOT": 3, "FETCH_ERROR": 1}
    health = monitor_health(now, report, batch, run)
    assert health["health"] == "degraded"
    assert "4 source(s) en échec" in " ".join(health["reasons"])



def test_stale_yesterday_schedule_never_reports_green_zero_of_zero():
    now = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
    data = build_dashboard_data(
        now=now,
        schedule={"period_date": "2026-12-01", "slots": []},
        ledger={"site_completions": {}},
        candidates=[],
        super_info={
            "eligible": False,
            "last_at": now.isoformat(),
            "next_at": (now + timedelta(hours=3)).isoformat(),
        },
        monitor_info={"health": "healthy"},
    )
    assert data["schedule_missing"] is True
    assert data["action_required"] is True
    text = json.dumps(build_payload(data, "C_TEST"), ensure_ascii=False)
    assert "planning du jour absent" in text
    assert "0/0 créneaux dus réussis" not in text


def test_explicit_missed_backlog_slots_remain_visible_not_credited():
    now = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)
    period = now.date().isoformat()
    schedule = {
        "period_date": period,
        "slots": [
            {
                "index": 0, "planned_at": "2026-12-02T03:00:00+00:00",
                "status": "skipped_because_scheduler_was_offline",
            },
            {
                "index": 1, "planned_at": "2026-12-02T07:00:00+00:00",
                "status": "skipped_period_already_elapsed",
            },
            {
                "index": 2, "planned_at": "2026-12-02T15:00:00+00:00",
                "status": "dispatched",
            },
        ],
    }
    data = build_dashboard_data(
        now=now, schedule=schedule,
        ledger={"site_completions": {f"{period}:2": ["code", "parrainage"]}},
        candidates=[],
        super_info={"eligible": False, "last_at": now.isoformat()},
        monitor_info={"health": "healthy"},
    )
    assert data["skipped_slots"] == 2
    assert data["sites"]["code"]["done_due"] == 1
    assert data["action_required"] is True
    text = json.dumps(build_payload(data, "C_TEST"), ensure_ascii=False)
    assert "2 créneaux perdus" in text
    assert "1/3 confirmées" in text

def test_mobile_summary_is_compact_and_counts_confirmed_out_of_daily_total():
    data = {
        "generated_at": "2026-12-24T16:13:00Z",
        "total_slots": 5, "future_slots": 2, "next_slot": "2026-12-24T17:05:00Z",
        "sites": {"code": {"done_due": 3, "due": 3, "future": 2},
                  "parrainage": {"done_due": 0, "due": 3, "future": 2,
                                 "unconfirmed_due": 3, "overdue_missing": 3}},
        "super": {"health": "paused"},
        "monitor": {"health": "degraded", "source_errors": 5, "failed_writes": 0,
                    "reasons": ["long technical details"], "run_url": "https://github.com/x/y/actions/runs/1"},
        "candidates": [{"program": "nrjmobile"}], "action_required": True,
    }
    payload = build_payload(data, "C_TEST")
    body = "\n".join(b["text"]["text"] for b in payload["blocks"] if b["type"] == "section")
    assert len(body) < 340
    assert "3/5" in body and "0/5" not in body and "quota non vérifié" in body
    assert "3 non confirm\u00e9es" in body
    assert "18:05" in body and "2 restantes" in body
    assert "Super-Parrain" not in body and "en pause" not in body
    assert "Super-Parrain" not in payload["text"]
    assert any(e.get("action_id") == "autofresh_open_super_parrain" for b in payload["blocks"] if b["type"] == "actions" for e in b["elements"])
    assert "*Offres*" not in body and "*Offres*" not in payload["text"]
    assert "5 sources" not in body and "1 signalement non confirm\u00e9" not in body
    assert data["monitor"]["source_errors"] == 5 and len(data["candidates"]) == 1
    assert len(body.splitlines()) == 3
    assert "long technical details" not in body
    assert "Turnstile" not in body
    assert "pas de relance" not in body
    assert "3/5" in payload["text"]
    assert "\n" in payload["text"] and r"\n" not in payload["text"]

# The daily report is allowed only after the scheduled site-access window.
# Dry runs remain available for daytime diagnostics.
@pytest.mark.parametrize("stamp", [
    "2026-12-25T23:15:00+00:00",  # 00:15 Paris, next date
    "2026-12-25T17:45:00+00:00",  # daytime
    "2026-07-25T21:51:59+00:00",  # 23:51:59 summer
])
def test_daily_main_never_posts_outside_end_of_day(monkeypatch, tmp_path, stamp):
    from tools import slack_daily_status as daily
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(stamp).astimezone(tz)
    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily, "runtime_data", lambda *a, **k: pytest.fail("read outside end-of-day window"))
    monkeypatch.setattr(daily, "CAPTURE_PATH", tmp_path / "capture.json")
    assert daily.main([]) == 0
    receipt = json.loads(daily.CAPTURE_PATH.read_text())["delivery"]
    assert receipt["status"] == "skipped_outside_window"
    assert receipt["period_date"] == datetime.fromisoformat(stamp).astimezone(daily.PARIS).date().isoformat()


@pytest.mark.parametrize("stamp", [
    "2026-12-25T22:52:00+00:00",  # winter
    "2026-07-25T21:52:00+00:00",  # summer
])
def test_daily_main_sends_in_paris_window(monkeypatch, tmp_path, stamp):
    from tools import slack_daily_status as daily
    now = datetime.fromisoformat(stamp)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily, "CAPTURE_PATH", tmp_path / "capture.json")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    monkeypatch.setenv("AUTOFRESH_SLACK_CHANNEL", "C_TEST")
    monkeypatch.setattr(daily, "runtime_data", lambda *a, **k: {"generated_at": now.isoformat(), "super": {"health": "paused"}})
    sent = []
    monkeypatch.setattr(daily, "deliver", lambda payload, token: sent.append(payload) or "confirmed")
    assert daily.main([]) == 0
    assert len(sent) == 1
    assert "AutoFresh" in sent[0]["text"]
    capture = json.loads(daily.CAPTURE_PATH.read_text())
    assert capture["delivery"]["status"] == "confirmed"
    assert capture["payload"] == sent[0]


def test_daily_main_does_not_send_if_midnight_passed_during_build(monkeypatch, tmp_path):
    from tools import slack_daily_status as daily
    initial = datetime.fromisoformat("2026-12-25T22:58:00+00:00")
    after = datetime.fromisoformat("2026-12-25T23:00:00+00:00")
    moments = iter([initial, after, after])
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(moments, after).astimezone(tz)
    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily, "CAPTURE_PATH", tmp_path / "capture.json")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    monkeypatch.setenv("AUTOFRESH_SLACK_CHANNEL", "C_TEST")
    monkeypatch.setattr(daily, "runtime_data", lambda *a, **k: {"generated_at": initial.isoformat()})
    monkeypatch.setattr(daily, "deliver", lambda *a: pytest.fail("sent after Paris midnight"))
    assert daily.main([]) == 0
    assert json.loads(daily.CAPTURE_PATH.read_text())["delivery"]["status"] == "skipped_window_closed"


@pytest.mark.parametrize("outcome", ["rejected", "unconfirmed"])
def test_failed_daily_delivery_is_not_reported_confirmed(monkeypatch, tmp_path, outcome):
    from tools import slack_daily_status as daily
    now = datetime.fromisoformat("2026-12-25T22:52:00+00:00")
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily, "CAPTURE_PATH", tmp_path / "capture.json")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    monkeypatch.setenv("AUTOFRESH_SLACK_CHANNEL", "C_TEST")
    monkeypatch.setattr(daily, "runtime_data", lambda *a, **k: {"generated_at": now.isoformat()})
    calls = []
    def deliver(payload, token):
        calls.append(payload)
        # A crash during the request cannot leave a confirmed receipt.
        assert json.loads(daily.CAPTURE_PATH.read_text())["delivery"]["status"] == "attempt_unconfirmed"
        return outcome
    monkeypatch.setattr(daily, "deliver", deliver)
    assert daily.main([]) == 1
    assert len(calls) == 1
    assert json.loads(daily.CAPTURE_PATH.read_text())["delivery"]["status"] == outcome


@pytest.mark.parametrize("body,outcome", [
    (b'{"ok":true}', "confirmed"),
    (b'{"ok":false,"error":"not_in_channel"}', "rejected"),
    (b'invalid', "unconfirmed"),
    (b'{}', "unconfirmed"),
    (b'[]', "unconfirmed"),
])
def test_daily_transport_classifies_slack_ack(monkeypatch, body, outcome):
    from tools import slack_daily_status as daily
    from io import BytesIO
    monkeypatch.setattr(daily.urllib.request, "urlopen", lambda *a, **k: BytesIO(body))
    assert daily.deliver({"channel": "synthetic"}, "test-token") == outcome


def test_daily_transport_uncertain_does_not_retry(monkeypatch):
    from tools import slack_daily_status as daily
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        raise TimeoutError("synthetic transport timeout")
    monkeypatch.setattr(daily.urllib.request, "urlopen", fail)
    assert daily.deliver({"channel":"synthetic"}, "test-token") == "unconfirmed"
    assert calls == [1]


@pytest.mark.parametrize("failure", ["configuration_missing", "preparation_failed"])
def test_daily_pre_send_failures_have_receipts(monkeypatch, tmp_path, failure):
    from tools import slack_daily_status as daily
    now = datetime.fromisoformat("2026-12-25T22:52:00+00:00")
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily, "CAPTURE_PATH", tmp_path / "capture.json")
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("AUTOFRESH_SLACK_CHANNEL", raising=False)
    monkeypatch.setattr(daily, "deliver", lambda *a: pytest.fail("unexpected send"))
    if failure == "preparation_failed":
        def fail(*args):
            raise RuntimeError("synthetic preparation failure")
        monkeypatch.setattr(daily, "runtime_data", fail)
        with pytest.raises(RuntimeError, match="synthetic preparation failure"):
            daily.main([])
    else:
        monkeypatch.setattr(daily, "runtime_data", lambda *a: {"generated_at": now.isoformat()})
        assert daily.main([]) == 1
    assert json.loads(daily.CAPTURE_PATH.read_text())["delivery"]["status"] == failure


def test_daily_dry_run_never_overwrites_capture_or_delivers(monkeypatch, tmp_path):
    from tools import slack_daily_status as daily
    capture = tmp_path / "capture.json"
    capture.write_text("unchanged")
    monkeypatch.setattr(daily, "CAPTURE_PATH", capture)
    monkeypatch.setattr(daily, "runtime_data", lambda *a: {})
    monkeypatch.setattr(daily, "deliver", lambda *a: pytest.fail("dry-run send"))
    assert daily.main(["--dry-run"]) == 0
    assert capture.read_text() == "unchanged"


# Wake earlier than the delivery time; do not capture stale ledger data or
# send after midnight even if the scheduler or runner is delayed.
@pytest.mark.parametrize("stamp,expected", [
    ("2026-12-25T22:43:00+00:00", 540),
    ("2026-07-25T21:50:00+00:00", 120),
    ("2026-12-25T22:52:00+00:00", 0),
    ("2026-12-25T22:59:29+00:00", 0),
    ("2026-12-25T22:59:30+00:00", None),
    ("2026-12-25T23:00:00+00:00", None),
    ("2026-12-25T21:50:00+00:00", None),
])
def test_report_wait_bounds(stamp, expected):
    from tools.wait_slack_report import seconds_until_window
    assert seconds_until_window(datetime.fromisoformat(stamp)) == expected


def test_report_wait_rechecks_deadline_after_sleep():
    from tools.wait_slack_report import wait_for_window
    t0 = datetime.fromisoformat("2026-12-25T22:43:00+00:00")
    t1 = datetime.fromisoformat("2026-12-25T23:00:00+00:00")
    times = iter([t0, t1])
    waits = []
    assert wait_for_window(lambda: next(times), waits.append) is None
    assert waits == [540]


def test_report_wait_returns_the_paris_period_only_inside_delivery_window():
    from tools.wait_slack_report import wait_for_window
    t0 = datetime.fromisoformat("2026-07-25T21:43:00+00:00")
    t1 = datetime.fromisoformat("2026-07-25T21:52:00+00:00")
    times = iter([t0, t1])
    waits = []
    assert wait_for_window(lambda: next(times), waits.append) == "2026-07-25"
    assert waits == [540]
