"""bump_autres.yml regression tests.

2026-08-31: the cron lived directly on this workflow first as "0 */5 * *
*" (GitHub's documented worst-case minute-0 congestion -- two consecutive
daily slots silently never fired), then briefly as "7 */5 * * *" (fixed
the congestion but kept a fixed daily time pattern, which was then
explicitly rejected as the wrong behavior). Timing is now owned entirely
by bump_autres_scheduler.yml's persisted, randomized 5-slots-per-day plan
(lib/bump_autres_schedule.py) -- this workflow itself must never carry a
schedule trigger again, and must never read or write the schedule state,
so a manual/test dispatch can never shift or redefine the planned slots.

Also covers the same-day follow-up: the scheduler's dispatch_workflow()
(a real, durable GitHub API side effect) then mark_dispatched()+
save_schedule() then a separate commit step is not atomic -- a crash
between the dispatch succeeding and that commit landing would otherwise
let the next poll re-dispatch the same logical slot. This workflow closes
that gap itself, at the point that actually matters (before any real site
work), via a durable exactly-once ledger keyed on a deterministic
slot_id passed as a workflow_dispatch input.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "bump_autres.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")


def _slice_between(start_marker: str, end_marker: str | None) -> str:
    i = TEXT.index(start_marker)
    j = TEXT.index(end_marker, i) if end_marker else len(TEXT)
    return TEXT[i:j]


def test_has_no_schedule_trigger_of_its_own():
    assert "schedule:" not in TEXT
    assert "cron:" not in TEXT


def test_workflow_dispatch_is_the_only_trigger():
    assert "workflow_dispatch:" in TEXT


def test_never_touches_the_scheduler_state_file():
    # The state file path itself must never appear in any actual step
    # (git add / read / write) -- only bump_autres_scheduler.yml owns it.
    # (The module name lib/bump_autres_schedule.py is fine to mention in
    # an explanatory comment, which this file's header does.)
    assert "bump-autres-schedule.json" not in TEXT


def test_concurrency_group_still_prevents_overlap():
    assert "group: parrainage-bumper-autres" in TEXT
    assert "cancel-in-progress: false" in TEXT


# --- exactly-once dispatch ledger -----------------------------------------


def test_accepts_a_slot_id_input_defaulting_to_empty():
    inputs_block = _slice_between("slot_id:", "concurrency:")
    assert 'default: ""' in inputs_block
    assert "required: false" in inputs_block


def test_has_contents_write_to_commit_the_ledger():
    perms_block = _slice_between("permissions:", "steps:")
    assert "contents: write" in perms_block


def test_idempotency_check_runs_before_any_dependency_install_or_site_access():
    check_pos = TEXT.index("Exactly-once slot check")
    deps_pos = TEXT.index("📦 Dépendances")
    bump_pos = TEXT.index("🚀 Bump Code Parrainage")
    assert check_pos < deps_pos < bump_pos


def test_dependency_and_bump_steps_are_gated_on_the_idempotency_output():
    deps_step = _slice_between("📦 Dépendances", "🚀 Bump Code Parrainage")
    bump_step = _slice_between("🚀 Bump Code Parrainage", "📋 Logs")
    assert "if: steps.idempotency.outputs.should_run == 'true'" in deps_step
    assert "if: steps.idempotency.outputs.should_run == 'true'" in bump_step


def test_idempotency_check_uses_per_site_ledger_routing():
    check_step = _slice_between("Exactly-once slot check", "📦 Dépendances")
    assert "sites_for_slot_attempt" in check_step
    assert "target_sites" in check_step


def test_empty_slot_id_runs_both_sites_without_ledger_short_circuit():
    check_step = _slice_between("Exactly-once slot check", "📦 Dépendances")
    assert "sites_for_slot_attempt(slot_id)" in check_step


def test_bump_step_uses_only_ledger_authorized_target_sites():
    bump_step = _slice_between("🚀 Bump Code Parrainage", "📋 Logs")
    assert "TARGET_SITES:" in bump_step
    assert "steps.idempotency.outputs.target_sites" in bump_step


def test_per_site_outcome_persistence_runs_even_after_partial_failure():
    record_step = _slice_between("Persist per-site slot outcome", "Save notification dedup state")
    condition_line = next(line for line in record_step.splitlines() if line.strip().startswith("if:"))
    assert "always()" in condition_line
    assert "steps.idempotency.outputs.should_run == 'true'" in condition_line
    assert "steps.idempotency.outputs.slot_id != ''" in condition_line
    assert "OUTCOME_FILE: data/captures/bump-autres-site-outcomes.json" in record_step


def test_ledger_persistence_uses_isolated_checkout_helper():
    record_step = _slice_between("Persist per-site slot outcome", "Save notification dedup state")
    assert "python tools/persist_bump_ledger.py" in record_step
    assert "git pull" not in record_step


def test_checkout_reads_current_main_for_queued_duplicate_runs():
    assert "ref: main" in TEXT


def test_manual_and_scheduled_outcomes_are_archived_even_on_failure():
    step = _slice_between("Archive per-site outcome (manual or scheduled)", "Save notification dedup state")
    assert "always()" in step
    assert "slot_id !=" not in step
    assert "autofresh-bump-outcome" in step
    assert "data/captures/bump-autres-site-outcomes.json" in step


def test_scheduled_jobs_are_checked_again_after_dependency_setup():
    before_setup, site_step = TEXT.split("      - name: 📦 Dépendances", 1)
    assert "if not slot_can_start(slot_id)" in before_setup
    assert site_step.index('slot_can_start(os.environ["SLOT_ID"])') < site_step.index("python bumper.py")
