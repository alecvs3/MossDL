"""A part of a page whose links appear only after its own check or password ("Solve the captcha to unlock the links").

Explore shows it as one row, whose address is the page with "#locked=..." behind it. Following that row opens the
page in the solver's browser, passes the check inside that one form and lists the links that were not there before.
A password is never guessed: such a row says that it needs one.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote, urldefrag, urljoin

from bs4 import BeautifulSoup, Tag

from .telemetry import telemetry_bus

NEEDS_PASSWORD = "This section needs a password, which the page does not give. Open the page in your browser to enter it."
CHECKS_OFF = ("This section opens after a check, and automatic checks are off for this site. Turn them on under "
              "Settings > CAPTCHA, or open the page in your browser.")
NOT_PASSED = "The check on this section could not be passed. Open the page in your browser and unlock the section there."
NOTHING_NEW = "The section was opened, but no links appeared in it."

_MARK = "locked="
_CHECK = "[data-sitekey], .cf-turnstile, .g-recaptcha, .h-captcha, [name=cf-turnstile-response], [name=g-recaptcha-response], [name=h-captcha-response]"
_CONTENT = re.compile(r"\b(?:links?|downloads?|content|files?|mirrors?|section|post)\b", re.I)
_LOCKED = re.compile(r"\b(?:unlock|locked|hidden|protected|reveal)\b", re.I)
_LOCK_PLUGIN = re.compile(r"\b(?:passster|post-password-form)\b", re.I)
# Fields that make it some other form: signing in or up, commenting, searching, a contact form.
_OTHER_FIELD = re.compile(r"mail|user|login|\blog\b|name|phone|comment|message|subject|search|\bs\b|\bq\b", re.I)
_OTHER_FORM = re.compile(r"\b(?:newsletter|subscribe|log ?in|sign ?(?:in|up)|register|comment|contact|forgot)\b", re.I)
_MAX_WORDS = 600
_TITLES = "h1, h2, h3, h4, h5, h6, legend, p, label"  # the first of these with words in it names the section
_WORTH_PARSING = re.compile(r"data-sitekey|cf-turnstile|g-recaptcha|h-captcha|type=[\"']?password", re.I)


@dataclass(frozen=True)
class LockedSection:
    key: str  # "1:Hidden links", the first section with that heading; its id may be new on every load
    heading: str
    password: bool
    known: bool  # made by a plugin whose only purpose is locking content


def _words(tag: Tag | None) -> str:
    return " ".join(tag.get_text(" ").split()) if tag else ""


def _password_field(form: Tag) -> bool:
    return any(str(field.get("type") or "text").lower() == "password" for field in form.select("input"))


def _is_other_form(form: Tag) -> bool:
    if form.select_one("textarea:not([name$=-response]), select, input[type=email], input[type=search], input[type=file]"):
        return True
    fields = [f"{field.get('name') or ''} {field.get('id') or ''}" for field in form.select("input")
              if str(field.get("type") or "text").lower() not in {"hidden", "submit", "button", "password"}]
    return any(_OTHER_FIELD.search(field) for field in fields) or bool(_OTHER_FORM.search(
        f"{form.get('id') or ''} {form.get('class') or ''} {form.get('action') or ''} ".replace("-", " ").replace("wp login.php", "")))


def locked_sections(html: str) -> list[LockedSection]:
    if not _WORTH_PARSING.search(html):
        return []
    soup = BeautifulSoup(html, "html.parser")
    found: list[LockedSection] = []
    for form in soup.find_all("form"):
        words = _words(form)
        password = _password_field(form)
        box = form.parent if form.parent and form.parent.name not in {"body", "html", "main", "article"} and _words(form.parent) == words else form
        known = bool(_LOCK_PLUGIN.search(f"{' '.join(box.get('class') or [])} {' '.join(form.get('class') or [])}"))
        says = bool(_LOCKED.search(words) and _CONTENT.search(words))
        if len(words) > _MAX_WORDS or not (password or form.select_one(_CHECK)) or not says or _is_other_form(form):
            continue
        title = next((text for tag in form.select(_TITLES) if (text := _words(tag))), "")
        same = sum(section.heading == title[:100] for section in found)
        found.append(LockedSection(f"{same + 1}:{title[:100]}", title[:100], password, known))
    return found


def address_of(page: str, section: LockedSection) -> str:
    return f"{urldefrag(page)[0]}#{_MARK}{quote(section.key, safe='')}"


def split_address(url: str) -> tuple[str, str]:
    """The page and the section's key, or ("", "") for an ordinary address."""
    page, fragment = urldefrag(url)
    key = unquote(fragment.removeprefix(_MARK)) if fragment.startswith(_MARK) else ""
    return (page, key) if re.fullmatch(r"[1-9]\d?:.{0,100}", key) else ("", "")


