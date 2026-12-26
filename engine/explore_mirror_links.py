"""Links that fetch the same file from different hosts: "Any of these mirrors works", or a row of host names.

Each link is named after its host, and the others are kept as its backups. The page's own address stays the one that is
opened, since a site may count the visit or refuse a direct one. In a row beside known file hosts, a host we have never
seen counts too when its link has the same shape and leads to one file. A control the site repeats in every row, such as
"Report dead link", does not end the row.

Buttons are grouped when their clicks call the same function with one argument changed. Their labels stay as they are,
since following a button looks it up by its label.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from itertools import groupby
from urllib.parse import urlsplit

from .dom_cleaner import CleanedElement
from .element_scorer import _PREMIUM_UPSELL_RE, _SHARE_LINK_RE, _STORAGE_BRAND_DOMAINS, ElementScorer, MatrixElement
from .explore_mirror_choice import effort, host_terms, log, on_host, recognised
from .explore_other_product import on_code_host
from .file_types import is_domain_like, name_category
from .link_protectors import is_filecrypt, is_keeplinks
from .outgoing_links import _read as read_address
from .shortlink_resolver import _KNOWN_STORAGE_HOSTS

_SAYS_MIRRORS = re.compile(r"\b(?:mirrors?|alternative (?:links?|downloads?|hosts?))\b", re.I)
_SAID_HOST = re.compile(r"\s*(?:download|get(?: it)?)(?: now)? (?:from|via|on|at) ([\w][\w .-]{1,30}?)\s*|\s*([\w][\w.-]{1,30}) mirror\s*", re.I)

# One file's address: "/ABCDEFg6Hi1j/file", "/f/AbcDEfgh7i", "/abc123def456/Game.rar". An advert opens a front page or a worded one.
_FILE_ID = re.compile(r"(?=[\w-]*[A-Za-z])(?=[\w-]*(?:\d|[a-z][A-Z]))[\w-]{6,}={0,2}")
_WORDS = re.compile(r"(?:[a-z]+|\d+)(?:[-_](?:[a-z]+|\d+))+|[a-z]{4,}\d{1,4}", re.I)  # "voyager-shader-2-0", "deal2026"
_NOT_A_HOST = re.compile(r"\b(?:premium|\w*vpn|buy|donate|support us|sponsor\w*|advert\w*|ads?|trailer|official|store|discord|telegram|join|follow|sign up)\b", re.I)
_REFERRAL = re.compile(r"(?:^|&)(?:aff\w*|ref|referr\w*|partner|promo|coupon|utm_\w+)=", re.I)
_CALL = re.compile(r"\s*(?:return\s+)?([\w.$]+)\(([^()]*)\)")
_HOST_IN_LABEL = re.compile(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,12})\b", re.I)
_PLAIN = re.compile(r"(?:(?:direct|download|downloads|mirror|alternative|backup|main|link|server|fast|free|here|now|file|#?\d{1,2})\W*)+", re.I)
_USENET = re.compile(r"\b(?:nzb|usenet)\b", re.I)
_OTHER_SITES = frozenset("""youtube.com youtu.be discord.gg discord.com patreon.com ko-fi.com t.me telegram.me facebook.com twitter.com x.com
instagram.com tiktok.com reddit.com pinterest.com vk.com steampowered.com steamcommunity.com epicgames.com gog.com wikipedia.org imdb.com
paypal.com virustotal.com""".split())
_Link = tuple[MatrixElement, str, str]  # link, host, the name the page gives the host


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.lower())


def carried_host(url: str) -> str:
    """The host of the address a link carries, plain or base64, in its path or query. "" when it carries none."""
    parts = urlsplit(url)
    for token in [*reversed(parts.path.split("/")), *(pair.partition("=")[2] for pair in parts.query.split("&"))]:
        address = read_address(token) if len(token) >= 12 else None
        if address:
            return ElementScorer.extract_host(address)
    return ""


def _host_and_name(item: MatrixElement, el: CleanedElement, here: str) -> tuple[str, str]:
    """The host as an address when known, and the name the page uses for it."""
    said = next((m for key in ("aria-label", "title") if (m := _SAID_HOST.fullmatch(str(el.attributes.get(key) or "")))), None)
    name = (said[1] or said[2]).strip() if said else ""
    host = carried_host(item.target_url) or (item.host if item.host != here else "")
    return (host if host and host != here else name.lower()), name or host


def _without_host(label: str, host: str, name: str) -> str:
    for word in sorted({name.lower(), host, host.split(".")[0]} - {""}, key=len, reverse=True):  # "host.com" before "host"
        label = label.replace(word, " ")
    return " ".join(re.sub(r"[^\w.]+", " ", label).split())


def _names_only_a_host(label: str, host: str) -> bool:
    """"ViKinG" for vikingfile.com, or the name of some other file host, as when "DataNodes" opens filekeeper.net."""
    words = [_squash(word) for word in label.split()]
    return len("".join(words)) >= 3 and all(word in _squash(host) for word in words) or label.strip().lower() in _STORAGE_BRAND_DOMAINS


def _labelled_host(label: str) -> str:
    """The host a label consists of: "1fichier.com", "Rapidgator". "" when it says anything else."""
    named, brand = _HOST_IN_LABEL.search(label), _STORAGE_BRAND_DOMAINS.get(label.strip().lower(), "")
    if named and (is_domain_like(named[1]) or not name_category(named[1])):  # not "game.rar"
        host = named[1].lower()
    else:
        host = brand or min((known for known in _KNOWN_STORAGE_HOSTS if known.split(".")[0] == _squash(label)), default="")
    return host if host and _names_only_a_host(label, host) and not on_host(host, _OTHER_SITES) and not on_code_host(host) else ""


def _row_hosts(links: list[MatrixElement], here: str) -> dict[int, str]:
    """The host each link leads to. Behind a link protector or the site's own redirect, that is the one in the label."""
    labels: dict[str, set[str]] = defaultdict(set)
    for item in links:
        labels[item.host].add(_labelled_host(item.text))
    return {id(item): _labelled_host(item.text) if item.host == here or is_filecrypt(item.target_url) or is_keeplinks(item.target_url)
            or len(labels[item.host] - {""}) >= 2 else item.host for item in links}


