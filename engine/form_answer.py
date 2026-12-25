"""What a submitted form answered with: a page that offers the downloads, or only one more hand-on page.

A download button can be a form whose answer is an ordinary page with the choices on it. Taking one of its links would
choose for the person, or wander off to another article, so such a page is where following ends and Explore reads it.
"""
from __future__ import annotations

import re
import urllib.parse

from .telemetry import telemetry_bus
from .way_on import FEW_LINKS, _Links

_ONWARD = re.compile(r"\b(?:continue|proceed|next|go to (?:the )?(?:link|download|file)|get (?:the )?link)\b", re.I)
_WIDGET = re.compile(r"cf-turnstile|g-recaptcha|h-captcha", re.I)
_FORM = re.compile(r"<form\b[^>]*>.*?</form\s*>", re.I | re.S)
_POST = re.compile(r"""^<form\b[^>]*\bmethod\s*=\s*["']?post\b""", re.I)


def answers_with_choices(page: str, page_url: str, next_link: str | None) -> bool:
    """Whether this page is where a clicked form leads, and `next_link` just one of the many links on it."""
    if not next_link:
        return False
    reader = _Links()
    reader.feed(page)
    links = [(urllib.parse.urljoin(page_url, address), wording) for address, wording, _ in reader.links]
    offered = [wording for address, wording in links if address == next_link]
    if len({address for address, _ in links if not address.startswith(page_url + "#")}) <= FEW_LINKS:
        return False
    if not offered or any(len(wording.split()) <= 8 and _ONWARD.search(wording) for wording in offered):
        return False  # named by a refresh or script, or the page itself says it leads on
    telemetry_bus.record(level="INFO", subsystem="provider:shortlink", tier="engine",
                         message="[FORM_ANSWER_PAGE] the form's answer is an ordinary page; its links are for Explore to list",
                         context={"page": page_url, "not_taken": next_link})
    return True


def checked_form(page: str) -> str:
    """The form a check belongs to: the one around it, else the first that posts, else the first."""
    forms = _FORM.findall(page)
    return next((form for form in forms if _WIDGET.search(form)), None) or next((form for form in forms if _POST.match(form)), None) or page
