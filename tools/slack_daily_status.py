#!/usr/bin/env python3
"""Daily read-only Slack dashboard for AutoFresh."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lib.slack_controls import command_button

DATA_DIR = ROOT / "data"
SCHEDULE_PATH = DATA_DIR / "bump-autres-schedule.json"
LEDGER_PATH = DATA_DIR / "bump-autres-dispatch-ledger.json"
MONITOR_PATH = DATA_DIR / "captures" / "monitor-last-report.json"
MONITOR_BATCH_PATH = DATA_DIR / "captures" / "monitor-auto-accept-batch.json"
MONITOR_MAX_AGE = timedelta(hours=36)
CAPTURE_PATH = DATA_DIR / "captures" / "slack-daily-status.json"
RCTV_LISTINGS_URL = "https://www.referralcode.tv/my-account/?tab=listings"
ACCOUNT_SHORTCUTS = (
    ("referraldrop", "ReferralDrop", "https://referraldrop.com/en/user/TheSuperPenguins"),
    ("1parrainage", "1Parrainage", "https://www.1parrainage.com/espace_parrain/"),
    ("super_parrain", "Super-Parrain", "https://www.super-parrain.com/users/adrien-b-8"),
    ("parrainage_co", "Parrainage.co", "https://parrainage.co/account/offers"),
    ("referralcodes", "ReferralCodes", "https://referralcodes.com/profile"),
)
PARIS = ZoneInfo("Europe/Paris")
CATCHUP_TOLERANCE = timedelta(minutes=20)

FIELD_LABELS = {
    "personal_code": "code de parrainage",
    "personal_link": "lien de parrainage",
    "referee_reward": "gain filleul",
    "referrer_reward": "gain parrain",
    "conditions": "conditions",
    "min_deposit": "dépôt minimum",
    "min_spend": "dépense minimum",
    "trade_min": "minimum de trade",
    "qualification_days": "délai",
    "expiry_date": "expiration",
    "reward_type": "type de récompense",
}


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    except Exception:
        return None


def _paris_time(value: datetime | None) -> str:
    return value.astimezone(PARIS).strftime("%H:%M") if value else "—"


def _program_label(program: str) -> str:
    special = {
        "igraal": "iGraal",
        "totalenergies": "TotalEnergies",
        "nrjmobile": "NRJ Mobile",
        "traderepublic": "Trade Republic",
        "boursobank": "BoursoBank",
        "kraken": "Kraken",
    }
    return special.get(program.lower(), program.replace("-", " ").title())


def _command_value(command: str, suffix: str) -> str:
    return json.dumps(
        {"command": command, "correlation_id": f"daily:{suffix}", "origin": "daily_status"},
        ensure_ascii=False,
        separators=(",", ":"),
    )[:2000]


def _command_button(label: str, command: str, suffix: str) -> dict[str, Any]:
    return {
        "type": "button",
        "action_id": "autofresh_command",
        "text": {"type": "plain_text", "text": label[:75]},
        "value": _command_value(command, suffix),
    }


def _rctv_button(label: str = "Remonter ReferralCode.tv") -> dict[str, Any]:
    return {
        "type": "button",
        "style": "primary",
        "action_id": "autofresh_open_rctv",
        "text": {"type": "plain_text", "text": label[:75]},
        "url": RCTV_LISTINGS_URL,
    }


def _account_button(slug: str, name: str, url: str) -> dict[str, Any]:
    """Open a site in the operator browser; never authenticate or dispatch a write."""
    return {
        "type": "button",
        "action_id": f"autofresh_open_{slug}",
        "text": {"type": "plain_text", "text": name},
        "url": url,
    }


def filter_actionable_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hide reconciled candidates and observations locked by an operator."""
    try:
        from lib.operator_overrides import OperatorOverrideStore, resolve_effective_value
        store = OperatorOverrideStore()
    except Exception:
        return list(candidates or [])

    from lib.monitor.rejections import is_rejected_candidate
    out = []
    for item in candidates or []:
        program = str(item.get("program") or "").strip().lower()
        field = str(item.get("field") or "").strip()
        observed = item.get("observed")
        if not program or not field or observed is None:
            out.append(item)
            continue
        if is_rejected_candidate(program, field, str(observed)):
            continue
        try:
            # The monitor keeps the public observation, but auto-accept rejects
            # any override for this field. Do not present it as an actionable
            # replacement for the operator's value in the daily dashboard.
            if any(o.field == field for o in store.list_for_program(program)):
                continue
            effective = resolve_effective_value(
                program,
                field,
                canonical=None if item.get("canonical") is None else str(item.get("canonical")),
                store=store,
            )
            if str(effective.value or "").strip() == str(observed).strip():
                continue
        except Exception:
            pass
        out.append(item)
    return out


