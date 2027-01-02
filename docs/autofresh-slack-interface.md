# AutoFresh ↔ Slack

Slack talks directly to the GitHub Actions backend over a serverless
Cloudflare Worker. No local process and no Hermes runtime dependency are
required; normal operation works with the PC off.

```
Slack (/autofresh <command>, or a "Confirmer l'écriture" button click)
  → Cloudflare Worker (slack-worker/) — signature verification, allowlist
  → GitHub Actions workflow_dispatch (hermes_operator.yml; historical filename)
  → lib/hermes_interface.py
  → workflow "Post Slack reply" step
  → chat.postMessage back into the same Slack channel
```

The old Hermes/Telegram integration is legacy/optional. It is not part of
the production Slack control path.

## Components

| Component | Where | Role |
|---|---|---|
| `slack-worker/` | Cloudflare Worker | Verifies Slack requests, dispatches `workflow_dispatch` |
| `hermes_operator.yml` `reply_channel` input | GitHub Actions | Opt-in: when set, posts the result back to that Slack channel |
| `lib/slack_format.py` | Python | Renders the result JSON as Slack Block Kit (text/blocks separated) |
| `lib/hermes_interface.py` | Python | Unchanged operator logic (parsing, overrides, plan, writers) |

## Usage

- `/autofresh aide` — complete user-facing command menu.
- `/autofresh Kraken statut` — read-only status, replies in the same channel.
- `/autofresh Kraken valeurs` — current personalized values/overrides.
- `/autofresh bump` — read-only status of randomized bump schedules.
- `/autofresh plateformes` — current capability/status of the seven platforms.
- `/autofresh Kraken gain filleul 20 €` — persists the personalized value;
  if a compatible platform has a real pending difference, the Slack reply
  includes a **Confirmer l'écriture** button.
- Clicking that button re-dispatches the identical command with
  `run_writers=true` — this is the only way a real platform write happens
  from Slack. No write ever happens from the slash command alone.
The visible command vocabulary is French and avoids backend terms such as
`pending_update`, `SAFE_DIFF`, `writer` or snake_case field names.

The current production channel is `#autofresh`; the backend remains
channel-agnostic and replies to the channel id received from Slack.

## Security

- Every inbound request (slash command, button click) is verified against
  `SLACK_SIGNING_SECRET` (HMAC, 5-minute replay window) before anything
  else runs.
- Only Slack user IDs in `SLACK_ALLOWED_USERS` (the same allowlist already
  used by Hermes — one shared source of truth) may dispatch anything.
- `run_writers` defaults to `false` on every slash-command dispatch;
  `true` only ever comes from the signed, allowlisted button-click path.
- A short-TTL (60s) KV idempotency store prevents a Slack retry or a
  double-click from dispatching twice.
- The Worker never sees `SLACK_BOT_TOKEN` — only the GitHub Actions step
  (server-side, using an existing GitHub secret) calls the Slack Web API.
- No new Slack OAuth scopes: the reused app already has `chat:write`.

## Deploying / redeploying the Worker

```
cd slack-worker
npx wrangler deploy
```

Required one-time setup (see `slack-worker/README.md` for the full list):
create the `IDEMPOTENCY` KV namespace, set the three Worker secrets, add
the `SLACK_BOT_TOKEN` GitHub Actions secret, and register the Worker's two
endpoint URLs as the Slack app's Slash Command and Interactivity Request
URLs (dashboard-only — Slack has no API for this).

## Failure behavior

- Wrong/missing Slack signature → `401`, nothing dispatched.
- Not on the allowlist → rejected before any GitHub call.
- GitHub dispatch fails → Slack sees an immediate ephemeral error; no
  silent success is ever reported.
- `SLACK_BOT_TOKEN` missing or the Slack API call fails → the workflow
  step logs a `::warning::` and exits `0` (never fails the whole run over
  a notification-only concern) — the mutation itself (if any) already
  succeeded or failed independently, and its true outcome is always in the
  workflow's own logs/artifact.

## Production notifications and closure validation (2026-09-04)

Scheduled workflows now deliver the sanitized outbox directly to Slack through
`tools/notify_slack.py`. Configure the repository variable
`AUTOFRESH_SLACK_CHANNEL` only for the operator's confirmed channel; reuse the
existing `SLACK_BOT_TOKEN`. Artifacts and per-workflow deduplication are retained.
This is separate from command replies, whose destination is `reply_channel`.

Tests cover a signed HTTP request through the actual Worker handler, unauthorized
and invalid-signature rejection, an unarmed preview, and a single confirmed
dispatch with duplicate suppression. Production Slack delivery and command
round-trips have been observed live; real platform writing still requires a
genuine SAFE_DIFF, explicit confirmation, and backend post-verification.


## Bump scheduler reliability

Cloudflare Cron wakes `bump_autres_scheduler.yml` at minutes 05/20/35/50.
GitHub has an independent backup at 11/26/41/56, plus a watchdog at 13/43.
All three only wake the serialized scheduler: the five persisted daily
slots and platform quotas remain unchanged. After an outage, older missed
slots are not replayed in a burst. The Worker records a private sanitized
receipt in KV and marks rejected dispatches as failed Cron Events.
The deploy workflow verifies the registered cron with the Cloudflare API.
A successful deploy or dispatch is not proof of a real site boost.


## Interactive scheduled notifications (2026-09-15)

Routine operation is now click-first. Scheduled runtime alerts sent to
`#autofresh` use Block Kit controls instead of asking the operator to remember
slash commands:

