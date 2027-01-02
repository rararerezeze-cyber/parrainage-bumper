from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from tools import post_slack_controls as panel
from tools import slack_daily_status as daily


def test_pinned_panel_is_the_same_nine_controls_without_a_duplicate_title():
    payload = panel.build_panel("C_TEST")
    assert payload["text"] == "AutoFresh"  # accessibility fallback, not rendered in blocks
    assert [b["type"] for b in payload["blocks"]] == ["actions", "actions", "actions"]
    original = [e for b in daily.build_payload({}, "C_TEST")["blocks"]
                if b["type"] == "actions" for e in b["elements"]]
    ordered = [e for b in payload["blocks"] for e in b["elements"]]
    expected_order = [original[i] for i in (1, 6, 7, 3, 5, 4, 8, 0, 2)]
    assert [e["text"]["text"] for e in ordered] == [
        "ReferralCode.tv", "Super-Parrain", "Parrainage.co",
        "Code parrainage", "1Parrainage", "ReferralDrop",
        "ReferralCodes", "Remontées", "Commandes",
    ]
    # Only presentation changes: URLs, action IDs, values and any confirmations stay exact.
    def behavior(element):
        return {k: v for k, v in element.items() if k not in {"text", "style"}}
    assert [behavior(e) for e in ordered] == [behavior(e) for e in expected_order]
    assert ordered[0]["style"] == "primary"
    assert ordered[6]["style"] == "danger"  # red native Slack visual accent, still a link
    assert all("style" not in e for i, e in enumerate(ordered) if i not in (0, 6))
    assert [len(b["elements"]) for b in payload["blocks"]] == [2, 5, 2]
    assert all(len(b["elements"]) <= 5 for b in payload["blocks"])
    assert payload["unfurl_links"] is False
    assert payload["unfurl_media"] is False


def test_refresh_already_pinned_panel_can_edit_only_without_pin_or_post(monkeypatch):
    calls = []
    def api(method, params, token):
        calls.append(method)
        return {"ok": True, "channel": "C_TEST", "ts": "1234567890.123456"}
    monkeypatch.setattr(panel, "slack_api", api)
    assert panel.refresh_panel("C_TEST", "1234567890.123456", "test-token", pin=False) == "edited"
    assert calls == ["chat.update"]


@pytest.mark.parametrize("pin_response", [{"ok": True}, {"ok": False, "error": "already_pinned"}])
def test_refresh_edits_and_pins_exact_existing_message_never_posts(monkeypatch, pin_response):
    calls = []
    def api(method, params, token):
        calls.append((method, params))
        if method == "chat.update":
            return {"ok": True, "channel": "C_TEST", "ts": "1234567890.123456"}
        assert method == "pins.add"
        return pin_response
    monkeypatch.setattr(panel, "slack_api", api)
    assert panel.refresh_panel("C_TEST", "1234567890.123456", "test-token") == "pinned"
    assert [method for method, _ in calls] == ["chat.update", "pins.add"]
    assert calls[0][1]["ts"] == "1234567890.123456"
    assert calls[0][1]["channel"] == "C_TEST"
    assert calls[0][1]["text"] == "AutoFresh"
    assert calls[1][1] == {"channel": "C_TEST", "timestamp": "1234567890.123456"}


def test_missing_pin_scope_does_not_repeat_edit_or_post(monkeypatch):
    calls = []
    def api(method, params, token):
        calls.append(method)
        if method == "chat.update":
            return {"ok": True, "channel": "C_TEST", "ts": "1234567890.123456"}
        return {"ok": False, "error": "missing_scope"}
    monkeypatch.setattr(panel, "slack_api", api)
    assert panel.refresh_panel("C_TEST", "1234567890.123456", "test-token") == "pin_missing_scope"
    assert calls == ["chat.update", "pins.add"]


def test_uncertain_edit_does_not_pin_or_post(monkeypatch):
    calls = []
    def api(method, params, token):
        calls.append(method)
        return None
    monkeypatch.setattr(panel, "slack_api", api)
    assert panel.refresh_panel("C_TEST", "1234567890.123456", "test-token") == "edit_unconfirmed"
    assert calls == ["chat.update"]


def test_archive_keeps_full_daily_evidence_without_slack_send(monkeypatch, tmp_path):
    now = datetime(2026, 12, 30, 22, 52, tzinfo=timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily, "CAPTURE_PATH", tmp_path / "capture.json")
    data = {"generated_at": now.isoformat(), "total_slots": 5,
            "sites": {"code": {"done_due": 5, "due": 5},
                      "parrainage": {"done_due": 4, "due": 5}},
            "super": {"health": "paused"}}
    monkeypatch.setattr(daily, "runtime_data", lambda *a, **k: data)
    monkeypatch.setattr(daily, "deliver", lambda *a: pytest.fail("archive only must never send Slack"))
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.setenv("AUTOFRESH_SLACK_CHANNEL", "C_TEST")
    assert daily.main(["--archive-only"]) == 0
    capture = json.loads(daily.CAPTURE_PATH.read_text(encoding="utf-8"))
    assert capture["delivery"]["status"] == "archived_only"
    assert capture["data"] == data
    assert capture["payload"] == daily.build_payload(data, "C_TEST")


def test_production_entrypoint_only_refreshes_the_existing_panel(monkeypatch):
    monkeypatch.setenv("AUTOFRESH_SLACK_CHANNEL", panel.EXPECTED_CHANNEL)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    calls = []
    def refresh(channel, ts, token, *, pin):
        calls.append((channel, ts, pin))
        return "edited"
    monkeypatch.setattr(panel, "refresh_panel", refresh)
    assert panel.main() == 0
    assert calls == [(panel.EXPECTED_CHANNEL, panel.MESSAGE_TS, False)]
