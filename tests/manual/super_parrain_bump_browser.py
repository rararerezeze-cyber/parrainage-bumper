"""Offline browser smoke test. Run with CHROMIUM_EXECUTABLE and python -m ... or PYTHONPATH=."""
import asyncio
import json
import os
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright

import bumper


BASE = "https://super.test"
DASH = "/tableau-de-bord/codes-promo"
OFFERS = ("first", "stale", "untouched", "cooldown")
FULL_CYCLE_OFFERS = tuple(f"offer-{index:02d}" for index in range(1, 39)) + ("cooldown",)


async def browser_case(browser, stale, width, auth_block=False, offers=OFFERS):
    touched = Counter()
    login_submits = []
    date_format = "%d/%m/%Y %H:%M:%S"
    current_time = datetime.now(ZoneInfo("Europe/Paris"))
    now = current_time.strftime(date_format)
    previous_date = (current_time - timedelta(days=2)).strftime(date_format)
    cards = dict.fromkeys(offers, previous_date)
    cards["cooldown"] = now

    async def route_request(route):
        if not route.request.url.startswith(f"{BASE}/"):
            return await route.abort()
        path = urlsplit(route.request.url).path
        if path == "/login":
            return await route.fulfill(content_type="text/html; charset=utf-8", body=(
                '<form method="post" action="/login_check">'
                '<input type="email" name="_username"><input type="password" name="_password">'
                '<button type="submit">Connexion</button></form>'
            ))
        if path == "/login_check":
            assert route.request.method == "POST"
            login_submits.append(True)
            if auth_block:
                return await route.fulfill(status=403, headers={"cf-mitigated": "challenge"},
                    content_type="text/html; charset=utf-8",
                    body="<title>Just a moment</title><p>Verify you are human</p>")
            return await route.fulfill(content_type="text/html; charset=utf-8", body=f"<script>location.replace({json.dumps(DASH)})</script>")
        if path == DASH:
            def card(slug, date):
                timer = (
                    "<p>23h59min46 secondes restantes avant de pouvoir à nouveau faire remonter votre code</p>"
                    if slug == "cooldown" else ""
                )
                link = f'<a href="{DASH}/{slug}/edit">Modifier</a>'
                if width > 800:
                    return f"<tr><td>{slug}</td><td>Mise à jour le {date}{timer}</td><td>{link}</td></tr>"
                return f"<article><p>{slug}</p><p>Mise à jour le {date}</p>{timer}{link}</article>"

            all_cards = "".join(card(slug, date) for slug, date in cards.items())
            if width > 800:
                all_cards = f"<table>{all_cards}</table>"
            return await route.fulfill(content_type="text/html; charset=utf-8", body=all_cards)
        for slug in offers:
            if path != f"{DASH}/{slug}/edit":
                continue
            if route.request.method == "POST":
                touched[slug] += 1
                assert "code=unchanged" in route.request.post_data
                if stale and slug == "stale":
                    return await route.fulfill(status=422, body="Enregistrement refusé")
                cards[slug] = now
                return await route.fulfill(status=200, content_type="text/html; charset=utf-8",
                                           body=f"<script>location.replace({json.dumps(DASH)})</script>")
            body = ('<form><button type="submit">Rechercher</button></form>'
                    '<form method="post"><label>Code promo <input name="code" value="unchanged"></label>'
                    '<label>Conditions <textarea>inchangées</textarea></label>'
                    '<button type="submit">Enregistrer</button></form>')
            return await route.fulfill(content_type="text/html; charset=utf-8", body=body)
        await route.abort()

    async def local_context(browser, *, standard=False):
        assert standard is True
        context = await browser.new_context(
            viewport={"width": width, "height": 900}, service_workers="block"
        )
        await context.route("**/*", route_request)
        return context

    bumper.new_context = local_context
    bumper.CONFIG["super"].update(url=BASE, email="fixture@example.test", password="fixture-only")
    bumper._notify = lambda *_args, **_kwargs: None
    with TemporaryDirectory() as work:
        previous = Path.cwd()
        try:
            os.chdir(work)
            try:
                await bumper.run_super(browser)
            except RuntimeError as err:
                assert (auth_block and "cloudflare_turnstile_challenge" in str(err)) or (stale and "aucun rejeu" in str(err)), err
            else:
                assert not stale and not auth_block
            report = json.loads(Path("data/captures/super-parrain-last-cycle.json").read_text())
            assert login_submits == [True]
            if auth_block:
                assert not touched
                assert report["auth_block_reason"] == "cloudflare_turnstile_challenge"
                assert report["saves"] == report["bump_attempts"] == 0
                assert not Path("last_super_run.txt").exists()
            elif stale:
                assert touched == {"first": 1, "stale": 1}
                assert (report["bump_attempts"], report["saves"], report["bump_unconfirmed"]) == (2, 1, 1)
            else:
                expected_saves = {slug: 1 for slug in offers if slug != "cooldown"}
                assert touched == expected_saves
                assert report["bump_attempts"] == report["saves"] == len(expected_saves)
                assert report["bump_cooldown"] == 1
                assert report["bump_unconfirmed"] == 0
                print(f"{report['saves']}/{len(expected_saves)} eligible code dates verified")
        finally:
            os.chdir(previous)


async def main():
    os.environ["AUTOFRESH_SUPER"] = "1"
    os.environ["AUTOFRESH_MODE"] = "canary"
    os.environ["AUTOFRESH_CANARY_PROGRAMS"] = "never-match"
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            executable_path=os.environ.get("CHROMIUM_EXECUTABLE"), args=["--no-sandbox"]
        )
        await browser_case(browser, stale=True, width=390)
        await browser_case(browser, stale=False, width=1440, offers=FULL_CYCLE_OFFERS)
        await browser_case(browser, stale=False, width=1440, auth_block=True)
        await browser.close()
    print("All three offline browser scenarios passed.")


if __name__ == "__main__":
    asyncio.run(main())