def opens_one_file(url: str) -> bool:
    names = [part.rpartition(".")[0] or part for part in urlsplit(url).path.split("/")]
    return any(_FILE_ID.fullmatch(name) and not _WORDS.fullmatch(name) for name in names)


def _why_not_a_file(item: MatrixElement, label: str) -> str:
    """Why an unknown host's link is no mirror, or ""."""
    parts = urlsplit(item.target_url)
    if on_host(item.host, _OTHER_SITES) or on_code_host(item.host) or _SHARE_LINK_RE.match(item.target_url):
        return "another_kind_of_site"
    if _PREMIUM_UPSELL_RE.search(label) or _NOT_A_HOST.search(f"{label} {item.host}") or _REFERRAL.search(parts.query):
        return "offer"
    if not opens_one_file(item.target_url):
        return "no_file_in_address"
    return ""


def _host_rows(raw: list[CleanedElement], items: list[MatrixElement], here: str) -> list[list[_Link]]:
    """Runs of neighbouring links of one shape, in which known file hosts vouch for the rest."""
    by_key = {(item.target_url, item.text): item for item in items}

    def shape(el: CleanedElement) -> tuple | None:
        if el.tag != "a" or el.is_ad or el.is_image or not el.target_url.startswith("http"):
            return None
        if ElementScorer.extract_host(el.target_url) == here and not (_labelled_host(el.text) and opens_one_file(el.target_url)):
            return None
        own = _labelled_host(el.text).split(".")[0] or _squash(el.text)  # "dlhoster dlhoster-1fichier" differs in the host's name only
        return el.dom_region, el.section_heading, _squash(el.context_hint), tuple(c for c in el.element_classes if not own or own not in _squash(c))

    def control(el: CleanedElement) -> tuple | None:
        """What a link to the site itself or a button is known by, to see whether every row has one."""
        own = not el.target_url or ElementScorer.extract_host(el.target_url) == here
        return (el.tag, el.text, el.dom_region, el.section_heading) if own and shape(el) is None else None

    seen = Counter(control(el) for el in raw)
    rows = []
    for key, run in groupby((el for el in raw if not (kind := control(el)) or seen[kind] < 2), shape):
        found = {id(item): item for el in run if (item := by_key.get((el.target_url, el.text)))} if key else {}
        links = [item for item in found.values() if not item.is_chrome and item.followable and item.file_kind not in ("pictures", "checksums")]
        host_of = _row_hosts(links, here)
        known = [item for item in links if ElementScorer.is_storage_host(host_of[id(item)]) and not on_code_host(item.host)
                 and opens_one_file(item.target_url) and (item.payload_role == "core_payload" or item.host == here)]
        if len(links) < 2 or not known or any(item.is_multipart for item in links):
            continue
        row: list[_Link] = []
        for item in links:
            host = host_of[id(item)]
            if item not in known:
                named = bool(host) and _names_only_a_host(item.text, host)
                why = _why_not_a_file(item, item.text) or ("" if named or len({host_of[id(k)] for k in known}) >= 2 and host and len(item.text) <= 40 else "only_one_known_host")
                if why:
                    log(f"left out of a row of file hosts: {why}", url=item.target_url.split("?")[0][:160], text=item.text[:60])
                    continue
                item.payload_role = "core_payload"
                level = min(k.score for k in known)
                item.score = max(item.score, level - 5 if level < 70 else max(level - 5, 70))  # just below them, but shown whenever they are
                item.category = "high_utility" if item.score >= 70 else "candidate"
                log("took an unknown host beside known ones as a mirror", host=host, text=item.text[:60])
            item.mirror_host = host
            row.append((item, host, host))
        rows.append(row)
    return rows


