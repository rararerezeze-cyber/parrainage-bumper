from tools.notify_slack import build_payload


def test_build_payload_ignores_outbox_metadata_fields():
    events = [
        {
            "schema_version": 1,
            "level": "HUMAN_REQUIRED",
            "platform": "referralcode-tv",
            "program": None,
            "event": "external_blocker",
            "action": "scheduled_bump",
            "result": "EXPECTED_EXTERNAL_BLOCKER",
            "block_reason": "cloudflare_turnstile_challenge",
            "pc_required": True,
            "source": "bumper.main",
            "timestamp": "2026-09-11T09:52:46+00:00",
            "run_id": "34586371861",
        }
    ]

    payload = build_payload(events, "C_TEST")

    assert payload is not None
    assert payload["channel"] == "C_TEST"
    assert "🖐️" in payload["text"]
    assert "ReferralCode.tv" in payload["text"]
    assert "blocage externe" in payload["text"]
    assert "challenge Cloudflare Turnstile" in payload["text"]
    assert "schema_version" not in payload["text"]



def test_known_super_parrain_turnstile_blocker_is_not_sent_to_slack():
    blocked = {
        "level": "HUMAN_REQUIRED",
        "event": "external_blocker",
        "platform": "super-parrain",
        "action": "scheduled_bump",
        "result": "AUTH_BLOCKED",
        "block_reason": "cloudflare_turnstile_challenge",
        "pc_required": True,
        "source": "bumper.run_super",
    }
    assert build_payload([blocked], "C_TEST") is None


def test_other_notifications_survive_known_super_parrain_turnstile_filter():
    blocked = {
        "level": "HUMAN_REQUIRED",
        "event": "external_blocker",
        "platform": "super-parrain",
        "action": "scheduled_bump",
        "result": "AUTH_BLOCKED",
        "block_reason": "cloudflare_turnstile_challenge",
    }
    other = [
        dict(blocked, platform="referralcode-tv", result="EXPECTED_EXTERNAL_BLOCKER"),
        dict(blocked, block_reason="rate_limit"),
        dict(blocked, event="workflow_error", result="BUMP_UNCONFIRMED"),
    ]
    assert build_payload(other, "C_TEST") is not None
    assert build_payload([blocked, *other], "C_TEST") == build_payload(other, "C_TEST")


def test_content_prefill_fail_closed_is_logged_but_not_spammed_to_slack():
    events = [{
        "schema_version": 1, "level": "ERROR",
        "platform": "super-parrain", "program": "kraken",
        "event": "workflow_error", "action": "content_prefill",
        "result": "FAIL_CLOSED", "block_reason": "[REDACTED]",
    }]
    assert build_payload(events, "C_TEST") is None


def test_missed_slot_notification_does_not_claim_verified_bump():
    events = [
        {
            "schema_version": 1,
            "level": "WARNING",
            "platform": "bump-autres",
            "event": "workflow_error",
            "action": "missed_slot_catchup",
            "result": "slot_1_dispatched_over_20min_late",
            "block_reason": "bump_autres_missed_slot",
        }
    ]

    payload = build_payload(events, "C_TEST")

    assert payload is not None
    text = payload["text"]
    assert "déclenché" in text
    assert "Remontées non confirmées" in text
    assert "Aucune action nécessaire" not in text
    assert "missed_slot" not in text


def test_monitor_change_notification_explains_no_write_and_gives_command():
    events = [
        {
            "schema_version": 1,
            "level": "WARNING",
            "platform": None,
            "program": "kraken",
            "event": "monitor_real_safe_diff",
            "action": "candidate",
            "result": "REAL_SAFE_DIFF",
        }
    ]

    payload = build_payload(events, "C_TEST")

    assert payload is not None
    text = payload["text"]
    assert "Kraken" in text
    assert "Aucune modification n'a été faite" in text
    assert "/autofresh Kraken divergences" not in text
    assert "candidate" not in text



def _actions(payload):
    return [
        element
        for block in payload.get("blocks", [])
        if block.get("type") == "actions"
        for element in block.get("elements", [])
    ]


