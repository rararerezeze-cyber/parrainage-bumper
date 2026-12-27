"""Read-only quota evidence for the daily Slack report.

Only explicit, labelled server readings from existing main-branch jobs count.
This module does not contact Parrainage.co, modify the dispatch ledger, or
decide whether a boost may be started or retried.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import time
from datetime import date

_SLOT = re.compile(r"slot_id='(\d{4}-\d{2}-\d{2}):(\d+)' target_sites=(\[.*\])")
_BEFORE = re.compile(r"Quota serveur avant: ([0-5])/5")
_AFTER = re.compile(r"Quota serveur apres \(lecture seule\): ([0-5]|illisible)/5")
_DIAG = "Diagnostic quota visible (sans texte compte): "
_LOG = re.compile(r"(\d{2}:\d{2}:\d{2})\s+INFO\s+(.*)")
_STEP = "Bump Code Parrainage & Parrainage.co"


def _diagnostic_value(message):
    if not message.startswith(_DIAG) or len(message) > 1024:
        return None
    try:
        row = ast.literal_eval(message[len(_DIAG):])
    except (ValueError, SyntaxError):
        return None
    if not isinstance(row, dict):
        return None
    candidates = row.get("explicit_remaining_candidates")
    if (row.get("has_boost_control") is True
            and row.get("has_remaining_label") is True
            and isinstance(candidates, list) and len(candidates) == 1
            and type(candidates[0]) is int and 0 <= candidates[0] <= 5):
        return candidates[0]
    return None


def _read_slot(log, day, expected):
    slots = set()
    observations = []
    waiting_for_diagnostic = False
    seen = set()
    for line in log.splitlines():
        parts = line.split("\t", 3)
        if len(parts) < 3 or parts[0] != "bump":
            continue
        step, body = parts[1], "\t".join(parts[2:])
        stamp, sep, body = body.partition(" ")
        if not sep or not stamp.startswith(day + "T"):
            continue
        slot_match = _SLOT.fullmatch(body) if step in {"Exactly-once slot check", "UNKNOWN STEP"} else None
        if slot_match:
            match = slot_match
            if match[1] == day:
                try:
                    sites = ast.literal_eval(match[3])
                except (ValueError, SyntaxError):
                    continue
                if isinstance(sites, list) and "parrainage" in sites:
                    slots.add(int(match[2]))
            continue
        if not (step.endswith(_STEP) or step == "UNKNOWN STEP"):
            continue
        match = _LOG.fullmatch(body)
        if not match:
            continue
        # gh may label old steps UNKNOWN STEP and repeat the same log in cat.
        # Deduplicate the original time + exact message, not the outer archive time.
        key = (match[1], match[2])
        if key in seen:
            continue
        seen.add(key)
        msg = match[2]
        before, after = _BEFORE.fullmatch(msg), _AFTER.fullmatch(msg)
        if before:
            observations.append(("before", int(before[1])))
            waiting_for_diagnostic = False
        elif after:
            waiting_for_diagnostic = after[1] == "illisible"
            if not waiting_for_diagnostic:
                observations.append(("after", int(after[1])))
        elif waiting_for_diagnostic and msg.startswith(_DIAG):
            value = _diagnostic_value(msg)
            if value is not None:
                observations.append(("after", value))
            waiting_for_diagnostic = False
    if len(slots) != 1 or not observations:
        return None
    slot = next(iter(slots))
    if slot not in expected or sum(p == "before" for p, _ in observations) != 1:
        return None
    if observations[0][0] != "before":
        return None
    return slot, observations


def reconcile(logs, day, expected, *, complete=True):
    """Report account quota used, not attribution to individual boost actions."""
    unknown = {"used": None, "final": False, "slots": []}
    by_slot = {}
    for log in logs:
        found = _read_slot(log, day, expected)
        if not found:
            continue
        slot, observations = found
        if slot in by_slot:
            # Two actual runs for one slot are not a safe reconciliation.
            return unknown
        by_slot[slot] = observations
    previous = None
    last_phase = None
    for slot in sorted(by_slot):
        for phase, remaining in by_slot[slot]:
            if previous is not None and remaining > previous:
                return unknown  # reset / inconsistent reads
            previous, last_phase = remaining, phase
    if previous is None:
        return unknown
    final = previous == 0 or bool(complete and expected and
                                  max(by_slot) == max(expected) and last_phase == "after")
    return {"used": 5 - previous, "final": final, "slots": sorted(by_slot)}


def fetch_quota_report(repo, day, expected):
    """Read bounded Actions history; no workflow dispatch or site access."""
    unknown = {"used": None, "final": False, "slots": []}
    if not expected or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return unknown
    try:
        if date.fromisoformat(day).isoformat() != day:
            return unknown
    except ValueError:
        return unknown
    deadline = time.monotonic() + 65
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}

    def gh(*args):
        timeout = min(9, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError
        return subprocess.run(["gh", *args], env=env, check=True,
                              capture_output=True, encoding="utf-8", errors="replace",
                              timeout=timeout).stdout

    try:
        runs = json.loads(gh("run", "list", "--repo", repo, "--workflow", "bump_autres.yml",
                             "--created", day, "--limit", "30",
                             "--json", "databaseId,status,createdAt,headBranch,event"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return unknown
    if not isinstance(runs, list) or len(runs) >= 30:
        return unknown
    matching = [r for r in runs if isinstance(r, dict)
                and r.get("headBranch") == "main" and r.get("event") == "workflow_dispatch"
                and str(r.get("createdAt", "")).startswith(day + "T")]
    complete = True
    logs = []
    if len(matching) > 12:
        return unknown
    for r in matching:
        if r.get("status") != "completed" or type(r.get("databaseId")) is not int:
            complete = False
            continue
        try:
            logs.append(gh("run", "view", str(r["databaseId"]), "--repo", repo, "--log"))
        except (OSError, subprocess.SubprocessError):
            complete = False
    return reconcile(logs, day, expected, complete=complete)
