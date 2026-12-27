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


def test_delayed_quota_confirmation_is_read_only():
    import asyncio
    from lib.parrainage_bump_proof import observe_consumption

    reads = iter([5, None, 4])
    waits = []

    async def read():
        return next(reads)

    async def sleep(delay):
        waits.append(delay)

    assert asyncio.run(observe_consumption(5, read, sleep=sleep)) == (True, [5, None, 4])
    assert waits == [3, 6]


def test_bounded_observation_does_not_invent_success():
    import asyncio
    from lib.parrainage_bump_proof import observe_consumption

    async def sleep(delay):
        pass

    async def unchanged():
        return 5

    async def ambiguous():
        return 3

    assert asyncio.run(observe_consumption(5, unchanged, sleep=sleep)) == (False, [5] * 5)
    assert asyncio.run(observe_consumption(5, ambiguous, sleep=sleep)) == (False, [3])


def test_session_error_stops_observation():
    import asyncio
    import pytest
    from lib.parrainage_bump_proof import observe_consumption

    async def read():
        raise RuntimeError("session lost")

    with pytest.raises(RuntimeError, match="session lost"):
        asyncio.run(observe_consumption(5, read))


def test_quota_variants_and_private_diagnostics():
    from lib.parrainage_bump_proof import quota_diagnostics
    assert parse_remaining("3/5 boosts restants aujourd’hui") == 3
    assert parse_remaining("3/5 restant(s) aujourd'hui") == 3
    assert parse_remaining("3/5") is None
    d = quota_diagnostics("private offer title; 3/5 boosts")
    assert d == {"numeric_candidates": [3], "explicit_remaining_candidates": [], "has_remaining_label": False, "has_boost_control": False}
