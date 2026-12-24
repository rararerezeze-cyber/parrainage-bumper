#!/usr/bin/env python3
"""Cycle Super-Parrain unifie: bumper historique + Autofresh dans la meme passe.

Une sauvegarde par code promo = update eventuel + remontee.
N'execute PAS une passe writer separee + bumper.

Le mode canary reste fail-closed, mais en runtime NORMAL_BUMP les programmes
explicitement présents dans la file pending deviennent le scope contenu du
cycle. Les autres différences restent BUMP_ONLY. Cela permet de traiter en lot
les changements déjà acceptés sans ouvrir le rollout à toutes les divergences.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib.content_plan import CONTENT_PLAN_ENV, build_plan, serialize_plan
from lib.super_parrain_content import compare_from_mapping_platform_values
from lib.super_parrain_policy import parse_canary_programs, policy_snapshot
from lib.super_parrain_schedule import (
    close_verified_fused_pending,
    decide_super_parrain_action,
    is_eligible,
    save_cycle_report,
)
from lib.inventory import list_mapping_refs


def _record_cycle_outcome(**kwargs) -> None:
    """BEST_EFFORT: never let bookkeeping break a healthy bump."""
    try:
        from lib.write_status import record_operational_cycle

        record_operational_cycle("super-parrain", **kwargs)
    except Exception as exc:  # noqa: BLE001
        print(f"WARN: could not record operational cycle: {exc}")


def _report_content_failure(*, program: str | None, error: str, saves: str | None) -> None:
    """A real content write whose POST_VERIFY failed must be observable.

    GH run 33098049116 produced CANARY_FAILED and emitted nothing: the fused
    cycle set write_status as a plain dict key inside bumper.py and never went
    through lib.write_status / lib.notify, so no Hermes event and no artifact
    were produced at all.
    """
    _record_cycle_outcome(
        result="CANARY_FAILED", post_match=False, program=program, saves=saves, error=error
    )
    try:
        from lib.write_status import mark_canary_failed

        # Records last_failure and emits the post_verify_failure event.
        # Never demotes an already WRITE_VERIFIED platform.
        mark_canary_failed("super-parrain", error, program=program)
    except Exception as exc:  # noqa: BLE001
        print(f"WARN: could not record canary failure: {exc}")
    try:
        from lib.notify import EVENT_POST_VERIFY_FAILURE, emit

        emit(
            "ERROR",
            EVENT_POST_VERIFY_FAILURE,
            platform="super-parrain",
            program=program,
            action="fused_content_write",
            result="CANARY_FAILED",
            post_match=False,
            block_reason=error,
            source="tools.super_parrain_cycle",
        )
    except Exception:
        pass


def dry_precheck_report(env: dict | None = None) -> dict:
    env = env or os.environ
    canary = parse_canary_programs(env)
    need = []
    canary_need = []
    for ref in list_mapping_refs():
        if ref.platform != "super-parrain":
            continue
        diff = compare_from_mapping_platform_values(ref.program, ref.language)
        if diff.needs_update:
            item = {
                "program": ref.program,
                "changed_fields": list(diff.changed_fields.keys()),
            }
            need.append(item)
            if canary is None or ref.program in canary:
                canary_need.append(item)
    return {
        "programs_scanned": sum(
            1 for r in list_mapping_refs() if r.platform == "super-parrain"
        ),
        "need_update": need,
        "need_update_count": len(need),
        "canary_need_update": canary_need,
        "canary_need_update_count": len(canary_need),
        "policy": policy_snapshot(env),
    }


def _ensure_canary_env(env: dict) -> dict:
    """Defaut securise: canary kraken si rien n'est force."""
    env.setdefault("AUTOFRESH_SUPER", "1")
    env.setdefault("AUTOFRESH_MODE", "canary")
    env.setdefault("AUTOFRESH_CANARY_PROGRAMS", "kraken")
    return env