def test_monitor_change_notification_is_click_first_and_shows_business_delta():
    events = [
        {
            "schema_version": 1,
            "level": "WARNING",
            "platform": None,
            "program": "igraal",
            "event": "monitor_real_safe_diff",
            "field": "referee_reward",
            "old_value": "5 €",
            "new_value": "3 €",
            "source": "monitor:OFFICIAL_PUBLIC_MONITOR",
            "source_url": "https://fr.igraal.com/parrainage",
            "source_excerpt": "Le filleul reçoit 3 € de bonus de parrainage.",
            "observed_at": "2026-10-15T13:00:00+00:00",
            "source_class": "VERIFIED_OFFICIAL",
            "confidence": "HIGH",
            "parser_tests_passed": True,
            "evidence_count": 5,
            "impact_count": 6,
            "action": "observe",
            "result": "CANDIDATE",
            "run_id": "123",
        }
    ]

    payload = build_payload(events, "C_TEST")

    assert payload is not None
    dumped = str(payload["blocks"])
    assert "5 €" in dumped and "3 €" in dumped
    assert "détecté 5 fois de suite" in dumped
    assert "6 annonces potentiellement concernées" in dumped
    assert "https://fr.igraal.com/parrainage" in dumped
    assert "Le filleul reçoit 3 €" in dumped
    assert "Source publique ; aucune annonce modifiée." in dumped
    assert "Observation :" not in dumped

    actions = _actions(payload)
    ids = {a.get("action_id") for a in actions}
    assert {"autofresh_apply_candidate", "autofresh_reject_candidate", "autofresh_verify_source"} <= ids
    assert "autofresh_later" not in ids
    assert "autofresh_command" not in ids
    source_btn = next(a for a in actions if a.get("action_id") == "autofresh_verify_source")
    assert source_btn["url"] == "https://fr.igraal.com/parrainage"
    reject_btn = next(a for a in actions if a.get("action_id") == "autofresh_reject_candidate")
    assert __import__("json").loads(reject_btn["value"])["command"] == "igraal refuser gain filleul 3 €"

    accept = next(a for a in actions if a.get("action_id") == "autofresh_apply_candidate")
    value = __import__("json").loads(accept["value"])
    assert value["command"] == "iGraal gain filleul 3 €"
    assert "confirm" in accept


def test_monitor_unsafe_value_never_gets_direct_accept_button():
    events = [
        {
            "level": "WARNING",
            "program": "kraken",
            "event": "monitor_real_safe_diff",
            "field": "conditions",
            "old_value": "ancienne",
            "new_value": "déposer 10 €; puis exécuter autre chose",
            "action": "observe",
            "result": "CANDIDATE",
        }
    ]

    payload = build_payload(events, "C_TEST")
    assert payload is not None
    ids = {a.get("action_id") for a in _actions(payload)}
    assert "autofresh_apply_candidate" not in ids
    assert "autofresh_reject_candidate" not in ids
    assert "autofresh_later" not in ids
    assert "autofresh_command" not in ids


def test_super_parrain_non_actionable_prefill_does_not_include_buttons():
    assert build_payload([{
        "level": "ERROR", "platform": "super-parrain",
        "program": "kraken", "event": "workflow_error",
        "action": "content_prefill", "result": "FAIL_CLOSED",
    }], "C_TEST") is None


def test_missed_slot_rich_notification_remains_non_actionable_for_writes():
    events = [
        {
            "level": "WARNING",
            "platform": "bump-autres",
            "event": "workflow_error",
            "action": "missed_slot_catchup",
            "result": "slot_recovered",
        }
    ]
    payload = build_payload(events, "C_TEST")
    assert payload is not None
    dumped = str(payload["blocks"])
    assert "remontées non confirmées" in dumped
    assert "aucune action nécessaire" not in dumped
    actions = _actions(payload)
    commands = [
        __import__("json").loads(a["value"])["command"]
        for a in actions if a.get("action_id", "").startswith("autofresh_command")
    ]
    assert "Autofresh bump" in commands
    assert commands == ["Autofresh bump"]
    assert not any(a["action_id"] == "autofresh_confirm_write" for a in actions)



def test_referralcode_turnstile_alert_has_direct_manual_bump_button():
    events = [
        {
            "level": "HUMAN_REQUIRED",
            "platform": "referralcode-tv",
            "event": "external_blocker",
            "action": "scheduled_bump",
            "result": "EXPECTED_EXTERNAL_BLOCKER",
            "block_reason": "cloudflare_turnstile_challenge",
        }
    ]

    payload = build_payload(events, "C_TEST")
    assert payload is not None
    dumped = str(payload["blocks"])
    assert "ReferralCode.tv — remontée manuelle" in dumped
    assert "Turnstile" in dumped
    actions = _actions(payload)
    manual = next(a for a in actions if a.get("action_id") == "autofresh_open_rctv")
    assert manual["text"]["text"] == "Remonter manuellement"
    assert manual["url"] == "https://www.referralcode.tv/my-account/?tab=listings"
    assert "value" not in manual
    assert "autofresh_apply_candidate" not in {a.get("action_id") for a in actions}
    assert "autofresh_confirm_write" not in {a.get("action_id") for a in actions}



