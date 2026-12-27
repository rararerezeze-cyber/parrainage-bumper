from lib.parrainage_bump_proof import quota_diagnostics
from tools import slack_daily_status as daily

def test_quota_diagnostics_reports_explicit_labels_only():
    sample = "Remonter toutes mes annonces\nAutre information\n0/5 restante(s) aujourd'hui\nRemettre en haut (5/5)"
    assert quota_diagnostics(sample)["explicit_remaining_candidates"] == [0]
    assert quota_diagnostics("Remonter toutes mes annonces\nRemettre en haut (5/5)")["explicit_remaining_candidates"] == []
    assert quota_diagnostics("Remonter toutes mes annonces\n1/5 restantes aujourd'hui\n2/5 restantes aujourd'hui")["explicit_remaining_candidates"] == [1, 2]

def test_parrainage_report_prefers_observed_used_quota_not_zero_confirmation():
    row = {"done_due": 0, "due": 5, "unconfirmed_due": 5, "quota": {"used": 4, "final": False}}
    line = daily._parrainage_line(row, 5)
    assert "4/5" in line and "quota" in line and "non vérifié" in line
    assert "0/5" not in line

def test_parrainage_report_uses_known_full_quota_distinct_from_public_rank():
    row = {"done_due": 0, "due": 5, "unconfirmed_due": 5, "quota": {"used": 5, "final": True}}
    line = daily._parrainage_line(row, 5)
    assert "5/5 quota" in line and "✅" in line and "confirmées" not in line

def test_parrainage_report_missing_evidence_is_not_zero():
    row = {"done_due": 0, "due": 5, "unconfirmed_due": 5, "quota": {"used": None, "final": False}}
    line = daily._parrainage_line(row, 5)
    assert "quota non vérifié" in line
    assert "0/5" not in line


DAY = "2026-12-26"

def _log(slot, before, *after, day=DAY):
    hour = f"{8 + slot * 3:02d}"
    prefix = f"bump\tBump Code Parrainage & Parrainage.co\t{day}T{hour}:00:"
    lines = [f"bump\tExactly-once slot check\t{day}T{hour}:00:00Z slot_id='{day}:{slot}' target_sites=['code', 'parrainage']",
             f"{prefix}01Z {hour}:00:01  INFO        Quota serveur avant: {before}/5"]
    for i, reading in enumerate(after, 2):
        lines.append(f"{prefix}{i:02d}Z {hour}:00:{i:02d}  INFO        {reading}")
    return "\n".join(lines)

def test_reconcile_five_historical_runs_without_inventing_fifth():
    from tools.parrainage_quota_report import reconcile
    logs = [_log(i, 5-i, "Quota serveur apres (lecture seule): illisible/5",
                 "Diagnostic quota visible (sans texte compte): {'numeric_candidates': [0, 5], 'has_remaining_label': True, 'has_boost_control': True}") for i in range(5)]
    result = reconcile(logs, DAY, set(range(5)))
    assert result["used"] == 4 and result["final"] is False

def test_reconcile_explicit_zero_quota_after_last_pass():
    from tools.parrainage_quota_report import reconcile
    logs = [_log(i, 5-i, "Quota serveur apres (lecture seule): illisible/5") for i in range(4)]
    logs.append(_log(4, 1, "Quota serveur apres (lecture seule): illisible/5",
                     "Diagnostic quota visible (sans texte compte): {'numeric_candidates': [0, 5], 'has_remaining_label': True, 'has_boost_control': True, 'explicit_remaining_candidates': [0]}",
                     "Quota serveur apres (lecture seule): illisible/5"))
    result = reconcile(logs, DAY, set(range(5)))
    assert result["used"] == 5 and result["final"] is True

def test_reconcile_no_label_or_conflicting_readings_do_not_count():
    from tools.parrainage_quota_report import reconcile
    log = _log(0, 5, "Quota serveur apres (lecture seule): illisible/5",
               "Diagnostic quota visible (sans texte compte): {'numeric_candidates':[0,5], 'has_remaining_label':False, 'has_boost_control':True, 'explicit_remaining_candidates': [0]}")
    assert reconcile([log], DAY, {0})["used"] == 0
    assert reconcile([_log(0, 4), _log(1, 5)], DAY, {0, 1})["used"] is None
    assert reconcile([_log(0, 4, day="2026-12-25")], DAY, {0})["used"] is None

def test_reconcile_skipped_duplicates_and_missing_latest_slot():
    from tools.parrainage_quota_report import reconcile
    result = reconcile([_log(0, 5, "Quota serveur apres (lecture seule): 4/5"),
                        "skipped duplicate"], DAY, {0, 1})
    assert result["used"] == 1 and not result["final"]
    result = reconcile([_log(0, 5, "Quota serveur apres (lecture seule): 4/5")], DAY, {0})
    assert result["used"] == 1 and result["final"]


def test_unknown_step_labels_and_duplicate_cat_logs_are_reconciled():
    from tools.parrainage_quota_report import reconcile
    log = _log(0, 5, "Quota serveur apres (lecture seule): 4/5")
    log = log.replace("Exactly-once slot check", "UNKNOWN STEP").replace("Bump Code Parrainage & Parrainage.co", "UNKNOWN STEP")
    assert reconcile([log + "\n" + log], DAY, {0}) == {"used": 1, "final": True, "slots": [0]}

def test_reconcile_only_pre_action_zero_used_does_not_show_misleading_zero():
    row = {"done_due": 0, "due": 1, "unconfirmed_due": 1, "quota": {"used": 0, "final": False}}
    assert "0/5" not in daily._parrainage_line(row, 5)
