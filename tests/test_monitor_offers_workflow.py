"""monitor_offers.yml's business/status commit step must not silently
swallow a persistence failure, and must not silently stage nothing due to
an absent optional pathspec.

Plain text checks on purpose (not a YAML parser) -- consistent with
tests/test_workflow_persistence.py, tests/test_hermes_operator_workflow.py
and tests/test_capture_readonly_workflow.py.

Two real, distinct issues fixed here:
1. `git pull --rebase ... || true` / `git push || true` masked a failed
   persistence attempt -- the workflow could report success (and the
   commit step itself would not go red) even though the commit never
   reached the remote. Same class of bug already fixed in
   controlled_write.yml and hermes_operator.yml this session.
2. `git add pathA pathB ... 2>/dev/null || true` included
   data/monitor/accepted-fields.json and data/monitor/accepted-history.jsonl,
   neither of which exists yet in this repo. `git add` aborts the ENTIRE
   invocation (stages nothing at all, not even the paths that do exist and
   did change) the instant one pathspec matches nothing -- verified
   empirically in an isolated throwaway repo. `2>/dev/null || true` masked
   the resulting `fatal: pathspec ... did not match any files`, so this
   step likely staged nothing on every run, ever. Same class of bug just
   fixed in capture_readonly.yml.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "monitor_offers.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")

COMMIT_STEP = TEXT[TEXT.index("- name: Commit monitor state and verified batch baselines") :]


def test_commit_step_never_silently_swallows_a_failed_push():
    assert "git push || true" not in COMMIT_STEP
    after_commit = COMMIT_STEP.split("git commit -m", 1)[-1]
    assert 'git worktree add --detach "$publish" HEAD' in after_commit
    assert 'if ! git -C "$publish" fetch origin' in after_commit
    assert 'if ! git -C "$publish" rebase FETCH_HEAD' in after_commit
    assert 'if ! git -C "$publish" push origin' in after_commit
    assert "exit 1" in after_commit
    assert "git stash" not in after_commit


def test_no_retry_storm_added():
    assert COMMIT_STEP.count('if ! git -C "$publish" rebase FETCH_HEAD') == 1
    assert COMMIT_STEP.count('if ! git -C "$publish" push origin') == 1


def test_git_add_no_longer_masks_a_missing_pathspec():
    """The old single `git add ... 2>/dev/null || true` line is gone --
    replaced by a per-file existence check, so a genuinely absent optional
    file can never abort staging of the files that do exist."""
    code_lines = [
        line
        for line in COMMIT_STEP.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any("2>/dev/null || true" in line for line in code_lines), (
        "the masked unconditional git add must be gone from the executable "
        "code, not merely absent from comments"
    )
    assert '[ -f "$f" ] && git add "$f"' in COMMIT_STEP


def test_optional_batch_state_paths_are_conditionally_staged():
    for path in (
        "data/monitor/accepted-fields.json",
        "data/monitor/accepted-history.jsonl",
        "data/pending_writes.json",
    ):
        assert path in COMMIT_STEP
    assert '[ -f "$f" ] && git add "$f"' in COMMIT_STEP


def test_monitor_workflow_runs_one_global_verified_batch():
    assert "Apply verified batch and reconcile safe writers" in TEXT
    assert "apply_verified_batch(" in TEXT
    assert "run_writers=True" in TEXT
    assert "ONEPARRAINAGE_EMAIL" in TEXT
    assert "CODE_PARRAINAGE_EMAIL" in TEXT
    assert "PARRAINAGE_CO_EMAIL" in TEXT
    assert "TWOCAPTCHA_KEY" in TEXT


def test_observations_are_persisted_before_the_writer_can_fail():
    import yaml

    steps = yaml.safe_load(TEXT)["jobs"]["monitor"]["steps"]
    names = [step.get("name") for step in steps]
    before = names.index("Persist observations before writers")
    writers = names.index("Apply verified batch and reconcile safe writers")
    after = names.index("Commit monitor state and verified batch baselines")
    assert before < writers < after
    observation_commit = steps[before]["run"]
    assert "--should-commit" not in observation_commit
    for path in ["data/monitor/last-observations.json", "data/monitor/history.jsonl",
                 "data/captures/monitor-last-report.json"]:
        assert path in observation_commit
        assert path not in steps[after]["run"]
    assert "always()" in steps[after]["if"]
    assert "steps.writers.outcome != 'skipped'" in steps[after]["if"]
    assert "data/captures/monitor-auto-accept-batch.json" in steps[after]["run"]


def test_fatal_observer_failure_cannot_reuse_an_old_report_for_writes():
    import yaml

    steps = yaml.safe_load(TEXT)["jobs"]["monitor"]["steps"]
    observe = next(step for step in steps if step.get("id") == "observe")
    assert "set +e" not in observe["run"]
    executable = "\n".join(line for line in observe["run"].splitlines() if not line.strip().startswith("#"))
    assert "exit 0" not in executable
    assert observe.get("continue-on-error") is not True


def test_explicit_observation_only_dispatch_never_calls_acceptance_or_writers(tmp_path, monkeypatch):
    import json
    import yaml
    import lib.monitor.auto_accept as batch

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/captures").mkdir(parents=True)
    monkeypatch.setenv("RUN_WRITERS", "false")
    monkeypatch.setenv("GITHUB_RUN_ID", "readonly-test")
    monkeypatch.setattr(batch, "auto_accept_enabled", lambda: True)

    def forbidden(*args, **kwargs):
        raise AssertionError("observation-only dispatch called a writer/acceptance")

    monkeypatch.setattr(batch, "apply_verified_batch", forbidden)
    steps = yaml.safe_load(TEXT)["jobs"]["monitor"]["steps"]
    writer = next(s for s in steps if s.get("id") == "writers")
    assert "github.event_name == 'schedule'" in writer["env"]["RUN_WRITERS"]
    assert "github.event_name == 'workflow_dispatch' && inputs.run_writers" in writer["env"]["RUN_WRITERS"]
    assert "require_new_verified_candidate=True" in writer["run"]
    code = writer["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    exec(code, {})
    report = json.loads((tmp_path / "data/captures/monitor-auto-accept-batch.json").read_text())
    assert report["reason"] == "observation_only"
    assert report["applied"] is False
    assert report["failed_writes"] == 0
    assert report["run_id"] == "readonly-test"


def test_writer_crash_records_current_unknown_result_before_failing(tmp_path, monkeypatch):
    import json
    import pytest
    import yaml
    import lib.monitor.auto_accept as batch

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/captures").mkdir(parents=True)
    monkeypatch.setenv("RUN_WRITERS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "crash-test")
    monkeypatch.setattr(batch, "auto_accept_enabled", lambda: True)
    monkeypatch.setattr(batch, "observations_from_last_report", lambda: [])

    def crash(*args, **kwargs):
        raise RuntimeError("private-auth-detail-must-not-be-persisted")

    monkeypatch.setattr(batch, "apply_verified_batch", crash)
    steps = yaml.safe_load(TEXT)["jobs"]["monitor"]["steps"]
    writer = next(s for s in steps if s.get("id") == "writers")
    code = writer["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    with pytest.raises(SystemExit):
        exec(code, {})
    raw = (tmp_path / "data/captures/monitor-auto-accept-batch.json").read_text()
    report = json.loads(raw)
    assert report["ok"] is False
    assert report["reason"] == "writer_exception"
    assert report["failed_writes"] is None
    assert report["run_id"] == "crash-test"
    assert "private-auth-detail" not in raw



def test_push_recovery_is_observation_only_and_manual_dispatch_defaults_safe():
    import yaml
    workflow = yaml.safe_load(TEXT)
    triggers = workflow.get("on") or workflow.get(True)
    assert triggers["workflow_dispatch"]["inputs"]["run_writers"]["default"] is False
    assert triggers["push"]["paths"] == [".github/workflows/monitor_offers.yml"]
    writer = next(x for x in workflow["jobs"]["monitor"]["steps"] if x.get("id") == "writers")
    assert "github.event_name == 'schedule'" in writer["env"]["RUN_WRITERS"]
    assert "github.event_name == 'workflow_dispatch' && inputs.run_writers" in writer["env"]["RUN_WRITERS"]
    assert "require_new_verified_candidate=True" in writer["run"]



def test_scheduled_cycle_without_new_verified_candidate_is_readonly_and_successful(tmp_path, monkeypatch):
    """Exercise the actual workflow embedded Python without network or site credentials."""
    import json
    import yaml
    import lib.monitor.auto_accept as batch

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/captures").mkdir(parents=True)
    monkeypatch.setenv("RUN_WRITERS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "scheduled-readonly-proof")
    monkeypatch.setattr(batch, "auto_accept_enabled", lambda: True)
    monkeypatch.setattr(batch, "observations_from_last_report", lambda: [])
    monkeypatch.setattr(batch, "evaluate_all", lambda _obs: {
        "accepts": [], "rejects": [], "scope": "ALL_VERIFIED",
    })

    def forbidden(*args, **kwargs):
        raise AssertionError("The scheduled monitor retried a stale, unrelated live writer")

    monkeypatch.setattr(batch, "apply_accepts", forbidden)
    monkeypatch.setattr(batch, "execute_safe_sync_routes", forbidden)
    steps = yaml.safe_load(TEXT)["jobs"]["monitor"]["steps"]
    writer = next(step for step in steps if step.get("id") == "writers")
    code = writer["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    exec(code, {})
    report = json.loads((tmp_path / "data/captures/monitor-auto-accept-batch.json").read_text())
    assert report["ok"] is True
    assert report["applied"] is False
    assert report["reason"] == "no_verified_candidate"
    assert report["failed_writes"] == 0
    assert report["verified_writes"] == 0
    assert report["run_id"] == "scheduled-readonly-proof"