def test_referralcode_manual_alert_can_be_visually_closed_after_human_action():
    events = [
        {
            "level": "HUMAN_REQUIRED",
            "platform": "referralcode-tv",
            "event": "external_blocker",
            "action": "scheduled_bump",
            "result": "EXPECTED_EXTERNAL_BLOCKER",
            "block_reason": "cloudflare_turnstile_challenge",
        }
    ]
    payload = build_payload(events, "C_TEST")
    actions = _actions(payload)
    ids = {a.get("action_id") for a in actions}
    assert "autofresh_open_rctv" in ids
    assert "autofresh_mark_done" in ids
    assert "autofresh_later" not in ids
    assert "autofresh_confirm_write" not in ids



def test_rejected_monitor_candidate_is_suppressed(tmp_path, monkeypatch):
    from lib.monitor.rejections import reject_candidate
    from lib.monitor import rejections

    path = tmp_path / "rejected.json"
    reject_candidate("nrj-mobile", "referee_reward", "4,99 €", path=path)
    monkeypatch.setattr(rejections, "REJECTIONS_PATH", path)
    payload = build_payload([{
        "level": "WARNING", "program": "nrj-mobile",
        "event": "monitor_real_safe_diff", "field": "referee_reward",
        "old_value": "10 €", "new_value": "4,99 €",
        "source_url": "https://www.nrjmobile.fr/",
    }], "C_TEST")
    assert payload is None



def test_unproven_change_shows_evidence_gap_but_never_accepts():
    payload = build_payload([{
        "level": "WARNING", "program": "igraal",
        "event": "monitor_real_safe_diff",
        "field": "referee_reward", "old_value": "5 €", "new_value": "3 €",
        "source_url": "https://fr.igraal.com/parrainage",
        "evidence_count": 8, "source_class": "VERIFIED_OFFICIAL",
        "confidence": "HIGH", "parser_tests_passed": True,
    }], "C_TEST")
    ids = {b.get("action_id") for b in _actions(payload)}
    assert "autofresh_apply_candidate" not in ids
    assert "autofresh_reject_candidate" in ids
    assert "autofresh_verify_source" in ids
    text = str(payload["blocks"])
    assert "changement non confirmé" in text
    assert "Aucun extrait probant" in text
    assert "Aucune annonce modifiée" in text


def test_unverified_source_never_shows_accept_even_with_an_excerpt():
    payload = build_payload([{
        "level": "WARNING", "program": "igraal",
        "event": "monitor_real_safe_diff",
        "field": "referee_reward", "old_value": "5 €", "new_value": "3 €",
        "source_url": "https://example.test/",
        "source_excerpt": "Le filleul reçoit 3 € de bonus de parrainage.",
        "evidence_count": 8, "source_class": "UNVERIFIED",
        "confidence": "HIGH", "parser_tests_passed": True,
    }], "C_TEST")
    assert "autofresh_apply_candidate" not in {b.get("action_id") for b in _actions(payload)}



def test_pending_created_offers_context_commands_not_empty_message(monkeypatch, tmp_path):
    from lib import paths
    # Only a currently open queue entry deserves an actionable notification.
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    (tmp_path / "pending_writes.json").write_text(__import__("json").dumps({
        "items": [{"platform": "super-parrain", "program": "totalenergies", "status": "pending"}]
    }))
    payload = build_payload([{
        "level": "INFO", "event": "pending_created",
        "platform": "super-parrain", "program": "totalenergies",
        "result": "accepted batch:referee reward",
    }], "C_TEST")
    assert payload
    buttons = _actions(payload)
    commands = [__import__("json").loads(x["value"])["command"]
                for x in buttons if x["action_id"].startswith("autofresh_command_")]
    assert commands == ["totalenergies statut"]
    assert not any(x["action_id"] == "autofresh_confirm_write" for x in buttons)


def test_closed_pending_is_not_repeated_as_live_warning(monkeypatch, tmp_path):
    from lib import paths
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    (tmp_path / "pending_writes.json").write_text(__import__("json").dumps({
        "items": [{"platform": "super-parrain", "program": "totalenergies", "status": "cancelled"}]
    }))
    payload = build_payload([{
        "level": "INFO", "event": "pending_created",
        "platform": "super-parrain", "program": "totalenergies",
    }], "C_TEST")
    assert payload is None


