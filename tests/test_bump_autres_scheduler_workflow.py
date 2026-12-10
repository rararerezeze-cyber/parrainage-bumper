"""bump_autres_scheduler.yml shape checks (plain text, same convention as
this repo's other workflow regression tests)."""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "bump_autres_scheduler.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")


def test_has_native_backup_cron_and_serialization_with_cloudflare():
    data = yaml.safe_load(TEXT)
    triggers = data.get(True) or data.get("on") or {}
    assert triggers["schedule"] == [{"cron": "11,26,41,56 * * * *"}]
    assert "workflow_dispatch" in triggers
    assert "push" in triggers and triggers["push"]["paths"] == [
        ".github/workflows/bump_autres_scheduler.yml"
    ]
    assert data["concurrency"]["cancel-in-progress"] is False


def test_has_permissions_to_dispatch_and_commit():
    assert "actions: write" in TEXT
    assert "contents: write" in TEXT


def test_has_its_own_concurrency_group():
    assert "group: parrainage-bumper-autres-scheduler" in TEXT


def test_invokes_the_scheduler_script():
    assert "tools/bump_autres_scheduler.py" in TEXT


def test_persists_schedule_state_through_race_safe_helper():
    assert "tools/persist_bump_schedule_state.py" in TEXT
    assert "git pull --rebase" not in TEXT


def test_workflow_dispatch_available_for_manual_testing():
    assert "workflow_dispatch:" in TEXT
