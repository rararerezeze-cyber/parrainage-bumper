from lib.parrainage_bump_proof import parse_remaining, verify_consumed


def test_captured_account_label():
    assert parse_remaining("Boosts\n🚀 Remonter toutes mes annonces\n3/5 restante(s) aujourd'hui") == 3


def test_quota_variants_and_duplicate_controls():
    assert parse_remaining("1 / 5 restante aujourd’hui") == 1
    assert parse_remaining("0/5 restantes aujourd'hui") == 0
    assert parse_remaining("5/5 restantes aujourd'hui\n5/5 restantes aujourd'hui") == 5


def test_missing_invalid_or_conflicting_quota():
    assert parse_remaining("HTTP 200 OK") is None
    assert parse_remaining("6/5 restantes aujourd'hui") is None
    assert parse_remaining("3/5 restantes aujourd'hui\n2/5 restantes aujourd'hui") is None


def test_only_single_decrement_is_proof():
    assert verify_consumed(3, 2)
    assert verify_consumed(1, 0)
    for before, after in [(3, 3), (3, 1), (3, 4), (0, 0), (None, 2), (3, None)]:
        assert not verify_consumed(before, after)
