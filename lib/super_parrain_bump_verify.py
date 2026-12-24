"""Verify a Super Parrain boost against the account dashboard, not a click."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


_PATH = re.compile(r"/tableau-de-bord/codes-promo/[^/]+/edit/?")
_LABEL = re.compile(r"\bmise\s+[àa]\s+jour\s+le\b", re.IGNORECASE)
_DATE = re.compile(r"\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2}:\d{2})(?!\d)")
_COOLDOWN = re.compile(r"\brestant\w*\s+avant\b", re.IGNORECASE)
_PARIS = ZoneInfo("Europe/Paris")


@dataclass(frozen=True)
class Card:
    updated_at: datetime
    cooldown: bool


def is_edit_url(url, base):
    current = urlsplit(url)
    expected = urlsplit(base)
    return (current.scheme, current.netloc) == (expected.scheme, expected.netloc) and (
        _PATH.fullmatch(current.path) is not None and not current.query and not current.fragment
    )


def read_card(cards):
    """Refuse duplicate/ambiguous cards or timestamps, including DST ambiguity."""
    if len(cards) != 1:
        return None
    content = cards[0]
    labels = list(_LABEL.finditer(content))
    if len(labels) != 1 or not (date := _DATE.match(content, labels[0].end())):
        return None
    try:
        local = datetime.strptime(" ".join(date.groups()), "%d/%m/%Y %H:%M:%S").replace(tzinfo=_PARIS)
    except ValueError:
        return None
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        return None
    return Card(local.astimezone(timezone.utc), bool(_COOLDOWN.search(content)))


def eligible(card, now):
    return card is not None and not card.cooldown and now - card.updated_at >= timedelta(hours=24)


def confirmed(before, after):
    return before is not None and after is not None and after.updated_at > before.updated_at


async def verify_submission(before, submit, reread):
    """A timeout may follow a real submit; only read after it, never click again."""
    try:
        await submit()
    except Exception:
        pass
    return confirmed(before, await reread())


async def dashboard_cards(page, dashboard_url):
    response = await page.goto(dashboard_url, wait_until="domcontentloaded")
    if response is None or not response.ok or page.url.rstrip("/") != dashboard_url:
        raise RuntimeError("Tableau Super Parrain inaccessible")
    return await page.evaluate(r"""
        () => {
          const links = Array.from(document.querySelectorAll('a[href]')).filter(a =>
            a.origin === location.origin && a.getClientRects().length > 0 &&
            /^\/tableau-de-bord\/codes-promo\/[^/]+\/edit\/?$/.test(a.pathname) &&
            !a.search && !a.hash);
          const cards = {};
          for (const link of links) {
            let card = link.parentElement;
            while (card && card !== document.body) {
              if (links.some(other => other.href !== link.href && card.contains(other))) break;
              if (/mise\s+[àa]\s+jour\s+le\b/i.test(card.innerText)) {
                (cards[link.href] ??= []).push(card.innerText);
                break;
              }
              card = card.parentElement;
            }
            cards[link.href] ??= [];
          }
          return cards;
        }
    """)


async def save_button(page, expected_url):
    if page.url != expected_url:
        raise RuntimeError("Fiche Super Parrain inattendue")
    button = page.get_by_role("button", name="Enregistrer", exact=True)
    if await button.count() != 1 or not await button.is_enabled():
        raise RuntimeError("Bouton Enregistrer unique et actif introuvable")
    owned = await button.evaluate("""button => {
      const form = button.form;
      return !!form && button.type === 'submit' && (button.getAttribute('formmethod') || form.method).toLowerCase() === 'post' &&
        new URL(button.getAttribute('formaction') || form.action, location.href).origin === location.origin &&
        /code promo/i.test(form.innerText) && /conditions/i.test(form.innerText);
    }""")
    if not owned:
        raise RuntimeError("Le bouton ne soumet pas le formulaire du code promo")
    return button


def cycle_result(returncode, stats):
    saves = stats.get("saves")
    if (returncode or not isinstance(saves, int) or saves != stats.get("bump_attempts")
            or stats.get("bump_unconfirmed") or stats.get("bump_unreadable")):
        return "FAILED"
    if saves:
        return "SUCCESS"
    return "SKIPPED" if stats.get("bump_cooldown") else "FAILED"


def recovery_authorized(decision, env):
    """Manual recovery ignores the local cycle clock, never a site cooldown."""
    return (
        env.get("SUPER_PARRAIN_RECOVERY") == "1"
        and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and decision.get("runtime_mode") == "NORMAL_BUMP"
        and decision.get("historical_bumper_authorized") is True
        and decision.get("canary_pending") is False
        and decision.get("reason") != "auth_blocker_retry_cooldown"
    )
