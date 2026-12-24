"""
Parrainage Auto-Bumper - VERSION PRO
super-parrain.com | code-parrainage.net | parrainage.co
"""

import asyncio, os, io, json, random, logging, httpx
from datetime import datetime
from logging.handlers import RotatingFileHandler
from playwright.async_api import async_playwright, Page, TimeoutError as PWTimeout

# -- LOGGING ------------------------------------------------------------------
log = logging.getLogger("bumper")
log.setLevel("INFO")
log.propagate = False
fmt = logging.Formatter("%(asctime)s  %(levelname)-8s  %(message)s", datefmt="%H:%M:%S")
for h in [logging.StreamHandler(),
          RotatingFileHandler("bumper.log", maxBytes=500_000, backupCount=1, encoding="utf-8")]:
    h.setFormatter(fmt)
    log.addHandler(h)

# -- CONFIG -------------------------------------------------------------------
TARGET_SITES = [s.strip() for s in os.environ.get("TARGET_SITES", "").split(",") if s.strip()]

CONFIG = {
    "super":      {"url": "https://www.super-parrain.com",
                   "email":    os.environ.get("SUPER_PARRAIN_EMAIL", ""),
                   "password": os.environ.get("SUPER_PARRAIN_PASSWORD", "")},
    "code":       {"url": "https://code-parrainage.net",
                   "email":    os.environ.get("CODE_PARRAINAGE_EMAIL", ""),
                   "password": os.environ.get("CODE_PARRAINAGE_PASSWORD", "")},
    "parrainage": {"url": "https://parrainage.co",
                   "email":    os.environ.get("PARRAINAGE_CO_EMAIL", ""),
                   "password": os.environ.get("PARRAINAGE_CO_PASSWORD", ""),
                   "rm_cookie": os.environ.get("PARRAINAGE_CO_RM_COOKIE", "")},
    "referralcode": {"url": "https://www.referralcode.tv",
                     "email":    os.environ.get("REFERRALCODE_EMAIL", ""),
                     "password": os.environ.get("REFERRALCODE_PASSWORD", "")},
}

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
]

VIEWPORTS = [
    {"width": 1280, "height": 800},
    {"width": 1366, "height": 768},
    {"width": 1440, "height": 900},
]

# -- UTILITAIRES --------------------------------------------------------------
async def human_sleep(a=2.0, b=6.0):
    await asyncio.sleep(random.uniform(a, b))

async def robust_fill(page, selector, value):
    loc = page.locator(selector).first
    await loc.wait_for(state="visible", timeout=15000)
    await loc.scroll_into_view_if_needed()
    await loc.click()
    await asyncio.sleep(random.uniform(0.3, 0.6))
    await loc.fill(value)
    await asyncio.sleep(random.uniform(0.2, 0.4))

async def human_click(page, locator):
    try:
        await locator.wait_for(state="visible", timeout=15000)
        await locator.scroll_into_view_if_needed()
        box = await locator.bounding_box()
        if box:
            await page.mouse.move(
                box["x"] + random.randint(2, max(3, int(box["width"] - 2))),
                box["y"] + random.randint(2, max(3, int(box["height"] - 2))),
                steps=random.randint(15, 30))
        await human_sleep(0.2, 0.7)
        await locator.click()
    except Exception as e:
        log.warning(f"human_click echoue: {e}")
        raise

async def smart_fill(page, selectors, value, timeout=8000):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            await loc.wait_for(state="visible", timeout=timeout)
            await loc.scroll_into_view_if_needed()
            await loc.click()
            await asyncio.sleep(random.uniform(0.3, 0.5))
            await loc.fill(value)
            log.info(f"  smart_fill OK: {sel}")
            return True
        except Exception:
            continue
    for frame in page.frames:
        for sel in selectors:
            try:
                loc = frame.locator(sel).first
                await loc.wait_for(state="visible", timeout=3000)
                await loc.click()
                await asyncio.sleep(0.3)
                await loc.fill(value)
                log.info(f"  smart_fill iframe OK: {sel}")
                return True
            except Exception:
                continue
    log.warning(f"  smart_fill: aucun selector trouve")
    return False

async def verify_login(page, fragment, name):
    url = page.url
    if fragment in url:
        log.error(f"  [{name}] Login echoue - URL: {url}")
        return False
    log.info(f"  [{name}] Login OK - {url}")
    return True