def build_dashboard_data(*, now: datetime, schedule: dict[str, Any], ledger: dict[str, Any],
                         candidates: list[dict[str, Any]], super_info: dict[str, Any],
                         monitor_info: dict[str, Any] | None = None) -> dict[str, Any]:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    period = str(schedule.get("period_date") or "")
    slots = schedule.get("slots") or []
    current_period = period == now.astimezone(PARIS).date().isoformat()
    schedule_missing = not current_period or not bool(slots)
    skipped_slots = sum(
        1 for slot in slots
        if slot.get("status") in {
            "skipped_period_already_elapsed",
            "skipped_because_scheduler_was_offline",
        }
    ) if current_period else 0
    due_slots, future_slots = [], []
    overdue_slot_ids: set[str] = set()

    if current_period:
        for slot in slots:
            planned = _dt(slot.get("planned_at"))
            if planned is None:
                continue
            slot_id = f"{period}:{int(slot.get('index', 0))}"
            if planned <= now:
                due_slots.append(slot)
                if planned + CATCHUP_TOLERANCE < now:
                    overdue_slot_ids.add(slot_id)
            else:
                future_slots.append(slot)

    completions = ledger.get("site_completions") or {}
    due_ids = {f"{period}:{int(s.get('index', 0))}" for s in due_slots} if current_period else set()
    site_rows = {}
    for site in ("code", "parrainage"):
        site_rows[site] = {
            "done_due": sum(1 for sid in due_ids if site in (completions.get(sid) or [])),
            "due": len(due_ids),
            "future": len(future_slots),
            "overdue_missing": sum(1 for sid in overdue_slot_ids if site not in (completions.get(sid) or [])),
        }

    # An issued slot without a verified receipt is not a proven failed bump.
    issued_ids = {f"{period}:{int(s.get('index', 0))}" for s in due_slots if s.get("status") == "dispatched"}
    retryable = ledger.get("retryable_sites") or {}
    site_rows["parrainage"]["unconfirmed_due"] = sum(1 for sid in issued_ids if "parrainage" not in (completions.get(sid) or []) and "parrainage" not in (retryable.get(sid) or []))
    next_slot = min((_dt(s.get("planned_at")) for s in future_slots), default=None) if future_slots else None
    actionable = list(candidates or [])
    # Public-source candidates are unconfirmed signals, not operator actions.
    action_required = (
        schedule_missing or skipped_slots > 0
        or any(r["overdue_missing"] > 0 for r in site_rows.values())
    )
    monitor_info = monitor_info or {"health": "unknown", "reasons": ["état du monitor indisponible"]}
    if monitor_info.get("health") not in {"healthy", "partial"}:
        action_required = True

    super_next = _dt(super_info.get("next_at"))
    super_last = _dt(super_info.get("last_at"))
    super_eligible = bool(super_info.get("eligible"))
    if super_info.get("paused"):
        super_health = "paused"
    elif super_info.get("auth_block_reason"):
        super_health = "auth_blocked"
        action_required = True
    elif super_eligible and super_next and now - super_next > timedelta(hours=4):
        super_health = "late"
        action_required = True
    elif super_eligible:
        super_health = "eligible"
    elif super_last:
        super_health = "waiting"
    else:
        super_health = "unknown"
        action_required = True

    return {
        "generated_at": now.isoformat(),
        "period": period,
        "current_period": current_period,
        "total_slots": len(slots) if current_period else 0,
        "schedule_missing": schedule_missing,
        "skipped_slots": skipped_slots,
        "due_slots": len(due_ids),
        "future_slots": len(future_slots),
        "next_slot": next_slot.isoformat() if next_slot else None,
        "sites": site_rows,
        "candidates": actionable,
        "monitor": monitor_info,
        "super": {
            **super_info,
            "last_at": super_last.isoformat() if super_last else None,
            "next_at": super_next.isoformat() if super_next else None,
            "health": super_health,
        },
        "action_required": action_required,
    }