def _scope_env_to_pending(env: dict, decision: dict) -> dict:
    """In NORMAL_BUMP, only accepted/deferred pending programs may mutate content."""
    if decision.get("runtime_mode") != "NORMAL_BUMP":
        return env
    pending = sorted(
        {
            str(p).strip()
            for p in (decision.get("pending_programs") or [])
            if str(p).strip()
        }
    )
    if pending:
        env["AUTOFRESH_MODE"] = "canary"
        env["AUTOFRESH_CANARY_PROGRAMS"] = ",".join(pending)
    return env


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--execute", action="store_true", help="Lance bumper.py fuse (1 save/code)")
    p.add_argument(
        "--force-slot",
        action="store_true",
        help="Dry pre-check hors creneau (jamais pour execute)",
    )
    p.add_argument(
        "--full",
        action="store_true",
        help="Rollout complet (desactive canary) — UNIQUEMENT apres canary WRITE_VERIFIED",
    )
    args = p.parse_args()

    env_preview = _ensure_canary_env(os.environ.copy())
    decision = decide_super_parrain_action()
    if args.full:
        env_preview["AUTOFRESH_MODE"] = "full"
        env_preview.pop("AUTOFRESH_CANARY_PROGRAMS", None)
    else:
        env_preview = _scope_env_to_pending(env_preview, decision)

    from lib.super_parrain_bump_verify import recovery_authorized

    recovery_requested = os.environ.get("SUPER_PARRAIN_RECOVERY") == "1"
    recovery = args.execute and not args.full and recovery_authorized(decision, os.environ)
    if recovery_requested and not recovery:
        print("Super Parrain recovery refused: a manual, authorized main run is required.")
        return 3

    eligible, nxt, hours = is_eligible()
    pre = dry_precheck_report(env_preview)
    policy = pre["policy"]

    report = {
        "mode": "fused_bumper_canary" if policy.get("mode") == "canary" else "fused_bumper",
        "decision": decision,
        "recovery_bump_only": recovery,
        "eligible": eligible,
        "next_eligible_at": nxt.isoformat(),
        "hours_remaining": round(hours, 2),
        "pre_check": pre,
        "policy": policy,
        "note": (
            "Au creneau: bumper.py ouvre chaque codes-promo/edit. "
            "Canary: seul(s) "
            f"{policy.get('canary_programs')} recoivent un prefill contenu; "
            "les autres = BUMP_ONLY. UN SEUL Enregistrer / code."
        ),
    }

    print(
        f"PRE-CHECK: scanned={pre['programs_scanned']} "
        f"need_update={pre['need_update_count']} "
        f"canary_eligible_updates={pre['canary_need_update_count']} "
        f"policy={policy}"
    )
    for item in pre["canary_need_update"]:
        print(f"  CANARY - {item['program']}: {item['changed_fields']}")
    if pre["need_update_count"] > pre["canary_need_update_count"]:
        print(
            f"  (autres diffs non canary: "
            f"{pre['need_update_count'] - pre['canary_need_update_count']} → BUMP_ONLY)"
        )

    if not args.execute:
        report["summary"] = {
            "PRE_CHECK": "OK",
            "CANARY_PROGRAMS": policy.get("canary_programs"),
            "UPDATE_IF_NEEDED": (
                f"CANARY_ONLY ({pre['canary_need_update_count']} programmes)"
                if policy.get("mode") == "canary"
                else f"DRY ({pre['need_update_count']} programmes)"
            ),
            "POST_VERIFY": "DEFERRED_TO_LIVE_CANARY",
            "BUMP_CYCLE_24H": "DRY",
            "server_actions": 0,
            "max_saves_if_executed": "≈N codes-promo (1 save/code fuse)",
            "content_writes_if_executed": pre["canary_need_update_count"],
        }
        if not eligible and not args.force_slot:
            report["summary"]["BUMP_CYCLE_24H"] = "WAIT"
        path = save_cycle_report(report)
        print("--- CYCLE SUMMARY ---")
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        print(f"report={path}")
        return 0

    if not eligible and not recovery:
        report["summary"] = {
            "PRE_CHECK": "SKIP",
            "UPDATE_IF_NEEDED": "SKIP",
            "POST_VERIFY": "SKIP",
            "BUMP_CYCLE_24H": "WAIT",
            "server_actions": 0,
            "reason": "hors_creneau_24h",
        }
        path = save_cycle_report(report)
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        print(f"report={path}")
        return 0

    # CANARY_PENDING: never run historical bumper / never touch last_super_run
    if (
        (not recovery and (decision.get("skip_bump") or decision.get("action") == "wait"))
        or decision.get("action") in ("skip", "canary_exclusive")
        or decision.get("canary_pending")
    ):
        report["summary"] = {
            "PRE_CHECK": "SKIP",
            "UPDATE_IF_NEEDED": "DEFER_TO_ACTIVATION_CANARY",
            "POST_VERIFY": "SKIP",
            "BUMP_CYCLE_24H": "BLOCKED_CANARY_PENDING",
            "server_actions": 0,
            "reason": decision.get("reason")
            or "CANARY_PENDING_historical_bump_suspended",
            "hint": (
                "activation_canary.yml is the sole live-save owner while "
                "CANARY_PENDING. Historical bumper saves are suspended."
            ),
        }
        path = save_cycle_report(report)
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        print(f"report={path}")
        return 3

    # Execute fused cycle via bumper (canary by default)
    env = _ensure_canary_env(os.environ.copy())
    if args.full:
        env["AUTOFRESH_MODE"] = "full"
        env.pop("AUTOFRESH_CANARY_PROGRAMS", None)
    else:
        env = _scope_env_to_pending(env, decision)
    env["TARGET_SITES"] = "super"
    env["AUTOFRESH_SUPER"] = "1"

    # The pre-check is the single authority on which programs may receive a
    # content mutation. Publishing it to the bumper subprocess is what stops the
    # runtime from widening the plan on its own -- the exact failure of GH run
    # 33098049116, where canary_need_update_count=0 still produced a real Save.
    content_plan = build_plan([]) if recovery else build_plan([item["program"] for item in pre["canary_need_update"]])
    env[CONTENT_PLAN_ENV] = serialize_plan(content_plan)
    report["content_plan"] = content_plan
    print(
        f"EXECUTE fused bumper mode={env.get('AUTOFRESH_MODE')} "
        f"canary={env.get('AUTOFRESH_CANARY_PROGRAMS', '*')} "
        f"content_plan={content_plan['allowed_programs'] or 'NONE (bump-only)'} "
        f"(1 Enregistrer / code) …"
    )
    # Do not let a previous cycle's evidence stand in for today's run.
    from lib.super_parrain_bump_verify import cycle_result

    cycle_path = ROOT / "data" / "captures" / "super-parrain-last-cycle.json"
    previous_mtime = cycle_path.stat().st_mtime_ns if cycle_path.exists() else None
    proc = subprocess.run(
        [sys.executable, str(ROOT / "bumper.py")],
        cwd=str(ROOT),
        env=env,
    )
    bumper_stats = {}
    if cycle_path.exists() and cycle_path.stat().st_mtime_ns != previous_mtime:
        try:
            bumper_stats = json.loads(cycle_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

    saves = bumper_stats.get("saves")
    bump_result = cycle_result(proc.returncode, bumper_stats)
    bump_attempts = bumper_stats.get("bump_attempts")
    canary_verdict = bumper_stats.get("canary_verdict")
    write_status = bumper_stats.get("write_status")
    post_match = None
    if canary_verdict is not None:
        post_match = canary_verdict.get("post_match")

    report["bumper_returncode"] = proc.returncode
    report["bumper_stats"] = bumper_stats
    report["summary"] = {
        "PRE_CHECK": "OK",
        "CANARY_PROGRAMS": policy.get("canary_programs"),
        "UPDATE_IF_NEEDED": "FUSED_CANARY" if policy.get("mode") == "canary" else "FUSED_IN_SAVE",
        "POST_VERIFY": (
            "PASS"
            if post_match is True
            else ("FAIL" if post_match is False else ("SKIP" if proc.returncode != 0 else "NONE"))
        ),
        "CANARY_POST_MATCH": post_match,
        "WRITE_STATUS": write_status,
        "BUMP_CYCLE_24H": {"SUCCESS": "OK", "SKIPPED": "WAIT", "FAILED": "FAIL"}[bump_result],
        "server_actions": (
            "unknown" if saves is None or saves != bump_attempts or bumper_stats.get("announcement_actions_unknown")
            else saves + int(bumper_stats.get("announcement_saves") or 0)
        ),
        "historical_bump_saves": saves,
        "historical_bump_attempts": bump_attempts,
        "historical_bump_unconfirmed": bumper_stats.get("bump_unconfirmed"),
        "historical_bump_cooldown": bumper_stats.get("bump_cooldown"),
        "historical_bump_unreadable": bumper_stats.get("bump_unreadable"),
        "announcement_saves": bumper_stats.get("announcement_saves", 0),
        "programs_needing_update": pre["need_update_count"],
        "canary_need_update": pre["canary_need_update_count"],
        "autofresh_updated": (bumper_stats.get("autofresh") or {}).get("updated"),
        "autofresh_bump_only": (bumper_stats.get("autofresh") or {}).get("bump_only"),
        "canary_skipped": (bumper_stats.get("autofresh") or {}).get("canary_skipped"),
    }
    # BUMP_RESULT and CONTENT_RESULT are distinct outcomes. A healthy bump with a
    # failed content write is NOT a fully healthy cycle, and must not be shown as
    # one (GH run 33098049116 surfaced as a plain green run).
    content_failed = post_match is False
    auth_block_reason = bumper_stats.get("auth_block_reason")
    if auth_block_reason in {"cloudflare_turnstile_challenge", "rate_limit"}:
        report["summary"]["AUTH_BLOCK_REASON"] = auth_block_reason
        report["summary"]["AUTH_PHASE"] = bumper_stats.get("auth_phase")
    else:
        auth_block_reason = None
    report["summary"]["BUMP_RESULT"] = bump_result
    report["summary"]["CONTENT_RESULT"] = (
        "FAILED"
        if content_failed
        else ("SUCCESS" if post_match is True else "NO_CONTENT_WRITE")
    )
    if content_failed:
        _report_content_failure(
            program=(canary_verdict or {}).get("program"),
            error=(canary_verdict or {}).get("error") or "post_match_false",
            saves=str(saves) if saves is not None else None,
        )
    else:
        _record_cycle_outcome(
            result=(
                "AUTH_BLOCKED" if auth_block_reason and bump_result == "FAILED"
                else "BUMP_UNVERIFIED" if bump_result == "FAILED"
                else "BUMP_SKIPPED" if bump_result == "SKIPPED"
                else "BUMP_ONLY" if post_match is None else "CONTENT_VERIFIED"
            ),
            post_match=post_match,
            program=(canary_verdict or {}).get("program"),
            saves=str(saves) if saves is not None else None,
            error=auth_block_reason,
        )

    try:
        report["pending_closed"] = close_verified_fused_pending(report)
    except Exception as exc:  # fail closed: a cleanup error never clears pending
        report["pending_closed"] = []
        report["pending_close_error"] = str(exc)
    path = save_cycle_report(report)
    print("--- CYCLE SUMMARY ---")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(f"report={path}")
    # Bumper ok même si canary content fail (bump historique préservé)
    # Mais code retour 2 si canary post_match=false pour signaler
    if bump_result == "FAILED":
        return 1
    if post_match is False:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
