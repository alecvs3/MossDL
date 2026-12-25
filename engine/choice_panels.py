"""Download choices that open somewhere else on the page: tabs, menus and buttons with the links in a panel of their own.

The panel is found by what ties it to its control in the page's code (an id, a shared value, its place), never by wording.
Only panels with links to file hosts count. Their links are listed with the choices that lead to them, menus inside
menus included. Choices whose panel is not in the page at all are pressed in a browser: see choice_presses.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .dom_cleaner import CleanedElement
from .element_scorer import _PREMIUM_UPSELL_RE, _SIZE_RE, ElementScorer, MatrixElement
from .explore_mirror_choice import _plugins, host_terms, log, on_host
from .explore_mirror_links import _OTHER_SITES, _join, _labelled_host, _names_only_a_host, _squash, _why_not_a_file
from .explore_other_product import on_code_host

MAX_DEPTH = 3
MAX_CONTROLS = 400
MAX_LINKS = 120
# Never pressed and never listed: signing in, paying, supporting. Pages also mark these by switching the control off.
NOT_A_CHOICE = re.compile(
    r"premium|\bvip\b|donat|donador|donaci|spende|booster|supporter|patreon|\bbuy\b|purchase|compra|kaufen|achet|\bpay|pagar|\bcart\b|checkout"
    r"|subscri|suscri|abonn|sign.?(?:in|up)\b|log.?in\b|iniciar sesi|regist|\baccounts?\b|\bcuenta\b|\bkonto\b|\bcompte\b|\bconta\b"
    r"|куп|войти|регистрац|аккаунт|донат|会员|登录|注册|购买|会員|ログイン|購入", re.I)
_HINT = re.compile(r"aria-controls|data-[\w-]*(?:target|tab|pane|panel|toggle|dropdown)|\b(?:x|v|ng)-(?:show|if)\b|<details\b|tabpanel", re.I)
_CONDITIONS = {"x-show", "x-if", "v-show", "v-if", "ng-show", "ng-if"}
_QUOTED = re.compile(r"""['"]([^'"]{1,60})['"]""")
_FRAME = ["nav", "header", "footer"]
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)


@dataclass(frozen=True)
class Choice:
    """A link and the choices that lead to it, outermost first."""
    path: tuple[str, ...]
    order: int  # which of the outermost choices, from the top of the page
    url: str
    text: str
    host: str  # the file host it leads to, by its address or by its label
    size: str = ""
    set_apart: bool = False  # the page puts it under a warning


def is_file_host(host: str) -> bool:
    """A host for people's files. Having a plugin is not enough: there are plugins for social sites too."""
    return (ElementScorer.is_storage_host(host) or host_terms(host) is not None) and not on_code_host(host) and not on_host(host, _OTHER_SITES)


def named_host(label: str) -> str:
    """The file host a label consists of, "" when it says anything else."""
    host = _labelled_host(label)
    if not host and 3 <= len(_squash(label)) <= 30:
        host = min((known for known in _plugins() if known.split(".")[0] == _squash(label) and is_file_host(known)), default="")
    return host if host and is_file_host(host) else ""


def _words(tag: Tag) -> list[str]:
    return [text for s in tag.stripped_strings if (text := " ".join(s.split())) and re.search(r"\w", text)]


def _name(tag: Tag, values: set[str] = frozenset()) -> str:
    """What a control or link is called: the word it passes on, a file host's name, else its first words."""
    words = _words(tag)
    named = next((w for w in words if w in values), None) or next((w for w in words if named_host(w)), None)
    image = tag.find("img", alt=True)
    return (named or (words[0] if words else str(tag.get("aria-label") or tag.get("title") or (image["alt"] if image else ""))))[:60].strip()


def _is_control(tag: Tag) -> bool:
    if tag.name == "summary" or tag.name == "button" or tag.get("role") in {"button", "tab", "menuitem"} or tag.get("aria-controls"):
        return True
    return tag.name == "a" and str(tag.get("href") or "#").strip().lower().startswith(("#", "javascript:"))


def _off(tag: Tag) -> bool:
    return tag.has_attr("disabled") or tag.get("aria-disabled") == "true"


def _quoted(tag: Tag, handlers: bool) -> set[str]:
    found: set[str] = set()
    for name, value in tag.attrs.items():
        if ("click" in name if handlers else name in _CONDITIONS):
            found.update(_QUOTED.findall(str(value)))
    return found


