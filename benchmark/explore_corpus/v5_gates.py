"""Per-capture access decisions. Only categorical evidence leaves the browser."""
from __future__ import annotations

import asyncio
import re
from time import monotonic

from engine.browser_solver import try_turnstile_checkbox
from engine.button_follower import _has_captcha
from engine.explore_intent import download_requires_login
from engine.explore_orchestrator import detect_access_gate
from engine.page_state_detector import is_monetized_gate_host

_CHECKS = {"captcha_gate", "verification_gate"}
_BLOCKS = {
    "payment_gate": r"(?:payment|premium (?:membership|account)|subscription) required|(?:subscribe|pay|upgrade to premium) to (?:continue|download|access)",
    "access_gate": r"access denied|you have been blocked|(?:not available|unavailable) in your (?:region|country)|403 forbidden",
    "removed_gate": r"file (?:not found|has been (?:deleted|removed)|no longer available)|link (?:has )?expired",
}


async def page_gate(page):
    if is_monetized_gate_host(page.url):
        return "monetized_ad_gate"
    title, html, text, image_challenge = await page.evaluate("""() => [
        document.title, document.documentElement.outerHTML,
        document.body?.innerText.slice(0, 4000) || '',
        [...document.querySelectorAll('img#captchaImage, img[alt*="captcha" i]')].some(
            el => el.getClientRects().length && el.checkVisibility({opacityProperty:true, visibilityProperty:true})
        ) && /captcha will automatically reload|enter (?:the )?captcha|click inside the orange circle/i.test(document.body.innerText)
    ]""")
    # Use the shared login detector, but require visible widget evidence.
    gate, _ = detect_access_gate(title, html, page.url)
    if gate == "login_gate" or download_requires_login(html):
        return "login_gate"
    for reason, pattern in _BLOCKS.items():
        if re.search(rf"^(?:{pattern})\b", title + "\n" + text, re.I | re.M):
            return reason
    if image_challenge:
        return "captcha_gate"
    if re.match(r"^(?:please wait while your request is being verified|"
                r"security check\s+your browser is being verified\b)", text.strip(), re.I):
        return "verification_gate"
    if gate == "verification_gate":
        return gate
    if await _has_captcha(page):
        return "captcha_gate"
    return None


class CaptureGates:
    def __init__(self, verification_ms: int):
        self.remaining = max(0, verification_ms) / 1000
        self.deadline: asyncio.Timeout | None = None
        self.events: list[str] = []

    async def _read_gate(self, page):
        # Redirects can replace the document between load-state and evaluate,
        # including reloads that leave the URL unchanged.
        from patchright.async_api import Error

        for attempt in range(4):
            before = page.url
            try:
                gate = await page_gate(page)
            except Error as exc:
                if "execution context was destroyed" not in str(exc).lower() or attempt == 3:
                    raise
            else:
                if before == page.url:
                    return gate
                if attempt == 3:
                    raise RuntimeError("Unstable navigation during gate check")
            self.events.append("gate_navigation_retry")
            await page.wait_for_load_state("domcontentloaded")

    async def __call__(self, page):
        gate = await self._read_gate(page)
        if gate not in _CHECKS:
            return gate
        if not self.remaining:
            self.events.append("verification_unavailable")
            return gate
        # Pause only the navigation clock while verification has its own deadline.
        original = self.deadline.when() if self.deadline else None
        if original is not None:
            self.deadline.reschedule(original + self.remaining)
        start = monotonic()
        self.events.append("verification_started")
        attempted = False
        try:
            async with asyncio.timeout(self.remaining):
                while gate in _CHECKS:
                    if not attempted and await try_turnstile_checkbox(page):
                        attempted = True
                        self.events.append("checkbox_clicked")
                    await asyncio.sleep(0.25)
                    await page.wait_for_load_state("domcontentloaded")
                    gate = await self._read_gate(page)
                self.events.append("verification_cleared" if not gate else "verification_blocked")
                return gate
        except TimeoutError:
            self.events.append("verification_timeout")
            return gate
        finally:
            elapsed = monotonic() - start
            self.remaining = max(0, self.remaining - elapsed)
            if original is not None and not self.deadline.expired():
                self.deadline.reschedule(original + elapsed)