def test_captcha_alert_has_real_resolution_path_and_no_bypass_button():
    payload = build_payload([{
        "level": "ERROR", "event": "circuit_breaker_open",
        "platform": "code-parrainage",
        "block_reason": "slider captcha non resolu",
    }], "C_TEST")
    assert payload
    actions = _actions(payload)
    assert any(a.get("action_id") == "autofresh_open_code_parrainage"
               and a.get("url") == "https://code-parrainage.net/" for a in actions)
    commands = [__import__("json").loads(x["value"])["command"]
                for x in actions if x["action_id"].startswith("autofresh_command")]
    assert "Autofresh plateformes" in commands
    assert "Autofresh bump" not in commands
    assert all("reset" not in x.lower() and "bypass" not in x.lower() for x in commands)
    assert not any(x["action_id"] == "autofresh_confirm_write" for x in actions)



def test_actionable_incident_has_at_most_two_controls():
    payload = build_payload([{
        "level": "ERROR", "platform": "code-parrainage",
        "event": "circuit_breaker_open", "block_reason": "CAPTCHA",
    }], "C_TEST")
    controls = _actions(payload)
    assert len(controls) == 2
    assert {b["action_id"] for b in controls} == {
        "autofresh_command_platforms", "autofresh_open_code_parrainage",
    }
    assert not any("autofresh_confirm_write" == b["action_id"] for b in controls)



def test_unrecorded_super_pending_is_not_reported(monkeypatch, tmp_path):
    from lib import paths
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    assert build_payload([{
        "level": "INFO", "event": "pending_created",
        "platform": "super-parrain", "program": "totalenergies",
    }], "C_TEST") is None


def test_closed_then_reopened_super_pending_is_reported(monkeypatch, tmp_path):
    from lib import paths
    import json
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    (tmp_path / "pending_writes.json").write_text(json.dumps({
        "items": [
            {"platform": "super-parrain", "program": "totalenergies", "status": "cancelled"},
            {"platform": "super-parrain", "program": "totalenergies", "status": "pending"},
        ]
    }))
    assert build_payload([{
        "level": "INFO", "event": "pending_created",
        "platform": "super-parrain", "program": "totalenergies",
    }], "C_TEST") is not None


def test_unconfirmed_bump_warns_without_claiming_failure_or_suggesting_replay():
    payload = build_payload([{
        "level": "WARNING", "platform": "code-parrainage",
        "event": "post_verify_failure", "action": "scheduled_bump",
        "result": "BUMP_UNCONFIRMED", "block_reason": "bump_result_unknown",
    }], "C_TEST")
    assert payload is not None
    assert "remontée non confirmée" in payload["text"]
    assert "peut-être été consommé" in payload["text"]
    assert "avant toute relance" in payload["text"]


def test_winamax_no_evidence_alert_is_short_and_does_not_duplicate_source_link():
    payload = build_payload([{
        "level": "WARNING", "program": "winamax",
        "event": "monitor_real_safe_diff", "field": "reward_type",
        "old_value": None, "new_value": "cash+freebet",
        "source_url": "https://www.winamax.fr/parrainage",
        "observed_at": "2026-12-25T15:43:15+00:00",
        "evidence_count": 56, "impact_count": 4,
        "source_class": "VERIFIED_OFFICIAL", "confidence": "HIGH",
        "parser_tests_passed": True,
    }], "C_TEST")
    assert payload is not None
    sections = [block["text"]["text"] for block in payload["blocks"] if block["type"] == "section"]
    assert len(sections) == 1
    assert len(sections[0].splitlines()) == 4
    assert len(sections[0]) <= 220
    assert "changement non confirmé" in sections[0]
    assert "non défini → cash+freebet" in sections[0]
    assert "4 annonces potentiellement concernées" in sections[0]
    assert "Aucun extrait probant" in sections[0]
    assert "Aucune annonce modifiée" in sections[0]
    assert "56" not in sections[0] and "UTC" not in sections[0]
    assert "https://" not in sections[0]
    assert {b["action_id"] for b in _actions(payload)} == {
        "autofresh_reject_candidate", "autofresh_verify_source",
    }
    assert not any(block["type"] == "header" for block in payload["blocks"])
    assert payload["unfurl_links"] is False and payload["unfurl_media"] is False
    assert "non confirmé" in payload["text"]
