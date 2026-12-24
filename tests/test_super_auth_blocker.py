"""Offline regression for Super Parrain authentication gates."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import bumper
from lib import super_parrain_schedule as schedule
from lib import write_status
from lib.super_parrain_bump_verify import recovery_authorized


def test_standard_context_uses_browser_defaults():
    browser = MagicMock(new_context=AsyncMock())
    asyncio.run(bumper.new_context(browser, standard=True))
    browser.new_context.assert_awaited_once_with(locale="fr-FR", timezone_id="Europe/Paris")


@pytest.mark.parametrize("stage", ["initial", "redirect", "response"])
def test_challenge_reports_zero_writes_and_does_not_repeat_or_leak_tokens(tmp_path, monkeypatch, stage):
    monkeypatch.chdir(tmp_path)
    page = MagicMock()
    ctx = MagicMock(new_page=AsyncMock(return_value=page), close=AsyncMock())
    page.close = AsyncMock()
    page.handlers = {}
    page.on.side_effect = lambda name, fn: page.handlers.setdefault(name, fn)
    base = bumper.CONFIG["super"]["url"]
    page.url = base + "/login"
    page.goto = AsyncMock(return_value=MagicMock(ok=True, status=200, headers={
        "cf-mitigated": "challenge"
    } if stage == "initial" else {}))
    async def submit(*_args, **_kwargs):
        if stage == "redirect":
            frame = page.main_frame
            frame.url = base + "/login_check?__cf_chl_rt_tk=CANARY_SECRET_TOKEN"
            page.handlers["framenavigated"](frame)
        if stage == "response":
            response = MagicMock()
            response.url = base + "/login_check"
            response.headers = {"cf-mitigated": "challenge"}
            response.request.is_navigation_request.return_value = True
            response.request.frame = page.main_frame
            page.handlers["response"](response)
    page.locator.return_value.first.click = AsyncMock(side_effect=submit)
    page.wait_for_url = AsyncMock(side_effect=TimeoutError("URL challenge token CANARY_SECRET_TOKEN"))
    nc = AsyncMock(return_value=ctx)
    fill = AsyncMock()
    dashboard = AsyncMock()
    notify = MagicMock()
    monkeypatch.setattr(bumper, "new_context", nc)
    monkeypatch.setattr(bumper, "robust_fill", fill)
    monkeypatch.setattr(bumper, "human_sleep", AsyncMock())
    monkeypatch.setattr("lib.auth_policy.detect_cloudflare_challenge", AsyncMock(return_value=False))
    monkeypatch.setattr("lib.super_parrain_bump_verify.dashboard_cards", dashboard)
    monkeypatch.setattr(bumper, "_notify", notify)
    with pytest.raises(bumper.NonRetryableError, match="cloudflare_turnstile_challenge") as exc:
        asyncio.run(bumper.run_super(MagicMock()))
    assert "CANARY_SECRET_TOKEN" not in str(exc.value)
    nc.assert_awaited_once()
    expected = 0 if stage == "initial" else 1
    assert page.locator.return_value.first.click.await_count == expected
    assert fill.await_count == expected * 2
    dashboard.assert_not_awaited()
    ctx.close.assert_awaited_once()
    report = json.loads((tmp_path / "data/captures/super-parrain-last-cycle.json").read_text())
    assert report["auth_block_reason"] == "cloudflare_turnstile_challenge"
    assert report["saves"] == report["bump_attempts"] == 0
    assert "CANARY_SECRET_TOKEN" not in json.dumps(report)
    assert not (tmp_path / "last_super_run.txt").exists()
    assert notify.call_count == 1
    assert notify.call_args.kwargs["platform"] == "super-parrain"


def test_external_blocker_cooldown_is_separate_from_last_success(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    last = tmp_path / "last.txt"
    last.write_text((now - timedelta(days=4)).isoformat())
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"version": 1, "platforms": {"super-parrain": {
        "status": "WRITE_VERIFIED", "last_operational_cycle": {
            "result": "AUTH_BLOCKED", "at": (now - timedelta(hours=2)).isoformat()
        }}}}))
    monkeypatch.setattr(schedule, "LAST_SUPER_RUN", last)
    monkeypatch.setattr(schedule, "PENDING_PATH", tmp_path / "pending.json")
    monkeypatch.setattr(schedule, "JITTER_PATH", tmp_path / "jitter.json")
    monkeypatch.setattr(write_status, "STATUS_PATH", status)
    monkeypatch.setattr(schedule, "super_parrain_runtime_mode", lambda: "NORMAL_BUMP")
    monkeypatch.setattr(schedule, "is_historical_bumper_authorized", lambda: True)
    d = schedule.decide_super_parrain_action()
    assert schedule.is_eligible()[0] is True  # successful bump remains overdue
    assert d["action"] == "wait" and d["reason"] == "auth_blocker_retry_cooldown"
    assert not d["run_bump"] and d["skip_bump"]
    assert d["hours_remaining"] > 21
    assert not recovery_authorized(d, {"SUPER_PARRAIN_RECOVERY": "1", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main"})
    blob = json.loads(status.read_text())
    blob["platforms"]["super-parrain"]["last_operational_cycle"]["at"] = (now - timedelta(hours=25)).isoformat()
    status.write_text(json.dumps(blob))
    assert schedule.decide_super_parrain_action()["action"] == "cycle"
    assert last.read_text() == (now - timedelta(days=4)).isoformat()


def test_slack_auth_blocker_opens_codes_without_false_done():
    from tools.notify_slack import build_payload
    payload = build_payload([{
        "level": "HUMAN_REQUIRED", "platform": "super-parrain",
        "event": "external_blocker", "action": "scheduled_bump",
        "result": "AUTH_BLOCKED", "block_reason": "cloudflare_turnstile_challenge",
    }], "C_TEST")
    buttons = [e for b in payload["blocks"] for e in b.get("elements", []) if e.get("type") == "button"]
    b = next(x for x in buttons if x.get("action_id") == "autofresh_open_super_parrain")
    assert b["url"] == "https://www.super-parrain.com/tableau-de-bord/codes-promo"
    assert not any(x.get("action_id") == "autofresh_confirm_write" for x in buttons)


def test_daily_dashboard_keeps_auth_blocker_red_even_with_a_retry_time():
    from tools.slack_daily_status import build_dashboard_data, build_payload
    now = datetime.now(timezone.utc)
    data = build_dashboard_data(now=now,
        schedule={"period_date": now.date().isoformat(), "slots": []},
        ledger={"site_completions": {}}, candidates=[],
        monitor_info={"health": "healthy"},
        super_info={"eligible": False, "last_at": (now-timedelta(days=4)).isoformat(),
                    "next_at": (now+timedelta(hours=22)).isoformat(),
                    "auth_block_reason": "cloudflare_turnstile_challenge"})
    assert data["super"]["health"] == "auth_blocked"
    assert data["action_required"] is True
    payload = build_payload(data, "C_TEST")
    assert "connexion bloquée" in str(payload["blocks"]).lower()
    assert "aucune remontée" in str(payload["blocks"]).lower()


def test_old_random_delay_cannot_push_the_daily_cycle_past_24_hours(tmp_path, monkeypatch):
    last = datetime(2026, 12, 20, 7, 52, 45, tzinfo=timezone.utc)
    last_file = tmp_path / "last.txt"
    last_file.write_text(last.isoformat())
    jitter_file = tmp_path / "jitter.json"
    jitter_file.write_text(json.dumps({"for_cycle_after":last.isoformat(),"jitter_minutes":180}))
    monkeypatch.setattr(schedule, "LAST_SUPER_RUN", last_file)
    monkeypatch.setattr(schedule, "JITTER_PATH", jitter_file)
    due = last + timedelta(hours=24)
    assert schedule.next_eligible_at() == due
    assert not schedule.is_eligible(due-timedelta(seconds=1))[0]
    assert schedule.is_eligible(due)[0]
    assert json.loads(jitter_file.read_text())["jitter_minutes"] == 180