_LOOK = """([key]) => {
  const words = (el) => el.textContent.replace(/\\s+/g, '');
  const title = (form) => ([...form.querySelectorAll('%s')].map(words).find(Boolean) || '');
  const wanted = key.slice(key.indexOf(':') + 1).replace(/\\s+/g, '');
  const answer = '[name=cf-turnstile-response], [name=g-recaptcha-response], [name=h-captcha-response], [data-sitekey]';
  // The form is marked once: after that the same element is looked at, whatever the page does to it.
  const find = () => [...document.forms].filter((f) => f.querySelector(answer) && title(f).startsWith(wanted))[parseInt(key) - 1];
  const form = document.querySelector('form[data-mossdl-locked]') || find();
  if (form && !form.hasAttribute('data-mossdl-locked')) {
    form.setAttribute('data-mossdl-locked', '1');
    form.parentElement.setAttribute('data-mossdl-box', '1');
  }
  const box = document.querySelector('[data-mossdl-box]');
  const field = form && [...form.querySelectorAll('[name$=-response]')].find((el) => el.value);
  const links = (root) => [...root.querySelectorAll('a[href]')].map((a) => a.href);
  return {ready: document.readyState !== 'loading', form: Boolean(form && form.getClientRects().length), token: Boolean(field),
          links: links(document), inside: box ? links(box) : []};
}""" % _TITLES
_BUTTON = "[data-mossdl-locked] :is(button, input[type=submit], input[type=button])"


class SectionVisit:
    """Passed to `render_page_sync`. `recorded` is all it learns, so a recorded visit can be played back."""

    def __init__(self, key: str, seconds: float = 60.0) -> None:
        self.key, self.seconds = key, seconds
        self.recorded: dict[str, Any] = {"before": [], "opened": False, "found": False}

    async def prepare(self, page: Any) -> None:
        return None

    async def _look(self, page: Any) -> dict[str, Any]:
        try:
            return await page.evaluate(_LOOK, [self.key])
        except Exception as exc:  # the page is loading itself again; the next look sees it
            _log("look_failed", page.url, error=type(exc).__name__)
            return {}

    async def finish(self, page: Any) -> None:
        from .browser_solver import try_turnstile_checkbox
        end = time.monotonic() + self.seconds
        # A Cloudflare page may come first. It is replaced by the real one.
        state = await self._look(page)
        while not state.get("form") and time.monotonic() < end:
            await try_turnstile_checkbox(page)
            await asyncio.sleep(0.5)
            state = await self._look(page)
        if not state.get("form"):
            _log("section_missing", page.url, key=self.key)
            return
        self.recorded.update(found=True, before=sorted(set(state["links"])))
        try:
            await page.locator("[data-mossdl-locked]").scroll_into_view_if_needed(timeout=3000)
            while not state.get("token") and time.monotonic() < end:
                await try_turnstile_checkbox(page)
                await asyncio.sleep(0.5)
                state = await self._look(page)
            if not state.get("token"):
                _log("no_answer_to_check", page.url)
                return
            await page.locator(_BUTTON).first.click(timeout=5000)
        except Exception as exc:
            _log("not_submitted", page.url, error=type(exc).__name__, detail=str(exc)[:200])
            return
        steady, last = 0, None
        while time.monotonic() < end and steady < 3:
            await asyncio.sleep(0.5)
            state = await self._look(page)
            new = set(state.get("links") or ()) - set(self.recorded["before"])
            # Adverts add links at any time, so while the form is still there only links inside its box count.
            unlocked = bool(state.get("ready")) and (not state["form"] or bool(new & set(state["inside"])))
            steady = steady + 1 if unlocked and new and new == last else 0
            if unlocked and not new and last == new:
                end = min(end, time.monotonic() + 6)  # opened, and still empty
            last = new if unlocked else None
            self.recorded["opened"] = unlocked
        _log("opened" if self.recorded["opened"] else "still_locked", page.url, links=len(last or ()))


def new_links_only(html: str, url: str, before: list[str]) -> str:
    """A page holding only the links that appeared, so that ranking is not swayed by the rest."""
    def plain(address: str) -> str:
        return urldefrag(address)[0].rstrip("/")

    known, soup, rows = {plain(address) for address in (url, *before)}, BeautifulSoup(html, "html.parser"), []
    for anchor in soup.find_all("a", href=True):
        if plain(urljoin(url, str(anchor["href"]).strip())) not in known:
            rows.append(f"<p>{anchor}</p>")
    title = soup.title.string if soup.title and soup.title.string else ""
    return f"<html><head><title>{title}</title></head><body><main>{''.join(rows)}</main></body></html>" if rows else ""


def _log(outcome: str, url: str, **context: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message=f"[LOCKED_SECTION] {outcome}",
                         context={"url": url, **context})