class _Page:
    def __init__(self, soup: BeautifulSoup) -> None:
        self.controls = [tag for tag in soup.find_all(_is_control) if not tag.find_parent(_FRAME)]
        inside = {id(tag) for control in self.controls for tag in control.find_all(True)} | {id(control) for control in self.controls}
        self.by_id: dict[str, Tag] = {}
        self.by_condition: dict[str, list[Tag]] = defaultdict(list)
        self.by_value: dict[str, list[Tag]] = defaultdict(list)
        for tag in soup.find_all(True):
            if tag.get("id"):
                self.by_id.setdefault(str(tag["id"]), tag)
            if id(tag) in inside:
                continue
            for value in _quoted(tag, False):
                self.by_condition[value].append(tag)
            for name, value in tag.attrs.items():
                if name.startswith("data-") and isinstance(value, str) and 0 < len(value) <= 60:
                    self.by_value[value].append(tag)

    def panel(self, control: Tag) -> Tag | None:
        """The part of the page this control opens, or None when the page does not say."""
        if control.name == "summary":
            return control.find_parent("details")
        around = {id(tag) for tag in control.parents} | {id(control)}
        # "Skip to content" also points at a part of the page, but opens nothing.
        opens = control.name != "a" or control.get("role") or any(k.startswith(("aria-", "data-")) for k in control.attrs)
        ties = [str(v).lstrip("#") for k, v in control.attrs.items() if k == "aria-controls" or k.startswith("data-") or (opens and k == "href" and str(v).startswith("#"))]
        ties = [tie for tie in ties if tie]
        for tie in ties:
            if (found := self.by_id.get(tie)) is not None and id(found) not in around:
                return found
        # A condition or value shared with one part of the page. The same one inside that part does not count again.
        for pool, values in ((self.by_condition, _quoted(control, True)), (self.by_value, ties)):
            for value in values:
                tags = [tag for tag in pool.get(value, ()) if id(tag) not in around and tag.find("a", href=True)]
                ids = {id(tag) for tag in tags}
                outer = [tag for tag in tags if not any(id(parent) in ids for parent in tag.parents)]
                if len(outer) == 1:
                    return outer[0]
        after = control.find_next_sibling()
        if after is not None and (after.has_attr("hidden") or after.get("aria-hidden") == "true" or _HIDDEN_STYLE.search(str(after.get("style") or ""))):
            return after
        return None


def _headings(link: Tag, panel: Tag) -> list[str]:
    """Titles between a panel and its link: short text without links standing before the block the link is in."""
    found, tag = [], link
    while tag is not None and tag is not panel:
        before = tag.find_previous_sibling()
        if before is not None and not before.find(["a", "button"]) and before.name not in {"a", "button"}:
            text = " ".join(_words(before))
            if 0 < len(text) <= 40:
                found.append(text.rstrip(":"))
        tag = tag.parent
    return found[::-1]


def find_choices(html: str, url: str, raw: list[CleanedElement]) -> list[Choice]:
    """Links to file hosts that stand in a panel some control opens. Empty unless the page has two or more."""
    links = {el.target_url for el in raw if el.tag == "a" and el.target_url.startswith("http") and not el.is_ad}
    if not _HINT.search(html) or not any(is_file_host(ElementScorer.extract_host(link)) for link in links) and not any(
            named_host(_half(el.text)) for el in raw if el.tag == "a" and el.target_url in links):
        return []
    page = _Page(BeautifulSoup(html, "html.parser"))
    if len(page.controls) > MAX_CONTROLS:
        log("choices not read: too many controls", count=len(page.controls), url=url[:160])
        return []
    panels: list[tuple[Tag, str, str]] = []
    for control in page.controls:
        panel = page.panel(control)
        if panel is None or not panel.find("a", href=True):
            continue
        name = _name(control, _quoted(control, True))
        why = "switched_off" if _off(control) else "account_or_payment" if NOT_A_CHOICE.search(name) else "no_name" if not name else ""
        if why:
            log(f"choice left out: {why}", choice=name[:60])
            continue
        size = _SIZE_RE.search(" ".join(_words(control)))
        panels.append((panel, name, size[0] if size else ""))
    opened = {id(panel): (name, size, order) for order, (panel, name, size) in reversed(list(enumerate(panels)))}
    found: dict[str, Choice] = {}
    refused: dict[str, tuple[Choice, str]] = {}
    for panel, _, _ in panels:
        for link in panel.find_all("a", href=True):
            address = urljoin(url, str(link["href"]).strip())
            way = [opened[id(parent)] for parent in link.parents if id(parent) in opened][::-1]
            if address in found or address in refused or address not in links or not way:
                continue
            if len(way) > MAX_DEPTH:
                log("choice left out: too_deep", url=address.split("?")[0][:160], depth=len(way))
                continue
            nearest = next(parent for parent in link.parents if id(parent) in opened)
            name, own = _name(link), ElementScorer.extract_host(address)
            elsewhere = on_host(own, _OTHER_SITES) or on_code_host(own)
            host = own if is_file_host(own) else "" if elsewhere else named_host(name)
            heads = [text for text in _headings(link, nearest) if _squash(text)]
            size = next((size for _, size, _ in reversed(way) if size), "")
            choice = Choice((*(n for n, _, _ in way), *heads), way[0][2], address, name, host, size, link.find_parent(role="alert") is not None)
            bare = host == own and not (urlsplit(address).path.strip("/") or urlsplit(address).query or urlsplit(address).fragment)
            why = "account_or_payment" if NOT_A_CHOICE.search(name) else "front_page" if bare else "" if host else _why_not_a_file(_as_item(address, own), name) or "unknown_host"
            if why == "unknown_host" and _names_only_a_host(way[-1][0], own):
                refused[address] = (choice, own)  # a file host we do not know, if its neighbours are
            elif why:
                log(f"choice left out: {why}", url=address.split("?")[0][:160], text=name[:60])
                refused[address] = (choice, "")
            else:
                found[address] = choice
    if found:
        for address, (choice, own) in refused.items():
            if own:
                found[address] = Choice(choice.path, choice.order, address, choice.text, own, choice.size, choice.set_apart)
    if len(found) < 2 or len(found) > MAX_LINKS:
        if found:
            log("choices not used", count=len(found), url=url[:160])
        return []
    log("found the links behind the page's choices", count=len(found), choices=sorted({c.path[0] for c in found.values()})[:8])
    return sorted(found.values(), key=lambda c: c.order)


