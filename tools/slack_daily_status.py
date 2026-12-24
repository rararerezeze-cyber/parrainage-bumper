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


def _site_line(label: str, row: dict[str, Any], *, missed_day: int = 0) -> str:
    due = int(row.get("due") or 0)
    done = int(row.get("done_due") or 0)
    future = int(row.get("future") or 0)
    overdue = int(row.get("overdue_missing") or 0)
    if missed_day:
        icon, tail = "⚠️", f" · {missed_day} créneau{'x' if missed_day > 1 else ''} perdu{'s' if missed_day > 1 else ''} (non rattrapé{'s' if missed_day > 1 else ''} en rafale)"
    elif row.get("unconfirmed_due"):
        uncertain = int(row["unconfirmed_due"])
        icon, tail = "⚠️", f" · {uncertain} non confirmé(s) ; pas de relance aveugle"
        if overdue > uncertain:
            tail += f" · {overdue-uncertain} en retard"
    elif overdue:
        icon, tail = "⚠️", f" · {overdue} créneau{'x' if overdue > 1 else ''} en retard"
    elif done == due:
        icon, tail = "✅", ""
    else:
        icon, tail = "🕒", " · rattrapage encore dans la tolérance"
    return f"{icon} *{label}* — {done}/{due} créneaux dus réussis" + (f" · {future} à venir" if future else "") + tail


