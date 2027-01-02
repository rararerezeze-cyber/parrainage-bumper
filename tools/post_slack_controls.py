"""Refresh the same pinned AutoFresh controls; never post a new message or bump."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.slack_daily_status import dashboard_action_blocks

MESSAGE_TS = "1798584729.434579"
EXPECTED_CHANNEL = "C0BTFU4ACGM"


def build_panel(channel: str) -> dict[str, Any]:
    # Slack already shows the application author. Keep the text as the
    # accessibility fallback only, then present the links before the commands.
    actions = [e for b in dashboard_action_blocks() for e in b["elements"]]
    links_by_id = {e["action_id"]: e for e in actions if "url" in e}
    # The brand accents are from the public site styles/logos. Slack allows
    # green primary (confirmation) and red danger only; ordinary links stay neutral.
    # ReferralCode.tv's public styles were not accessible, so no color is guessed.
    ordered_sites = (
        ("autofresh_open_rctv", ""),
        ("autofresh_open_super_parrain", "\U0001f535 "),  # navy #193654
        ("autofresh_open_parrainage_co", "\U0001f535 "),  # #2c7be5
        ("autofresh_open_code_parrainage", "\U0001f535 "),  # cyan #00acdd
        ("autofresh_open_1parrainage", "\U0001f7e0 "),  # #f17824
        ("autofresh_open_referraldrop", "\U0001f535 "),  # #2e61f5
        ("autofresh_open_referralcodes", "\U0001f534 "),  # logo #d70602 and #3b91fe
    )
    links = []
    for action_id, accent in ordered_sites:
        element = links_by_id[action_id]
        label = "ReferralCode.tv" if action_id == "autofresh_open_rctv" else element["text"]["text"]
        element = {**element, "text": {**element["text"], "text": accent + label}}
        element.pop("style", None)
        links.append(element)
    commands = [e for e in actions if "url" not in e]
    return {
        "channel": channel,
        "text": "AutoFresh",
        "blocks": [
            {"type": "actions", "block_id": "autofresh_pinned_primary", "elements": links[:2]},
            {"type": "actions", "block_id": "autofresh_pinned_accounts", "elements": links[2:]},
            {"type": "actions", "block_id": "autofresh_pinned_commands", "elements": commands},
        ],
        "unfurl_links": False,
        "unfurl_media": False,
    }


def slack_api(method: str, payload: dict[str, Any], token: str) -> dict[str, Any] | None:
    """One bounded API request. Never repeat an ambiguous delivery or log credentials."""
    if method not in {"chat.update", "pins.add"}:
        raise ValueError("Unexpected Slack method")
    request = urllib.request.Request(
        "https://slack.com/api/" + method,
        method="POST",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.load(response)
        return result if isinstance(result, dict) else None
    except Exception as exc:
        print(f"::warning::{method} response unavailable ({type(exc).__name__})")
        return None


def refresh_panel(channel: str, ts: str, token: str, *, pin: bool = True) -> str:
    if not re.fullmatch(r"\d{10,12}\.\d{6}", ts) or not channel or not token:
        return "configuration_missing"
    payload = build_panel(channel)
    # chat.update retains the original app authorship, timestamp, and button handler.
    # No links in the fallback text can unfurl; only supported update fields are sent.
    update = {k: v for k, v in payload.items() if not k.startswith("unfurl_")}
    update["ts"] = ts
    response = slack_api("chat.update", update, token)
    if not response:
        return "edit_unconfirmed"
    if response.get("ok") is False:
        return "edit_rejected"
    if response.get("ok") is not True or response.get("channel") != channel or response.get("ts") != ts:
        return "edit_unconfirmed"
    print("panel_edit=confirmed")
    if not pin:
        return "edited"
    result = slack_api("pins.add", {"channel": channel, "timestamp": ts}, token)
    if not result:
        return "pin_unconfirmed"
    if result.get("ok") is True or result.get("error") == "already_pinned":
        return "pinned"
    if result.get("error") == "missing_scope":
        return "pin_missing_scope"
    return "pin_rejected"


def main() -> int:
    channel = os.environ.get("AUTOFRESH_SLACK_CHANNEL", "").strip()
    token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    if channel != EXPECTED_CHANNEL:
        print("::error::AutoFresh channel does not match the authorized panel")
        return 1
    outcome = refresh_panel(channel, MESSAGE_TS, token, pin=False)
    print("panel_outcome=" + outcome)
    return 0 if outcome == "edited" else 1


if __name__ == "__main__":
    raise SystemExit(main())
