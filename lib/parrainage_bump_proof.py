"""Conservative proof of a single official Parrainage.co boost.

Account capture data/captures/parrainage-co-raw.txt records the label
"3/5 restante(s) aujourd'hui". HTTP success alone does not prove a boost.
The counter confirms quota consumption, not the public position of each ad.
"""
from __future__ import annotations

import re
import asyncio
from collections.abc import Awaitable, Callable

_QUOTA = re.compile(
    r"(?<![\d/])(\d+)\s*/\s*5\s+restante(?:s|\(s\))?\s+aujourd['’]hui",
    re.IGNORECASE,
)


def parse_remaining(text: str) -> int | None:
    values = {int(value) for value in _QUOTA.findall(text or "")}
    if len(values) != 1:
        return None
    value = next(iter(values))
    return value if 0 <= value <= 5 else None


def verify_consumed(before: int | None, after: int | None) -> bool:
    return (
        before is not None
        and after is not None
        and 1 <= before <= 5
        and after == before - 1
    )


async def observe_consumption(
    before: int,
    read_remaining: Callable[[], Awaitable[int | None]],
    *,
    delays: tuple[float, ...] = (0, 3, 6, 12, 20),
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[bool, list[int | None]]:
    """Read-only bounded observation; never issue or replay the boost.

    A stale/missing quota can settle after the redirect. An unexpected valid
    change (reset or multiple boosts) cannot prove this specific action.
    Exceptions from the reader (auth loss, rate limit, etc.) propagate.
    """
    observations: list[int | None] = []
    if not 1 <= before <= 5:
        return False, observations
    for delay in delays:
        if delay:
            await sleep(delay)
        after = await read_remaining()
        observations.append(after)
        if verify_consumed(before, after):
            return True, observations
        if after is not None and after != before:
            break
    return False, observations
