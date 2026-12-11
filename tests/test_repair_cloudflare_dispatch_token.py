from tools.repair_cloudflare_dispatch_token import repair


def test_rejected_receipt_without_replacement_never_writes():
    calls = []

    def call(url, token, **kw):
        calls.append((url, kw.get("method")))
        return 200, {"accepted": False, "http_status": 401}

    assert repair({"CLOUDFLARE_API_TOKEN": "cf", "CLOUDFLARE_ACCOUNT_ID": "id"}, call) == "dedicated_replacement_not_configured"
    assert len(calls) == 1


def test_valid_dedicated_candidate_only_dispatches_readonly_ci_then_updates_existing_secret(capsys):
    calls = []

    def call(url, token, **kw):
        calls.append((url, token, kw))
        if len(calls) == 1:
            return 200, {"accepted": False, "http_status": 401}
        if len(calls) == 2:
            return 204, None
        return 200, {"success": True}

    env = {"CLOUDFLARE_API_TOKEN": "cf-secret", "CLOUDFLARE_ACCOUNT_ID": "id",
           "AUTOFRESH_GH_DISPATCH_TOKEN": "dedicated-secret"}
    assert repair(env, call) == "dedicated_token_restored"
    assert calls[1][0].endswith("/actions/workflows/ci.yml/dispatches")
    assert calls[1][2]["body"] == {"ref": "main"}
    assert calls[2][0].endswith("/workers/scripts/autofresh-slack/secrets")
    assert calls[2][2]["method"] == "PUT"
    assert calls[2][2]["body"] == {"name": "GH_DISPATCH_TOKEN", "text": "dedicated-secret", "type": "secret_text"}
    assert "dedicated-secret" not in capsys.readouterr().out


def test_invalid_candidate_does_not_replace_worker_secret():
    calls = []

    def call(url, token, **kw):
        calls.append(url)
        return (200, {"accepted": False, "http_status": 401}) if len(calls) == 1 else (401, None)

    assert repair({"CLOUDFLARE_API_TOKEN": "cf", "CLOUDFLARE_ACCOUNT_ID": "id",
                   "GH_DISPATCH_TOKEN": "bad", "GITHUB_TOKEN": "must-not-use"}, call) == "no_valid_dedicated_replacement"
    assert len(calls) == 2


def test_healthy_receipt_skips_repair_even_when_candidate_configured():
    calls = []

    def call(url, token, **kw):
        calls.append(url)
        return 200, {"accepted": True, "http_status": 204}

    assert repair({"CLOUDFLARE_API_TOKEN": "cf", "CLOUDFLARE_ACCOUNT_ID": "id",
                   "GH_DISPATCH_TOKEN": "candidate"}, call) == "no_auth_rejection_no_change"
    assert len(calls) == 1
