from engine.errors import NeedsUser
from engine.file_types import is_file_link
from engine.models import ResolvedItem
from engine.shortlinks import catalog_hosts, extract_static_targets, fetch_and_extract, is_catalogued, load_catalog

_catalog = load_catalog()
_hosts = catalog_hosts(_catalog)


import urllib.parse


def extract_links(params):
    url = params["url"]
    if is_file_link(url):
        return []
    if not is_catalogued(url, _catalog):
        return []

    targets = extract_static_targets(url)
    if not targets:
        targets = fetch_and_extract(url)
    if not targets:
        raise NeedsUser(
            "This shortlink requires browser interaction, a timer, login, or CAPTCHA",
            "browser_handoff",
            {"url": url,
             "host": next((host for host in _hosts if host in url.lower()),
                          (urllib.parse.urlsplit(url).hostname or "unknown").lower().removeprefix("www.")),
             "reason": "page_interaction_required"},
        )
    return [ResolvedItem("shortlink", url, "resolved-link", direct_url=target,
                         metadata={"shortlink": True, "definition_status": "inventory"}).to_dict()
            for target in targets]
