"""Persisted, randomized 5-slots-per-24h scheduler for bump_autres.yml.

Replaces a same-session prior attempt (cron "0 */5 * * *", then "7 */5 * *
*") that fixed GitHub's minute-0 congestion issue but kept a fixed daily
time pattern -- explicitly rejected: the actual requirement is 5 real
cycles per 24h at *varying*, non-predictable times, not a fixed cadence.

Modeled on the one proven randomized-timing precedent in this repo,
lib.super_parrain_schedule's persistent 0-3h jitter: generate once,
persist to disk, and never reroll a period that has already started. Git
history confirms bump_autres.yml itself never had a randomized schedule of
its own (always a fixed cron since creation) -- there is no prior
mechanism to restore for this specific workflow; the pattern being reused
here is super_parrain_schedule's *persistence* discipline, not a literal
prior implementation.

Architecture (poller decoupled from the real site-bump dispatch --
mirrors bump_super_parrain.yml's "poll frequently, decide from persisted
state" shape, generalized from a rolling cooldown to N fixed daily slots):

  bump_autres_scheduler.yml (frequent poll, every ~15 min, off-peak minute)
    -> tools/bump_autres_scheduler.py
      -> ensure_schedule_for(now): generate today's SLOTS_PER_DAY random
         slots ONCE, persisted to data/bump-autres-schedule.json; never
         rerolled once a Paris calendar day has started.
      -> due_undispatched_slots(): any planned slot whose time has passed
         and hasn't been dispatched yet. This IS "missed slot detection"
         -- a slot due 3 hours ago because the poller itself was delayed
         is picked up exactly the same way as one due 30 seconds ago.
      -> dispatch each due slot exactly once (workflow_dispatch on
         bump_autres.yml), mark it dispatched, persist.

  bump_autres.yml itself carries NO schedule trigger at all --
  workflow_dispatch only. It never reads or writes this schedule file, so
  a manual/test dispatch of it can never shift or redefine the 5 planned
  slots.

Period = calendar day in Europe/Paris. Slot timestamps are stored in UTC
so elapsed-time calculations are unambiguous through DST transitions.

A bucket whose window has already fully elapsed relative to `now` at
generation time gets no slot for that day (see generate_slots) -- this is
what prevents a late-in-the-day first deploy, or a scheduler recovering
from a long outage, from retroactively flooding several catch-up
dispatches in one poll. It only ever reduces a single day's count below
SLOTS_PER_DAY; it never piles missed slots up across day boundaries.

EXACTLY-ONCE ACROSS THE DISPATCH CRASH WINDOW (2026-08-31 audit)
------------------------------------------------------------------
The scheduler's own sequence -- dispatch_workflow() (a real, durable
GitHub API side effect) THEN mark_dispatched()+save_schedule() THEN a
separate workflow step commits+pushes -- is not atomic. If the runner
dies anywhere after the dispatch call succeeds but before that commit
lands (crash, OOM, cancelled run, a rebase/push conflict), the schedule
on `main` still shows the slot as "planned". The next ~15-min poll would
then see it as still due and dispatch it again -- a real second site bump
for the same logical slot -- even though the FIRST dispatch already
happened for real.

Fixed at the point that actually matters (not by reordering the
scheduler, which cannot make a GitHub API call and a git push atomic no
matter the order): every dispatch carries a deterministic slot_id()
("{period_date}:{index}") as a workflow_dispatch input, and
bump_autres.yml itself checks LEDGER_PATH before doing any real site
work, skipping cleanly if that slot_id was already recorded. This makes
re-dispatching the same logical slot -- for any reason, not just this one
crash window -- a safe, verified no-op, regardless of whether the
scheduler's own state ever successfully commits.
"""
from __future__ import annotations

import json
import random
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from lib.paths import DATA_DIR

