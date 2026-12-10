/**
 * Cloudflare Worker — Autofresh Slack operator interface (serverless, no
 * VPS, no local Hermes process required).
 *
 * Secrets (wrangler secret put) — never commit values:
 *   SLACK_SIGNING_SECRET   Slack app "Basic Information" -> Signing Secret
 *   GH_DISPATCH_TOKEN      fine-grained PAT / equivalent, actions:write on
 *                            this repo only (reused from the existing
 *                            AUTOFRESH_GH_DISPATCH_TOKEN credential)
 *   SLACK_ALLOWED_USERS    comma-separated Slack user IDs authorized to
 *                            operate Autofresh (reused from the existing
 *                            Hermes Slack allowlist — same workspace)
 *
 * Vars (wrangler.toml [vars] / dashboard):
 *   GITHUB_REPO   owner/repo, e.g. "rararerezeze-cyber/parrainage-bumper"
 *   GITHUB_REF    branch to dispatch against, always "main" in production
 *
 * KV binding:
 *   IDEMPOTENCY   short-TTL dedupe store for Slack retries / double-clicks
 *
 * Endpoints:
 *   GET  /health
 *   POST /slack/commands       Slash command (/autofresh <command>)
 *   POST /slack/interactivity  Block Kit button clicks (write confirmation)
 *
 * Flow (mirrors telegram-worker's proven shape, adapted for Slack):
 *   slash command → signature + allowlist → GH workflow_dispatch
 *     (hermes_operator.yml, run_writers=false, reply_channel=<channel>)
 *     → workflow itself posts the full Block Kit result back to Slack
 *   button click  → signature + allowlist → GH workflow_dispatch
 *     (same command, run_writers=true) → workflow posts the write result
 *
 * Hermes is never in this path. Nothing here depends on any local process.
 */
import {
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

const WORKFLOW_FILE = "hermes_operator.yml";
const SCHEDULER_WORKFLOW_FILE = "bump_autres_scheduler.yml";
// Cloudflare KV enforces a hard minimum of 60s for expirationTtl -- a
// smaller value makes env.IDEMPOTENCY.put() throw (verified live against
// the real namespace: "Invalid expiration_ttl of 30. Expiration TTL must
// be at least 60."). That exception, unhandled, is exactly what broke
// every dispatching slash command on 2026-08-31 (the /autofresh aide path
// never reaches seenRecently() and was unaffected).
export const IDEMPOTENCY_TTL_SECONDS = 60;
// Scheduler wake-ups are keyed by a 15-minute bucket rather than the raw
// Cloudflare scheduledTime. This protects GitHub from duplicate cron sources
// firing a few seconds apart while keeping each intended 15-minute wake-up
// independent. Keep the bucket marker alive beyond one full interval.
export const SCHEDULER_DEDUPE_TTL_SECONDS = 20 * 60;
const SCHEDULER_BUCKET_MS = 15 * 60 * 1000;

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    try {
      if (request.method === "GET" && url.pathname === "/health") {
        return json({ ok: true, service: "autofresh-slack" });
      }

      if (request.method === "POST" && url.pathname === "/slack/commands") {
        return await handleSlashCommand(request, env, ctx);
      }

      if (request.method === "POST" && url.pathname === "/slack/interactivity") {
        return await handleInteractivity(request, env, ctx);
      }

      return new Response("Not found", { status: 404 });
    } catch (err) {
      // An unhandled exception must never surface to Slack as an opaque
      // generic error (or as GitHub receiving no dispatch while the user
      // sees nothing explaining why) -- always degrade to a real,
      // fast, informative Slack-shaped response. Logged for `wrangler
      // tail` / dashboard visibility.
      console.error("unhandled_exception", url.pathname, err && err.stack ? err.stack : err);
      if (url.pathname === "/slack/commands") {
        return ephemeral("Erreur interne AutoFresh — réessaie dans quelques instants.");
      }
      return new Response(null, { status: 200 }); // interactivity: ack anyway, nothing more we can tell the user here
    }
  },

  async scheduled(controller, env, ctx) {
    // GitHub's native cron has repeatedly arrived hours late. Cloudflare
    // only wakes the existing scheduler workflow; it never decides when a
    // real site visit happens. The persisted random slots remain the sole
    // timing authority inside bump_autres_scheduler.yml.
    const scheduledTime = Number(controller.scheduledTime) || Date.now();
    const key = schedulerBucketKey(scheduledTime);
    ctx.waitUntil((async () => {
      // A KV outage must not suppress the scheduler heartbeat. The durable
      // slot ledger remains authoritative; a wake-up is never a site action.
      try {
        if (env.IDEMPOTENCY && await env.IDEMPOTENCY.get(key)) return;
      } catch {
        console.error("scheduler_dedupe_read_failed");
      }
      const result = await dispatchSchedulerWorkflow(env);
      // A private, sanitized receipt distinguishes a failed dispatch from
      // an absent cron invocation. Never store credentials or API bodies.
      const receipt = {
        scheduled_at: new Date(scheduledTime).toISOString(),
        observed_at: new Date().toISOString(),
        accepted: result.ok,
        http_status: result.status,
        reason: result.error || (result.ok ? "accepted" : "github_rejected"),
      };
      try {
        if (env.IDEMPOTENCY) {
          await env.IDEMPOTENCY.put("scheduler:last_wakeup", JSON.stringify(receipt),
            { expirationTtl: 7 * 86400 });
        }
      } catch {
        console.error("scheduler_receipt_write_failed");
      }
      if (!result.ok) {
        console.error("scheduler_dispatch_failed", result.status, result.error || "");
        // Mark the scheduled invocation as failed in Cloudflare Cron Events.
        throw new Error("scheduler_dispatch_failed:" + result.status);
      }
      console.log("scheduler_dispatch_accepted", receipt.scheduled_at, result.status);
      // Only record a successfully accepted wake-up. Never mark a failed
      // GitHub dispatch as delivered.
      try {
        if (env.IDEMPOTENCY) {
          await env.IDEMPOTENCY.put(key, "1", { expirationTtl: SCHEDULER_DEDUPE_TTL_SECONDS });
        }
      } catch {
        console.error("scheduler_dedupe_write_failed");
      }
    })());
  },
};