def _site_line(label: str, row: dict[str, Any], total: int, *, missed_day: int = 0) -> str:
    due = int(row.get("due") or 0)
    done = int(row.get("done_due") or 0)
    overdue = int(row.get("overdue_missing") or 0)
    uncertain = int(row.get("unconfirmed_due") or 0)
    icon = "\u2705" if done == due and not missed_day else "\u26a0\ufe0f"
    if not due and not missed_day:
        icon = "🕒"
    notes = []
    if uncertain:
        notes.append(f"{uncertain} non confirm\u00e9e{'s' if uncertain > 1 else ''}")
    if missed_day:
        notes.append(f"{missed_day} cr\u00e9neau{'x' if missed_day > 1 else ''} perdu{'s' if missed_day > 1 else ''}")
    late = max(0, overdue - uncertain - missed_day)
    if late:
        notes.append(f"{late} en retard")
    elif done < due and not notes:
        notes.append("en cours")
    return f"{icon} *{label}* : {done}/{total} confirm\u00e9es" + (" \u00b7 " + " \u00b7 ".join(notes) if notes else "")



def _parrainage_line(row: dict[str, Any], total: int, *, missed_day: int = 0) -> str:
    quota = row.get("quota") or {}
    used = quota.get("used")
    done = int(row.get("done_due") or 0)
    due = int(row.get("due") or 0)
    uncertain = int(row.get("unconfirmed_due") or 0)
    final = quota.get("final") is True
    if type(used) is int and 0 <= used <= 5 and (used or final):
        icon = "✅" if used == 5 else ("🕒" if due < total else "⚠️")
        prefix = "" if final else "≥"
        suffix = "" if final else " · dernier non vérifié"
        return f"{icon} *Parrainage.co* : {prefix}{used}/5 quota utilisé{suffix}"
    if done or not due:
        return _site_line("Parrainage.co", row, total, missed_day=missed_day)
    tail = f" · {uncertain} non confirmée{'s' if uncertain != 1 else ''}" if uncertain else ""
    if missed_day:
        tail += f" · {missed_day} créneau{'x' if missed_day > 1 else ''} perdu{'s' if missed_day > 1 else ''}"
    return "⚠️ *Parrainage.co* : quota non vérifié" + tail


def dashboard_action_blocks() -> list[dict[str, Any]]:
    blocks = []
    # Keep two compact rows. Code-Parrainage is a direct account shortcut,
    # placed alongside ReferralCode.tv to avoid an extra row.
    blocks.append(
        {
            "type": "actions",
            "block_id": "autofresh_daily_main",
            "elements": [
                _command_button("Remontées", "Autofresh bump", "bump"),
                _rctv_button(),
                command_button("Commandes", "Autofresh menu", origin="daily", suffix="menu"),
                _account_button("code_parrainage", "Code parrainage", "https://code-parrainage.net/login"),
            ],
        }
    )
    blocks.append({
        "type": "actions",
        "block_id": "autofresh_daily_accounts",
        "elements": [_account_button(slug, name, url) for slug, name, url in ACCOUNT_SHORTCUTS],
    })
    return blocks