SCHEDULE_PATH = DATA_DIR / "bump-autres-schedule.json"
# Durable exactly-once ledger, checked by bump_autres.yml itself before it
# does any real site work -- see LEDGER note below.
LEDGER_PATH = DATA_DIR / "bump-autres-dispatch-ledger.json"
LEDGER_MAX_ENTRIES = 200
TARGET_SITES = ("code", "parrainage")
MAX_RECOVERY_DISPATCHES = 1
RECOVERY_DELAY_MINUTES = 10
SLOTS_PER_DAY = 5
# Parrainage.co still had 1/5 at 02:07 UTC, but 5/5 at 04:52 UTC.
# Conservatively start new plans after 06 UTC; existing plans are immutable.
QUOTA_WINDOW_START_UTC_HOUR = 6
PARIS = ZoneInfo("Europe/Paris")
DISPATCH_MARGIN = timedelta(minutes=45)
SITE_START_MARGIN = timedelta(minutes=30)  # Site step has a 20-minute timeout.
# Guarantees a minimum gap of 2*BUCKET_MARGIN_MINUTES between two slots in
# adjacent buckets (the worst case: one slot at its bucket's latest
# possible time, the next at its bucket's earliest possible time) --
# 20min margin -> >=40min minimum gap, still leaving ~4h of real
# randomness range within each ~4.8h bucket.
BUCKET_MARGIN_MINUTES = 20
# A slot dispatched more than this long after its planned_at is reported
# as a "rattrapage" (catch-up) -- reporting only, never changes whether or
# when the dispatch itself happens.
CATCHUP_TOLERANCE_MINUTES = 20

REPO = "rararerezeze-cyber/parrainage-bumper"
WORKFLOW_FILE = "bump_autres.yml"

STATUS_PLANNED = "planned"
STATUS_DISPATCHED = "dispatched"
STATUS_SKIPPED_ELAPSED = "skipped_period_already_elapsed"
STATUS_SKIPPED_BACKLOG = "skipped_because_scheduler_was_offline"


def period_date_for(now: datetime) -> date:
    return now.astimezone(PARIS).date()


def _day_bounds(period_date: date) -> tuple[datetime, datetime]:
    def midnight(day: date) -> datetime:
        return datetime.combine(day, datetime.min.time(), PARIS).astimezone(timezone.utc)
    return midnight(period_date), midnight(period_date + timedelta(days=1))


def _dispatch_deadline(period_date: date) -> datetime:
    return _day_bounds(period_date)[1] - DISPATCH_MARGIN


def _schedule_dispatch_open(schedule: dict[str, Any], now: datetime) -> bool:
    today = period_date_for(now)
    return schedule.get("period_date") == today.isoformat() and now < _dispatch_deadline(today)


def slot_can_start(sid: str, now: datetime | None = None) -> bool:
    """Fail closed for delayed scheduled jobs, not operator/manual runs."""
    if not sid:
        return True
    now = now if now is not None else datetime.now(timezone.utc)
    today = period_date_for(now)
    day, sep, index = sid.partition(":")
    return (
        sep == ":" and day == today.isoformat()
        and index in {str(i) for i in range(SLOTS_PER_DAY)}
        and now < _day_bounds(today)[1] - SITE_START_MARGIN
    )

def _bucket_bounds(period_date: date, n: int = SLOTS_PER_DAY) -> list[tuple[datetime, datetime]]:
    start, end = _day_bounds(period_date)
    start = max(start, datetime.combine(period_date, datetime.min.time(), timezone.utc).replace(hour=QUOTA_WINDOW_START_UTC_HOUR))
    total = (end - start) / n
    return [(start + total * i, start + total * (i + 1)) for i in range(n)]