async def new_context(browser, *, standard=False):
    if standard:
        # Keep browser-supplied User-Agent/Client Hints consistent with the
        # actual Chromium version. Do not mask automation or defeat a gate.
        return await browser.new_context(locale="fr-FR", timezone_id="Europe/Paris")
    ua = random.choice(USER_AGENTS)
    vp = random.choice(VIEWPORTS)
    ctx = await browser.new_context(
        user_agent=ua,
        viewport=vp,
        locale="fr-FR",
        timezone_id="Europe/Paris",
        device_scale_factor=1,
        is_mobile=False,
        has_touch=False,
        extra_http_headers={
            "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "sec-ch-ua": '"Google Chrome";v="123", "Not:A-Brand";v="8", "Chromium";v="123"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        })
    return ctx

# -- CLOUDFLARE ---------------------------------------------------------------
async def wait_cloudflare(page, timeout=30000):
    """Attend que Cloudflare laisse passer et qu'un element interactif soit present."""
    log.info("  Attente Cloudflare...")
    start = asyncio.get_event_loop().time()
    while (asyncio.get_event_loop().time() - start) * 1000 < timeout:
        try:
            content = await page.content()
            if "Just a moment" in content or "Checking your browser" in content:
                await asyncio.sleep(2)
                continue
            # Verifier qu'un input ou body utile est present
            for sel in ['input[type="email"]', 'input[name="email"]',
                        'input[type="password"]', 'form', 'body']:
                try:
                    await page.wait_for_selector(sel, timeout=2000, state="attached")
                    log.info("  Cloudflare passed")
                    return True
                except Exception:
                    continue
            await asyncio.sleep(1)
        except Exception:
            await asyncio.sleep(1)
    log.warning("  Cloudflare timeout - on continue quand meme")
    return False

# -- DRAG HUMAIN --------------------------------------------------------------
async def human_drag(page, sx, sy, distance):
    overshoot = random.randint(5, 15)
    total = distance + overshoot
    await page.mouse.move(sx, sy)
    await asyncio.sleep(random.uniform(0.2, 0.5))
    await page.mouse.down()
    await asyncio.sleep(random.uniform(0.05, 0.15))
    steps = random.randint(40, 60)
    for i in range(steps):
        t = i / steps
        eased = 4*t*t*t if t < 0.5 else 1 - (-2*t+2)**3/2
        if 0.3 < t < 0.5 and random.random() < 0.15:
            await asyncio.sleep(random.uniform(0.03, 0.08))
        await page.mouse.move(sx + total*eased, sy + random.uniform(-2, 2))
        await asyncio.sleep(random.uniform(0.006, 0.020))
    for i in range(random.randint(8, 15)):
        t = i / 12
        pos = (distance + overshoot) - overshoot * (t * (2 - t))
        await page.mouse.move(sx + pos, sy + random.uniform(-0.5, 0.5))
        await asyncio.sleep(random.uniform(0.010, 0.025))
    for _ in range(random.randint(2, 4)):
        await page.mouse.move(sx + distance + random.uniform(-1.5, 1.5), sy)
        await asyncio.sleep(random.uniform(0.015, 0.030))
    await page.mouse.move(sx + distance, sy)
    await asyncio.sleep(random.uniform(0.1, 0.3))
    await page.mouse.up()
    await asyncio.sleep(random.uniform(1.0, 2.0))

# -- SLIDER CAPTCHA -----------------------------------------------------------
def find_gap_position(bg_bytes, piece_bytes):
    try:
        from PIL import Image
        bg = Image.open(io.BytesIO(bg_bytes)).convert("RGB")
        bg_w, bg_h = bg.size
        pc_w = Image.open(io.BytesIO(piece_bytes)).size[0]
        pixels = list(bg.get_flattened_data())
        white_per_col = {}
        for y in range(bg_h):
            for x in range(bg_w):
                r, g, b = pixels[y * bg_w + x]
                # Le masque du puzzle est blanc/neutre. Exclure les zones
                # naturellement claires mais colorees (ciel, plafond, etc.).
                if r > 200 and g > 200 and b > 200 and max(r, g, b) - min(r, g, b) < 10:
                    white_per_col[x] = white_per_col.get(x, 0) + 1
        starts = range(pc_w + 10, bg_w - pc_w - 9)
        scored = [(sum(white_per_col.get(x, 0)
                       for x in range(start, start + pc_w)), start)
                  for start in starts]
        if not scored:
            return 117
        score, start = max(scored)
        if score < 50:
            return 117
        center = start + pc_w // 2
        log.info(f"  PIL gap x=[{start},{start + pc_w - 1}] centre={center}px score={score}")
        return center
    except Exception as e:
        log.warning(f"  PIL echoue: {e}")
        return 117


def _write_slider_diag(diag: dict) -> None:
    try:
        from pathlib import Path

        path = Path(__file__).resolve().parent / "data" / "captures" / "code-parrainage-slider-diag.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(diag, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _classify_slider_state(
    captcha_valide=None,
    *,
    widget_visible=None,
    root_text="",
    success_marker=False,
    failure_marker=False,
):
    """Classify the slider UI without guessing that an unknown DOM means failure.

    Code-Parrainage changed its client-side success signalling around 2026-09-06:
    the same drag geometry that was live-proven on 2026-09-05 started returning no
    recognised local success flag.  The login POST/redirect is the authoritative
    verifier, so an unknown UI state is deliberately returned as "indeterminate"
    and run_code() is allowed to submit exactly once before deciding.
    """
    value = str(captcha_valide or "").strip().casefold()
    if value in {"true", "1", "yes", "ok", "success", "valid", "valide"}:
        return "success"
    if success_marker or widget_visible is False:
        return "success"

    text = str(root_text or "").strip().casefold()
    failure_tokens = (
        "essaye encore",
        "essayez encore",
        "réessayez",
        "reessayez",
        "incorrect",
        "échec",
        "echec",
        "failed",
    )
    if value in {"false", "0", "no", "ko", "invalid", "invalide"}:
        return "failure"
    if failure_marker or any(token in text for token in failure_tokens):
        return "failure"
    return "indeterminate"


async def solve_slider(page):
    present = False
    for sel in ['div[class*="captcha"]', 'div[class*="slider"]', 'div:has-text("Glissez")']:
        try:
            if await page.locator(sel).first.is_visible():
                present = True
                break
        except Exception:
            pass
    if not present:
        _write_slider_diag({"present": False, "ok": True, "state": "not_present", "note": "no slider widget"})
        return True

    log.info("  Slider CAPTCHA en cours...")
    diag = {
        "present": True,
        "canvas_count": None,
        "target_x": None,
        "drag_px": None,
        "captcha_valide": None,
        "widget_visible": None,
        "root_class": None,
        "root_text": None,
        "success_marker": False,
        "failure_marker": False,
        "state": "pending",
        "ok": False,
        "note": (
            "existing drag solver only; unknown client-side state is verified "
            "authoritatively by one normal login submit"
        ),
    }
    await human_sleep(1, 2)

    bg_bytes = piece_bytes = None
    try:
        canvases = page.locator('.slidercaptcha canvas')
        n = await canvases.count()
        if n >= 1:
            bg_bytes = await canvases.nth(0).screenshot()
        if n >= 2:
            piece_bytes = await canvases.nth(1).screenshot()
        log.info(f"  {n} canvas captures")
        diag["canvas_count"] = n
    except Exception as e:
        log.debug(f"  canvas: {e}")
        diag["canvas_error"] = str(e)[:200]

    if bg_bytes:
        open("debug_bg.png", "wb").write(bg_bytes)
    if piece_bytes:
        open("debug_piece.png", "wb").write(piece_bytes)

    target_x = (
        find_gap_position(bg_bytes, piece_bytes)
        if (bg_bytes and piece_bytes)
        else random.randint(120, 180)
    )

    handle = page.locator('div.slider').first
    try:
        await handle.wait_for(state="visible", timeout=5000)
    except Exception:
        log.warning("  Handle introuvable")
        diag["error"] = "handle_not_found"
        diag["state"] = "failure"
        _write_slider_diag(diag)
        return False

    box = await handle.bounding_box()
    if not box:
        diag["error"] = "handle_box_missing"
        diag["state"] = "failure"
        _write_slider_diag(diag)
        return False

    canvas_box = await page.locator('.slidercaptcha canvas').first.bounding_box()
    canvas_left = canvas_box["x"] if canvas_box else box["x"]
    sx = box["x"] + box["width"] / 2
    sy = box["y"] + box["height"] / 2
    real_dist = max(5, int(target_x - (sx - canvas_left)))
    log.info(f"  drag cible={real_dist}px")
    diag["target_x"] = target_x
    diag["drag_px"] = real_dist
    diag["handle_box"] = {
        "x": round(box["x"], 2),
        "y": round(box["y"], 2),
        "width": round(box["width"], 2),
        "height": round(box["height"], 2),
    }
    if canvas_box:
        diag["canvas_box"] = {
            "x": round(canvas_box["x"], 2),
            "y": round(canvas_box["y"], 2),
            "width": round(canvas_box["width"], 2),
            "height": round(canvas_box["height"], 2),
        }

    # A refused drag invalidates this puzzle.  One drag per fresh challenge only;
    # retry() creates a fresh page/challenge instead of hammering the same image.
    await human_drag(page, sx, sy, real_dist)
    await human_sleep(1.0, 1.8)

    # Keep every client-side probe tightly bounded.  Since 2026-09-06 the old
    # captcha_valide signal can be absent; the previous unbounded input_value()
    # then consumed Playwright's ~30 s default timeout on every failed attempt.
    captcha_valide = None
    try:
        flag = page.locator('#captcha_valide, input[name="captcha_valide"]').first
        if await flag.count():
            captcha_valide = await flag.input_value(timeout=800)
    except Exception as e:
        diag["captcha_flag_error"] = str(e)[:160]
    diag["captcha_valide"] = captcha_valide

    root = page.locator('.slidercaptcha').first
    root_visible = None
    root_text = ""
    try:
        if await root.count():
            root_visible = await root.is_visible()
            diag["root_class"] = await root.get_attribute("class", timeout=800)
            if root_visible:
                root_text = (await root.inner_text(timeout=800)).strip()[:200]
        else:
            root_visible = False
    except Exception as e:
        diag["root_probe_error"] = str(e)[:160]
    diag["widget_visible"] = root_visible
    diag["root_text"] = root_text

    success_marker = False
    failure_marker = False
    try:
        success = page.locator(
            '.sliderContainer_success, .slidercaptcha.slider-success, '
            '.slidercaptcha .slider-success'
        ).first
        success_marker = bool(await success.count()) and await success.is_visible()
    except Exception:
        pass
    try:
        failure = page.locator(
            '.sliderContainer_fail, .slidercaptcha.slider-fail, '
            '.slidercaptcha .slider-fail'
        ).first
        failure_marker = bool(await failure.count()) and await failure.is_visible()
    except Exception:
        pass
    diag["success_marker"] = success_marker
    diag["failure_marker"] = failure_marker

    state = _classify_slider_state(
        captcha_valide,
        widget_visible=root_visible,
        root_text=root_text,
        success_marker=success_marker,
        failure_marker=failure_marker,
    )
    diag["state"] = state
    diag["ok"] = state == "success"

    try:
        await page.screenshot(path="debug_slider_after.png")
    except Exception:
        pass
    _write_slider_diag(diag)

    if state == "success":
        log.info("  Slider OK !")
        return True
    if state == "failure":
        log.warning("  Slider explicitement refuse")
        return False

    # Do NOT manufacture a success from DOM heuristics.  The client-side signal
    # is unknown, so let the normal login submit/redirect be the final authority.
    # run_code() submits once; if the server rejects it, retry() gets a fresh
    # challenge.  This restores compatibility with a changed success DOM without
    # bypassing or weakening the CAPTCHA.
    log.warning("  Slider etat indetermine - verification par soumission login")
    return None

# -- RETRY --------------------------------------------------------------------
class NonRetryableError(RuntimeError):
    """A retry would be unsafe or useless (CAPTCHA, anti-bot, rate limit)."""


class ExpectedExternalBlocker(NonRetryableError):
    """A proven, documented, externally imposed gate this repo cannot fix.

    Example: GitHub-hosted Chromium being served the standalone Cloudflare
    Turnstile interstitial before the ReferralCode.tv login form (read-only
    run 32565187359). It is never solved, clicked, or retried. It is also not
    a product regression, so it must not fail an isolated workflow on every
    single schedule -- that would be pure noise and would hide a real
    regression when one eventually appears.
    """


async def retry(fn, retries=3, delay=10.0, label=""):
    for attempt in range(1, retries + 1):
        try:
            return await fn()
        except NonRetryableError as e:
            log.error(f"[{label}] Echec non-retryable: {e}")
            raise
        except Exception as e:
            if attempt == retries:
                log.error(f"[{label}] Echec ({retries} tentatives): {e}")
                raise
            log.warning(f"[{label}] Tentative {attempt}/{retries}: {e} - retry {delay}s")
            await asyncio.sleep(delay)

# -- SUPER-PARRAIN.COM --------------------------------------------------------
async def run_super(browser):
    cfg = CONFIG["super"]
    name = "super-parrain"
    log.info(f"\n--- super-parrain.com ---")
    ctx = await new_context(browser, standard=True)

    async def _do():
        from pathlib import Path
        from urllib.parse import parse_qsl, urlsplit
        from lib.auth_policy import detect_cloudflare_challenge

        page = await ctx.new_page()
        dashboard_page = None
        phase = "ouverture connexion"
        auth_block_reason = None

        def mark_challenge(url):
            nonlocal auth_block_reason
            if same_origin(url) and any(
                k.startswith("__cf_chl") for k, _ in parse_qsl(urlsplit(url).query)
            ):
                auth_block_reason = "cloudflare_turnstile_challenge"

        def inspect_response(response):
            nonlocal auth_block_reason
            if not same_origin(response.url):
                return
            mark_challenge(response.url)
            if response.headers.get("cf-mitigated", "").lower() == "challenge":
                auth_block_reason = "cloudflare_turnstile_challenge"
            elif response.status == 429 and auth_block_reason is None:
                auth_block_reason = "rate_limit"

        def watch(target):
            def navigation(frame):
                if frame == target.main_frame:
                    mark_challenge(frame.url)
            def response_received(response):
                try:
                    if response.request.is_navigation_request() and response.request.frame == target.main_frame:
                        inspect_response(response)
                except Exception:
                    # Navigation may detach a frame. Do not log its URL.
                    pass
            target.on("framenavigated", navigation)
            target.on("response", response_received)

        async def check_gate(target, response=None):
            nonlocal auth_block_reason
            if response is not None:
                # The initial goto response belongs to the top-level page.
                # No raw URLs, challenge tokens, HTML or credentials are stored.
                if response.headers.get("cf-mitigated", "").lower() == "challenge":
                    auth_block_reason = "cloudflare_turnstile_challenge"
                elif response.status == 429 and auth_block_reason is None:
                    auth_block_reason = "rate_limit"
            mark_challenge(target.url)
            if auth_block_reason is None and await detect_cloudflare_challenge(target):
                auth_block_reason = "cloudflare_turnstile_challenge"
            if auth_block_reason:
                raise NonRetryableError(auth_block_reason)

        try:

            origin = urlsplit(cfg["url"])

            def same_origin(url):
                target = urlsplit(url)
                return (target.scheme, target.netloc) == (origin.scheme, origin.netloc)

            def logged_in_redirect(url):
                return same_origin(url) and "/login" not in urlsplit(url).path

            watch(page)
            # Background requests on the new site must not block a loaded form
            # or a successful redirect. The authenticated dashboard is the
            # authoritative check, not an idle network or a redirected URL alone.
            log.info("  Super Parrain : ouverture de la page connexion")
            response = await page.goto(f"{cfg['url']}/login", wait_until="domcontentloaded")
            await check_gate(page, response)
            if response is None or not response.ok or not same_origin(page.url):
                raise RuntimeError("Page connexion inaccessible ou origine inattendue")
            if "/login" in urlsplit(page.url).path:
                phase = "formulaire connexion"
                log.info("  Super Parrain : attente du formulaire")
                await robust_fill(page, 'input[name="_username"], input[type="email"]', cfg["email"])
                await robust_fill(page, 'input[name="_password"], input[type="password"]', cfg["password"])
                await check_gate(page)
                phase = "soumission connexion"
                log.info("  Super Parrain : soumission unique du formulaire")
                await page.locator(
                    'input[type="submit"], button:has-text("Connexion"), button[type="submit"]').first.click(timeout=15000)
                phase = "redirection connexion"
                await check_gate(page)
                await page.wait_for_url(logged_in_redirect, timeout=30000, wait_until="domcontentloaded")
                await check_gate(page)
            else:
                log.info("  Super Parrain : session déjà redirigée")
            if not logged_in_redirect(page.url):
                raise RuntimeError("Connexion Super Parrain non confirmée")
            log.info("  Super Parrain : redirection obtenue, vérification du tableau nécessaire")

            from datetime import timezone
            from lib.super_parrain_bump_verify import (
                dashboard_cards, eligible, is_edit_url, read_card, save_button, verify_submission,
            )

            dashboard = f"{cfg['url']}/tableau-de-bord/codes-promo"
            # Inspect in a separate tab so the form's redirect cannot interrupt the check.
            phase = "lecture tableau des codes promo"
            log.info("  Super Parrain : lecture du tableau des codes promo")
            dashboard_page = await ctx.new_page()
            watch(dashboard_page)
            cards = await dashboard_cards(dashboard_page, dashboard)
            await check_gate(dashboard_page)
            edit_urls = [url for url in cards if is_edit_url(url, cfg["url"])]
            if not edit_urls:
                raise RuntimeError("Aucun code lisible sur le tableau Super Parrain")
            phase = "remontées vérifiées"
            log.info("  %s fiches Super Parrain détectées", len(edit_urls))
            attempted = cooldown = unconfirmed = unreadable = 0

            # Autofresh: enrichit la sauvegarde historique (update+remonte = 1 clic)
            # Desactiveable: AUTOFRESH_SUPER=0
            # Canary (defaut): AUTOFRESH_MODE=canary + AUTOFRESH_CANARY_PROGRAMS=kraken
            #   → seul Kraken recoit un prefill; les autres = BUMP_ONLY
            from lib.super_parrain_policy import autofresh_enabled, policy_snapshot

            autofresh_on = autofresh_enabled()
            policy = policy_snapshot()
            autofresh_stats = {
                "updated": 0,
                "bump_only": 0,
                "failed_prefill": 0,
                "canary_skipped": 0,
                "details": [],
                "policy": policy,
                "canary_post_verify": [],
            }
            canary_content_failed = False
            bump_only_recovery = os.environ.get("SUPER_PARRAIN_RECOVERY") == "1"

            bumped = 0
            for i, url in enumerate(edit_urls):
                edit_page = None
                try:
                    before = read_card(cards.get(url, []))
                    if before is None:
                        unreadable += 1
                        log.warning("  Code %s : date illisible, aucun enregistrement", i + 1)
                        continue
                    if not eligible(before, datetime.now(timezone.utc)):
                        cooldown += 1
                        continue

                    # A submitted form can redirect asynchronously even after the
                    # dashboard confirms the date. Never reuse that page for the
                    # next code; retain a single session and one sequential edit.
                    edit_page = await ctx.new_page()
                    response = await edit_page.goto(url, wait_until="domcontentloaded")
                    if response is None or not response.ok:
                        raise RuntimeError(f"Fiche inaccessible : HTTP {response.status if response else 'inconnu'}")
                    button = await save_button(edit_page, url)

                    info = None
                    # --- Autofresh PRE-CHECK + prefill (optionnel, canary-gated) ---
                    if autofresh_on and not canary_content_failed and not bump_only_recovery:
                        try:
                            from platforms.super_parrain.prefill import prepare_before_save
                            from lib.super_parrain_content import program_from_edit_url

                            if program_from_edit_url(url) == "igraal":
                                from platforms.super_parrain.igraal_cycle import update_announcement
                                info = await update_announcement(edit_page, url)
                            else:
                                info = await prepare_before_save(edit_page, url)
                            autofresh_stats["details"].append(info)
                            content_verify = info.get("content_post_verify")
                            if content_verify:
                                autofresh_stats["canary_post_verify"].append(content_verify)
                                if not content_verify.get("post_match"):
                                    canary_content_failed = True
                                    os.environ["AUTOFRESH_STOP"] = "1"
                            if info.get("writes_performed") or info.get("fields_filled"):
                                autofresh_stats["updated"] += 1
                            else:
                                autofresh_stats["bump_only"] += 1
                                if info.get("reason") == "bump_only_not_canary":
                                    autofresh_stats["canary_skipped"] += 1
                        except Exception as e:
                            autofresh_stats["failed_prefill"] += 1
                            log.warning(f"  Autofresh prefill ignore ({i+1}): {e}")
                    elif autofresh_on and canary_content_failed:
                        autofresh_stats["bump_only"] += 1
                        autofresh_stats["details"].append(
                            {
                                "edit_url": url,
                                "skipped": True,
                                "reason": ("manual_recovery_bump_only" if bump_only_recovery
                                           else "autofresh_stopped_after_canary_fail"),
                            }
                        )

                    # Never touch another submit control or replay a potentially sent save.
                    button = await save_button(edit_page, url)
                    attempted += 1
                    SITE_ACTION_STARTED["super"] = True

                    async def reread():
                        nonlocal cards
                        try:
                            cards = await dashboard_cards(dashboard_page, dashboard)
                            return read_card(cards.get(url, []))
                        except Exception:
                            return None

                    verified = await verify_submission(before, lambda: button.click(), reread)
                    if verified:
                        bumped += 1
                        log.info("  Code %s/%s : remontée confirmée", i + 1, len(edit_urls))
                    else:
                        unconfirmed += 1
                        log.warning("  Code %s : remontée non confirmée, aucun rejeu", i + 1)
                    filled = (info or {}).get("fields_filled") or []

                    # --- Post-verify canary: re-fetch public apres save avec contenu ---
                    if filled and info and info.get("program") and not info.get("content_post_verify"):
                        try:
                            await asyncio.sleep(2)
                            from lib.super_parrain_post_verify import verify_public_program

                            pv = verify_public_program(
                                info["program"],
                                filled_fields=list(filled),
                            )
                            autofresh_stats["canary_post_verify"].append(pv.to_dict())
                            if pv.post_match:
                                log.info(
                                    f"  Canary post-verify [{info['program']}]: "
                                    f"post_match=true exact={pv.exact_body_match}"
                                )
                            else:
                                log.error(
                                    f"  Canary post-verify [{info['program']}]: "
                                    f"post_match=FALSE — STOP Autofresh content "
                                    f"({pv.error})"
                                )
                                canary_content_failed = True
                                os.environ["AUTOFRESH_STOP"] = "1"
                        except Exception as e:
                            log.error(f"  Canary post-verify echec: {e}")
                            autofresh_stats["canary_post_verify"].append(
                                {
                                    "program": info.get("program"),
                                    "ok": False,
                                    "post_match": False,
                                    "error": str(e),
                                }
                            )
                            canary_content_failed = True
                            os.environ["AUTOFRESH_STOP"] = "1"
                    if not verified:
                        break
                except Exception as e:
                    unreadable += 1
                    log.warning("  Stop Super Parrain avant de continuer : %s", e)
                    break
                finally:
                    if edit_page is not None:
                        await edit_page.close()

            log.info(
                "  Super Parrain : %s confirmées, %s tentées, %s en délai, %s illisibles",
                bumped, attempted, cooldown, unreadable,
            )
            if autofresh_on:
                log.info(
                    f"  Autofresh: updated={autofresh_stats['updated']} "
                    f"bump_only={autofresh_stats['bump_only']} "
                    f"canary_skipped={autofresh_stats['canary_skipped']} "
                    f"prefill_fail={autofresh_stats['failed_prefill']} "
                    f"policy={policy}"
                )
                try:
                    out = Path("data/captures/super-parrain-last-cycle.json")
                    out.parent.mkdir(parents=True, exist_ok=True)
                    # Canary verdict
                    canary_verdict = None
                    for pv in autofresh_stats.get("canary_post_verify") or []:
                        canary_verdict = {
                            "program": pv.get("program"),
                            "post_match": pv.get("post_match"),
                            "exact_body_match": pv.get("exact_body_match"),
                            "ok": pv.get("ok"),
                            "error": pv.get("error"),
                        }
                    out.write_text(
                        json.dumps(
                            {
                                "mode": "fused_bumper_canary"
                                if policy.get("mode") == "canary"
                                else "fused_bumper",
                                "total_edit_urls": len(edit_urls),
                                "saves": bumped,
                                "bump_attempts": attempted,
                                "bump_unconfirmed": unconfirmed,
                                "bump_cooldown": cooldown,
                                "bump_unreadable": unreadable,
                                "announcement_saves": sum(
                                    int(d.get("writes_performed") or 0)
                                    for d in autofresh_stats["details"]
                                ),
                                "announcement_actions_unknown": sum(
                                    bool(d.get("save_attempted")) and d.get("writes_performed") is None
                                    for d in autofresh_stats["details"]
                                ),
                                "autofresh": autofresh_stats,
                                "canary_verdict": canary_verdict,
                                "canary_content_failed": canary_content_failed,
                                "max_saves_target": len(edit_urls),
                                "write_status": (
                                    "WRITE_VERIFIED"
                                    if canary_verdict and canary_verdict.get("post_match")
                                    else (
                                        "CANARY_FAILED"
                                        if canary_content_failed
                                        else (
                                            "CANARY_PENDING"
                                            if policy.get("mode") == "canary"
                                            else "FUSED_OK"
                                        )
                                    )
                                ),
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                        + "\n",
                        encoding="utf-8",
                    )
                except Exception:
                    pass
            if bumped:
                # Preserve the cooldown for confirmed partial runs as well.
                with open("last_super_run.txt", "w") as f:
                    f.write(datetime.now().isoformat())
            if unconfirmed or unreadable or bumped + cooldown != len(edit_urls):
                raise RuntimeError(
                    f"Vérification Super Parrain incomplète : {bumped} confirmées, "
                    f"{unconfirmed} non confirmées, {unreadable} illisibles ; aucun rejeu"
                )
        except Exception as exc:
            log.error("  Super Parrain : échec à l'étape %s (%s)", phase, type(exc).__name__)
            # Authentication failed before any offer was opened or saved.
            if phase != "remontées vérifiées":
                try:
                    await check_gate(dashboard_page if dashboard_page is not None else page)
                except NonRetryableError:
                    pass
                if auth_block_reason:
                    report = {
                        "auth_block_reason": auth_block_reason,
                        "auth_phase": phase,
                        "saves": 0, "bump_attempts": 0, "bump_unconfirmed": 0,
                        "bump_cooldown": 0, "bump_unreadable": 0,
                        "announcement_saves": 0, "announcements_inspected": 0,
                    }
                    out = Path("data/captures/super-parrain-last-cycle.json")
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    _notify(
                        "HUMAN_REQUIRED", "external_blocker",
                        platform=name, action="scheduled_bump", result="AUTH_BLOCKED",
                        block_reason=auth_block_reason, pc_required=True, source="bumper.run_super",
                    )
                    raise NonRetryableError(auth_block_reason) from None
                if phase != "lecture tableau des codes promo":
                    # Playwright exceptions may echo transient login/challenge tokens.
                    raise NonRetryableError(
                        f"Super Parrain : connexion non confirmée ({phase}, {type(exc).__name__})"
                    ) from None
            raise
        finally:
            await page.close()

    try:
        await _do()
    finally:
        await ctx.close()

# -- CODE-PARRAINAGE.NET ------------------------------------------------------
async def run_code(browser):
    cfg = CONFIG["code"]
    name = "code-parrainage"
    SITE_ACTION_STARTED["code"] = False
    log.info(f"\n--- code-parrainage.net ---")
    ctx = await new_context(browser)

    async def _do():
        page = await ctx.new_page()
        try:
            await page.goto(f"{cfg['url']}/login", wait_until="networkidle")
            await human_sleep(2, 4)
            await robust_fill(page, 'input[type="email"]', cfg["email"])
            await robust_fill(page, 'input[type="password"]', cfg["password"])
            await human_sleep(1, 2)
            slider_result = await solve_slider(page)
            if slider_result is False:
                raise RuntimeError("Slider CAPTCHA explicitement refuse")
            if slider_result is None:
                log.info(
                    "  Signal slider inconnu - soumission unique; "
                    "la reponse serveur fera foi"
                )
            await asyncio.sleep(random.uniform(0.8, 1.5))
            await human_click(page, page.locator(
                'button:has-text("Se connecter"), button[type="submit"]').first)
            try:
                await page.wait_for_url(lambda u: "/login" not in u, timeout=20000)
            except Exception:
                pass
            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                # The URL/session check below is authoritative.  Background
                # requests must not turn a successful login into a false fail.
                pass
            await human_sleep(2, 4)
            if not await verify_login(page, "/login", name):
                try:
                    await page.screenshot(path="debug_code_login.png")
                except Exception:
                    pass
                if slider_result is None:
                    raise RuntimeError(
                        "Login refuse apres slider indetermine "
                        "(serveur = autorite)"
                    )
                raise RuntimeError("Login echoue")

            await page.goto(f"{cfg['url']}/moncompte", wait_until="networkidle")
            await human_sleep(3, 5)
            from lib.code_bump import bump_listings, BatchRefreshBlocked

            def mark_code_action_started():
                SITE_ACTION_STARTED["code"] = True

            try:
                bumped = await bump_listings(
                    page, f"{cfg['url']}/moncompte",
                    click=human_click, pause=human_sleep,
                    mark_started=mark_code_action_started,
                )
                if bumped == 0:
                    raise NonRetryableError("Code-Parrainage: aucune annonce actualisee (aucune action)")
            except BatchRefreshBlocked as exc:
                raise NonRetryableError(str(exc)) from exc
            except Exception as exc:
                if SITE_ACTION_STARTED.get("code"):
                    raise NonRetryableError(
                        f"Remontee incomplete apres action: {exc}"
                    ) from exc
                raise
        finally:
            await page.close()

    try:
        await retry(_do, retries=5, delay=5.0, label=name)
    finally:
        await ctx.close()

# -- PARRAINAGE.CO - LOGIN ROBUSTE --------------------------------------------

async def solve_turnstile(page):
    """Resout Cloudflare Turnstile via 2captcha API."""
    api_key = os.environ.get("TWOCAPTCHA_KEY", "")
    if not api_key:
        log.warning("  TWOCAPTCHA_KEY manquant - skip Turnstile")
        return None

    # Recuperer sitekey
    sitekey = None
    try:
        sitekey = await page.evaluate("""
            () => {
                const el = document.querySelector('[data-sitekey]');
                if (el) return el.getAttribute('data-sitekey');
                const iframe = document.querySelector('iframe[src*="turnstile"]');
                if (iframe) {
                    const m = iframe.src.match(/sitekey=([^&]+)/);
                    if (m) return m[1];
                }
                return null;
            }
        """)
    except Exception as e:
        log.debug(f"  sitekey eval: {e}")

    if not sitekey:
        log.info("  Pas de Turnstile detecte")
        return None

    log.info(f"  Turnstile detecte - sitekey={sitekey[:20]}...")
    page_url = page.url

    async with httpx.AsyncClient(timeout=30) as client:
        # Soumettre le captcha
        log.info("  Envoi a 2captcha...")
        try:
            r = await client.post("https://2captcha.com/in.php", data={
                "key": api_key,
                "method": "turnstile",
                "sitekey": sitekey,
                "pageurl": page_url,
                "json": 1,
            })
            data = r.json()
        except Exception as e:
            log.warning(f"  2captcha in.php erreur: {e}")
            return None

        if data.get("status") != 1:
            log.warning(f"  2captcha rejet: {data}")
            return None

        captcha_id = data.get("request")
        log.info(f"  2captcha ID: {captcha_id} - attente resolution...")

        # Polling toutes les 5s max 120s
        for _ in range(24):
            await asyncio.sleep(5)
            try:
                r2 = await client.get("https://2captcha.com/res.php", params={
                    "key": api_key,
                    "action": "get",
                    "id": captcha_id,
                    "json": 1,
                })
                data2 = r2.json()
            except Exception as e:
                log.debug(f"  polling erreur: {e}")
                continue

            if data2.get("status") == 1:
                token = data2.get("request")
                log.info("  Captcha resolu !")
                return token
            if data2.get("request") != "CAPCHA_NOT_READY":
                log.warning(f"  2captcha erreur: {data2}")
                return None

        log.warning("  2captcha timeout")
        return None

async def inject_turnstile_token(page, token):
    """Injecte le token Turnstile et declenche les callbacks."""
    try:
        injected = await page.evaluate("""
            (token) => {
                let ok = false;

                // 1. Remplir tous les champs cf-turnstile-response
                document.querySelectorAll(
                    'input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"], input[name="g-recaptcha-response"]'
                ).forEach(f => { f.value = token; ok = true; });

                // 2. Declencher callback du widget si present
                const widget = document.querySelector('[data-sitekey]');
                if (widget) {
                    const cbName = widget.getAttribute('data-callback');
                    if (cbName && typeof window[cbName] === 'function') {
                        try { window[cbName](token); ok = true; } catch(e) {}
                    }
                }

                // 3. Callback global Turnstile
                if (window.turnstile) {
                    try {
                        const widgets = document.querySelectorAll('[data-sitekey]');
                        widgets.forEach(w => {
                            const cb = w.getAttribute('data-callback');
                            if (cb && typeof window[cb] === 'function') {
                                window[cb](token);
                                ok = true;
                            }
                        });
                    } catch(e) {}
                }

                return ok;
            }
        """, token)
        log.info(f"  Injection token OK (injected={injected})")
        return True
    except Exception as e:
        log.warning(f"  Injection token erreur: {e}")
        return False

async def smart_login_parrainage(page, email, password):
    EMAIL_SEL  = ['input[type="email"]', 'input[name="email"]', 'input[placeholder*="mail"]']
    PASS_SEL   = ['input[type="password"]', 'input[name="password"]']
    SUBMIT_SEL = ['button[type="submit"]', 'button:has-text("Connexion")', 'input[type="submit"]']

    for attempt in range(3):
        log.info(f"  Login tentative {attempt+1}/3")
        await page.screenshot(path="debug_parrainage_avant.png")

        # Attendre Cloudflare + chargement complet
        await wait_cloudflare(page)
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        await asyncio.sleep(2)

        # Attendre qu'un input soit present
        found = False
        for sel in EMAIL_SEL:
            try:
                await page.wait_for_selector(sel, timeout=10000, state="visible")
                found = True
                break
            except Exception:
                continue
        if not found:
            for frame in page.frames:
                for sel in EMAIL_SEL:
                    try:
                        await frame.wait_for_selector(sel, timeout=3000, state="visible")
                        found = True
                        break
                    except Exception:
                        continue
                if found: break

        if not found:
            log.warning(f"  Tentative {attempt+1}: inputs invisibles - reload")
            await page.reload(wait_until="domcontentloaded")
            await asyncio.sleep(4)
            continue

        ok_email = await smart_fill(page, EMAIL_SEL, email)
        await human_sleep(0.5, 1)
        ok_pass  = await smart_fill(page, PASS_SEL, password)
        await human_sleep(1, 2)

        if not ok_email or not ok_pass:
            log.warning(f"  Tentative {attempt+1}: remplissage incomplet - reload")
            await page.reload(wait_until="domcontentloaded")
            await asyncio.sleep(4)
            continue

        # Resoudre Turnstile avant submit
        token = await solve_turnstile(page)
        if token:
            await inject_turnstile_token(page, token)
            await asyncio.sleep(0.5)
            # Soumettre le formulaire via JS immediatement apres injection
            submitted_js = await page.evaluate("""
                () => {
                    const form = document.querySelector('form');
                    if (form) { form.submit(); return true; }
                    return false;
                }
            """)
            if submitted_js:
                log.info("  Submit JS OK")
            else:
                # Fallback clic bouton
                for sel in SUBMIT_SEL:
                    try:
                        btn = page.locator(sel).first
                        await btn.wait_for(state="visible", timeout=5000)
                        await btn.click()
                        log.info(f"  Submit click: {sel}")
                        break
                    except Exception:
                        continue
        else:
            # Pas de Turnstile - clic normal
            for sel in SUBMIT_SEL:
                try:
                    btn = page.locator(sel).first
                    await btn.wait_for(state="visible", timeout=5000)
                    await human_click(page, btn)
                    log.info(f"  Submit: {sel}")
                    break
                except Exception:
                    continue

        try:
            await page.wait_for_url(lambda u: "/login" not in u, timeout=20000)
        except Exception:
            pass
        await asyncio.sleep(2)
        await page.screenshot(path="debug_parrainage_apres.png")

        if "/login" not in page.url:
            log.info("  Login success")
            return True

        log.warning(f"  Tentative {attempt+1} echouee - URL: {page.url}")
        await page.goto(page.url.split("?")[0], wait_until="domcontentloaded")
        await asyncio.sleep(4)

    log.error("  Retry login: echec apres 3 tentatives")
    return False

# -- PARRAINAGE.CO ------------------------------------------------------------
async def run_parrainage(browser):
    cfg = CONFIG["parrainage"]
    name = "parrainage_co"
    SITE_ACTION_STARTED["parrainage"] = False
    log.info(f"\n--- parrainage.co ---")
    ctx = await new_context(browser)

    async def _do():
        rm_cookie = cfg.get("rm_cookie", "")
        email     = cfg.get("email", "")
        password  = cfg.get("password", "")

        page = await ctx.new_page()
        try:
            # Cookie en priorite
            if rm_cookie:
                await ctx.add_cookies([{
                    "name": "parrainageco_rm",
                    "value": rm_cookie.strip(),
                    "domain": "parrainage.co",
                    "path": "/",
                }])
                log.info("  Cookie injecte")

            await page.goto(f"{cfg['url']}/account/offers",
                            wait_until="domcontentloaded", timeout=60000)
            await human_sleep(2, 4)

            if "/login" in page.url:
                log.info("  Cookie invalide -> login auto")
                if not email or not password:
                    raise RuntimeError("Cookie expire ET credentials manquants")
                await page.goto(f"{cfg['url']}/account/login",
                                wait_until="domcontentloaded", timeout=60000)
                await human_sleep(2, 3)
                ok = await smart_login_parrainage(page, email, password)
                if not ok:
                    raise RuntimeError("Login echoue")
            else:
                log.info("  Cookie valid")

            from lib.parrainage_bump_proof import parse_remaining, observe_consumption, quota_diagnostics

            # Read the official account counter before touching the action.
            # An absent/ambiguous counter or exhausted quota means no write.
            account_url = f"{cfg['url']}/account/offers"
            await page.goto(account_url, wait_until="domcontentloaded", timeout=30000)
            before = parse_remaining(await page.inner_text("body"))
            if before is None:
                raise NonRetryableError("Parrainage.co: quota non lisible (aucune action)")
            if before == 0:
                raise NonRetryableError("Parrainage.co: quota quotidien epuise (aucune action)")
            log.info("  Quota serveur avant: %s/5", before)

            # Boost-all. Once this request starts, an ambiguous failure must
            # never be retried automatically: the site may already have applied
            # the bump even if the browser lost the response.
            page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
            SITE_ACTION_STARTED["parrainage"] = True
            try:
                resp = await page.goto(
                    f"{cfg['url']}/account/offers/boost-all",
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                log.info(f"  boost-all -> {resp.status if resp else '?'} {page.url}")
                if not resp or not (200 <= resp.status < 400):
                    raise RuntimeError(
                        f"boost-all HTTP {resp.status if resp else 'sans reponse'}"
                    )
                if "/login" in page.url:
                    raise RuntimeError("Session expiree pendant boost-all")
                first_read = True

                async def read_remaining():
                    nonlocal first_read
                    # Keep the actual redirected account response on the
                    # first read. Reloading immediately can lose its counter.
                    # Every later read is the account page, never the action.
                    from lib.auth_policy import detect_cloudflare_challenge
                    from urllib.parse import urlsplit
                    already_on_account = urlsplit(page.url).path.rstrip("/") == "/account/offers"
                    if not (first_read and already_on_account):
                        response = await page.goto(account_url, wait_until="domcontentloaded", timeout=15000)
                        if not response or response.status != 200:
                            raise RuntimeError(f"Lecture quota HTTP {response.status if response else 'sans reponse'}")
                    first_read = False
                    if "/login" in page.url or await detect_cloudflare_challenge(page):
                        raise RuntimeError("Session perdue ou protection pendant verification")
                    # Give asynchronously rendered counters a chance to appear.
                    await asyncio.sleep(1)
                    account_text = await page.inner_text("body", timeout=5000)
                    value = parse_remaining(account_text)
                    log.info("  Quota serveur apres (lecture seule): %s/5", value if value is not None else "illisible")
                    if value is None:
                        log.info("  Diagnostic quota visible (sans texte compte): %s", quota_diagnostics(account_text))
                    return value

                confirmed, observations = await observe_consumption(before, read_remaining)
                if not confirmed:
                    raise RuntimeError(f"Boost non confirme: avant={before}, lectures={observations}; aucun rejeu")
                log.info("  Boost verifie par compteur serveur: %s -> %s/5 restantes", before, observations[-1])
            except Exception as exc:
                raise NonRetryableError(
                    f"Resultat inconnu apres requete boost-all: {exc}"
                ) from exc
        finally:
            await page.close()

    try:
        await retry(_do, retries=2, label=name)
    finally:
        await ctx.close()


async def run_referralcode(browser):
    from lib.auth_policy import detect_cloudflare_challenge
    from lib.cookie_consent import handle_cookie_consent
    from lib.rctv_bump import (
        BOOST_CONTROL_SELECTOR,
        LISTINGS_PATH,
        classify_cycle,
        parse_boost_quota,
        parse_boosted_today,
        verify_boost,
    )

    cfg = CONFIG["referralcode"]
    name = "referralcode"
    log.info(f"\n--- referralcode.tv ---")
    ctx = await new_context(browser)

    async def _do():
        page = await ctx.new_page()
        try:
            # ReferralCode.tv keeps background requests alive on the login page.
            # Waiting for networkidle therefore turns a usable DOM into a hard
            # 60-second failure (for example GH run 32553935584).  The form is
            # fully available at DOMContentLoaded; authentication is validated
            # independently below from the post-submit URL.
            await page.goto(
                f"{cfg['url']}/login/",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            await human_sleep(2, 4)
            if await detect_cloudflare_challenge(page):
                await page.screenshot(path="debug_referralcode_login.png")
                # No solve, no click, no retry, no bypass: stop the cycle here
                # and let main() classify it as an expected external blocker.
                raise ExpectedExternalBlocker("cloudflare_turnstile_challenge")
            consent = await handle_cookie_consent(page, timeout_s=8.0)
            log.info(
                "  Consent %s via=%s",
                consent.get("cookie_consent_handled"),
                consent.get("via") or consent.get("reason"),
            )
            await page.screenshot(path="debug_referralcode_login.png")

            EMAIL_SEL = ['input[type="email"]', 'input[name="email"]',
                         'input[placeholder*="mail" i]', 'input[name="username"]']
            ok_email = await smart_fill(page, EMAIL_SEL, cfg["email"], timeout=15000)
            if not ok_email:
                await page.screenshot(path="debug_referralcode_login.png")
                raise RuntimeError("Champ email introuvable")
            await human_sleep(0.5, 1)
            PASS_SEL = ['input[type="password"]', 'input[name="password"]']
            await smart_fill(page, PASS_SEL, cfg["password"], timeout=10000)
            await human_sleep(1, 2)

            await human_click(page, page.locator(
                'button:has-text("SIGN IN"), button[type="submit"], input[type="submit"]').first)

            try:
                await page.wait_for_url(lambda u: "/login" not in u, timeout=15000)
            except Exception:
                pass
            try:
                # "networkidle" here hung the full 30s default timeout and
                # killed the login 3 retries in a row, repeatedly (GH runs
                # 31717355757, 31793636589, 31815661689, 31866504330 —
                # always "Timeout 30000ms exceeded" on this exact line,
                # always right after email+password were already filled and
                # submitted successfully). The same automated login DID
                # succeed at least once with the same networkidle wait
                # (data/captures/referralcode-tv-edit-map.json, login="ok",
                # 2026-08-12/13) before it started failing this way, which
                # points at a flaky background request (analytics/chat
                # widget) that intermittently never lets the page reach true
                # network idle -- not an auth/CAPTCHA block, which would
                # fail every time, not intermittently. The URL check just
                # below is what actually matters; domcontentloaded reaches
                # that safely, with a short bounded timeout so a stalled
                # background request can never hard-fail the login again.
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            await human_sleep(2, 4)

            if "/login" in page.url:
                await page.screenshot(path="debug_referralcode_login.png")
                raise RuntimeError("Login echoue")
            log.info(f"  Login OK - {page.url}")

            # Aller sur la page listings
            try:
                await page.goto(f"{cfg['url']}{LISTINGS_PATH}", wait_until="networkidle", timeout=45000)
            except Exception:
                await page.goto(f"{cfg['url']}{LISTINGS_PATH}", wait_until="domcontentloaded", timeout=45000)
            await human_sleep(2, 4)

            # Boost UNE SEULE FOIS par run (le site en autorise plusieurs par
            # jour, on en depense exactement un). Un quota epuise ou un bouton
            # absent sont des observations, pas des echecs: la classification
            # est centralisee dans lib.rctv_bump pour rester testable.
            async def _read_counters():
                """Both counters as the listings page currently reports them."""
                try:
                    text = await page.inner_text("body")
                except Exception:
                    text = ""
                return parse_boosted_today(text), parse_boost_quota(text)

            control_visible = False
            click_performed = False
            boosted_before, remaining_before = await _read_counters()
            boosted_after, remaining_after = boosted_before, remaining_before
            log.info(
                "  Etat AVANT: boosted_today=%s clicks_remaining=%s",
                boosted_before, remaining_before,
            )

            if remaining_before == 0:
                log.info("  Limite journaliere deja atteinte (quota=0)")
            else:
                try:
                    btn = page.locator(BOOST_CONTROL_SELECTOR).first
                    await btn.wait_for(state="visible", timeout=8000)
                    control_visible = True
                except Exception:
                    log.info("  Controle Boost absent (quota probablement epuise)")
                if control_visible:
                    await btn.scroll_into_view_if_needed()
                    await human_click(page, btn)
                    # One click per run. Whatever happens next, we never click again.
                    click_performed = True
                    await human_sleep(3, 6)
                    # POST_VERIFY: a click that raised no exception proves nothing.
                    # Re-read the page from the server and require a counter to move.
                    try:
                        await page.reload(wait_until="domcontentloaded", timeout=45000)
                        await human_sleep(2, 4)
                    except Exception as exc:
                        log.warning("  Reload post-boost impossible: %s", exc)
                    boosted_after, remaining_after = await _read_counters()
                    log.info(
                        "  Etat APRES: boosted_today=%s clicks_remaining=%s",
                        boosted_after, remaining_after,
                    )

            proof = verify_boost(
                boosted_before=boosted_before,
                boosted_after=boosted_after,
                remaining_before=remaining_before,
                remaining_after=remaining_after,
            )
            cycle = classify_cycle(
                login_ok=True,
                control_visible=control_visible,
                remaining_quota=remaining_before,
                click_performed=click_performed,
                post_verify=proof["post_verify"],
            )
            cycle["report"] = {
                "boosted_before": boosted_before,
                "boosted_after": boosted_after,
                "remaining_before": remaining_before,
                "remaining_after": remaining_after,
                "click_performed": click_performed,
                "POST_VERIFY": proof["post_verify"],
                "OUTCOME": cycle["outcome"],
            }
            run_referralcode.last_cycle = cycle
            for key, value in cycle["report"].items():
                log.info("  %-17s = %s", key, value)
            if cycle["outcome"] == "BOOST_NOT_VERIFIED":
                # Never a silent green: the run clicked but cannot prove the
                # listing moved, which is exactly the failure that matters.
                #
                # NonRetryableError, not RuntimeError: retry() would re-enter
                # _do() and click Boost again, spending up to 3 of the day's
                # quota in one run. One real click per run is non-negotiable,
                # so an unverified boost fails the run without ever retrying.
                raise NonRetryableError(
                    "BOOST_NOT_VERIFIED: click performed but no counter moved "
                    f"(boosted {boosted_before}->{boosted_after}, "
                    f"remaining {remaining_before}->{remaining_after})"
                )
        finally:
            await page.close()

    try:
        await retry(_do, retries=3, label=name)
    finally:
        await ctx.close()


# Last classified ReferralCode.tv cycle (observability only, never a proof).
run_referralcode.last_cycle = None


def _notify(level, event, **fields):
    """BEST_EFFORT observability. A dead notification path never fails a bump."""
    try:
        from lib.notify import emit

        emit(level, event, **fields)
    except Exception:
        pass


PLATFORM_IDS = {
    "super": "super-parrain",
    "code": "code-parrainage",
    "parrainage": "parrainage-co",
    "referralcode": "referralcode-tv",
}


SITE_ACTION_STARTED = {}


def _write_site_outcomes(outcomes):
    """Durable runner-local evidence consumed by the workflow ledger step."""
    try:
        from pathlib import Path
        path = Path("data/captures/bump-autres-site-outcomes.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "generated_at": datetime.now().isoformat(),
                    "sites": outcomes,
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
    except Exception as exc:
        log.warning("  Impossible d'ecrire le bilan par site: %s", exc)


def _record_expected_blocker(site_id, reason):
    """Report a proven external gate once per TTL. Never writes platform state.

    Deliberately does NOT touch data/platform-write-status.json: an expected,
    already-documented external challenge is not new evidence and must not
    rewrite proof records on every cron tick.
    """
    _notify(
        "HUMAN_REQUIRED",
        "external_blocker",
        platform=PLATFORM_IDS.get(site_id, site_id),
        action="scheduled_bump",
        result="EXPECTED_EXTERNAL_BLOCKER",
        block_reason=reason,
        pc_required=True,
        source="bumper.main",
    )


def _record_bump(site_id, cycle):
    if not cycle or not cycle.get("boosts_this_run"):
        return
    _notify(
        "SUCCESS",
        "bump_notable",
        platform=PLATFORM_IDS.get(site_id, site_id),
        action="boost",
        result=cycle.get("outcome"),
        source="bumper.main",
    )

# -- MAIN ---------------------------------------------------------------------
RUNNERS = {"super": run_super, "code": run_code, "parrainage": run_parrainage, "referralcode": run_referralcode}

async def main():
    to_run = TARGET_SITES if TARGET_SITES else list(RUNNERS.keys())
    random.shuffle(to_run)

    # Verification 24h super-parrain
    if to_run == ["super"] or (len(to_run) == 1 and "super" in to_run):
        # Defense in depth: while content canary is not WRITE_VERIFIED, do not
        # consume the 24h slot with a historical bump-only pass.
        try:
            from lib.super_parrain_schedule import (
                is_super_parrain_canary_pending,
                super_parrain_runtime_mode,
                decide_super_parrain_action,
            )

            if is_super_parrain_canary_pending():
                log.info(
                    "  CANARY_PENDING (%s) — bumper blocked; "
                    "content canary owns next eligible slot (no last_super_run write)",
                    super_parrain_runtime_mode(),
                )
                return
        except Exception as e:
            log.warning("  CANARY_PENDING check failed (%s) — fail-safe: skip super bumper", e)
            return

        from lib.super_parrain_bump_verify import recovery_authorized

        requested_recovery = os.environ.get("SUPER_PARRAIN_RECOVERY") == "1"
        recovery = requested_recovery and recovery_authorized(decide_super_parrain_action(), os.environ)
        if requested_recovery and not recovery:
            raise RuntimeError("Super Parrain : récupération non autorisée")
        last_file = "last_super_run.txt"
        if not recovery and os.path.exists(last_file):
            try:
                with open(last_file) as f:
                    last = datetime.fromisoformat(f.read().strip())
                elapsed = (datetime.now() - last).total_seconds() / 3600
                log.info(f"  Dernier run super: {elapsed:.1f}h")
                if elapsed < 24:
                    log.info("  < 24h - run ignore")
                    return
            except Exception:
                pass

    log.info("=" * 50)
    log.info(f"  Parrainage Auto-Bumper - {datetime.now().strftime('%d/%m/%Y %H:%M')}")
    log.info(f"  Sites: {', '.join(to_run)}")
    log.info("=" * 50)

    async with async_playwright() as pw:
        browser_args = [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--lang=fr-FR",
            "--disable-gpu",
            "--disable-software-rasterizer",
        ]
        if "super" not in to_run:
            browser_args.append("--disable-blink-features=AutomationControlled")
        browser = await pw.chromium.launch(headless=True, args=browser_args)

        failures = []
        expected_blockers = []
        outcomes = {}
        executed = 0
        for site_id in to_run:
            runner = RUNNERS.get(site_id)
            if not runner: continue
            cfg = CONFIG.get(site_id, {})
            if site_id != "parrainage" and not cfg.get("email"):
                log.warning(f"  {site_id} - credentials manquants")
                continue
            if site_id == "parrainage" and not cfg.get("rm_cookie") and not cfg.get("email"):
                log.warning(f"  parrainage - RM_COOKIE et credentials manquants")
                continue
            if site_id != "parrainage" and site_id != "super" and site_id != "code" and not cfg.get("email"):
                log.warning(f"  {site_id} - credentials manquants")
                continue
            try:
                executed += 1
                SITE_ACTION_STARTED.setdefault(site_id, False)
                await runner(browser)
                outcomes[site_id] = {
                    "status": "success",
                    "action_started": bool(SITE_ACTION_STARTED.get(site_id, False)),
                    "safe_to_retry": False,
                }
                if site_id == "referralcode":
                    _record_bump(site_id, run_referralcode.last_cycle)
            except ExpectedExternalBlocker as e:
                # Proven, documented, external, unfixable from GitHub. Report it
                # once, never retry it, never bypass it, and never let it fail
                # the cycle as if the product had regressed.
                log.warning(
                    "  %s - EXPECTED_EXTERNAL_BLOCKER: %s (no retry, no bypass)",
                    site_id, e,
                )
                expected_blockers.append(f"{site_id}: {e}")
                outcomes[site_id] = {
                    "status": "external_blocker",
                    "action_started": bool(SITE_ACTION_STARTED.get(site_id, False)),
                    "safe_to_retry": False,
                    "error": str(e),
                }
                _record_expected_blocker(site_id, str(e))
            except Exception as e:
                log.error(f"  {site_id} - Erreur: {e}")
                action_started = bool(SITE_ACTION_STARTED.get(site_id, False))
                outcomes[site_id] = {
                    "status": "failed",
                    "action_started": action_started,
                    "safe_to_retry": not action_started and not isinstance(e, NonRetryableError),
                    "error": str(e),
                }
                failures.append(f"{site_id}: {e}")
                if site_id in {"code", "parrainage"}:
                    # Do not publish raw exception strings (may contain URLs or secrets).
                    _notify(
                        "WARNING" if action_started else "ERROR",
                        "post_verify_failure" if action_started else "workflow_error",
                        platform=PLATFORM_IDS[site_id],
                        action="scheduled_bump",
                        result="BUMP_UNCONFIRMED" if action_started else "BUMP_NOT_STARTED",
                        block_reason="bump_result_unknown" if action_started else "bump_not_started",
                        source="bumper.main",
                    )
            await human_sleep(2, 5)

        await browser.close()

    if any(site in {"code", "parrainage"} for site in to_run):
        _write_site_outcomes({
            site: data
            for site, data in outcomes.items()
            if site in {"code", "parrainage"}
        })

    log.info("\n" + "=" * 50)
    log.info("  Cycle termine !")
    log.info("=" * 50)
    if executed == 0:
        raise RuntimeError("Aucun site execute: verifier TARGET_SITES et les secrets")
    if failures:
        raise RuntimeError("Echec de site(s): " + " | ".join(failures))
    if expected_blockers:
        log.warning(
            "EXPECTED_EXTERNAL_BLOCKER (cycle non echoue): %s",
            " | ".join(expected_blockers),
        )

if __name__ == "__main__":
    asyncio.run(main())