def build_payload(data: dict[str, Any], channel: str) -> dict[str, Any]:
    now = _dt(data.get("generated_at")) or datetime.now(timezone.utc)
    sites = data.get("sites") or {}
    candidates = data.get("candidates") or []
    super_info = data.get("super") or {}
    if data.get("schedule_missing"):
        lines = [
            "⚠️ *Code-Parrainage / Parrainage.co* — planning du jour absent ; "
            "les remontées d'aujourd'hui ne sont pas confirmées."
        ]
    else:
        missed = int(data.get("skipped_slots") or 0)
        lines = [
            _site_line("Code-Parrainage", sites.get("code") or {}, missed_day=missed),
            _site_line("Parrainage.co", sites.get("parrainage") or {}, missed_day=missed),
        ]
    next_slot = _dt(data.get("next_slot"))
    if next_slot:
        lines.append(f"🗓️ Prochain créneau aléatoire : {_paris_time(next_slot)} (Paris)")

    health = str(super_info.get("health") or "")
    last_at = _dt(super_info.get("last_at"))
    next_at = _dt(super_info.get("next_at"))
    if health == "paused":
        lines.append("⏸️ *Super-Parrain* — remontées automatiques en pause")
    elif health == "auth_blocked":
        reason = {
            "cloudflare_turnstile_challenge": "Cloudflare",
            "rate_limit": "limitation du site",
        }.get(super_info.get("auth_block_reason"), "accès refusé")
        next_text = f" · prochain essai au plus tôt {_paris_time(next_at)}" if next_at and next_at > now else " · nouvel essai dû"
        lines.append(f"⚠️ *Super-Parrain* — connexion bloquée ({reason}), aucune remontée lors du dernier essai{next_text}")
    elif health == "late":
        lines.append(f"⚠️ *Super-Parrain* — éligible depuis {_paris_time(next_at)} ; cycle anormalement en retard")
    elif health == "eligible":
        lines.append(f"🕒 *Super-Parrain* — éligible depuis {_paris_time(next_at)} ; le prochain passage automatique s'en charge")
    elif health == "waiting":
        lines.append(f"✅ *Super-Parrain* — dernier cycle {_paris_time(last_at)} · prochaine éligibilité {_paris_time(next_at)}")
    else:
        lines.append("⚠️ *Super-Parrain* — aucun cycle réussi enregistré")

    lines.append("🖐️ *ReferralCode.tv* — remontée manuelle disponible (Turnstile)")
    monitor_info = data.get("monitor") or {"health": "unknown", "reasons": ["état du monitor indisponible"]}
    monitor_healthy = monitor_info.get("health") == "healthy"
    monitor_partial = monitor_info.get("health") == "partial"
    if not monitor_healthy:
        reasons = "; ".join(monitor_info.get("reasons") or ["état indisponible"])
        marker = "ℹ️" if monitor_partial else "⚠️"
        lines.append(f"{marker} *Monitor des offres* — {reasons}")
        if monitor_info.get("run_url"):
            lines.append(f"<{monitor_info['run_url']}|Voir la dernière exécution du monitor>")
    if candidates:
        # Keep source-monitor signals apart from account shortcuts: neither
        # the signal nor an inferred reward difference proves a listing changed.
        lines.append(
            f"🔎 *Offres publiques* — {len(candidates)} signalement"
            + ("s" if len(candidates) != 1 else "")
            + " non confirmé(s) · détails dans les alertes séparées"
        )
    elif monitor_healthy:
        lines.append("✅ *Offres publiques* — aucun changement confirmé en attente")
    elif monitor_partial:
        lines.append("ℹ️ *Offres publiques* — aucun signal confirmé sur les sources accessibles ; autres sources non vérifiables")
    else:
        lines.append("⚠️ *Offres publiques* — absence de changement non confirmée ; dernière observation à vérifier")

    needs_check = bool(data.get("action_required")) or (not monitor_healthy and not monitor_partial)
    if needs_check:
        state, header = "⚠️ Vérifier le suivi AutoFresh si nécessaire.", "⚠️ AutoFresh — point du jour"
    else:
        state, header = "✅ Rien d'urgent. AutoFresh continue automatiquement.", "✅ AutoFresh — point du jour"

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": header}},
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)[:2900]}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"{state} · mis à jour {_paris_time(now)} (Paris) · lecture seule"}]},
    ]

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
    # Public-offer signals are available through separate notifications only.
    # Never add a program-specific "Voir ..." button to this daily dashboard.

    return {
        "channel": channel,
        "text": "AutoFresh — point du jour : " + ("vérification utile" if needs_check else "rien d'urgent"),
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
        "failed_writes": failed, "run_url": (run or {}).get("html_url"),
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
    return build_dashboard_data(now=now, schedule=schedule, ledger=ledger, candidates=candidates,
                                super_info=super_info, monitor_info=health)


def deliver(payload: dict[str, Any], token: str) -> bool:
    req = urllib.request.Request(
        "https://slack.com/api/chat.postMessage",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            raw = response.read().decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                print("::error::Slack chat.postMessage returned invalid JSON")
                return False
            if body.get("ok") is True:
                return True
            error = str(body.get("error") or "unknown_error")
            details = (body.get("response_metadata") or {}).get("messages") or []
            suffix = f" details={details}" if details else ""
            print(f"::error::Slack chat.postMessage failed: {error}{suffix}")
            return False
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")[:1200]
        except Exception:
            body = ""
        print(f"::error::Slack chat.postMessage HTTP {exc.code}: {body}")
        return False
    except Exception as exc:
        print(f"::error::Slack chat.postMessage transport error: {type(exc).__name__}: {exc}")
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AutoFresh daily Slack dashboard")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    data = runtime_data()
    channel = os.environ.get("AUTOFRESH_SLACK_CHANNEL", "").strip() or "DRY_RUN"
    payload = build_payload(data, channel)
    if args.dry_run:
        # A dry run must not overwrite the daily capture or modify the repo.
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    CAPTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CAPTURE_PATH.write_text(json.dumps({"data": data, "payload": payload}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    real_channel = os.environ.get("AUTOFRESH_SLACK_CHANNEL", "").strip()
    if not token or not real_channel:
        print("::error::Slack daily status configuration missing")
        return 1
    ok = deliver(payload, token)
    print("slack_daily_status_delivered=" + str(ok).lower())
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