- a verified public-offer difference shows the field, old value, new value,
  evidence streak/impact when available and only shows **Accepter** after
  repeated observations and an HTTPS source. The buttons are **Accepter**,
  **Refuser** and **Vérifier la source**; no irrelevant public-vs-stored
  divergences command.
- **Accepter** is intentionally unarmed: it runs the normal operator `set`
  preview with `run_writers=false`. Compatible immediate site writes still
  require the separate **Confirmer l'écriture** button in the resulting message;
- contradictory Super-Parrain content checks and failed post-verification never
  expose a write/accept button. They only expose read-only **Voir le statut** /
  **Voir les divergences** controls; redundant **Plus tard** is removed;
- recovered bump delays are labelled **Aucune action nécessaire** and can expose
  a read-only **Voir les remontées** control;
- **Refuser** durably records the precise program / field / observed value in
  `data/monitor/rejected-candidates.json` through the existing unarmed
  operator workflow. That value is filtered from scheduled alerts, dashboard
  candidate counts and automatic batch acceptance. A genuinely different new
  value can still trigger review.
- **Vérifier la source** opens the original monitored HTTPS page; it does not
  claim the corresponding member listings have changed.
- **Plus tard** is legacy-only for already-posted Slack messages; it never
  persisted an ignore rule, so it is no longer offered in new cards.
- Existing NRJ Mobile 'Accepter 4,99 €' buttons are blocked by the Worker:
  4,99 € is the minimum monthly plan price, not the 10 € referral bonus.

Slash commands remain available as a fallback/admin surface, but are no longer
required for the common notification-response path.


### ReferralCode.tv manual bump

ReferralCode.tv remains deliberately human-only because the normal GitHub-hosted
browser is stopped by Cloudflare Turnstile. When ReferralCode.tv is involved in
an operator result or a blocker notification, Slack shows **Remonter
manuellement**. This is a plain URL button to
`https://www.referralcode.tv/my-account/?tab=listings`.

The button never dispatches a GitHub workflow, never starts a writer, never
clicks the site's boost control and never attempts to solve/bypass Turnstile.
The operator completes the boost on ReferralCode.tv in their own browser.
The read-only **Remontées** command includes this manual-only status without
reporting an unverified boost count. For Super-Parrain it labels the latest
confirmed backend cycle as automatic, rather than implying it covers manual edits.


## Permanent Slack control panel and daily evidence (2026-12-30)

The AutoFresh channel has one pinned, undated control panel. It is the existing
29 December message, refreshed in place via the manual
`autofresh_slack_control_panel.yml` workflow on main. The workflow never posts
a new message or starts a platform action.

The nine buttons keep their existing behavior and the app author supplies the
only title. Referral links come first, with Remontées and Commandes at the
bottom. Remontées and Commandes are
read-only backend queries. The links appear in operator order: ReferralCode.tv,
Super-Parrain, Parrainage.co, Code parrainage, 1Parrainage, ReferralDrop and
ReferralCodes. Only ReferralCode.tv uses native Slack green; the other buttons
stay neutral, without emoji. The links open the existing verified URLs for the
operator. They do not
automatically log in, bypass CAPTCHA, boost listings, persist credentials or
arm a writer.

The end-of-day workflow still calculates and archives the exact same daily
status at 23:52 Europe/Paris (primary and guarded fallback, one reservation per
day). The GitHub Actions artifact `autofresh-daily-status` includes the full
data, quota evidence and rendered payload, with receipt status
`archived_only`; no recurring Slack message is sent. Separate actionable
offer and automation alerts remain active.

Interactive alerts also close visually:

- **Accepter** replaces the old alert with **Changement accepté** while the
  unarmed impact preview is prepared;
- **Confirmer l'écriture** replaces the confirmation card with **Écriture
  confirmée** while post-verification runs;
- **Plus tard** replaces the alert with **Reporté** without changing backend
  state;
- ReferralCode.tv blocker alerts expose **Marquer fait** after the operator has
  completed the manual bump. This only closes the Slack alert; it does not
  claim automated verification behind Turnstile.

NRJ Mobile monitor: use the official referral FAQ, not the general tariff home page. The
10 € reward for each party is distinct from the 4,99 €/month minimum subscription.
The parser must match explicit referral-reward language; generic proximity to
“parrainage” cannot establish a bonus.

### Politique commune de preuve pour toutes les offres

Cette procédure s'applique à **chaque programme surveillé**, et pas seulement
à NRJ Mobile. Toute proposition d'un changement de valeur doit distinguer :

- la valeur actuellement enregistrée dans AutoFresh et la nouvelle valeur
  observée sur le site officiel ;
- l'URL précise de la source suivie, un extrait littéral pertinent et l'heure
  d'observation ; un nombre de répétitions seul n'est pas une preuve ;
- les annonces *potentiellement concernées*, sans prétendre que leurs pages
  publiées ont effectivement été modifiées.

Le bouton **Accepter** apparaît uniquement avec un extrait vérifiable de la
valeur, une source officielle HTTPS, un parseur testé, une confiance HIGH et
au moins trois observations réelles cohérentes. Le même verrou bloque aussi
l'acceptation automatique en lot. Si une preuve manque, seule une
information non confirmée est présentée, avec **Refuser** (persistant) et
**Vérifier la source** (navigation) ; aucune écriture de valeur n'est lancée.
Les extraits sont issus du texte source, bornés et expurgés des secrets.