def generate_slots(
    period_date: date,
    *,
    now: datetime,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """One planned time per bucket, spanning the confirmed quota-safe daytime window
    split into SLOTS_PER_DAY equal windows within the Paris calendar day. The
    offset within each window is genuinely random, so the exact times
    vary day to day rather than forming a fixed pattern.
    """
    rng = rng or random.Random()
    slots: list[dict[str, Any]] = []
    for i, (b_start, b_end) in enumerate(_bucket_bounds(period_date)):
        b_end = min(b_end, _dispatch_deadline(period_date))
        if now >= b_end:
            slots.append(
                {
                    "index": i,
                    "planned_at": None,
                    "status": STATUS_SKIPPED_ELAPSED,
                    "dispatched_at": None,
                    "catchup": False,
                }
            )
            continue
        margin = timedelta(minutes=BUCKET_MARGIN_MINUTES)
        window_start = max(b_start, now) + margin
        window_end = b_end - margin
        if window_end <= window_start:
            # `now` lands right at the bucket's tail -- still give it a
            # real, immediate slot rather than silently dropping it.
            window_start = max(b_start, now)
            window_end = b_end
        span_seconds = max((window_end - window_start).total_seconds(), 0.0)
        offset = rng.uniform(0, span_seconds) if span_seconds > 0 else 0.0
        planned_at = window_start + timedelta(seconds=offset)
        slots.append(
            {
                "index": i,
                "planned_at": planned_at.isoformat(),
                "status": STATUS_PLANNED,
                "dispatched_at": None,
                "catchup": False,
            }
        )
    return slots


def _load_raw() -> dict[str, Any] | None:
    if not SCHEDULE_PATH.exists():
        return None
    try:
        return json.loads(SCHEDULE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_schedule() -> dict[str, Any] | None:
    """Read the persisted schedule without creating or mutating anything."""
    return _load_raw()


def save_schedule(data: dict[str, Any]) -> None:
    SCHEDULE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SCHEDULE_PATH.with_suffix(SCHEDULE_PATH.suffix + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tmp.replace(SCHEDULE_PATH)


def ensure_schedule_for(now: datetime, *, rng: random.Random | None = None) -> dict[str, Any]:
    """Return today's schedule, generating it once if this is the first
    call for this Paris calendar date. Never rerolls an already-started
    period -- the entire point of persisting it (2026-08-31 requirement:
    "ne jamais reroll les slots d'une periode deja commencee").
    """
    today = period_date_for(now)
    period = today.isoformat()
    existing = _load_raw()
    # Keep the existing plan on cutover day: same date:index identities,
    # no regeneration or replay of already issued slots.
    if existing and existing.get("period_date") == period:
        return existing
    data = {
        "version": 1,
        "period_date": period,
        "timezone": PARIS.key,
        "generated_at": now.isoformat(),
        "slots": generate_slots(today, now=now, rng=rng),
    }
    save_schedule(data)
    return data


def due_undispatched_slots(schedule: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    if not _schedule_dispatch_open(schedule, now):
        return []
    out = []
    for slot in schedule.get("slots") or []:
        if slot.get("status") != STATUS_PLANNED:
            continue
        planned_raw = slot.get("planned_at")
        if not planned_raw:
            continue
        planned_at = datetime.fromisoformat(planned_raw)
        if planned_at <= now:
            out.append(slot)
    return sorted(out, key=lambda s: s["planned_at"])


def skip_overdue_backlog(
    schedule: dict[str, Any], *, now: datetime
) -> tuple[dict[str, Any], list[int]]:
    """Keep only the latest due slot after a scheduler outage.

    Dispatching five hours-old slots simultaneously caused cancelled GitHub
    jobs and can violate normal platform bump cadence. Mark older missed
    slots explicitly (not as successful) and run at most the latest one.
    """
    today = period_date_for(now)
    if schedule.get("period_date") == today.isoformat() and now >= _dispatch_deadline(today):
        expired = []
        for slot in schedule.get("slots") or []:
            if slot.get("status") == STATUS_PLANNED:
                slot.update(status=STATUS_SKIPPED_BACKLOG, skipped_at=now.isoformat(),
                            skip_reason="paris_day_dispatch_deadline")
                expired.append(slot["index"])
        return schedule, expired
    due = due_undispatched_slots(schedule, now)
    if len(due) <= 1:
        return schedule, []
    skipped_indices: list[int] = []
    for missed in due[:-1]:
        index = int(missed["index"])
        for slot in schedule.get("slots") or []:
            if slot.get("index") == index and slot.get("status") == STATUS_PLANNED:
                slot["status"] = STATUS_SKIPPED_BACKLOG
                slot["skipped_at"] = now.isoformat()
                slot["skip_reason"] = "scheduler_offline_multiple_overdue_slots"
                skipped_indices.append(index)
                break
    return schedule, skipped_indices


def mark_dispatched(schedule: dict[str, Any], index: int, *, now: datetime) -> dict[str, Any]:
    for slot in schedule.get("slots") or []:
        if slot.get("index") == index:
            planned_at = datetime.fromisoformat(slot["planned_at"])
            slot["status"] = STATUS_DISPATCHED
            slot["dispatched_at"] = now.isoformat()
            slot["catchup"] = (now - planned_at) > timedelta(minutes=CATCHUP_TOLERANCE_MINUTES)
            break
    return schedule


def slot_id(period_date: str, index: int) -> str:
    """Deterministic identifier for one logical daily slot -- derived
    purely from already-persisted data (no new randomness/timing), stable
    across any number of re-dispatches of the same slot."""
    return f"{period_date}:{index}"


def _load_ledger() -> dict[str, Any]:
    if not LEDGER_PATH.exists():
        return {
            "version": 1,
            "dispatched_slot_ids": [],
            "site_completions": {},
            "retryable_sites": {},
        }
    try:
        data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise RuntimeError("Unreadable bump ledger; refusing site access") from exc
    if not (
        isinstance(data, dict)
        and data.get("version") == 1
        and isinstance(data.get("dispatched_slot_ids"), list)
        and all(isinstance(sid, str) and sid for sid in data["dispatched_slot_ids"])
    ):
        raise RuntimeError("Invalid bump ledger; refusing site access")

    completions = data.setdefault("site_completions", {})
    retryable = data.setdefault("retryable_sites", {})
    if not isinstance(completions, dict) or not isinstance(retryable, dict):
        raise RuntimeError("Invalid bump ledger site state; refusing site access")
    for mapping in (completions, retryable):
        for sid, sites in mapping.items():
            if not isinstance(sid, str) or not sid or not isinstance(sites, list):
                raise RuntimeError("Invalid bump ledger site state; refusing site access")
            if any(site not in TARGET_SITES for site in sites):
                raise RuntimeError("Invalid bump ledger site id; refusing site access")
    return data


def _save_ledger(data: dict[str, Any]) -> None:
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER_PATH.with_suffix(LEDGER_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(LEDGER_PATH)


def completed_sites_for_slot(sid: str) -> set[str]:
    if not sid:
        return set()
    data = _load_ledger()
    explicit = set((data.get("site_completions") or {}).get(sid) or [])
    if explicit:
        return explicit
    if sid in (data.get("dispatched_slot_ids") or []):
        # Legacy slot-level records predate per-site accounting. Treat them as
        # consumed to preserve the old no-replay safety guarantee.
        return set(TARGET_SITES)
    return set()


def retryable_sites_for_slot(sid: str) -> set[str]:
    if not sid:
        return set()
    data = _load_ledger()
    return set((data.get("retryable_sites") or {}).get(sid) or [])


def sites_for_slot_attempt(sid: str) -> list[str]:
    """Sites that may be touched by this dispatch.

    First dispatch: both sites. Recovery dispatch: only explicitly retryable
    sites that are not already completed. Unknown/unsafe partial outcomes are
    never replayed automatically.
    """
    if not sid:
        return list(TARGET_SITES)
    data = _load_ledger()
    if sid in (data.get("dispatched_slot_ids") or []):
        return []
    completions_map = data.get("site_completions") or {}
    retryable_map = data.get("retryable_sites") or {}
    if sid not in completions_map and sid not in retryable_map:
        return list(TARGET_SITES)
    completed = set(completions_map.get(sid) or [])
    retryable = set(retryable_map.get(sid) or [])
    return [site for site in TARGET_SITES if site in retryable and site not in completed]


def is_slot_already_processed(sid: str) -> bool:
    if not sid:
        return False
    return sid in (_load_ledger().get("dispatched_slot_ids") or [])


def record_site_outcomes(
    sid: str,
    *,
    completed_sites: list[str] | tuple[str, ...] | set[str] = (),
    retryable_sites: list[str] | tuple[str, ...] | set[str] = (),
) -> dict[str, Any]:
    if not sid:
        raise ValueError("slot id required")
    completed = {site for site in completed_sites if site in TARGET_SITES}
    retryable = {site for site in retryable_sites if site in TARGET_SITES}

    data = _load_ledger()
    completions_map = data.setdefault("site_completions", {})
    retryable_map = data.setdefault("retryable_sites", {})

    merged = set(completions_map.get(sid) or [])
    merged.update(completed)
    if merged:
        completions_map[sid] = [site for site in TARGET_SITES if site in merged]

    retryable.difference_update(merged)
    if retryable:
        retryable_map[sid] = [site for site in TARGET_SITES if site in retryable]
    else:
        retryable_map.pop(sid, None)

    ids = data.setdefault("dispatched_slot_ids", [])
    if set(TARGET_SITES).issubset(merged) and sid not in ids:
        ids.append(sid)

    # Keep the legacy full-slot list bounded. Site maps are pruned by the same
    # logical horizon using insertion order, without inventing outcomes.
    if len(ids) > LEDGER_MAX_ENTRIES:
        data["dispatched_slot_ids"] = ids[-LEDGER_MAX_ENTRIES:]
    for key in ("site_completions", "retryable_sites"):
        mapping = data.get(key) or {}
        if len(mapping) > LEDGER_MAX_ENTRIES:
            keep = list(mapping.keys())[-LEDGER_MAX_ENTRIES:]
            data[key] = {k: mapping[k] for k in keep}

    _save_ledger(data)
    return data


def record_slot_processed(sid: str) -> dict[str, Any]:
    """Compatibility helper: mark both target sites completed."""
    return record_site_outcomes(sid, completed_sites=TARGET_SITES, retryable_sites=())


def retryable_incomplete_slots(
    schedule: dict[str, Any],
    now: datetime,
) -> list[dict[str, Any]]:
    """Previously dispatched slots eligible for one safe, site-scoped recovery."""
    if not _schedule_dispatch_open(schedule, now):
        return []
    out = []
    for slot in schedule.get("slots") or []:
        if slot.get("status") != STATUS_DISPATCHED:
            continue
        sid = slot_id(schedule.get("period_date") or "", slot.get("index"))
        retryable = retryable_sites_for_slot(sid)
        if not retryable:
            continue
        if int(slot.get("recovery_count") or 0) >= MAX_RECOVERY_DISPATCHES:
            continue
        baseline_raw = slot.get("recovery_dispatched_at") or slot.get("dispatched_at")
        if not baseline_raw:
            continue
        baseline = datetime.fromisoformat(baseline_raw)
        if (now - baseline) < timedelta(minutes=RECOVERY_DELAY_MINUTES):
            continue
        out.append(slot)
    return sorted(out, key=lambda s: s.get("dispatched_at") or "")


def mark_recovery_dispatched(
    schedule: dict[str, Any],
    index: int,
    *,
    now: datetime,
) -> dict[str, Any]:
    for slot in schedule.get("slots") or []:
        if slot.get("index") == index:
            slot["recovery_count"] = int(slot.get("recovery_count") or 0) + 1
            slot["recovery_dispatched_at"] = now.isoformat()
            break
    return schedule



def dispatch_workflow(token: str, *, ref: str = "main", slot_id: str | None = None) -> None:
    body: dict[str, Any] = {"ref": ref}
    if slot_id:
        body["inputs"] = {"slot_id": slot_id}
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/dispatches",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "autofresh-bump-scheduler",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=30):
        pass


def fetch_last_run(token: str) -> dict[str, Any] | None:
    """Light cross-check for the Slack 'erreur eventuelle' line -- the
    most recent bump_autres.yml run's own conclusion. Best-effort by
    design (see callers): must never block or fail schedule-driven
    dispatch on its own account.
    """
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/runs?per_page=1",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "autofresh-bump-scheduler",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    runs = body.get("workflow_runs") or []
    return runs[0] if runs else None


def summarize(schedule: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    """Pure summary over an already-loaded schedule -- what the Slack
    'Autofresh bump' status is built from."""
    slots = schedule.get("slots") or []
    plannable = [s for s in slots if s.get("status") in (STATUS_PLANNED, STATUS_DISPATCHED)]
    done = [s for s in slots if s.get("status") == STATUS_DISPATCHED]
    pending = sorted(
        (s for s in slots if s.get("status") == STATUS_PLANNED),
        key=lambda s: s["planned_at"],
    )
    next_slot = pending[0] if pending else None
    last_done = max(done, key=lambda s: s["dispatched_at"]) if done else None
    period = schedule.get("period_date") or ""
    completed_cycles = 0
    per_site_completed = {site: 0 for site in TARGET_SITES}
    partial_cycles = 0
    retryable_cycles = 0
    for slot in plannable:
        sid = slot_id(period, slot.get("index"))
        completed = completed_sites_for_slot(sid)
        for site in TARGET_SITES:
            if site in completed:
                per_site_completed[site] += 1
        if set(TARGET_SITES).issubset(completed):
            completed_cycles += 1
        elif completed:
            partial_cycles += 1
        if retryable_sites_for_slot(sid):
            retryable_cycles += 1

    return {
        "period_date": schedule.get("period_date"),
        "cycles_planned": len(plannable),
        "cycles_done": len(done),
        "cycles_completed": completed_cycles,
        "per_site_completed": per_site_completed,
        "partial_cycles": partial_cycles,
        "retryable_cycles": retryable_cycles,
        "next_planned_at": next_slot["planned_at"] if next_slot else None,
        "last_dispatched_at": last_done["dispatched_at"] if last_done else None,
        "any_catchup": any(s.get("catchup") for s in done),
    }


def format_bump_status_fr(summary: dict[str, Any], *, last_run: dict[str, Any] | None) -> str:
    lines = ["*Bumper Code-Parrainage / Parrainage.co*"]
    lines.append(f"• cycles prévus aujourd'hui : {summary['cycles_planned']}")
    lines.append(f"• cycles déclenchés (pas une preuve de bump) : {summary['cycles_done']}/{summary['cycles_planned']}")
    recorded = summary.get("per_site_completed") or {}
    for site, label in (("code", "Code-Parrainage"), ("parrainage", "Parrainage.co")):
        lines.append(
            f"• {label} : {recorded.get(site, 0)}/{summary['cycles_planned']} cycles enregistrés "
            "(historique non réaudité)"
        )
    if summary.get("next_planned_at"):
        lines.append(f"• prochain passage prévu : {summary['next_planned_at']} (planning aléatoire)")
    else:
        lines.append("• prochain passage prévu : plus de créneau aujourd'hui (nouveau planning demain)")
    lines.append(
        f"• dernier passage : {summary['last_dispatched_at']}"
        if summary.get("last_dispatched_at")
        else "• dernier passage : aucun aujourd'hui"
    )
    lines.append(f"• rattrapage : {'oui' if summary.get('any_catchup') else 'non'}")
    if last_run and last_run.get("conclusion") not in (None, "success"):
        lines.append(f"• erreur : dernier run GitHub Actions = {last_run.get('conclusion')}")
    return "\n".join(lines)
