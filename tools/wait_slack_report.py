"""Wait for the report's existing Paris send window, without sending anything."""
from datetime import datetime, timezone
import os
import time

from tools.slack_daily_status import PARIS, daily_send_window


def seconds_until_window(now: datetime) -> float | None:
    local = now.astimezone(PARIS)
    if local.hour != 23 or local.minute < 40:
        return None
    if daily_send_window(now):
        return 0
    target = local.replace(minute=52, second=0, microsecond=0)
    remaining = (target - local).total_seconds()
    return remaining if remaining > 0 else None


def wait_for_window(clock, sleep) -> str | None:
    initial = clock()
    delay = seconds_until_window(initial)
    if delay is None:
        return None
    if delay:
        sleep(delay)
    current = clock()
    if not daily_send_window(current) or current.astimezone(PARIS).date() != initial.astimezone(PARIS).date():
        return None
    return current.astimezone(PARIS).date().isoformat()


if __name__ == "__main__":
    period = wait_for_window(lambda: datetime.now(timezone.utc), time.sleep)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"eligible={'true' if period else 'false'}\nperiod={period or ''}\n")
    print("Paris report window opened" if period else "Outside Paris report window; no send")
