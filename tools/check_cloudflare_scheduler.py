"""Read-only deployment diagnostics; no secrets or response bodies in logs."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
import os
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = tomllib.loads((ROOT / "slack-worker/wrangler.toml").read_text(encoding="utf-8"))
API = "https://api.cloudflare.com/client/v4"


def read_json(path: str) -> tuple[int, dict | list | None]:
    request = urllib.request.Request(
        API + path,
        headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"]},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None
    except (OSError, ValueError):
        return 0, None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--require-fresh-receipt', action='store_true')
    args = parser.parse_args()
    account = urllib.parse.quote(os.environ["CLOUDFLARE_ACCOUNT_ID"], safe="")
    name = urllib.parse.quote(CONFIG["name"], safe="")
    base = f"/accounts/{account}/workers/scripts/{name}"
    status, payload = read_json(base + "/schedules")
    expected = set(CONFIG["triggers"]["crons"])
    actual = set()
    if status == 200 and isinstance(payload, dict) and payload.get("success"):
        actual = {row["cron"] for row in (payload.get("result") or {}).get("schedules", [])
                  if isinstance(row, dict) and isinstance(row.get("cron"), str)}
    cron_ok = actual == expected
    print(f"cloudflare_cron_http={status} registered_expected={cron_ok}")
    if not cron_ok:
        print("::error::Cloudflare registered cron does not match configuration")
    status, payload = read_json(base + "/secrets")
    token_present = None
    if status == 200 and isinstance(payload, dict) and payload.get("success"):
        token_present = any(isinstance(row, dict) and row.get("name") == "GH_DISPATCH_TOKEN"
                            for row in (payload.get("result") or []))
    print(f"cloudflare_dispatch_secret_http={status} present={token_present}")
    if token_present is False:
        print("::error::Cloudflare GitHub dispatch secret is absent")
    ns = next(row["id"] for row in CONFIG["kv_namespaces"] if row["binding"] == "IDEMPOTENCY")
    key = urllib.parse.quote("scheduler:last_wakeup", safe="")
    status, receipt = read_json(f"/accounts/{account}/storage/kv/namespaces/{ns}/values/{key}")
    print(f"cloudflare_scheduler_receipt_http={status}")
    fresh_accepted = False
    if status == 200 and isinstance(receipt, dict):
        # Strictly allow-list types and fields. Never print raw API responses.
        for field in ("scheduled_at", "observed_at"):
            try:
                value = datetime.fromisoformat(str(receipt[field]).replace("Z", "+00:00"))
                print(f"{field}={value.isoformat()}")
            except (KeyError, ValueError):
                pass
        for field in ("accepted", "http_status"):
            value = receipt.get(field)
            if type(value) in (bool, int):
                print(f"{field}={value}")
        try:
            observed = datetime.fromisoformat(str(receipt["observed_at"]).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - observed).total_seconds()
            fresh_accepted = 0 <= age <= 45 * 60 and receipt.get("accepted") is True
            print(f"cloudflare_receipt_age_seconds={int(age)}")
        except (KeyError, ValueError, TypeError):
            pass
    else:
        print("No readable scheduler receipt yet; registration is not execution proof.")
    print(f"cloudflare_fresh_accepted_receipt={fresh_accepted}")
    if args.require_fresh_receipt and not fresh_accepted:
        print("::error::No recent accepted Cloudflare scheduler wake-up; inspect Cron Events or dispatch authorization.")
        return 1
    return 0 if cron_ok and token_present is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
