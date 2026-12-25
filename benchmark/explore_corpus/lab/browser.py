"""Clearcote laboratory adapter. No external URLs, profiles or fallback browsers."""
from __future__ import annotations

from contextlib import contextmanager
import re
import time

from engine.clearcote_manager import get_clearcote_executable

from .policy import choose

_OBSERVE = """main => ({
    stage: main.dataset.step,
    options: [...main.querySelectorAll('a,button')].map(el => {
        const r = el.getBoundingClientRect();
        return {
            id: el.id, text: el.innerText, tag: el.localName,
            disabled: el.matches(':disabled') || el.getAttribute('aria-disabled') === 'true',
            visible: el.checkVisibility() && r.width > 0 && r.height > 0,
            bbox: {x: r.x, y: r.y, width: r.width, height: r.height}
        };
    })
})"""


@contextmanager
def clearcote():
    from patchright.sync_api import sync_playwright
    executable = get_clearcote_executable()
    if not executable or not executable.is_file():
        raise RuntimeError("Clearcote is required for the owned browser experiment")
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=str(executable), headless=True,
                                         args=["--disable-background-networking"])
        try:
            yield browser
        finally:
            browser.close()


def _ms(start):
    return (time.perf_counter() - start) * 1000


def _act(page, stage, action, chosen, delivered):
    if action in ("clarify", "defer"):
        return action
    if not re.fullmatch(r"c[0-9a-f]{24}", chosen):
        raise ValueError("invalid control identity")
    control = page.locator(f'main[data-step="{stage}"] #{chosen}')
    if action == "click":
        control.click()
        page.locator(f'main[data-step="{stage}"]').wait_for(state="detached")
        return "changed"
    with page.expect_download() as pending:
        control.click()
    download = pending.value
    path = download.path()
    if path is None or path.stat().st_size > 65536:
        raise ValueError("unexpected fixture payload")
    delivered.append(path.read_bytes())
    return "download"


@contextmanager
def local_page(browser, origin):
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin):
        raise ValueError("expected the local experiment origin")
    context = browser.new_context(accept_downloads=True, service_workers="block",
                                  viewport={"width": 1280, "height": 800})
    try:
        context.set_default_timeout(5000)
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                      else route.abort())
        page = context.new_page()
        yield page
    finally:
        context.close()


def observe(page, previous):
    state = page.locator("main[data-step]").evaluate(_OBSERVE)
    for c in state["options"]:
        old = previous.get(c["id"]) if previous is not None else None
        c["newly_appeared"] = c["id"] not in previous if previous is not None else None
        c["became_enabled"] = old["disabled"] and not c["disabled"] if old else None
    return state["stage"], state["options"]


def collect(browser, origin, layout, policy, goal, history, attempt):
    """Drive only the lab server. The verifier key is never passed here."""
    if layout not in ("static", "dynamic"):
        raise ValueError("invalid fixture layout")
    with local_page(browser, origin) as page:
        downloads = []
        page.on("download", lambda item: downloads.append(item))
        page.goto(origin + "/" + layout, wait_until="domcontentloaded")
        previous = None
        delivered = []
        for seq in range(6):
            started = time.perf_counter()
            stage, options = observe(page, previous)
            action, chosen = choose(policy, goal, stage, options, seq)
            history.step(attempt, seq, stage, options, chosen, action, _ms(started))
            started = time.perf_counter()
            try:
                result = _act(page, stage, action, chosen, delivered)
                if len(downloads) != len(delivered):
                    raise RuntimeError("unexpected extra transfer")
            except Exception:
                history.transition(attempt, seq, "error", _ms(started))
                raise
            history.transition(attempt, seq, result, _ms(started))
            if result != "changed":
                return result, delivered
            previous = {c["id"]: c for c in options}
        raise RuntimeError("fixture decision budget exhausted")
