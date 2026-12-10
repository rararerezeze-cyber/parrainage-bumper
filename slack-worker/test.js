import { test } from "node:test";
import assert from "node:assert/strict";
import {
  timingSafeEqual,
  computeSlackSignature,
  verifySlackRequest,
  parseAllowedUsers,
  isUserAllowed,
  helpText,
  normalizeSlashCommandText,
  buildDispatchBody,
  dispatchUrl,
  parseConfirmValue,
  isSafeCommandText,
  clip,
} from "./lib.js";
import worker, { IDEMPOTENCY_TTL_SECONDS, SCHEDULER_DEDUPE_TTL_SECONDS, schedulerBucketKey } from "./worker.js";

test("Worker signed request path: read/preview stays unarmed; confirmation dispatches once", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  const seen = new Map();
  const env = {
    SLACK_SIGNING_SECRET: "test-signing-secret", SLACK_ALLOWED_USERS: "U_TEST",
    GH_DISPATCH_TOKEN: "test-dispatch-token", GITHUB_REPO: "example/test",
    IDEMPOTENCY: {
      get: async (key) => seen.get(key),
      put: async (key, value, options) => {
        assert.ok(options.expirationTtl >= 60);
        seen.set(key, value);
      },
    },
  };
  async function request(path, fields, validSignature = true) {
    const body = new URLSearchParams(fields).toString();
    const timestamp = String(Math.floor(Date.now() / 1000));
    const signature = await computeSlackSignature(env.SLACK_SIGNING_SECRET, timestamp, body);
    return worker.fetch(new Request(`https://example.invalid${path}`, {
      method: "POST", body, headers: {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": validSignature ? signature : "v0=invalid",
      },
    }), env, { waitUntil: () => {} });
  }
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "https://api.github.com/repos/example/test/actions/workflows/hermes_operator.yml/dispatches");
    calls.push(JSON.parse(options.body));
    return new Response(null, { status: 204 });
  };
  try {
    const slash = { user_id: "U_TEST", channel_id: "C_TEST", trigger_id: "read-1", text: "Kraken statut" };
    assert.equal((await request("/slack/commands", slash, false)).status, 401);
    await request("/slack/commands", { ...slash, user_id: "U_OTHER" });
    assert.equal(calls.length, 0);
    await request("/slack/commands", slash);
    await request("/slack/commands", slash);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].inputs.run_writers, "false");
    assert.equal(calls[0].inputs.reply_channel, "C_TEST");
    await request("/slack/commands", { ...slash, trigger_id: "preview-1", text: "Kraken code TESTCODE" });
    assert.equal(calls[1].inputs.run_writers, "false");
    const payload = JSON.stringify({ user: { id: "U_TEST" }, channel: { id: "C_TEST" },
      actions: [{ action_id: "autofresh_confirm_write",
        value: JSON.stringify({ command: "Kraken code TESTCODE", correlation_id: "confirm-1" }) }] });
    await request("/slack/interactivity", { payload });
    await request("/slack/interactivity", { payload });
    assert.equal(calls.length, 3);
    assert.equal(calls[2].inputs.run_writers, "true");
    assert.equal(calls[2].inputs.correlation_id, "confirm-1");

    // Rich scheduled notifications use the same signed interaction endpoint,
    // but read/detail and "Accepter" actions MUST remain unarmed.
    const details = JSON.stringify({ user: { id: "U_TEST" }, channel: { id: "C_TEST" },
      actions: [{ action_id: "autofresh_command",
        value: JSON.stringify({ command: "Kraken divergences", correlation_id: "details-1" }) }] });
    await request("/slack/interactivity", { payload: details });
    assert.equal(calls.length, 4);
    assert.equal(calls[3].inputs.run_writers, "false");
    assert.equal(calls[3].inputs.command, "Kraken divergences");

    const accept = JSON.stringify({ user: { id: "U_TEST" }, channel: { id: "C_TEST" },
      actions: [{ action_id: "autofresh_apply_candidate",
        value: JSON.stringify({ command: "Kraken gain filleul 50 €", correlation_id: "accept-1" }) }] });
    await request("/slack/interactivity", { payload: accept });
    assert.equal(calls.length, 5);
    assert.equal(calls[4].inputs.run_writers, "false");
    assert.equal(calls[4].inputs.command, "Kraken gain filleul 50 €");

    // Rejection of a specific monitored value is unarmed and durable server-side.
    const reject = JSON.stringify({ user: { id: "U_TEST" }, channel: { id: "C_TEST" },
      actions: [{ action_id: "autofresh_reject_candidate",
        value: JSON.stringify({ command: "nrj-mobile refuser gain filleul 4,99 €", correlation_id: "reject-1" }) }] });
    await request("/slack/interactivity", { payload: reject });
    assert.equal(calls.length, 6);
    assert.equal(calls[5].inputs.run_writers, "false");
    assert.equal(calls[5].inputs.command, "nrj-mobile refuser gain filleul 4,99 €");

    // A stale button on an old NRJ alert must NOT overwrite the 10 € bonus.
    const stale = JSON.stringify({ user: { id: "U_TEST" }, channel: { id: "C_TEST" },
      actions: [{ action_id: "autofresh_apply_candidate",
        value: JSON.stringify({ command: "NRJ Mobile gain filleul 4,99 €", correlation_id: "stale-nrj" }) }] });
    await request("/slack/interactivity", { payload: stale });
    assert.equal(calls.length, 6);

    // "Plus tard" is retained only for older Slack notifications.
    const later = JSON.stringify({ user: { id: "U_TEST" }, channel: { id: "C_TEST" },
      actions: [{ action_id: "autofresh_later",
        value: JSON.stringify({ correlation_id: "later-1" }) }] });
    await request("/slack/interactivity", { payload: later });
    assert.equal(calls.length, 6);

    // All six URL buttons must acknowledge without dispatching GitHub.
    for (const actionId of [
      "autofresh_open_rctv",
      "autofresh_open_referraldrop",
      "autofresh_open_1parrainage",
      "autofresh_open_super_parrain",
      "autofresh_open_parrainage_co",
      "autofresh_open_referralcodes",
      "autofresh_verify_source",
      "autofresh_open_code_parrainage",
    ]) {
      const navigation = JSON.stringify({ user: { id: "U_TEST" }, channel: { id: "C_TEST" },
        actions: [{ action_id: actionId }] });
      assert.equal((await request("/slack/interactivity", { payload: navigation })).status, 200);
      assert.equal(calls.length, 6);
    }

    const menuClick = JSON.stringify({
      user: { id: "U_TEST" }, channel: { id: "C_TEST" },
      actions: [{ action_id: "autofresh_command_menu",
        value: JSON.stringify({ command: "Autofresh menu", correlation_id: "menu-1" }) }],
    });
    assert.equal((await request("/slack/interactivity", { payload: menuClick })).status, 200);
    assert.equal(calls.length, 7);
    assert.equal(calls[6].inputs.command, "Autofresh menu");
    assert.equal(calls[6].inputs.run_writers, "false");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("Cloudflare cron only wakes the persisted bump scheduler workflow", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  const seen = new Map();
  const env = {
    GH_DISPATCH_TOKEN: "test-dispatch-token",
    GITHUB_REPO: "example/test",
    GITHUB_REF: "main",
    IDEMPOTENCY: {
      get: async (key) => seen.get(key),
      put: async (key, value, options) => {
        assert.ok(options.expirationTtl >= 60);
        seen.set(key, value);
      },
    },
  };
  globalThis.fetch = async (url, options) => {
    calls.push({ url, body: JSON.parse(options.body) });
    return new Response(null, { status: 204 });
  };
  const pending = [];
  const ctx = { waitUntil: (p) => pending.push(p) };
  try {
    const scheduledTime = Date.UTC(2026, 8, 13, 8, 3, 0);
    await worker.scheduled({ scheduledTime }, env, ctx);
    await Promise.all(pending);
    assert.equal(calls.length, 1);
    assert.equal(
      calls[0].url,
      "https://api.github.com/repos/example/test/actions/workflows/bump_autres_scheduler.yml/dispatches"
    );
    assert.deepEqual(calls[0].body, { ref: "main" });

    // A duplicate cron source firing seconds later lands in the same 15-minute
    // bucket and must not create a second GitHub workflow_dispatch.
    const pending2 = [];
    await worker.scheduled({ scheduledTime: scheduledTime + 13_000 }, env, { waitUntil: (p) => pending2.push(p) });
    await Promise.all(pending2);
    assert.equal(calls.length, 1);

    // The next intended 15-minute wake-up remains independent.
    const pending3 = [];
    await worker.scheduled({ scheduledTime: scheduledTime + 15 * 60 * 1000 }, env, { waitUntil: (p) => pending3.push(p) });
    await Promise.all(pending3);
    assert.equal(calls.length, 2);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("scheduler dedupe uses stable 15-minute buckets and a long-enough TTL", () => {
  const t = Date.UTC(2026, 8, 13, 8, 3, 0);
  assert.equal(schedulerBucketKey(t), schedulerBucketKey(t + 13_000));
  assert.notEqual(schedulerBucketKey(t), schedulerBucketKey(t + 15 * 60 * 1000));
  assert.ok(SCHEDULER_DEDUPE_TTL_SECONDS > 15 * 60);
});

test("IDEMPOTENCY_TTL_SECONDS respects Cloudflare KV's hard minimum of 60s", () => {
  // Regression guard for the 2026-08-31 incident: a value below 60 makes
  // env.IDEMPOTENCY.put() throw on every dispatching slash command
  // (verified live: "Invalid expiration_ttl of 30. Expiration TTL must be
  // at least 60."), which broke /autofresh for every command except the
  // short-circuited "aide" path.
  assert.ok(IDEMPOTENCY_TTL_SECONDS >= 60, `IDEMPOTENCY_TTL_SECONDS=${IDEMPOTENCY_TTL_SECONDS} is below Cloudflare KV's minimum of 60`);
});

test("timingSafeEqual: equal strings", () => {
  assert.equal(timingSafeEqual("abc", "abc"), true);
});

test("timingSafeEqual: different strings same length", () => {
  assert.equal(timingSafeEqual("abc", "abd"), false);
});

test("timingSafeEqual: different lengths", () => {
  assert.equal(timingSafeEqual("abc", "abcd"), false);
});

test("timingSafeEqual: non-string inputs never throw", () => {
  assert.equal(timingSafeEqual(null, "abc"), false);
  assert.equal(timingSafeEqual(undefined, undefined), false);
});

test("computeSlackSignature matches Slack's documented worked example", async () => {
  // From Slack's own "Verifying requests from Slack" docs.
  const signingSecret = "8f742231b10e8888abcd99yyyzzz85a5";
  const timestamp = "1531420618";
  const rawBody =
    "token=xyzz0WbapA4vBCDEFasx0q6G&team_id=T1DC2JH3J&team_domain=testteamnow&channel_id=G8PSS9T3V&channel_name=foobar&user_id=U2CERLKJA&user_name=roadrunner&command=%2Fwebhook-collect&text=&response_url=https%3A%2F%2Fhooks.slack.com%2Fcommands%2FT1DC2JH3J%2F397700885554%2F96rGlfmibIGlgcZRskXaIFfN&trigger_id=398738663015.47445629121.803a0bc887a14d10d2c447fce8b6703c";
  const sig = await computeSlackSignature(signingSecret, timestamp, rawBody);
  assert.equal(sig, "v0=a2114d57b48eac39b9ad189dd8316235a7b4a8d21a10bd27519666489c69b503");
});

test("verifySlackRequest: accepts a freshly-signed request", async () => {
  const signingSecret = "test-secret";
  const rawBody = "text=hello";
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signature = await computeSlackSignature(signingSecret, timestamp, rawBody);
  const result = await verifySlackRequest({ signingSecret, timestamp, signature, rawBody });
  assert.equal(result.ok, true);
});

test("verifySlackRequest: rejects a tampered body", async () => {
  const signingSecret = "test-secret";
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signature = await computeSlackSignature(signingSecret, timestamp, "text=hello");
  const result = await verifySlackRequest({ signingSecret, timestamp, signature, rawBody: "text=goodbye" });
  assert.equal(result.ok, false);
  assert.equal(result.reason, "bad_signature");
});

test("verifySlackRequest: rejects a stale timestamp (replay protection)", async () => {
  const signingSecret = "test-secret";
  const rawBody = "text=hello";
  const staleTimestamp = String(Math.floor(Date.now() / 1000) - 3600);
  const signature = await computeSlackSignature(signingSecret, staleTimestamp, rawBody);
  const result = await verifySlackRequest({ signingSecret, timestamp: staleTimestamp, signature, rawBody });
  assert.equal(result.ok, false);
  assert.equal(result.reason, "stale_timestamp");
});

test("verifySlackRequest: rejects missing headers", async () => {
  const result = await verifySlackRequest({ signingSecret: "x", timestamp: null, signature: null, rawBody: "" });
  assert.equal(result.ok, false);
  assert.equal(result.reason, "missing_headers");
});

test("verifySlackRequest: rejects wrong secret", async () => {
  const rawBody = "text=hello";
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signature = await computeSlackSignature("correct-secret", timestamp, rawBody);
  const result = await verifySlackRequest({ signingSecret: "wrong-secret", timestamp, signature, rawBody });
  assert.equal(result.ok, false);
});

test("parseAllowedUsers / isUserAllowed", () => {
  const set = parseAllowedUsers("U111, U222 ,,U333");
  assert.deepEqual([...set].sort(), ["U111", "U222", "U333"]);
  assert.equal(isUserAllowed("U222", set), true);
  assert.equal(isUserAllowed("U999", set), false);
});

test("isUserAllowed: empty allowlist fails closed", () => {
  assert.equal(isUserAllowed("U111", parseAllowedUsers("")), false);
  assert.equal(isUserAllowed("U111", parseAllowedUsers(undefined)), false);
});

test("helpText exposes a generic all-enseigne Slack operator surface", () => {
  const text = helpText();
  assert.match(text, /\/autofresh enseignes/);
  assert.match(text, /\/autofresh \[Enseigne\] statut/);
  assert.match(text, /\/autofresh \[Enseigne\] valeurs/);
  assert.match(text, /\/autofresh \[Enseigne\] divergences/);
  assert.match(text, /\/autofresh \[Enseigne\] plateformes/);
  assert.match(text, /\/autofresh bump/);
  assert.match(text, /gain filleul/);
  assert.match(text, /supprimer gain filleul/);
  assert.doesNotMatch(text, /Kraken/);
  assert.doesNotMatch(text, /\/autofresh Autofresh aide/);
});

test("normalizeSlashCommandText makes slash meta commands natural", () => {
  assert.equal(normalizeSlashCommandText("bump"), "Autofresh bump");
  assert.equal(normalizeSlashCommandText("plateformes"), "Autofresh plateformes");
  assert.equal(normalizeSlashCommandText("enseignes"), "Autofresh enseignes");
  assert.equal(normalizeSlashCommandText("offres"), "Autofresh enseignes");
  assert.equal(normalizeSlashCommandText("exemples"), "Autofresh exemples");
  assert.equal(normalizeSlashCommandText("Trade Republic statut"), "Trade Republic statut");
});

test("buildDispatchBody: coerces runWriters to the literal strings the workflow expects", () => {
  const body = buildDispatchBody({
    ref: "main",
    command: "Kraken statut",
    requester: "slack:U1",
    correlationId: "corr-1",
    runWriters: false,
    replyChannel: "C123",
  });
  assert.equal(body.ref, "main");
  assert.equal(body.inputs.command, "Kraken statut");
  assert.equal(body.inputs.run_writers, "false");
  assert.equal(body.inputs.reply_channel, "C123");

  const body2 = buildDispatchBody({ command: "x", runWriters: true });
  assert.equal(body2.inputs.run_writers, "true");
  assert.equal(body2.ref, "main"); // defaults when omitted
});

test("dispatchUrl builds the exact documented endpoint shape", () => {
  assert.equal(
    dispatchUrl("rararerezeze-cyber/parrainage-bumper", "hermes_operator.yml"),
    "https://api.github.com/repos/rararerezeze-cyber/parrainage-bumper/actions/workflows/hermes_operator.yml/dispatches"
  );
});

test("parseConfirmValue: valid JSON with a command survives", () => {
  const v = parseConfirmValue(JSON.stringify({ command: "Kraken gain filleul 20 €", correlation_id: "c1" }));
  assert.equal(v.command, "Kraken gain filleul 20 €");
});

test("parseConfirmValue: malformed JSON never throws, returns null", () => {
  assert.equal(parseConfirmValue("not json"), null);
  assert.equal(parseConfirmValue(""), null);
  assert.equal(parseConfirmValue(undefined), null);
});

test("parseConfirmValue: JSON without a usable command is rejected", () => {
  assert.equal(parseConfirmValue(JSON.stringify({ correlation_id: "c1" })), null);
  assert.equal(parseConfirmValue(JSON.stringify({ command: "" })), null);
  assert.equal(parseConfirmValue(JSON.stringify({ command: "   " })), null);
});

test("isSafeCommandText rejects shell metacharacters and injection payloads", () => {
  assert.equal(isSafeCommandText("Kraken statut"), true);
  assert.equal(isSafeCommandText("Kraken; rm -rf /"), false);
  assert.equal(isSafeCommandText("Kraken `id`"), false);
  assert.equal(isSafeCommandText("Kraken $(whoami)"), false);
  assert.equal(isSafeCommandText("curl http://evil"), false);
  assert.equal(isSafeCommandText(""), false);
  assert.equal(isSafeCommandText("x".repeat(4001)), false);
});

test("clip truncates on a character boundary with an ellipsis", () => {
  assert.equal(clip("hello world", 5), "hell…");
  assert.equal(clip("hi", 10), "hi");
});


test("interactive notification closure visibly replaces the original without arming writers", async () => {
  const originalFetch = globalThis.fetch;
  const githubCalls = [];
  const responseCalls = [];
  const pending = [];
  const seen = new Map();
  const env = {
    SLACK_SIGNING_SECRET: "test-signing-secret",
    SLACK_ALLOWED_USERS: "U_TEST",
    GH_DISPATCH_TOKEN: "test-dispatch-token",
    GITHUB_REPO: "example/test",
    IDEMPOTENCY: {
      get: async (key) => seen.get(key),
      put: async (key, value) => seen.set(key, value),
    },
  };

  async function request(action) {
    const payload = JSON.stringify({
      user: { id: "U_TEST" },
      channel: { id: "C_TEST" },
      response_url: "https://hooks.slack.test/response",
      actions: [action],
    });
    const body = new URLSearchParams({ payload }).toString();
    const timestamp = String(Math.floor(Date.now() / 1000));
    const signature = await computeSlackSignature(env.SLACK_SIGNING_SECRET, timestamp, body);
    const res = await worker.fetch(new Request("https://example.invalid/slack/interactivity", {
      method: "POST",
      body,
      headers: {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": signature,
      },
    }), env, { waitUntil: (p) => pending.push(p) });
    await Promise.all(pending.splice(0));
    return res;
  }

  globalThis.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    if (String(url).startsWith("https://hooks.slack.test/")) {
      responseCalls.push(body);
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
    githubCalls.push(body);
    return new Response(null, { status: 204 });
  };

  try {
    await request({
      action_id: "autofresh_later",
      value: JSON.stringify({ correlation_id: "later-ui" }),
    });
    assert.equal(githubCalls.length, 0);
    assert.equal(responseCalls.at(-1).replace_original, true);
    assert.match(responseCalls.at(-1).text, /reporté/i);

    await request({
      action_id: "autofresh_mark_done",
      value: JSON.stringify({ correlation_id: "done-ui" }),
    });
    assert.equal(githubCalls.length, 0);
    assert.equal(responseCalls.at(-1).replace_original, true);
    assert.match(responseCalls.at(-1).text, /terminé manuellement/i);

    await request({
      action_id: "autofresh_reject_candidate",
      value: JSON.stringify({
        command: "kraken refuser gain filleul 50 €",
        correlation_id: "reject-ui",
      }),
    });
    assert.equal(githubCalls.length, 1);
    assert.equal(githubCalls[0].inputs.run_writers, "false");
    assert.match(responseCalls.at(-1).text, /refus demandé/i);

    await request({
      action_id: "autofresh_apply_candidate",
      value: JSON.stringify({
        command: "Kraken gain filleul 50 €",
        correlation_id: "accept-ui",
      }),
    });
    assert.equal(githubCalls.length, 2);
    assert.equal(githubCalls[1].inputs.run_writers, "false");
    assert.equal(responseCalls.at(-1).replace_original, true);
    assert.match(responseCalls.at(-1).text, /changement accepté/i);

    await request({
      action_id: "autofresh_confirm_write",
      value: JSON.stringify({
        command: "Kraken gain filleul 50 €",
        correlation_id: "write-ui",
      }),
    });
    assert.equal(githubCalls.length, 3);
    assert.equal(githubCalls[2].inputs.run_writers, "true");
    assert.equal(responseCalls.at(-1).replace_original, true);
    assert.match(responseCalls.at(-1).text, /écriture confirmée/i);
  } finally {
    globalThis.fetch = originalFetch;
  }
});


test("scheduler wake-up is not lost when KV fails or GitHub rejects dispatch", async () => {
  const originalFetch = globalThis.fetch;
  let calls = 0;
  let marker = false;
  let failRead = true;
  const env = {
    GH_DISPATCH_TOKEN: "test-token",
    GITHUB_REPO: "example/test",
    IDEMPOTENCY: {
      get: async () => { if (failRead) throw Error("KV unavailable"); return marker; },
      put: async (key) => { if (key !== "scheduler:last_wakeup") marker = true; },
    },
  };
  globalThis.fetch = async () => new Response(null, { status: ++calls === 1 ? 503 : 204 });
  const wake = async () => {
    const pending = [];
    await worker.scheduled({ scheduledTime: Date.UTC(2026, 11, 10, 8, 3) }, env,
      { waitUntil: p => pending.push(p) });
    await Promise.all(pending);
  };
  try {
    await assert.rejects(wake(), /scheduler_dispatch_failed:503/);
    assert.equal(calls, 1);
    assert.equal(marker, false);
    failRead = false;
    await wake();
    assert.equal(calls, 2);
    assert.equal(marker, true);
    await wake();
    assert.equal(calls, 2);
  } finally {
    globalThis.fetch = originalFetch;
  }
});


test("scheduler stores only sanitized receipts and fails visibly on invalid dispatch credentials", async () => {
  const originalFetch = globalThis.fetch;
  const seen = new Map();
  const env = {
    GH_DISPATCH_TOKEN: "test-secret",
    GITHUB_REPO: "example/test",
    IDEMPOTENCY: {
      get: async key => seen.get(key),
      put: async (key, value) => seen.set(key, value),
    },
  };
  globalThis.fetch = async () => new Response("sensitive provider response", { status: 401 });
  const pending = [];
  try {
    await worker.scheduled({ scheduledTime: Date.UTC(2026, 11, 10, 8, 5) },
      env, { waitUntil: p => pending.push(p) });
    await assert.rejects(Promise.all(pending), /scheduler_dispatch_failed:401/);
    const raw = seen.get("scheduler:last_wakeup");
    const receipt = JSON.parse(raw);
    assert.equal(receipt.accepted, false);
    assert.equal(receipt.http_status, 401);
    assert.equal(receipt.reason, "github_rejected");
    assert.ok(!raw.includes("test-secret"));
    assert.ok(!raw.includes("sensitive provider response"));
    assert.equal(seen.size, 1);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
