"""Restore only the documented dedicated dispatch credential to its existing binding.

No secrets or HTTP response bodies in logs. No credential discovery beyond the
two named, purpose-specific Actions secrets. Validate Actions write via the
read-only CI workflow, never via a referral action or operator workflow.
"""
from __future__ import annotations

import json
import os
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = tomllib.loads((ROOT / "slack-worker/wrangler.toml").read_text(encoding="utf-8"))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, token, *, method="GET", body=None, github=False):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if github:
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    data = None if body is None else json.dumps(body).encode()
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as res:
            status = res.status
            try:
                payload = json.load(res)
            except (ValueError, UnicodeError):
                payload = None
            return status, payload
    except urllib.error.HTTPError as error:
        return error.code, None
    except (OSError, ValueError):
        return 0, None


def repair(env, call=request) -> str:
    cf = env.get("CLOUDFLARE_API_TOKEN")
    account = env.get("CLOUDFLARE_ACCOUNT_ID")
    if not cf or not account:
        return "missing_cloudflare_credentials"
    account = urllib.parse.quote(account, safe="")
    namespace = next(row["id"] for row in CONFIG["kv_namespaces"] if row["binding"] == "IDEMPOTENCY")
    base = f"https://api.cloudflare.com/client/v4/accounts/{account}"
    key = urllib.parse.quote("scheduler:last_wakeup", safe="")
    status, receipt = call(f"{base}/storage/kv/namespaces/{namespace}/values/{key}", cf)
    if status != 200 or not isinstance(receipt, dict):
        return "receipt_unavailable_no_change"
    if receipt.get("accepted") is not False or receipt.get("http_status") not in (401, 403):
        return "no_auth_rejection_no_change"

    repo = CONFIG["vars"]["GITHUB_REPO"]
    ref = CONFIG["vars"]["GITHUB_REF"]
    candidate = None
    tried = set()
    for name in ("AUTOFRESH_GH_DISPATCH_TOKEN", "GH_DISPATCH_TOKEN"):
        token = (env.get(name) or "").strip()
        if not token or token in tried:
            continue
        tried.add(token)
        status, _ = call(
            f"https://api.github.com/repos/{repo}/actions/workflows/ci.yml/dispatches",
            token, method="POST", body={"ref": ref}, github=True,
        )
        print(f"dedicated_dispatch_candidate={name} validation_http={status}")
        if status in (200, 201, 202, 204):
            candidate = token
            break
        if status not in (401, 403, 404):
            return "validation_ambiguous_no_change"
    if candidate is None:
        return "no_valid_dedicated_replacement" if tried else "dedicated_replacement_not_configured"
    worker = urllib.parse.quote(CONFIG["name"], safe="")
    status, result = call(
        f"{base}/workers/scripts/{worker}/secrets", cf,
        method="PUT",
        body={"name": "GH_DISPATCH_TOKEN", "text": candidate, "type": "secret_text"},
    )
    print(f"cloudflare_secret_update_http={status}")
    if 200 <= status < 300 and isinstance(result, dict) and result.get("success") is True:
        return "dedicated_token_restored"
    return "secret_update_unconfirmed_no_retry"


def main() -> int:
    try:
        result = repair(os.environ)
    except Exception:
        result = "repair_exception_no_retry"
    print(f"dispatch_token_repair={result}")
    if result in {"dedicated_replacement_not_configured", "no_valid_dedicated_replacement"}:
        print("::error::GitHub dispatch credential must be renewed in the existing Cloudflare GH_DISPATCH_TOKEN binding.")
        return 1
    if result in {"validation_ambiguous_no_change", "secret_update_unconfirmed_no_retry", "repair_exception_no_retry"}:
        print("::error::Dispatch credential repair unconfirmed; review before retry.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