def build_payload(data: dict[str, Any], channel: str) -> dict[str, Any]:
    now = _dt(data.get("generated_at")) or datetime.now(timezone.utc)
    sites = data.get("sites") or {}
    super_info = data.get("super") or {}
    if data.get("schedule_missing") or not data.get("total_slots"):
        lines = ["\u26a0\ufe0f *Remont\u00e9es* : planning du jour absent"]
    else:
        missed = int(data.get("skipped_slots") or 0)
        total = int(data["total_slots"])
        lines = [
            _site_line("Code-Parrainage", sites.get("code") or {}, total, missed_day=missed),
            _parrainage_line(sites.get("parrainage") or {}, total, missed_day=missed),
        ]
    next_slot = _dt(data.get("next_slot"))
    future = int(data.get("future_slots") or 0)
    if next_slot:
        lines.append(f"\U0001f552 *Prochaine* : {_paris_time(next_slot)} \u00b7 {future} restante{'s' if future != 1 else ''}")

    health = str(super_info.get("health") or "")
    next_at = _dt(super_info.get("next_at"))
    if health == "paused":
        # Paused integrations do not need a daily status line.
        pass
    elif health == "auth_blocked":
        lines.append("\u26a0\ufe0f *Super-Parrain* : connexion bloqu\u00e9e \u00b7 aucune remont\u00e9e au dernier essai")
    elif health == "late":
        lines.append("\u26a0\ufe0f *Super-Parrain* : en retard")
    elif health == "eligible":
        lines.append("\U0001f552 *Super-Parrain* : prochain passage attendu")
    elif health == "waiting":
        when = f" \u00b7 prochain {_paris_time(next_at)}" if next_at else ""
        lines.append(f"\u2705 *Super-Parrain* : dernier cycle confirm\u00e9{when}")
    else:
        lines.append("\u26a0\ufe0f *Super-Parrain* : non confirm\u00e9")

    monitor_info = data.get("monitor") or {}
    monitor_healthy = monitor_info.get("health") == "healthy"
    # Offer-monitor observations remain in the capture and separate alerts.
    # The daily report is reserved for bump status.
    details = monitor_info.get("run_url")
    context = f"Mis \u00e0 jour {_paris_time(now)} (Paris)"
    if details and not monitor_healthy:
        context += f" \u00b7 <{details}|D\u00e9tails de la veille>"
    header = f"AutoFresh \u00b7 {now.astimezone(PARIS):%d/%m}"
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": header}},
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": context}]},
    ]

    blocks.extend(dashboard_action_blocks())
    # Public-offer signals are available through separate notifications only.
    # Never add a program-specific "Voir ..." button to this daily dashboard.

    return {
        "channel": channel,
        "text": header + "\n" + "\n".join(lines),
        "blocks": blocks,
        "unfurl_links": False,
        "unfurl_media": False,
    }