def _button_rows(raw: list[CleanedElement], items: list[MatrixElement]) -> list[tuple[list[_Link], list[MatrixElement], list[MatrixElement]]]:
    """Buttons of one kind that each name a host: the mirrors, the Usenet ones, and those the page has switched off."""
    by_text = {item.text: item for item in items if item.tag == "button" and not item.target_url and not item.is_chrome}
    kinds: dict[tuple, list[CleanedElement]] = defaultdict(list)
    for el in raw:
        call = _CALL.match(str(el.attributes.get("onclick") or "")) if el.tag == "button" and el.text in by_text else None
        args = [arg.strip() for arg in call[2].split(",")] if call else []
        for at in range(len(args)):
            kinds[el.section_heading, call[1], at, *args[:at], None, *args[at + 1:]].append(el)

    def host_of(el: CleanedElement) -> str:
        item = by_text[el.text]
        if item.payload_role == "core_payload" and item.mirror_host and ElementScorer.is_storage_host(item.mirror_host):
            return item.mirror_host
        return "" if _PREMIUM_UPSELL_RE.search(el.text) or _NOT_A_HOST.search(el.text) else _labelled_host(el.text)

    rows, taken = [], set()
    for (heading, *_), els in kinds.items():
        els = [el for el in els if el.text not in taken]
        usenet = [by_text[el.text] for el in els if _USENET.search(el.text)]
        row = [(by_text[el.text], host, host) for el in els if not _USENET.search(el.text) and (host := host_of(el))]
        if len(row) + len(usenet) < 2 or not any(ElementScorer.is_storage_host(host) for _, host, _ in row):
            continue
        off = [by_text[el.text] for el in raw if el.tag == "button" and el.section_heading == heading and "disabled" in el.attributes
               and el.text in by_text and not el.attributes.get("onclick") and host_of(el)]
        taken.update(el.text for el in els)
        rows.append((row, usenet, off))
    return rows


def _group_buttons(raw: list[CleanedElement], items: list[MatrixElement]) -> int:
    grouped = 0
    for row, usenet, off in _button_rows(raw, items):
        _lift(row)
        if not _join(row, items, f"buttons:{row[0][0].id}"):
            continue
        for item in usenet:  # We can save the .nzb, not download from Usenet: listed after the hosts, and no backup for them.
            item.score, item.category, item.payload_role, item.is_best = max(link[0].score for link in row) - 10, "high_utility", "core_payload", False
            item.mirror_host, item.logical_group_id = "Usenet", row[0][0].logical_group_id
            item.mirrors = [{"host": host, "url": "", "terms": host_terms(host)} for _, host, _ in row]
        for item in off:
            item.score, item.category, item.is_best = 0, "secondary", False
            item.followable, item.unfollowable_reason = False, "The page has switched this button off"
            log("left out: the page has switched the button off", text=item.text[:60])
        grouped += len(row) + len(usenet)
    return grouped


