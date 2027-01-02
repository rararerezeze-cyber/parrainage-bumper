"""French Telegram UX layer: Autofresh menu/aide/exemples/plateformes,
French verb/field variants, ambiguous-field clarification, and the
never-a-writer invariant for every read-only meta-command.
"""
from __future__ import annotations

import pytest

from lib.autofresh_help import (
    TOPIC_BUMP,
    TOPIC_EXEMPLES,
    TOPIC_MENU,
    TOPIC_PLATEFORMES,
    TOPIC_ENSEIGNES,
    ambiguous_field_reply,
    build_bump_status,
    detect_meta_command,
)
from lib.hermes_interface import run_autofresh_command
from lib.offers import OffersRepository
from tools.telegram_update import apply_operator_command, parse_message

FIXTURE_OFFERS = None  # resolved via default OffersRepository (real offers.json has kraken)


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOFRESH_ALLOW_LOCAL_OPERATOR", "1")
    monkeypatch.delenv("AUTOFRESH_OPERATOR_TOKEN", raising=False)
    monkeypatch.delenv("HERMES_SHARED_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    ov = tmp_path / "operator-overrides.json"
    ov.write_text('{"version":1,"overrides":[]}\n', encoding="utf-8")
    monkeypatch.setattr("lib.operator_overrides.OPERATOR_OVERRIDES_PATH", ov)
    monkeypatch.setattr("lib.hermes_interface.OPERATOR_OVERRIDES_PATH", ov)
    monkeypatch.setattr(
        "lib.hermes_interface.RESULT_PATH", tmp_path / "hermes-last-result.json"
    )
    monkeypatch.setattr("lib.safety.snapshot_state", lambda *_a, **_k: {"id": "test"})


# --- detect_meta_command -----------------------------------------------

@pytest.mark.parametrize(
    "raw,expected_topic",
    [
        ("Autofresh", TOPIC_MENU),
        ("autofresh", TOPIC_MENU),
        ("  Autofresh  ", TOPIC_MENU),
        ("Autofresh aide", TOPIC_MENU),
        ("Aide Autofresh", TOPIC_MENU),
        ("Autofresh commandes", TOPIC_MENU),
        ("AUTOFRESH COMMANDES", TOPIC_MENU),
        ("Autofresh exemples", TOPIC_EXEMPLES),
        ("Autofresh plateformes", TOPIC_PLATEFORMES),
        ("Autofresh enseignes", TOPIC_ENSEIGNES),
        ("Autofresh offres", TOPIC_ENSEIGNES),
        ("enseignes", TOPIC_ENSEIGNES),
        ("offres", TOPIC_ENSEIGNES),
    ],
)
def test_detect_meta_command_matches(raw, expected_topic):
    assert detect_meta_command(raw) == expected_topic


@pytest.mark.parametrize(
    "raw",
    [
        "Kraken status",
        "Kraken gain filleul 20 €",
        "quelque chose d'autre",
        "",
    ],
)
def test_detect_meta_command_does_not_shadow_real_commands(raw):
    assert detect_meta_command(raw) is None


# --- ambiguous field clarify ---------------------------------------------

def test_ambiguous_field_reply_for_bare_recompense():
    hint = ambiguous_field_reply("récompense")
    assert hint is not None
    assert "gain filleul" in hint.lower()
    assert "gain parrain" in hint.lower()


def test_ambiguous_field_reply_none_for_known_alias():
    # "reward" is an existing resolved alias (referee_reward) -- must not
    # be reclassified as ambiguous, that would be a behavior change.
    assert ambiguous_field_reply("reward") is None


def test_kraken_recompense_gives_friendly_clarify_not_raw_error():
    offers = OffersRepository()
    with pytest.raises(ValueError) as excinfo:
        parse_message("Kraken récompense", offers)
    msg = str(excinfo.value)
    assert "gain filleul" in msg.lower()
    assert "unknown_field" not in msg


# --- parse_message: meta-commands + French verbs --------------------------

def test_parse_message_autofresh_returns_help_action():
    offers = OffersRepository()
    parsed = parse_message("Autofresh", offers)
    assert parsed["action"] == "help"
    assert parsed["help_topic"] == TOPIC_MENU
    assert parsed["program"] is None


def test_parse_message_kraken_statut_same_as_status():
    offers = OffersRepository()
    p_en = parse_message("Kraken status", offers)
    p_fr = parse_message("Kraken statut", offers)
    p_etat = parse_message("Kraken état", offers)
    assert p_en["action"] == p_fr["action"] == p_etat["action"] == "status"
    assert p_en["program"] == p_fr["program"] == p_etat["program"] == "kraken"


def test_parse_message_values_aliases():
    offers = OffersRepository()
    assert parse_message("Kraken valeurs", offers)["action"] == "list"
    assert parse_message("Kraken overrides", offers)["action"] == "list"
    assert parse_message("Kraken modifications", offers)["action"] == "list"


def test_parse_message_kraken_divergences():
    offers = OffersRepository()
    parsed = parse_message("Kraken divergences", offers)
    assert parsed["action"] == "divergences"
    assert parsed["program"] == "kraken"


def test_parse_message_kraken_plateformes():
    offers = OffersRepository()
    parsed = parse_message("Kraken plateformes", offers)
    assert parsed["action"] == "plateformes_program"
    assert parsed["program"] == "kraken"


def test_multiword_enseigne_display_names_work_for_status_and_writes():
    offers = OffersRepository()

    status = parse_message("Trade Republic statut", offers)
    assert status["action"] == "status"
    assert status["program"] == "traderepublic"
    assert status["offer_name"] == "Trade Republic"

    set_value = parse_message("NRJ Mobile gain filleul 20 €", offers)
    assert set_value["action"] == "set"
    assert set_value["program"] == "nrj-mobile"
    assert set_value["offer_name"] == "NRJ Mobile"
    assert set_value["value"] == "20 €"

    targeted = parse_message("L'Olivier Assurance Super-Parrain code ABC123", offers)
    assert targeted["action"] == "set"
    assert targeted["program"] == "lolivier"
    assert targeted["platform"] == "super-parrain"
    assert targeted["value"] == "ABC123"


def test_unknown_command_raises_cleanly_not_a_crash():
    offers = OffersRepository()
    with pytest.raises(ValueError):
        parse_message("ceci ne veut rien dire du tout", offers)


# --- apply_operator_command: help/divergences/plateformes never mutate ----

def test_apply_help_returns_menu_text_and_never_touches_store():
    parsed = {"action": "help", "help_topic": TOPIC_MENU, "program": None}
    result = apply_operator_command(parsed, message="Autofresh")
    assert result["action"] == "help"
    assert "AUTOFRESH" in result["text"]


def test_apply_divergences_for_program_with_no_pending_candidates():
    offers = OffersRepository()
    parsed = parse_message("Kraken divergences", offers)
    result = apply_operator_command(parsed, message="Kraken divergences")
    assert result["action"] == "divergences"
    assert result["divergences"] == []


# --- end-to-end via run_autofresh_command: always read-only ---------------

@pytest.mark.parametrize(
    "command",
    [
        "Autofresh",
        "Autofresh aide",
        "Autofresh commandes",
        "Aide Autofresh",
        "Autofresh exemples",
        "Autofresh plateformes",
        "Autofresh enseignes",
        "Kraken statut",
        "Kraken status",
        "Kraken état",
        "Kraken valeurs",
        "Kraken modifications",
        "Kraken divergences",
        "Kraken plateformes",
    ],
)
def test_read_only_commands_never_persist_or_write(monkeypatch, command):
    """Even with run_writers=True and persist=True, none of these may ever
    touch the override store or spawn the verified-writers subprocess."""
    writer_calls = []
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **k: writer_calls.append((a, k)) or pytest.fail("writer subprocess invoked"),
    )
    result = run_autofresh_command(
        command,
        requester={"source": "test"},
        persist=True,
        plan=True,
        run_writers=True,
    )
    assert result["ok"] is True
    assert result["human_summary"]
    assert writer_calls == []
    # No override mutation: precedence-chain read stays CANONICAL/absent.
    from lib.operator_overrides import OperatorOverrideStore

    assert OperatorOverrideStore().load() == []