def _half(text: str) -> str:
    """The cleaner joins an icon's name to the label: "Mega Mega"."""
    words = text.split()
    middle = len(words) // 2
    return " ".join(words[:middle]) if len(words) % 2 == 0 and words[:middle] == words[middle:] else text


def _as_item(url: str, host: str) -> MatrixElement:
    return MatrixElement(id="", tag="a", text="", target_url=url, host=host, score=0, category="secondary")


def _same_site(host: str, page_host: str) -> bool:
    return bool(host) and host.split(".")[-2:] == page_host.split(".")[-2:]


def rank_choices(choices: list[Choice], items: list[MatrixElement], url: str) -> int:
    """List each choice's links as downloads named after the way to them. One file on several hosts becomes one row's mirrors."""
    by_url: dict[str, list[MatrixElement]] = defaultdict(list)
    for item in items:
        by_url[item.target_url].append(item)
    first = min((choice.order for choice in choices), default=0)
    listed: list[tuple[Choice, MatrixElement]] = []
    for choice in choices:
        for item in by_url.get(choice.url, ())[:1]:
            if item.is_chrome or not item.followable and not item.filename_hint:
                log("choice left as ranked: in the page's frame", url=choice.url.split("?")[0][:160], text=choice.text[:60])
                continue
            listed.append((choice, item))
    files: dict[str, list[tuple[Choice, MatrixElement]]] = defaultdict(list)
    for choice, item in listed:
        if not named_host(choice.text) and not item.is_multipart and not item.mirrors:
            files[choice.text.lower()].append((choice, item))
    done: set[int] = set()
    for name, group in files.items():
        if len(group) >= 2 and len({c.path[0] for c, _ in group}) == len(group):
            top = max(item.score for _, item in group)
            group[0][1].score = max(top, 85)
            if _join([(item, choice.host, choice.host) for choice, item in group], items, f"choices:{name[:60]}"):
                done.update(id(item) for _, item in group)
    for choice, item in listed:
        if id(item) in done or item.mirrors:
            continue
        behind = [part for part in choice.path if _squash(part) not in _squash(f"{choice.text} {choice.host}")]
        item.text = " - ".join([choice.text or choice.host, " / ".join(behind)]) if behind else choice.text or item.text
        later = min(choice.order - first, 3) * 2
        # A link that goes through a third site first (adverts, a countdown) comes after the page's direct ones.
        detour = item.host != choice.host and not _same_site(item.host, ElementScorer.extract_host(url))
        worth = 85 - later - 5 * detour - 20 * choice.set_apart
        item.score = max(item.score, worth) if item.host == choice.host and not choice.set_apart else worth
        item.category = "high_utility" if item.score >= 70 else "candidate"
        item.payload_role, item.mirror_host = "core_payload", choice.host
        item.size_hint = item.size_hint or choice.size
        item.host_terms = host_terms(choice.host)
    ours = {id(item) for _, item in listed}
    best = max((item for _, item in listed), key=lambda item: item.score, default=None)
    others = [item for item in items if id(item) not in ours and not item.is_chrome]
    if best is not None and not any(item.is_best for item in items) and best.score >= max((item.score for item in others), default=0):
        best.is_best = True
    # The buttons that opened the panels: their links are in the list now.
    names = {_squash(part) for choice, _ in listed for part in choice.path}
    for item in others:
        if item.tag == "button" and not item.target_url and item.score >= 50 and any(_squash(w) in names for w in re.split(r"\s+", item.text)):
            log("choice button moved down: its links are listed", text=item.text[:60])
            item.score, item.category, item.is_best = 20, "secondary", False
    return len(listed)