def _lift(row: list[_Link]) -> None:
    """Two file hosts we know, side by side, are a download whatever each scored alone."""
    row[0][0].score = max(row[0][0].score, 85 if sum(recognised(host) for _, host, _ in row) >= 2 else 75)


def _join(links: list[_Link], items: list[MatrixElement], group: str) -> bool:
    """Make the links backups of each other. False when one host appears twice: two parts or two builds."""
    hosts = [host for _, host, _ in links]
    if len(set(hosts)) < len(hosts):
        log("not grouped: one host appears twice", group=group[:80], hosts=hosts[:8])
        return False
    level = max(item.score for item, *_ in links)
    links = sorted(links, key=lambda link: effort(link[1]))  # also the order in which a failed download tries the others
    known = recognised(links[0][1])
    for item, host, name in links:
        label = " ".join(item.text.split())
        item.mirror_host, item.logical_group_id = host, f"mirrors:{group}"
        item.score = level if recognised(host) or not known else level - 5  # an unknown host may be gone or lead elsewhere
        item.category = "high_utility" if level >= 70 else item.category
        item.mirrors = [{"host": other_host, "url": other.target_url, "terms": host_terms(other_host)} for other, other_host, _ in links if other is not item]
        if item.tag == "a" and name.lower() not in label.lower() and _squash(label) not in _squash(host):
            item.text = f"{label} - {name}"  # also when the label names another host: "DataNodes - filekeeper.net"
    starred = any(item.is_best for item, *_ in links)
    if starred or not any(item.is_best for item in items) and level >= max(item.score for item in items if not item.is_chrome):
        for item, *_ in links:
            item.is_best = item is links[0][0]
    log("grouped the mirrors of one file", group=group[:80], hosts=hosts[:8])
    return True


def group_mirror_links(raw: list[CleanedElement], items: list[MatrixElement], evidence: dict[tuple[str, str], CleanedElement], url: str) -> int:
    """Name and group the mirrors on a page. Returns how many links were grouped.

    Links count as one file in a row of bare host names (or one beside "Direct link"), under a heading that says mirrors, or when the page names a host
    for each and the sizes agree.
    """
    here, grouped = ElementScorer.extract_host(url), _group_buttons(raw, items)
    for row in _host_rows(raw, items, here):
        named = [_names_only_a_host(item.text, host) for item, host, _ in row]
        if len(row) >= 2 and any(named) and all(name or _PLAIN.fullmatch(item.text.strip()) for name, (item, *_) in zip(named, row)):
            _lift(row)
            grouped += len(row) * _join(row, items, f"row:{row[0][0].id}")
    groups: dict[tuple[str, str], list[tuple[MatrixElement, str, str, bool]]] = defaultdict(list)
    for item in items:
        el = evidence.get((item.target_url, item.text))
        if (el is None or item.tag != "a" or item.is_chrome or item.is_multipart or item.mirrors or not item.followable
                or item.method.upper() != "GET" or item.category != "high_utility" or item.file_kind in ("pictures", "checksums")):
            continue
        host, name = _host_and_name(item, el, here)
        if host:
            same_size = bool(item.size_hint and item.size_hint in item.text)
            heading_key = _without_host(el.section_heading.lower(), host, name) if el.section_heading else ""
            groups[heading_key, _without_host(item.text.lower(), host, name)].append((item, host, name, same_size))
    for (heading, label), links in groups.items():
        if len(links) >= 2 and (_SAYS_MIRRORS.search(heading) or all(same_size for *_, same_size in links)):
            grouped += len(links) * _join([link[:3] for link in links], items, f"{heading}:{label}")
    for item in items:
        if not item.is_chrome and item.file_kind != "pictures":
            item.host_terms = host_terms(item.mirror_host or item.host)
    return grouped