def test_status_command_result_is_read_only_shape():
    result = run_autofresh_command(
        "Kraken status",
        requester={"source": "test"},
        persist=True,
        plan=True,
        run_writers=True,
    )
    assert result["ok"] is True
    assert result["parsed"]["action"] == "status"
    # status never produces a writers report
    assert result.get("writers") is None


def test_menu_mentions_french_variants_help_text():
    result = run_autofresh_command(
        "Autofresh",
        requester={"source": "test"},
        persist=True,
        plan=True,
        run_writers=False,
    )
    text = result["human_summary"]
    for needle in ("statut", "gain filleul", "gain parrain", "supprimer"):
        assert needle in text.lower()


def test_plateformes_topic_lists_all_seven_platforms():
    from lib.autofresh_help import build_platforms_status
    from lib.write_status import ALL_PLATFORMS, format_telegram_platform_lines  # noqa: F401

    text = build_platforms_status()
    assert text.count("•") == len(ALL_PLATFORMS)


def test_global_plateformes_never_uses_mapped_language():
    """The global (no-program) view has no "mapped for X" concept -- must
    not claim a platform is "mappée"/"non mappée" without a program."""
    from lib.autofresh_help import build_platforms_status

    text = build_platforms_status()
    assert "mappée" not in text.lower()