async function handleSlashCommand(request, env, ctx) {
  const rawBody = await request.text();
  const verify = await verifySlackRequest({
    signingSecret: env.SLACK_SIGNING_SECRET,
    timestamp: request.headers.get("X-Slack-Request-Timestamp"),
    signature: request.headers.get("X-Slack-Signature"),
    rawBody,
  });
  if (!verify.ok) {
    return json({ ok: false, error: verify.reason }, 401);
  }

  const form = new URLSearchParams(rawBody);
  const userId = form.get("user_id") || "";
  const channelId = form.get("channel_id") || "";
  const triggerId = form.get("trigger_id") || "";
  const rawText = (form.get("text") || "").trim();
  const text = normalizeSlashCommandText(rawText);

  const allowed = parseAllowedUsers(env.SLACK_ALLOWED_USERS);
  if (!isUserAllowed(userId, allowed)) {
    return ephemeral("Non autorisé.");
  }

  if (!text || /^(aide|help|commandes|menu)$/i.test(text)) {
    return ephemeral(helpText());
  }

  if (!isSafeCommandText(text)) {
    return ephemeral("Commande non reconnue ou caractères non autorisés.\n\n" + helpText());
  }

  const dedupeKey = `slash:${userId}:${triggerId}`;
  if (await seenRecently(env, dedupeKey)) {
    return ephemeral("Déjà reçu — en cours de traitement.");
  }

  const correlationId = crypto.randomUUID();
  const dispatched = await dispatchWorkflow(env, {
    command: text,
    requester: `slack:${userId}`,
    correlationId,
    runWriters: false,
    replyChannel: channelId,
  });

  if (!dispatched.ok) {
    return ephemeral("Impossible de transmettre la commande à AutoFresh pour le moment.");
  }

  return ephemeral(
    `🔄 Commande reçue — « ${clip(text, 200)} »\nRésultat dans ce salon dans quelques instants.`
  );
}

