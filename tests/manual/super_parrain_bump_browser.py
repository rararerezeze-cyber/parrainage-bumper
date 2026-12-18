"""Offline browser smoke test. Run with CHROMIUM_EXECUTABLE and python -m ... or PYTHONPATH=."""
import asyncio
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright

import bumper


BASE = "https://super.test"
DASH = "/tableau-de-bord/codes-promo"
OFFERS = ("first", "stale", "untouched", "cooldown")
OLD = "15/12/2026 12:20:01"


async def browser_case(browser, stale, width):
    touched = Counter()
    now = datetime.now(ZoneInfo("Europe/Paris")).strftime("%d/%m/%Y %H:%M:%S")
    cards = dict.fromkeys(OFFERS, OLD)
    cards["cooldown"] = now

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path == "/login":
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
        for slug in OFFERS:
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

    async def local_context(browser):
        context = await browser.new_context(viewport={"width": width, "height": 900})
        await context.route("**/*", route_request)
        return context

    bumper.new_context = local_context
    bumper.CONFIG["super"]["url"] = BASE
    with TemporaryDirectory() as work:
        previous = Path.cwd()
        try:
            os.chdir(work)
            try:
                await bumper.run_super(browser)
            except RuntimeError as err:
                assert stale and "aucun rejeu" in str(err), err
            else:
                assert not stale
            report = json.loads(Path("data/captures/super-parrain-last-cycle.json").read_text())
            if stale:
                assert touched == {"first": 1, "stale": 1}
                assert (report["bump_attempts"], report["saves"], report["bump_unconfirmed"]) == (2, 1, 1)
            else:
                assert touched == {"first": 1, "stale": 1, "untouched": 1}
                assert (report["bump_attempts"], report["saves"], report["bump_cooldown"]) == (3, 3, 1)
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
        await browser_case(browser, stale=False, width=1440)
        await browser.close()
    print("Both offline browser scenarios passed.")


if __name__ == "__main__":
    asyncio.run(main())