def test_per_program_plateformes_distinguishes_known_followed_and_status():
    from lib.autofresh_help import ALL_PLATFORMS, build_platforms_status

    text = build_platforms_status(program="kraken")
    assert f"{len(ALL_PLATFORMS)} plateformes connues" in text
    assert "plateformes suivies pour Kraken" in text
    assert "SAFE_DIFF" not in text
    assert "canary" not in text.lower()


def test_referraldrop_shown_unmapped_for_kraken():
    """Real data check: referraldrop has no data/platform-mappings/
    referraldrop.kraken.*.json file -- must show as non-mappée, not silently
    counted as one of the "mapped" 6."""
    from lib.autofresh_help import build_platforms_status

    text = build_platforms_status(program="kraken")
    assert "`ReferralDrop` — non suivie pour ce programme" in text


def test_mapped_count_matches_real_mapping_files_on_disk():
    from pathlib import Path

    from lib.autofresh_help import ALL_PLATFORMS, _is_mapped_for_program
    from lib.paths import MAPPINGS_DIR

    real_mapped = {
        pid for pid in ALL_PLATFORMS if list(Path(MAPPINGS_DIR).glob(f"{pid}.kraken.*.json"))
    }
    computed_mapped = {pid for pid in ALL_PLATFORMS if _is_mapped_for_program(pid, "kraken")}
    assert computed_mapped == real_mapped


def test_examples_are_generic_and_use_french_statut():
    from lib.autofresh_help import build_examples

    text = build_examples()
    assert "[Enseigne] statut" in text
    assert "Kraken statut" not in text
    assert "Kraken status" not in text


def test_gain_parrain_line_never_implies_platform_write_works():
    from lib.autofresh_help import build_main_menu

    text = build_main_menu()
    assert "gain parrain" in text.lower()
    assert "non prise en charge" in text.lower() or "pas encore support" in text.lower()
    # Must not read as if it's already a working platform write.
    assert "définir le gain parrain" not in text.lower()


# --- "Autofresh bump" meta-command (2026-08-31) -------------------------


@pytest.mark.parametrize(
    "text",
    ["Autofresh bump", "autofresh bump", "Autofresh Bumps", "bump statut", "Etat bump", "État des bumps"],
)
def test_bump_meta_command_variants_are_recognized(text):
    assert detect_meta_command(text) == TOPIC_BUMP


@pytest.fixture()
def _isolated_bump_schedule(tmp_path, monkeypatch):
    """Provide a persisted schedule without letting the status command create one."""
    import random
    from datetime import datetime, timezone

    import lib.bump_autres_schedule as sched

    monkeypatch.setattr(sched, "SCHEDULE_PATH", tmp_path / "bump-autres-schedule.json")
    now = datetime.now(timezone.utc)
    sched.ensure_schedule_for(now, rng=random.Random(1))
    return sched


def test_bump_status_works_without_a_github_token_schedule_is_local(_isolated_bump_schedule, monkeypatch):
    """The schedule (cycles/next slot/last passage) comes from the local
    persisted file, not the GitHub API -- only the optional 'erreur
    éventuelle' cross-check needs a token, and its absence must never
    block the rest of the status."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    text = build_bump_status()
    assert "créneaux aléatoires prévus" in text
    assert "cycles lancés" in text
    assert "indisponible" not in text.lower()


def test_bump_status_reflects_the_persisted_schedule_not_a_run_history_heuristic(
    _isolated_bump_schedule, monkeypatch
):
    """Real behavior: build_bump_status() must reflect
    lib.bump_autres_schedule's persisted slots, never a 'last run + Nh'
    heuristic (explicitly rejected 2026-08-31)."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    text = build_bump_status()
    assert "créneaux aléatoires" in text
    assert "+5" not in text and "+ 5" not in text


