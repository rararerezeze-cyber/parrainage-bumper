"""Conservative proof of a single official Parrainage.co boost.

Account capture data/captures/parrainage-co-raw.txt records the label
"3/5 restante(s) aujourd'hui". HTTP success alone does not prove a boost.
The counter confirms quota consumption, not the public position of each ad.
"""
from __future__ import annotations

import re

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