async function handleInteractivity(request, env, ctx) {
  const rawBody = await request.text();
  const verify = await verifySlackRequest({
    signingSecret: env.SLACK_SIGNING_SECRET,
    timestamp: request.headers.get("X-Slack-Request-Timestamp"),
    signature: request.headers.get("X-Slack-Signature"),
    rawBody,
  });
  if (!verify.ok) {
    return json({ ok: false, error: verify.reason }, 401);
  }

  const form = new URLSearchParams(rawBody);
  let payload;
  try {
    payload = JSON.parse(form.get("payload") || "{}");
  } catch {
    return json({ ok: false, error: "invalid_payload" }, 400);
  }

  const userId = payload?.user?.id || "";
  const responseUrl = payload?.response_url || "";
  const channelId = payload?.channel?.id || "";

  const allowed = parseAllowedUsers(env.SLACK_ALLOWED_USERS);
  if (!isUserAllowed(userId, allowed)) {
    if (responseUrl) {
      ctx.waitUntil(postResponseUrl(responseUrl, {
        response_type: "ephemeral",
        text: "Non autorisé.",
        replace_original: false,
      }));
    }
    return new Response(null, { status: 200 });
  }

  const action = (payload?.actions || [])[0];
  const actionId = action?.action_id || "";

  // Account shortcuts are navigation-only. Slack may send interactions for
  // URL buttons; acknowledge known IDs without triggering GitHub or writers.
  const navigationActions = new Set([
    "autofresh_open_rctv",
    "autofresh_open_referraldrop",
    "autofresh_open_1parrainage",
    "autofresh_open_super_parrain",
    "autofresh_open_parrainage_co",
    "autofresh_open_referralcodes",
    "autofresh_verify_source",
    "autofresh_open_code_parrainage",
  ]);
  if (navigationActions.has(actionId)) {
    return new Response(null, { status: 200 });
  }

  // UI-only closure actions. They never change an override, never dispatch a
  // writer, and never create a hidden ignore rule. They only make the Slack
  // message state obvious instead of leaving a stale-looking active alert.
  if (actionId === "autofresh_later") {
    if (responseUrl) {
      ctx.waitUntil(postResponseUrl(responseUrl, statusReplacement(
        "⏸ AutoFresh — reporté",
        "Aucune modification n’a été faite. Cette alerte pourra revenir si la situation persiste."
      )));
    }
    return new Response(null, { status: 200 });
  }

  if (actionId === "autofresh_mark_done") {
    if (responseUrl) {
      ctx.waitUntil(postResponseUrl(responseUrl, statusReplacement(
        "✅ ReferralCode.tv — terminé manuellement",
        "Tu as marqué la remontée comme faite. AutoFresh ne prétend pas la vérifier derrière Turnstile."
      )));
    }
    return new Response(null, { status: 200 });
  }

  const commandActions = new Set([
    "autofresh_command",
    "autofresh_apply_candidate",
    "autofresh_reject_candidate",
    "autofresh_confirm_write",
  ]);
  if (!commandActions.has(actionId) && !/^autofresh_command_[a-z0-9._-]+$/.test(actionId)) {
    if (responseUrl) {
      ctx.waitUntil(postResponseUrl(responseUrl, {
        response_type: "ephemeral",
        text: "Action AutoFresh non reconnue ou expirée.",
        replace_original: false,
      }));
    }
    return new Response(null, { status: 200 });
  }

  const confirm = action ? parseConfirmValue(action.value) : null;
  if (!confirm || !isSafeCommandText(confirm.command)) {
    if (responseUrl) {
      ctx.waitUntil(postResponseUrl(responseUrl, {
        response_type: "ephemeral",
        text: "Bouton invalide ou expiré.",
        replace_original: false,
      }));
    }
    return new Response(null, { status: 200 });
  }

  // Prevent stale historic NRJ Mobile alerts from accepting the monthly
  // subscription price (4,99 €) as a referral bonus (officially 10 €).
  if (actionId === "autofresh_apply_candidate" &&
      /^nrj[\s-]*mobile\s+gain\s+filleul\s+4[,.]99\s*€?\s*$/i.test(confirm.command)) {
    if (responseUrl) {
      ctx.waitUntil(postResponseUrl(responseUrl, statusReplacement(
        "AutoFresh — ancienne alerte NRJ Mobile invalidée",
        "4,99 € était le prix minimum du forfait, pas le gain filleul. La page officielle confirme 10 € pour chaque partie. Aucune valeur modifiée."
      )));
    }
    return new Response(null, { status: 200 });
  }

  const dedupeKey = `interactive:${actionId}:${confirm.correlation_id || confirm.command}`;
  if (await seenRecently(env, dedupeKey)) {
    if (responseUrl) {
      ctx.waitUntil(postResponseUrl(responseUrl, {
        response_type: "ephemeral",
        text: "Déjà reçu — traitement en cours.",
        replace_original: false,
      }));
    }
    return new Response(null, { status: 200 });
  }

  // Only the existing explicit "Confirmer l'écriture" action may arm writers.
  // Notification "Accepter" buttons merely persist/preview the selected value;
  // the resulting Slack reply still requires a second explicit confirmation.
  const runWriters = actionId === "autofresh_confirm_write";
  const dispatched = await dispatchWorkflow(env, {
    command: confirm.command,
    requester: runWriters
      ? `slack-confirm:${userId}`
      : `slack-action:${userId}`,
    correlationId: confirm.correlation_id || crypto.randomUUID(),
    runWriters,
    replyChannel: channelId,
  });

  if (responseUrl) {
    if (!dispatched.ok) {
      ctx.waitUntil(postResponseUrl(responseUrl, {
        response_type: "ephemeral",
        text: "Impossible de lancer cette action pour le moment.",
        replace_original: false,
      }));
    } else if (actionId === "autofresh_reject_candidate") {
      ctx.waitUntil(postResponseUrl(responseUrl, statusReplacement(
        "AutoFresh — refus demandé",
        "Enregistrement durable demandé. La confirmation du backend sera publiée dans le salon ; aucune annonce ne sera modifiée."
      )));
    } else if (actionId === "autofresh_apply_candidate") {
      ctx.waitUntil(postResponseUrl(responseUrl, statusReplacement(
        "✅ AutoFresh — changement accepté",
        "La nouvelle valeur est en cours de préparation. Si une écriture immédiate est possible, un nouveau message demandera une confirmation séparée."
      )));
    } else if (runWriters) {
      ctx.waitUntil(postResponseUrl(responseUrl, statusReplacement(
        "⏳ AutoFresh — écriture confirmée",
        "Exécution en cours. Le résultat vérifié sera publié dans ce salon."
      )));
    } else {
      ctx.waitUntil(postResponseUrl(responseUrl, {
        response_type: "ephemeral",
        text: "🔎 Consultation lancée — résultat dans ce salon dans quelques instants.",
        replace_original: false,
      }));
    }
  }

  return new Response(null, { status: 200 });
}

