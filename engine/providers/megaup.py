"""Resolve MegaUp file pages before handing a verified byte stream to the engine."""
import html
import re
from urllib.parse import urlsplit

from .. import http_client
from ..button_follower import is_file_response
from ..errors import NeedsUser
from ..models import ResolvedItem
from ..reliability import has_html_prefix


def resolve_file_page(url, name, headers, cookies):
    def handoff(reason, verification_url=url):
        return NeedsUser(f"MegaUp requires browser interaction ({reason})", "browser_handoff",
                         {"url": verification_url, "reason": reason})

    with http_client.request("GET", url, headers=headers, cookies=cookies, stream=True) as page:
        if page.status != 200:
            raise handoff(f"landing page HTTP {page.status}")
        markup = page.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
    link = re.search(r"""href=["'](https://download\.megaup\.net/\?url=[^"'<>\s]+)["']""", markup, re.I)
    if not link:
        raise handoff("download control unavailable")
    target = html.unescape(link[1])
    transfer_headers = {**headers, "Referer": url}
    clearance = http_client.clearance_cache.get_clearance(target, user_agent=headers.get("User-Agent"))
    if clearance and clearance.user_agent:
        transfer_headers["User-Agent"] = clearance.user_agent
    with http_client.request("GET", target, headers={**transfer_headers, "Range": "bytes=0-511"},
                             stream=True) as response:
        filename = is_file_response({k.lower(): v for k, v in response.headers.items()})
        if response.status not in (200, 206) or filename is None:
            raise handoff(f"download control returned HTTP {response.status} {response.headers.get('Content-Type', '')}", target)
        prefix = response.read(512)
        if not prefix or has_html_prefix(prefix):
            raise handoff("download control returned an empty or HTML response")
        direct_url = response.geturl()
        scoped_cookies = clearance.cookies if clearance and urlsplit(direct_url).hostname == urlsplit(target).hostname else {}
        return [ResolvedItem("generic", url, name, direct_url=direct_url, headers=transfer_headers, cookies=scoped_cookies)]
