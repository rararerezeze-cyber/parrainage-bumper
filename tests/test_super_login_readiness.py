"""Offline regression: a busy page must not prevent the authenticated dashboard read."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bumper


class SuperLoginTests(unittest.TestCase):
    def test_dashboard_is_reached_without_waiting_for_network_silence(self):
        page = MagicMock()
        page.url = bumper.CONFIG["super"]["url"] + "/login"
        response = MagicMock(ok=True, status=200, headers={})
        async def goto(url, *, wait_until):
            if wait_until == "networkidle":
                raise TimeoutError("continuous background requests")
            page.url = url
            return response
        async def click(*args, **kwargs):
            page.url = bumper.CONFIG["super"]["url"] + "/"
        async def wait_for_url(predicate, **kwargs):
            self.assertTrue(predicate(page.url))
            self.assertNotEqual(kwargs.get("wait_until"), "networkidle")
        page.goto = AsyncMock(side_effect=goto)
        submit = AsyncMock(side_effect=click)
        page.locator.return_value.first.click = submit
        page.wait_for_url = AsyncMock(side_effect=wait_for_url)
        page.wait_for_load_state = AsyncMock(side_effect=TimeoutError("continuous background requests"))
        page.close = AsyncMock()
        ctx = MagicMock(new_page=AsyncMock(return_value=page), close=AsyncMock())
        dashboard = AsyncMock(return_value={})
        with patch.object(bumper, "new_context", AsyncMock(return_value=ctx)), \
             patch.object(bumper, "human_sleep", AsyncMock()), \
             patch.object(bumper, "robust_fill", AsyncMock()), \
             patch("lib.auth_policy.detect_cloudflare_challenge", AsyncMock(return_value=False)), \
             patch("lib.super_parrain_bump_verify.dashboard_cards", dashboard):
            with self.assertRaisesRegex(RuntimeError, "Aucun code lisible"):
                asyncio.run(bumper.run_super(MagicMock()))
        submit.assert_awaited_once()
        dashboard.assert_awaited_once()
        page.wait_for_load_state.assert_not_awaited()