def test_bump_status_surfaces_api_errors_without_crashing(_isolated_bump_schedule, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-for-test")

    def _boom(token, **k):
        raise RuntimeError("network unreachable")

    monkeypatch.setattr("lib.bump_autres_schedule.fetch_last_run", _boom)
    text = build_bump_status()
    # Best-effort cross-check failing must never crash or blank the schedule section.
    assert "créneaux aléatoires prévus" in text


def test_bump_status_includes_super_parrain_section(_isolated_bump_schedule, monkeypatch):
    """The exact requested combined format: bump_autres schedule status
    plus a read-only Super-Parrain 24h+jitter summary, never modifying
    that logic."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    # Normal-eligibility fixture must not read the live account blocker.
    monkeypatch.setattr("lib.super_parrain_schedule.last_auth_blocker", lambda: None)
    text = build_bump_status()
    assert "Super-Parrain" in text
    assert "dernier cycle automatique confirmé" in text
    assert "délai minimum de 24 h atteint" in text
    assert "décalage aléatoire" in text
    assert "prochaine éligibilité" in text


def test_bump_status_mentions_manual_referralcode_without_inventing_a_count(
    _isolated_bump_schedule, monkeypatch
):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    text = build_bump_status()
    assert text.count("*ReferralCode.tv*") == 1
    assert "Mode manuel via le bouton du canal" in text
    assert "aucun compteur automatique vérifié" in text


def test_bump_status_never_creates_a_missing_schedule(tmp_path, monkeypatch):
    import lib.bump_autres_schedule as sched

    missing = tmp_path / "missing-schedule.json"
    monkeypatch.setattr(sched, "SCHEDULE_PATH", missing)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    text = build_bump_status()

    assert "planning du jour : pas encore généré" in text
    assert not missing.exists()


def test_bump_meta_command_flows_end_to_end_through_apply_operator_command(
    _isolated_bump_schedule, monkeypatch
):
    """detect_meta_command -> parse_message -> apply_operator_command must
    reach build_bump_status(), exactly like the pre-existing menu/exemples/
    plateformes topics -- no separate dispatch path needed."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    offers = OffersRepository()
    parsed = parse_message("Autofresh bump", offers)
    assert parsed["action"] == "help"
    assert parsed["help_topic"] == TOPIC_BUMP

    result = apply_operator_command(parsed, message="Autofresh bump")
    assert "créneaux aléatoires prévus" in result["text"]


def test_bump_meta_command_never_persists_or_invokes_a_writer(_isolated_bump_schedule, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    r = run_autofresh_command(
        "Autofresh bump",
        requester={"source": "hermes"},
        run_writers=False,
    )
    assert r["ok"] is True
    assert r["platforms"] == []
    assert r["human_summary"]



def test_main_menu_starts_with_four_generic_commands_to_remember():
    from lib.autofresh_help import build_main_menu

    text = build_main_menu()
    assert "Les 4 commandes à retenir" in text
    assert "/autofresh [Enseigne] statut" in text
    assert "/autofresh [Enseigne] valeurs" in text
    assert "/autofresh [Enseigne] gain filleul 200 €" in text
    assert "/autofresh enseignes" in text
    assert "/autofresh bump" in text
    assert "Confirmer l'écriture" in text
    assert "Kraken" not in text


def test_examples_explain_what_each_read_command_does():
    from lib.autofresh_help import build_examples

    text = build_examples()
    assert "est-ce que cette annonce est à jour ?" in text
    assert "quelles valeurs AutoFresh utilise ?" in text
    assert "qu'est-ce qui diffère sur les sites ?" in text
    assert "où en sont les remontées automatiques ?" in text



def test_enseignes_topic_lists_real_offer_names_and_is_read_only():
    from lib.autofresh_help import build_enseignes_status

    text = build_enseignes_status()
    assert "AUTOFRESH — ENSEIGNES" in text
    for name in ("BoursoBank", "PayPal", "Wise", "Trade Republic", "Kraken"):
        assert f"• {name}" in text

    result = run_autofresh_command(
        "Autofresh enseignes",
        requester={"source": "test"},
        persist=True,
        plan=True,
        run_writers=True,
    )
    assert result["ok"] is True
    assert "BoursoBank" in result["human_summary"]
    assert result["platforms"] == []


def test_generic_help_does_not_present_one_brand_as_the_default():
    from lib.autofresh_help import build_examples, build_main_menu

    for text in (build_main_menu(), build_examples()):
        assert "[Enseigne]" in text
        assert "Kraken" not in text