def fetch_monitor_run() -> dict[str, Any] | None:
    """Read the latest main run; absence/auth/API failure is never healthy."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "rararerezeze-cyber/parrainage-bumper")
    if not token:
        return None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/workflows/monitor_offers.yml/runs?branch=main&per_page=1",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            runs = json.load(response).get("workflow_runs") or []
        return runs[0] if runs else None
    except Exception:
        return None


def monitor_health(now: datetime, report: dict[str, Any], batch: dict[str, Any],
                   run: dict[str, Any] | None) -> dict[str, Any]:
    reasons = []
    limitations = []
    observed_at = _dt(report.get("generated_at"))
    if observed_at is None:
        reasons.append("aucune observation datée disponible")
    elif observed_at > now or now - observed_at > MONITOR_MAX_AGE:
        reasons.append("observations périmées (plus de 36 h) ou date invalide")
    errors = int((report.get("by_status") or {}).get("ERROR") or 0)
    known_antibot = int((report.get("by_failure_code") or {}).get("403_ANTIBOT") or 0)
    if errors and errors == known_antibot:
        limitations.append(f"{errors} source(s) inaccessibles (protection anti-bot 403), sans contournement")
    elif errors:
        reasons.append(f"{errors} source(s) en échec d'observation")
    if run is None:
        reasons.append("santé GitHub du monitor indisponible")
    else:
        started = _dt(run.get("created_at"))
        if started is None or now - started > MONITOR_MAX_AGE:
            reasons.append("dernière exécution absente ou périmée")
        if run.get("status") != "completed":
            reasons.append("dernière exécution encore en cours")
        elif run.get("conclusion") != "success":
            reasons.append(f"dernière exécution : {run.get('conclusion') or 'résultat inconnu'}")
        if str(report.get("run_id") or "") != str(run.get("id") or ""):
            reasons.append("observations non persistées pour la dernière exécution")
    same_batch = bool(report.get("run_id")) and str(batch.get("run_id")) == str(report.get("run_id"))
    failed = int(batch["failed_writes"]) if same_batch and batch.get("failed_writes") is not None else None
    if same_batch and (failed or batch.get("ok") is not True):
        reasons.append(f"{failed} écriture(s) de contenu en échec" if failed is not None
                       else "réconciliation des writers en échec (nombre indisponible)")
    elif same_batch and batch.get("reason") == "observation_only":
        reasons.append("writers non exécutés lors du dernier passage (observation seule)")
    elif not same_batch:
        reasons.append("résultat des writers absent pour cette observation")
    return {
        "health": "degraded" if reasons else ("partial" if limitations else "healthy"),
        "reasons": reasons + limitations,
        "observed_at": observed_at.isoformat() if observed_at else None,
        "source_errors": errors, "failed_writes": failed, "run_url": (run or {}).get("html_url"),
    }


def fetch_super_paused() -> bool:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "rararerezeze-cyber/parrainage-bumper")
    if not token:
        return False
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/workflows/bump_super_parrain.yml", headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.load(response).get("state") == "disabled_manually"
    except Exception:
        return False


def runtime_data(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    schedule = _load_json(SCHEDULE_PATH, {})
    ledger = _load_json(LEDGER_PATH, {})
    monitor = _load_json(MONITOR_PATH, {})
    candidates = filter_actionable_candidates(monitor.get("candidates") or [])
    try:
        from lib.super_parrain_schedule import current_jitter_minutes, is_eligible, last_super_action_at, last_auth_blocker
        eligible, next_at, _ = is_eligible(now)
        last_at = last_super_action_at()
        blocker = last_auth_blocker()
        if blocker and blocker["retry_at"] > now:
            eligible = False
            next_at = max(next_at, blocker["retry_at"])
        super_info = {
            "auth_block_reason": blocker["reason"] if blocker else None,
            "eligible": eligible,
            "next_at": next_at.isoformat(),
            "last_at": last_at.isoformat() if last_at else None,
            "jitter_minutes": current_jitter_minutes(),
        }
    except Exception:
        super_info = {"eligible": False, "next_at": None, "last_at": None, "jitter_minutes": None}
    super_info["paused"] = fetch_super_paused()
    health = monitor_health(now, monitor, _load_json(MONITOR_BATCH_PATH, {}), fetch_monitor_run())
    data = build_dashboard_data(now=now, schedule=schedule, ledger=ledger, candidates=candidates,
                                super_info=super_info, monitor_info=health)
    if data["current_period"]:
        expected = {int(s["index"]) for s in schedule.get("slots", [])
                    if s.get("status") == "dispatched" and _dt(s.get("planned_at"))
                    and _dt(s["planned_at"]) <= now}
        if expected and os.environ.get("GITHUB_TOKEN"):
            from tools.parrainage_quota_report import fetch_quota_report
            repo = os.environ.get("GITHUB_REPOSITORY", "rararerezeze-cyber/parrainage-bumper")
            data["sites"]["parrainage"]["quota"] = fetch_quota_report(repo, data["period"], expected)
    return data


def deliver(payload: dict[str, Any], token: str) -> str:
    """One attempt only; distinguish explicit acknowledgement from ambiguity."""
    req = urllib.request.Request(
        "https://slack.com/api/chat.postMessage",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            try:
                body = json.loads(response.read().decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                print("::error::Slack chat.postMessage returned invalid JSON; delivery unconfirmed")
                return "unconfirmed"
            if isinstance(body, dict) and body.get("ok") is True:
                return "confirmed"
            if isinstance(body, dict) and body.get("ok") is False:
                print("::error::Slack chat.postMessage explicitly rejected the request")
                return "rejected"
            print("::error::Slack chat.postMessage returned no explicit acknowledgement")
            return "unconfirmed"
    except urllib.error.HTTPError as exc:
        # Without a valid Slack acknowledgement, do not infer whether a write happened.
        print(f"::error::Slack chat.postMessage HTTP {exc.code}; delivery unconfirmed")
        return "unconfirmed"
    except Exception as exc:
        print(f"::error::Slack chat.postMessage transport error: {type(exc).__name__}; delivery unconfirmed")
        return "unconfirmed"


def record_delivery(status: str, started_at: datetime, observed_at: datetime,
                    *, data: dict[str, Any] | None = None,
                    payload: dict[str, Any] | None = None) -> None:
    """Update this run's existing capture, not a cross-run delivery lock.

    GitHub Actions archives it even on a failed job. A cancelled runner may
    not upload any artifact: in that case delivery remains unknown.
    """
    capture = {
        "delivery": {
            "status": status,
            "period_date": started_at.astimezone(PARIS).date().isoformat(),
            "started_at": started_at.isoformat(),
            "observed_at": observed_at.isoformat(),
        },
    }
    if data is not None:
        capture["data"] = data
    if payload is not None:
        capture["payload"] = payload
    CAPTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = CAPTURE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(capture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(CAPTURE_PATH)
    print("slack_daily_status_outcome=" + status)


def daily_send_window(now: datetime) -> bool:
    """Site access closes at 23:30 Paris; allow its 20-minute timeout and settlement.
    Refuse late cron jobs, including those delayed across local midnight.
    """
    local = now.astimezone(PARIS)
    return local.hour == 23 and local.minute >= 52 and (local.minute < 59 or local.second < 30)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AutoFresh daily Slack dashboard")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--archive-only", action="store_true", help="Archive the full daily evidence without posting to Slack")
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    if not args.dry_run and not daily_send_window(now):
        record_delivery("skipped_outside_window", now, now)
        print("Daily Slack status skipped outside the end-of-day Paris window.")
        return 0
    try:
        data = runtime_data(now)
        channel = os.environ.get("AUTOFRESH_SLACK_CHANNEL", "").strip() or "DRY_RUN"
        payload = build_payload(data, channel)
    except Exception:
        if not args.dry_run:
            record_delivery("preparation_failed", now, datetime.now(timezone.utc))
        raise
    if args.dry_run:
        # A dry run must not overwrite the daily capture or modify the repo.
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.archive_only:
        record_delivery("archived_only", now, datetime.now(timezone.utc), data=data, payload=payload)
        print("Daily AutoFresh evidence archived; pinned controls remain unchanged.")
        return 0
    token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    real_channel = os.environ.get("AUTOFRESH_SLACK_CHANNEL", "").strip()
    if not token or not real_channel:
        record_delivery("configuration_missing", now, datetime.now(timezone.utc), data=data, payload=payload)
        print("::error::Slack daily status configuration missing")
        return 1
    send_at = datetime.now(timezone.utc)
    if not daily_send_window(send_at) or send_at.astimezone(PARIS).date() != now.astimezone(PARIS).date():
        record_delivery("skipped_window_closed", now, send_at, data=data, payload=payload)
        print("Daily Slack status skipped: Paris delivery window closed during preparation.")
        return 0
    # Persist a conservative receipt before the one network request. Never
    # retry an ambiguous result, and never infer delivery from a green run.
    record_delivery("attempt_unconfirmed", now, send_at, data=data, payload=payload)
    outcome = deliver(payload, token)
    record_delivery(outcome, now, datetime.now(timezone.utc), data=data, payload=payload)
    ok = outcome == "confirmed"
    print("slack_daily_status_delivered=" + str(ok).lower())
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
