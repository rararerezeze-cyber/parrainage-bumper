from datetime import datetime, timezone

import pytest

from lib import super_parrain_bump_verify as verify


OFFER = "https://www.super-parrain.com/tableau-de-bord/codes-promo/exemple/edit"
OLD = "Whatnot\nMise à jour le 15/12/2026 12:20:01\nModifier"
NEW = ("Whatnot\nMise à jour le 18/12/2026 14:46:20\n"
       "23h59min46 secondes restantes avant de pouvoir à nouveau faire remonter votre code")
NOW = datetime(2026, 12, 18, 13, 47, tzinfo=timezone.utc)


def test_same_date_is_not_confirmation_even_when_save_was_clicked():
    before = verify.read_card([OLD])
    assert not verify.confirmed(before, verify.read_card([OLD]))
    assert verify.confirmed(before, verify.read_card([NEW]))


def test_ineligible_if_cooldown_exists_or_date_is_recent():
    assert not verify.eligible(verify.read_card([NEW]), NOW)
    assert not verify.eligible(verify.read_card([NEW.splitlines()[1]]), NOW)
    assert verify.eligible(verify.read_card([OLD]), NOW)


@pytest.mark.parametrize("cards", [[], ["Connexion"], [OLD, NEW], [OLD + "\n" + NEW]])
def test_missing_or_ambiguous_offer_date_is_not_a_success(cards):
    assert verify.read_card(cards) is None
    assert not verify.confirmed(verify.read_card([OLD]), verify.read_card(cards))


def test_a_different_origin_or_resource_is_not_an_edit_url():
    assert verify.is_edit_url(OFFER, "https://www.super-parrain.com")
    assert not verify.is_edit_url(OFFER.replace("www.super-parrain.com", "example.net"),
                                  "https://www.super-parrain.com")
    assert not verify.is_edit_url(OFFER + "/other", "https://www.super-parrain.com")


@pytest.mark.parametrize("before,after,ok", [
    (OLD, OLD, False), (OLD, NEW, True), (OLD, None, False),
])
def test_one_submission_is_counted_only_after_dashboard_confirmation(before, after, ok):
    import asyncio
    events = []

    async def submit():
        events.append("submit")

    async def reread():
        events.append("read")
        return verify.read_card([after]) if after else None

    assert asyncio.run(verify.verify_submission(verify.read_card([before]), submit, reread)) is ok
    assert events == ["submit", "read"]


def test_click_error_still_reads_back_but_never_replays():
    import asyncio
    events = []

    async def submit():
        events.append("submit")
        raise TimeoutError

    async def reread():
        events.append("read")
        return verify.read_card([NEW])

    assert asyncio.run(verify.verify_submission(verify.read_card([OLD]), submit, reread))
    assert events == ["submit", "read"]


@pytest.mark.parametrize("returncode,stats,result", [
    (0, {}, "FAILED"),
    (1, {"saves": 1, "bump_attempts": 2, "bump_unconfirmed": 1}, "FAILED"),
    (0, {"saves": 0, "bump_attempts": 0, "bump_cooldown": 38}, "SKIPPED"),
    (0, {"saves": 37, "bump_attempts": 37, "bump_cooldown": 1}, "SUCCESS"),
])
def test_cycle_result_does_not_inflate_clicks_or_cooldowns(returncode, stats, result):
    assert verify.cycle_result(returncode, stats) == result


@pytest.mark.parametrize("event,ref,mode,authorized,pending,expected", [
    ("workflow_dispatch", "refs/heads/main", "NORMAL_BUMP", True, False, True),
    ("schedule", "refs/heads/main", "NORMAL_BUMP", True, False, False),
    ("workflow_dispatch", "refs/heads/feature", "NORMAL_BUMP", True, False, False),
    ("workflow_dispatch", "refs/heads/main", "CANARY_PENDING", True, True, False),
    ("workflow_dispatch", "refs/heads/main", "NORMAL_BUMP", False, False, False),
])
def test_recovery_requires_manual_main_and_existing_write_authorization(event, ref, mode, authorized, pending, expected):
    decision = {"runtime_mode": mode, "historical_bumper_authorized": authorized,
                "canary_pending": pending}
    env = {"GITHUB_EVENT_NAME": event, "GITHUB_REF": ref, "SUPER_PARRAIN_RECOVERY": "1"}
    assert verify.recovery_authorized(decision, env) is expected