async function dispatchWorkflow(env, { command, requester, correlationId, runWriters, replyChannel }) {
  const repo = env.GITHUB_REPO;
  const token = env.GH_DISPATCH_TOKEN;
  if (!repo || !token) {
    return { ok: false, status: 0, error: "missing_github_config" };
  }
  const body = buildDispatchBody({
    ref: env.GITHUB_REF || "main",
    command,
    requester,
    correlationId,
    runWriters,
    replyChannel,
  });
  try {
    const res = await fetch(dispatchUrl(repo, WORKFLOW_FILE), {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "autofresh-slack-worker",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify(body),
    });
    return { ok: res.ok, status: res.status };
  } catch {
    return { ok: false, status: 0, error: "network_error" };
  }
}

async function dispatchSchedulerWorkflow(env) {
  const repo = env.GITHUB_REPO;
  const token = env.GH_DISPATCH_TOKEN;
  if (!repo || !token) {
    return { ok: false, status: 0, error: "missing_github_config" };
  }
  try {
    const res = await fetch(dispatchUrl(repo, SCHEDULER_WORKFLOW_FILE), {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "autofresh-cloudflare-scheduler",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({ ref: env.GITHUB_REF || "main" }),
    });
    return { ok: res.ok, status: res.status };
  } catch {
    return { ok: false, status: 0, error: "network_error" };
  }
}

export function schedulerBucketKey(scheduledTime) {
  const bucket = Math.floor(Number(scheduledTime) / SCHEDULER_BUCKET_MS);
  return `scheduler:15m:${bucket}`;
}

async function seenRecently(env, key, expirationTtl = IDEMPOTENCY_TTL_SECONDS) {
  if (!env.IDEMPOTENCY) return false; // fail open on missing binding rather than fail closed on ops
  const existing = await env.IDEMPOTENCY.get(key);
  if (existing) return true;
  await env.IDEMPOTENCY.put(key, "1", { expirationTtl });
  return false;
}

function statusReplacement(title, detail) {
  return {
    replace_original: true,
    text: title,
    blocks: [
      {
        type: "section",
        text: { type: "mrkdwn", text: `*${title}*\n${detail}` },
      },
    ],
  };
}

async function postResponseUrl(responseUrl, body) {
  try {
    await fetch(responseUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    // best-effort only
  }
}

function ephemeral(text) {
  return json({ response_type: "ephemeral", text });
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
