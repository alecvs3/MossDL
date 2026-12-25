from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable

from .captcha import CaptchaChallenge, CaptchaManager, CaptchaType
from .shortlinks import _TargetParser, _is_resource_candidate, _safe_url, is_catalogued, load_catalog
from .flaresolverr_client import FlareSolverrClient
from .bypass_vip import BypassVipClient
from .shortlink_rules import DeepParamDecoder, SpecializedRuleRegistry
from .telemetry import telemetry_bus
from .continue_form import continue_form, download_form, scripted_target
from .form_answer import answers_with_choices, checked_form
from .way_on import ways_on
from .explore_session import HopSession, match_dedicated_plugin
from . import route_http



def is_safe_external_url(url: str, source_url: str = "") -> bool:
    return _safe_url(url, source_url) is not None and not _is_resource_candidate(url, source_url or url)


logger = logging.getLogger(__name__)

# File hosts without a plugin. Their page addresses can end in the file's own name
# (".../sample.zip"), so providers/generic.py checks for a page before downloading one.
FILE_PAGE_HOSTS = frozenset({
    "1cloudfile.com", "bowfile.com", "dailyuploads.net", "drop.download", "file-upload.net", "file-upload.org",
    "fileboom.me", "filekeeper.net", "hexupload.net", "katfile.com", "keep2share.cc", "mods.to", "modscloud.net",
    "qiwi.gg", "sendgb.com", "turbobit.net", "up-4ever.net", "uploadfiles.eu", "uploadhaven.com", "uploadrar.com",
    "userscloud.com",
})
_KNOWN_STORAGE_HOSTS = FILE_PAGE_HOSTS | {
    "mediafire.com", "gofile.io", "mega.nz", "pixeldrain.com", "1fichier.com",
    "rapidgator.net", "transfer.it",
    "drive.google.com", "dropbox.com", "github.com", "gitlab.com",
    "vikingfile.com", "vik1ngfile.site", "cyberdrop.me", "cyberdrop.to",
    "cyberfile.me", "filester.me", "iceyfile.com", "koofr.eu", "koofr.net", "k00.fr", "krakenfiles.com",
    "fileditch.com", "fileditchfiles.me", "fileditchfiles.st", "fileditchvids.st", "itsfileditchfiles.st",
    "theditch.st", "imglike.com", "imagepond.net",
    "imgbb.com", "ibb.co", "catbox.moe", "litter.catbox.moe", "files.catbox.moe", "fatbox.moe",
    "upload.ee", "bunkr.cr", "bunkr.site", "bunkr.ph", "bunkr.is", "bunkr.black", "bunkr.media", "bunkr.red",
    "anontransfer.com", "pcloud.com", "pcloud.link", "pc.cd", "e.pc.cd", "u.pc.cd",
    "1drv.ms", "onedrive.live.com", "box.com", "app.box.com", "postimg.cc", "postimg.org", "postimages.org",
    "imgbox.com", "imagebam.com", "imx.to", "imagevenue.com", "pixhost.to", "pixhost.cc", "pixhost.org",
    "imgur.com",
    "streamable.com", "sendvid.com", "whyp.it", "buzzheavier.com", "bzzhr.to",
    "pillowcase.su", "pillowcase.zip", "pillows.su", "mixdrop.co", "mixdrop.to", "mixdrop.sx",
    "doodstream.com", "dood.so", "dood.to", "streamtape.com", "streamtape.to", "voe.sx",
    "fuckingfast.co", "datanodes.to", "filecrypt.cc", "filecrypt.co",
    "multiup.io", "multiup.org", "webmshare.com", "send.now", "giphy.com", "clyp.it", "bandcamp.com", "vipr.im",
    "wetransfer.com", "we.tl", "cloud.mail.ru", "disk.yandex.com", "disk.yandex.ru", "disk.yandex.com.tr", "yadi.sk",
    "rootz.so", "gupload.xyz", "gupload.to", "archive.org", "nova.storage", "flickr.com", "vsco.co",
    "odysee.com", "rumble.com", "dailymotion.com", "dai.ly",
    "sharemods.com", "modsbase.com", "modsfire.com", "modsfile.com",
    "megaup.net", "send.cm", "simfileshare.net", "simfil.es", "modrinth.com",
    "docs.google.com", "workupload.com", "filebin.net",
    "ddownload.com", "nitroflare.com", "nitro.download", "smods.ru", "pixeldrain.net",
}
# Social/community platforms: valid terminal targets when a shortlink explicitly redirects
# to a post/video, but never a generic file-storage hoster (so "Follow us on TikTok" links
# on game pages do not receive the +40 storage-hoster bonus in ElementScorer).
_SOCIAL_MEDIA_HOSTS = {
    "twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com", "tiktok.com", "pinterest.com", "pin.it",
    "twitch.tv",
}
_DIRECT_FILE_EXTENSIONS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".iso", ".bin", ".exe", ".dmg",
    ".mp4", ".mkv", ".mp3", ".flac", ".apk", ".msi", ".deb", ".rpm", ".appimage", ".flatpak", ".pkg",
    ".001", ".002", ".003", ".004", ".005", ".r00", ".r01", ".z01", ".z02",
    ".mcpack", ".mcaddon", ".mcworld", ".mctemplate", ".scs", ".package", ".ts4script", ".jar",
    ".csv", ".tsv", ".xlsx", ".xls", ".pdb", ".pbf", ".h5", ".hdf5", ".shp", ".parquet",
    ".torrent", ".wad", ".pk3", ".pk4", ".vpk", ".bsa", ".ba2", ".omod", ".fomod", ".unitypackage",
    ".chd", ".cso", ".nsp", ".xci",
}


_NAVIGATION_HOSTS = _SOCIAL_MEDIA_HOSTS | {
    "docs.github.com", "lh3.googleusercontent.com", "xbox.com", "discord.com", "discord.gg",
    "wordpress.org", "gravatar.com", "googletagservices.com", "trafficbass.com",
    "privacymanager.io", "facebook.com", "instagram.com", "imasdk.googleapis.com",
}


def is_navigation_noise(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return not host or any(host == h or host.endswith("." + h) for h in _NAVIGATION_HOSTS)


def is_download_step(value: str) -> bool:
    return bool(re.search(r"\b(?:editions?|versions?|mirrors?|download|getmod|get-installer)\b", value, re.I))


@dataclass
class HopResult:
    hop_number: int
    input_url: str
    output_url: str
    strategy: str
    delay_seconds: float = 0.0
    captcha_encountered: bool = False
    status: str = "resolved"
    error: str | None = None
    plugin_provider: str | None = None


class _PageOpened(Exception):
    """A passed check left an ordinary page to read."""


class _FormExtractor(HTMLParser):
    """Extracts form actions, hidden inputs, and countdown timer metadata."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self._current_form: dict[str, Any] | None = None
        self.countdown_delay: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        tag_lower = tag.lower()

        if tag_lower == "form":
            self._current_form = {
                "action": attributes.get("action", ""),
                "method": attributes.get("method", "POST").upper(),
                "inputs": {},
            }
        elif tag_lower == "input" and self._current_form is not None:
            name = attributes.get("name")
            val = attributes.get("value", "")
            if name:
                self._current_form["inputs"][name] = val

        # Detect countdown delay in data attributes or tags
        for k, v in attributes.items():
            if v and ("delay" in k.lower() or "timer" in k.lower() or "seconds" in k.lower()):
                try:
                    num = int(re.search(r"\d+", v).group())
                    if 0 < num <= 30:
                        self.countdown_delay = max(self.countdown_delay, num)
                except Exception:
                    pass

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form" and self._current_form is not None:
            self.forms.append(self._current_form)
            self._current_form = None


_XFILESHARING_FILE_PATH_RE = re.compile(r"^/[a-z0-9]{12}/[^/]+$", re.I)
_AD_MACRO_TOKENS = ("{xapp}", "{xuid}", "{xpid}", "{xsid}", "{ag_custom_src_clickid}", "{ag_custom_src_net}")
_AD_CAMPAIGN_MARKERS = ("tablink_", "adbuster", "popunder")


def is_cloudflare_utility_url(url: str) -> bool:
    """Return True for Cloudflare utility/email-protection links and dash.cloudflare.com."""
    if not url:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if host == "dash.cloudflare.com" or host.endswith(".dash.cloudflare.com"):
        return True
    path_low = (parsed.path or "").lower()
    if path_low.startswith("/cdn-cgi/"):
        return True
    if parsed.query:
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        for key, vals in params.items():
            if key.lower() == "utm_source" and any(v.lower() == "email_protection" for v in vals):
                return True
    return False


def _is_ad_interstitial_url(url: str) -> bool:
    """Detect general tablink/popunder/ad-lander redirect URLs without site hardcoding."""
    if not url:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if not parsed.query:
        return False
    decoded_q = urllib.parse.unquote(parsed.query).lower()
    if any(tok in decoded_q for tok in _AD_MACRO_TOKENS):
        return True
    params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    lower_keys = {k.lower() for k in params}
    for key in ("utm_campaign", "utm_content", "utm_source"):
        vals = params.get(key) or params.get(key.upper()) or []
        if any(any(m in v.lower() for m in _AD_CAMPAIGN_MARKERS) for v in vals):
            return True
    if {"bnid", "land", "crid", "zid"}.issubset(lower_keys):
        return True
    return False


def _host_matches_any(host: str, domains: set[str] | frozenset[str]) -> bool:
    """Exact or subdomain boundary match so `notmega.nz.example` never spoofs `mega.nz`."""
    host = (host or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


class RecursiveShortlinkResolver:
    """
    Advanced recursive shortlink unraveller.
    Traverses multi-hop redirect chains, unpackages embedded parameters,
    respects countdown timers, and coordinates anti-bot CAPTCHAs.
    """

    def __init__(
        self,
        captcha_manager: CaptchaManager | None = None,
        flaresolverr: FlareSolverrClient | None = None,
        bypass_vip: BypassVipClient | None = None,
        max_hops: int = 8,
        request_timeout: float = 12.0,
        user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        plugins: Any = None,
        session: HopSession | None = None,
    ) -> None:
        self.captcha_manager = captcha_manager
        self.flaresolverr = flaresolverr or FlareSolverrClient()
        self.bypass_vip = bypass_vip or BypassVipClient()
        self.max_hops = max_hops
        self.request_timeout = request_timeout
        self.user_agent = user_agent
        self.plugins = plugins
        self.session = session
        self.http_fetcher: Callable[..., tuple[int, str, dict[str, str], str]] | None = None  # Hook for mocks
        self.rules = SpecializedRuleRegistry(user_agent=self.user_agent, request_timeout=self.request_timeout)
        self.param_decoder = DeepParamDecoder()
        self._shortlink_catalog: dict[str, Any] | None = None

    async def resolve(
        self,
        start_url: str,
        task_id: str | None = None,
        progress_callback: Callable[[HopResult], None] | None = None,
        max_hops: int | None = None,
        method: str = "GET",
        form_data: dict[str, str] | None = None,
        plugins: Any = None,
        session: HopSession | None = None,
        allow_captcha: bool = True,
    ) -> tuple[str, list[HopResult]]:
        """Alias for `resolve_chain` accepting optional `plugins` and `session`."""
        return await self.resolve_chain(
            start_url,
            task_id=task_id,
            progress_callback=progress_callback,
            max_hops=max_hops,
            method=method,
            form_data=form_data,
            plugins=plugins,
            session=session,
            allow_captcha=allow_captcha,
        )

    async def resolve_chain(
        self,
        start_url: str,
        task_id: str | None = None,
        progress_callback: Callable[[HopResult], None] | None = None,
        max_hops: int | None = None,
        method: str = "GET",
        form_data: dict[str, str] | None = None,
        plugins: Any = None,
        session: HopSession | None = None,
        allow_captcha: bool = True,
        source_url: str = "",
    ) -> tuple[str, list[HopResult]]:
        """
        Recursively resolves start_url until final direct or file host URL is reached.
        Supports initial GET or POST (e.g. safelink form submission) requests.
        `source_url` is the page start_url was found on, sent as the first referrer.
        Returns (final_url, list_of_hop_results).
        """
        current_url = start_url.strip()
        hops: list[HopResult] = []
        active_plugins = plugins if plugins is not None else self.plugins
        active_session = session if session is not None else self.session

        def _check_plugin_handoff(url_to_check: str, hop_num: int) -> HopResult | None:
            provider = match_dedicated_plugin(active_plugins, url_to_check)
            if not provider:
                return None
            hop = HopResult(
                hop_number=hop_num,
                input_url=url_to_check,
                output_url=url_to_check,
                strategy="plugin_handoff",
                status="resolved",
                plugin_provider=provider,
            )
            telemetry_bus.record(
                level="INFO",
                subsystem="provider:shortlink",
                message=f"[SHORTLINK_PLUGIN_HANDOFF] hop {hop_num} matched dedicated plugin '{provider}': {url_to_check}",
                context={"hop_number": hop_num, "url": url_to_check, "plugin_provider": provider},
                tier="engine",
            )
            hops.append(hop)
            if active_session is not None:
                active_session.record_hop(url_to_check, url_to_check, "plugin_handoff", "plugin_host", detail={"plugin_provider": provider})
            if progress_callback:
                progress_callback(hop)
            return hop

        # Reject Cloudflare utility/email-protection links and dash.cloudflare.com immediately.
        if is_cloudflare_utility_url(current_url):
            hop = HopResult(
                hop_number=1,
                input_url=current_url,
                output_url=current_url,
                strategy="cloudflare_utility_rejected",
                status="aborted",
                error=f"Refused Cloudflare utility or email-protection link: {current_url}",
            )
            telemetry_bus.record(
                level="INFO",
                subsystem="provider:shortlink",
                message="[SHORTLINK_CF_UTILITY_REJECTED] refusing Cloudflare utility URL",
                context={"url": current_url, "hop": 1},
                tier="engine",
            )
            hops.append(hop)
            if progress_callback:
                progress_callback(hop)
            return start_url, hops

        # Check dedicated plugin match before terminal heuristic on GET
        if method.upper() != "POST" and _check_plugin_handoff(current_url, 1) is not None:
            return current_url, hops

        # If start_url is already a direct archive/media file or terminal file host, return immediately
        if method.upper() != "POST" and self._is_terminal_target(current_url):
            telemetry_bus.record(
                level="INFO",
                subsystem="provider:shortlink",
                message=f"URL is already terminal target, skipping resolution: {current_url}",
                context={"start_url": current_url},
            )
            return current_url, []

        # The fields to send on the next hop: the clicked form's, then those of a form its answer leads to.
        posting: dict[str, str] | None = (form_data or {}) if method.upper() == "POST" else None
        visited_urls: set[str] = set()
        last_page_url: str | None = source_url or None
        last_content_type = ""
        behind_check = False
        hops_limit = max_hops or self.max_hops
        telemetry_bus.record(
            level="INFO",
            subsystem="provider:shortlink",
            message=f"Starting shortlink resolution chain for {start_url}",
            context={"start_url": start_url, "max_hops": hops_limit},
        )

        for hop_index in range(1, hops_limit + 1):
            hop_method = "POST" if posting is not None else "GET"
            hop_form_data, posting = posting, None

            if hop_index > 1 and _check_plugin_handoff(current_url, hop_index) is not None:
                break

            if active_session is not None:
                already_visited = active_session.has_visited(current_url, method=hop_method, form_data=hop_form_data)
            else:
                normalized_key = HopSession.visit_key(current_url, hop_method, hop_form_data)
                already_visited = normalized_key in visited_urls

            if already_visited:
                ct_low = last_content_type.lower()
                is_html_or_ad = (
                    _is_ad_interstitial_url(current_url)
                    or "text/html" in ct_low
                    or "xhtml" in ct_low
                )
                err_msg = f"Circular redirect loop detected at {current_url}"
                if current_url != start_url and is_html_or_ad:
                    err_msg = f"Unresolved HTML/ad redirect loop detected at {current_url}"
                    telemetry_bus.record(
                        level="WARN",
                        subsystem="provider:shortlink",
                        message="[SHORTLINK_UNRESOLVED_LOOP] refusing HTML/ad redirect target",
                        context={"start_url": start_url, "loop_url": current_url, "content_type": last_content_type},
                        tier="engine",
                    )
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=current_url,
                    strategy="loop_detected",
                    status="loop_detected",
                    error=err_msg,
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                if current_url != start_url and is_html_or_ad:
                    current_url = start_url
                break

            if active_session is not None:
                active_session.mark_visited(current_url, method=hop_method, form_data=hop_form_data)
            else:
                visited_urls.add(normalized_key)

            # A form step: the one the user clicked, or the next one its answer asked for
            if hop_form_data:
                try:
                    # _fetch already inherits the resolver's session.
                    overrides: dict[str, Any] = {"session": session} if session is not None else {}
                    if last_page_url:
                        overrides["referer"] = last_page_url
                    fetch_res = await self._fetch(current_url, method="POST", post_data=hop_form_data, **overrides)
                    status_code, content_type, headers, body, final_url = fetch_res
                    if status_code >= 400:
                        raise ValueError(f"The mirror form returned HTTP {status_code}. Open the source page to continue.")
                    location = next((v for k, v in headers.items() if k.lower() == "location"), None)
                    dest = (urllib.parse.urljoin(current_url, location) if location and 300 <= status_code < 400
                            else self._extract_post_response_target(body, current_url))
                    page_url = final_url or current_url
                    if not dest and self._detect_captcha(body, page_url, task_id):
                        hops.append(HopResult(hop_index, current_url, page_url, "captcha_failed", captcha_encountered=True,
                                              status="aborted", error="The next page asks for a verification. Open the source page to continue."))
                        if progress_callback:
                            progress_callback(hops[-1])
                        break
                    step = None if dest else continue_form(body, page_url)
                    if step:
                        reader = _FormExtractor()
                        reader.feed(body)
                        if reader.countdown_delay:
                            await asyncio.sleep(reader.countdown_delay)
                        hops.append(HopResult(hop_index, current_url, step[0], "form_step", delay_seconds=float(reader.countdown_delay)))
                        telemetry_bus.record(level="INFO", subsystem="provider:shortlink", tier="engine",
                                             message="[FORM_STEP] the answer holds the next continue form",
                                             context={"hop": hop_index, "url": step[0], "fields": sorted(step[1]),
                                                      "wait_seconds": reader.countdown_delay})
                        if progress_callback:
                            progress_callback(hops[-1])
                        last_page_url = page_url
                        current_url, posting = step
                        continue
                    next_url = dest or (final_url if final_url != current_url else None)
                    if next_url and is_safe_external_url(next_url, current_url):
                        hop = HopResult(
                            hop_number=hop_index,
                            input_url=current_url,
                            output_url=next_url,
                            strategy="safelink_post_extract" if dest else "form_post_submit",
                        )
                        hops.append(hop)
                        if progress_callback:
                            progress_callback(hop)
                        current_url = next_url
                        continue
                    raise ValueError("The mirror form did not return a host link. Open the source page to continue.")
                except Exception as exc:
                    hop = HopResult(
                        hop_number=hop_index,
                        input_url=current_url,
                        output_url=current_url,
                        strategy="form_post_error",
                        status="aborted",
                        error=str(exc),
                    )
                    hops.append(hop)
                    if progress_callback:
                        progress_callback(hop)
                    break

            # Check if current_url is already a final file host or direct media file
            if self._is_terminal_target(current_url):
                break

            # 1. Tier 0: Deep Parameter & Encoding Decoder (Offline < 1ms)
            from .outgoing_links import outgoing_target
            unpacked = outgoing_target(current_url) or self.param_decoder.decode(current_url) or self._extract_embedded_param_url(current_url)
            if unpacked and unpacked != current_url and is_safe_external_url(unpacked):
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=unpacked,
                    strategy="param_extract",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                current_url = unpacked
                continue

            # 2. Tier 1: Native Declarative Bypasser Rules (FastForward / AdsBypasser)
            rule_target = self.rules.match_and_bypass(current_url)
            if rule_target and rule_target != current_url and is_safe_external_url(rule_target):
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=rule_target,
                    strategy="rule_rewrite",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                current_url = rule_target
                continue

            # Specialized API hook (AdShrink / shrink-service prototype API)
            if ("adshnk.com" in current_url or "ashnk.com" in current_url) and not current_url.endswith(".html"):
                dest = await asyncio.to_thread(self.rules.query_adshrink_api, current_url)
                if dest and dest != current_url and is_safe_external_url(dest):
                    hop = HopResult(
                        hop_number=hop_index,
                        input_url=current_url,
                        output_url=dest,
                        strategy="adshrink_api_resolve",
                    )
                    hops.append(hop)
                    if progress_callback:
                        progress_callback(hop)
                    current_url = dest
                    continue

            # 3. Tier 2: Bypass.vip Cloud Fallback
            if self.bypass_vip and self.bypass_vip.enabled and hop_index > 0:
                vip_dest = await asyncio.to_thread(self.bypass_vip.resolve, current_url)
                if vip_dest and vip_dest != current_url and is_safe_external_url(vip_dest):
                    hop = HopResult(
                        hop_number=hop_index,
                        input_url=current_url,
                        output_url=vip_dest,
                        strategy="bypass_vip_cloud",
                    )
                    hops.append(hop)
                    if progress_callback:
                        progress_callback(hop)
                    current_url = vip_dest
                    continue

            # 4. Tier 3: HTTP Fetch & Follow
            try:
                fetch_res = await self._fetch(current_url, referer=last_page_url, session=active_session)
                if len(fetch_res) == 5:
                    status_code, content_type, headers, body, final_url = fetch_res
                else:
                    status_code, content_type, headers, body = fetch_res
                    final_url = current_url
                last_content_type = str(content_type or "")
            except Exception as exc:
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=current_url,
                    strategy="http_fetch_error",
                    status="aborted",
                    error=str(exc),
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                break

            # Handle 3xx Redirect headers or followed redirects
            redirect_header = headers.get("location") or headers.get("Location")
            next_url = None
            if redirect_header:
                next_url = urllib.parse.urljoin(current_url, redirect_header)
            elif final_url and final_url != current_url:
                next_url = final_url

            if next_url and is_cloudflare_utility_url(next_url):
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=next_url,
                    strategy="cloudflare_utility_rejected",
                    status="aborted",
                    error=f"Refused redirect to Cloudflare utility page: {next_url}",
                )
                telemetry_bus.record(
                    level="INFO",
                    subsystem="provider:shortlink",
                    message="[SHORTLINK_CF_UTILITY_REJECTED] refusing redirect to Cloudflare utility URL",
                    context={"start_url": start_url, "url": next_url, "hop": hop_index},
                    tier="engine",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                current_url = start_url
                break
            if next_url and next_url != current_url and is_safe_external_url(next_url, current_url):
                parsed_next = urllib.parse.urlsplit(next_url)
                if ("drive.google.com" in (parsed_next.hostname or "")) and ("tab=" in parsed_next.query or parsed_next.path in {"", "/"}):
                    break
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=next_url,
                    strategy="http_redirect",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                last_page_url = current_url
                current_url = next_url
                continue

            # Check if content is non-HTML (e.g. binary download began directly)
            _ct_low = content_type.lower()
            if _ct_low and "text/html" not in _ct_low and "text/plain" not in _ct_low and "xhtml" not in _ct_low:
                # Direct media file reached
                break

            # Sent back to the front page or to where the link was: nothing there belongs to this link.
            from .outgoing_links import led_back
            if source_url and (reason := led_back(start_url, current_url, source_url)):
                telemetry_bus.record(level="INFO", subsystem="provider:shortlink", tier="engine",
                                     message="[SHORTLINK_LED_BACK] " + reason, context={"start_url": start_url, "url": current_url, "hop": hop_index})
                hops.append(HopResult(hop_index, current_url, current_url, "led_back", status="aborted", error=reason))
                if progress_callback:
                    progress_callback(hops[-1])
                break

            # A file host's own page: its buttons, wait and check are for a browser (page_visit).
            if download_form(body, current_url):
                self._file_host_page(hops, hop_index, current_url, progress_callback)
                break

            # 3. Strategy: Check for Anti-Bot CAPTCHA Challenge in HTML
            captcha_challenge = self._detect_captcha(body, current_url, task_id)
            if captcha_challenge and not allow_captcha:
                telemetry_bus.record(level="INFO", subsystem="provider:shortlink", tier="engine",
                                     message="Explore automatic CAPTCHA solving disabled", context={"hop": hop_index})
                hops.append(HopResult(hop_index, current_url, current_url, "captcha_failed",
                                      captcha_encountered=True, status="aborted", error="Manual verification required"))
                break
            if captcha_challenge and self.captcha_manager:
                logger.info("Shortlink hop %d hit CAPTCHA [%s]", hop_index, captcha_challenge.captcha_type)
                # Check if FlareSolverr is active and capable of bypassing this challenge
                if self.flaresolverr and self.flaresolverr.is_available():
                    logger.info("Shortlink hop %d routing through FlareSolverr", hop_index)
                    flare_res = await self.flaresolverr.resolve(current_url)
                    if flare_res.status == "ok" and flare_res.url and flare_res.url != current_url:
                        hop = HopResult(
                            hop_number=hop_index,
                            input_url=current_url,
                            output_url=flare_res.url,
                            strategy="flaresolverr_bypass",
                            captcha_encountered=True,
                        )
                        hops.append(hop)
                        if progress_callback:
                            progress_callback(hop)
                        current_url = flare_res.url
                        continue
                try:
                    solution = await self.captcha_manager.request_solution(captcha_challenge)
                    opened = self._page_behind_check(body, current_url, solution)
                    if opened:
                        if verifier := getattr(self.captcha_manager, "verifier", None):
                            verifier.accept(captcha_challenge.id, "the page behind the check opened")
                        hops.append(HopResult(hop_index, current_url, opened[0], "captcha_solved", captcha_encountered=True))
                        if progress_callback:
                            progress_callback(hops[-1])
                        current_url, body = opened
                        last_page_url, behind_check = current_url, True
                        if active_session is not None:
                            active_session.mark_visited(current_url)
                        else:
                            visited_urls.add(HopSession.visit_key(current_url, "GET", None))
                        if self._is_terminal_target(current_url) or _check_plugin_handoff(current_url, hop_index) is not None:
                            break
                        raise _PageOpened
                    token = solution.get("token") or solution.get("text") or ""
                    # Submit token back to page/form
                    next_url = await self._submit_captcha_token(current_url, body, token, active_session)
                    # The page moving on is the site's acceptance; staying put is a rejection.
                    verifier = getattr(self.captcha_manager, "verifier", None)
                    if verifier is not None:
                        if next_url and next_url != current_url:
                            verifier.accept(captcha_challenge.id, "the shortlink moved past the challenge")
                        else:
                            verifier.reject(captcha_challenge.id, "the shortlink stayed on the challenge page")
                    hop = HopResult(
                        hop_number=hop_index,
                        input_url=current_url,
                        output_url=next_url,
                        strategy="captcha_solved",
                        captcha_encountered=True,
                    )
                    hops.append(hop)
                    if progress_callback:
                        progress_callback(hop)
                    current_url = next_url
                    continue
                except _PageOpened:
                    if download_form(body, current_url):
                        self._file_host_page(hops, hop_index, current_url, progress_callback)
                        break
                    if self._detect_captcha(body, current_url, task_id):
                        # It has a check of its own, which only its buttons lead up to.
                        hops.append(HopResult(hop_index, current_url, current_url, "page_needs_press"))
                        if progress_callback:
                            progress_callback(hops[-1])
                        break
                except Exception as cap_err:
                    hop = HopResult(
                        hop_number=hop_index,
                        input_url=current_url,
                        output_url=current_url,
                        strategy="captcha_failed",
                        status="aborted",
                        error=f"CAPTCHA required: {cap_err}",
                    )
                    hops.append(hop)
                    if progress_callback:
                        progress_callback(hop)
                    break

            # 4. Strategy: Check for Countdown Delay in Intermediate Page
            form_parser = _FormExtractor()
            form_parser.feed(body)
            delay = min(form_parser.countdown_delay, 15)
            if delay > 0:
                logger.info("Shortlink hop %d requires %d seconds delay", hop_index, delay)
                await asyncio.sleep(delay)

            # 5. Strategy: Campaign JSON State Parser (Rekonise / FastForward) & BlueMediaFiles Decoder
            rekonise_target = self.rules.parse_rekonise_campaign(body, current_url)
            if rekonise_target and rekonise_target != current_url and is_safe_external_url(rekonise_target):
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=rekonise_target,
                    strategy="campaign_state_extract",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                last_page_url = current_url
                current_url = rekonise_target
                continue

            bluemedia_target = self.rules.decode_bluemediafiles(body, current_url)
            if bluemedia_target and bluemedia_target != current_url and is_safe_external_url(bluemedia_target):
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=bluemedia_target,
                    strategy="bluemediafiles_token_decode",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                last_page_url = current_url
                current_url = bluemedia_target
                continue

            # A full release article has unrelated outbound navigation. Return
            # its URL to Explore so the next step uses the ranked DOM.
            from .explore_intent import is_release_page
            from .explore_listing import installer_links
            if is_release_page(current_url) or installer_links(body, current_url):
                telemetry_bus.record(level="INFO", subsystem="provider:shortlink",
                                     message="[SHORTLINK_RELEASE_PAGE]", context={"hop": hop_index})
                break

            # 6. Strategy: Target Link or Meta-Refresh Parser
            target_parser = _TargetParser()
            target_parser.feed(body)
            candidate_links = [
                urllib.parse.urljoin(current_url, v) for v in target_parser.values if is_safe_external_url(urllib.parse.urljoin(current_url, v))
            ]

            next_candidate = self._choose_best_target(ways_on(body, current_url, candidate_links, _KNOWN_STORAGE_HOSTS), current_url)
            scripted = None if next_candidate else scripted_target(body)
            if scripted and is_safe_external_url(scripted):
                next_candidate = scripted
            if method.upper() == "POST" and answers_with_choices(body, current_url, next_candidate):
                break
            if next_candidate and next_candidate != current_url:
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=next_candidate,
                    strategy="scripted_redirect" if scripted else "meta_refresh" if delay > 0 else "html_extract",
                    delay_seconds=float(delay),
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                current_url = next_candidate
                continue

            if behind_check and not _is_ad_interstitial_url(current_url):
                hops.append(HopResult(hop_index, current_url, current_url, "page_needs_press"))
                if progress_callback:
                    progress_callback(hops[-1])
                break

            # No further intermediate links found in HTML; guard ad/HTML landing pages honestly.
            if current_url != start_url and _is_ad_interstitial_url(current_url):
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=start_url,
                    strategy="ad_interstitial_rejected",
                    status="aborted",
                    error=f"Rejected ad/tablink interstitial redirect at {current_url}",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
                current_url = start_url
            elif (
                hop_index == 1
                and ("text/html" in _ct_low or "xhtml" in _ct_low)
                and _XFILESHARING_FILE_PATH_RE.match(urllib.parse.urlsplit(current_url).path or "")
            ):
                hop = HopResult(
                    hop_number=hop_index,
                    input_url=current_url,
                    output_url=current_url,
                    strategy="html_landing_page",
                    status="aborted",
                    error=f"URL returned an HTML page instead of a direct file: {current_url}",
                )
                hops.append(hop)
                if progress_callback:
                    progress_callback(hop)
            break

        if not hops or hops[-1].strategy != "plugin_handoff":
            _check_plugin_handoff(current_url, len(hops) + 1)

        telemetry_bus.record(
            level="INFO",
            subsystem="provider:shortlink",
            message=f"Shortlink resolution chain completed in {len(hops)} hops: {current_url}",
            context={"start_url": start_url, "final_url": current_url, "hops_count": len(hops)},
        )
        return current_url, hops


    @staticmethod
    def _file_host_page(hops: list[HopResult], hop_index: int, url: str,
                        progress_callback: Callable[[HopResult], None] | None) -> None:
        telemetry_bus.record(level="INFO", subsystem="provider:shortlink", tier="engine",
                             message="[SHORTLINK_FILE_HOST_PAGE] the page has a download form to press through",
                             context={"hop": hop_index, "url": url})
        hops.append(HopResult(hop_index, url, url, "page_needs_press"))
        if progress_callback:
            progress_callback(hops[-1])

    def _extract_embedded_param_url(self, url: str) -> str | None:
        """Extracts nested target URLs inside query string parameters or base64 tokens."""
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)

        # A shortener's quick link writes its destination out in full: ouo.io/qs/<id>?s=https://...
        openly = params.get("s", [""])[0]
        if openly.startswith(("http://", "https://")):
            if self._shortlink_catalog is None:
                self._shortlink_catalog = load_catalog()
            if is_catalogued(url, self._shortlink_catalog):
                return openly

        for key in ("url", "dest", "destination", "target", "redirect", "r", "u", "link", "go", "to", "v"):
            if key in params:
                val = params[key][0]
                if val.startswith(("http://", "https://")):
                    return val
                # Check base64 encoded URL
                try:
                    padded = val + "=" * (-len(val) % 4)
                    decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
                    if decoded.startswith(("http://", "https://")):
                        return decoded
                except Exception:
                    pass
        return None

    def _detect_captcha(self, html_text: str, page_url: str, task_id: str | None) -> CaptchaChallenge | None:
        """Inspects HTML for Turnstile, reCAPTCHA, or hCaptcha widgets."""
        # Cloudflare Turnstile / Bot Challenge Page
        # A widget or a full-page check, not a mere mention of Cloudflare's address such as a dns-prefetch hint.
        from .page_state_detector import CLOUDFLARE_CHALLENGE, TURNSTILE_WIDGET
        if TURNSTILE_WIDGET.search(html_text) or CLOUDFLARE_CHALLENGE.search(html_text):
            m = re.search(r'data-sitekey=["\']([^"\']+)["\']', html_text)
            site_key = m.group(1) if m else "cloudflare_managed"
            return CaptchaChallenge(
                task_id=task_id,
                provider_id=urllib.parse.urlsplit(page_url).hostname or "cloudflare",
                captcha_type=CaptchaType.TURNSTILE,
                params={"site_key": site_key, "page_url": page_url},
            )

        # Google reCAPTCHA
        if "g-recaptcha" in html_text or "google.com/recaptcha" in html_text:
            m = re.search(r'data-sitekey=["\']([^"\']+)["\']', html_text)
            if m:
                return CaptchaChallenge(
                    task_id=task_id,
                    provider_id=urllib.parse.urlsplit(page_url).hostname or "google",
                    captcha_type=CaptchaType.RECAPTCHA_V2,
                    params={"site_key": m.group(1), "page_url": page_url},
                )

        # hCaptcha
        if "h-captcha" in html_text or "hcaptcha.com" in html_text:
            m = re.search(r'data-sitekey=["\']([^"\']+)["\']', html_text)
            if m:
                return CaptchaChallenge(
                    task_id=task_id,
                    provider_id=urllib.parse.urlsplit(page_url).hostname or "hcaptcha",
                    captcha_type=CaptchaType.HCAPTCHA,
                    params={"site_key": m.group(1), "page_url": page_url},
                )

        return None

    @staticmethod
    def _page_behind_check(check_html: str, check_url: str, solution: dict[str, Any]) -> tuple[str, str] | None:
        """The page the solving browser reached, when a full-page check gave way to an ordinary page.

        Judged by content: the address usually stays the same."""
        from .media_hydrator import get_cached_solved_html
        from .page_state_detector import CLOUDFLARE_CHALLENGE
        if not CLOUDFLARE_CHALLENGE.search(check_html) or not solution.get("page_url"):
            return None  # a widget inside a page wants its answer submitted
        page = get_cached_solved_html(check_url) or ""
        if not page or CLOUDFLARE_CHALLENGE.search(page):
            return None
        from .button_follower import _strip_cf_challenge_params
        return _strip_cf_challenge_params(str(solution["page_url"])), page

    async def _submit_captcha_token(self, page_url: str, html_text: str, token: str, session: HopSession | None = None) -> str:
        """Posts completed CAPTCHA token to form action on page."""
        form_parser = _FormExtractor()
        form_parser.feed(checked_form(html_text))

        if form_parser.forms:
            form = form_parser.forms[0]
            action = urllib.parse.urljoin(page_url, form.get("action", ""))
            data = dict(form.get("inputs", {}))
            # Standard token fields
            data["cf-turnstile-response"] = token
            data["g-recaptcha-response"] = token
            data["h-captcha-response"] = token

            encoded = urllib.parse.urlencode(data).encode("utf-8")
            req = urllib.request.Request(
                action,
                data=encoded,
                headers={"User-Agent": self.user_agent, "Referer": page_url, **(session.headers_for(action, referer=page_url) if session else {}),
                         "Content-Type": "application/x-www-form-urlencoded"},
            )
            with route_http.urlopen(req, timeout=self.request_timeout) as resp:
                from .challenge_classifier import observe_received_response
                observe_received_response(
                    source="shortlink.token_post", status=getattr(resp, "status", 200),
                    headers=dict(resp.headers), final_url=resp.geturl() or action,
                )
                if session is not None:
                    session.record_response(resp.geturl() or action, resp.headers)
                return resp.geturl()

        return page_url

    def _choose_best_target(self, candidate_links: list[str], current_url: str) -> str | None:
        """Picks the candidate link most likely to be the destination file host."""
        curr_host = (urllib.parse.urlsplit(current_url).hostname or "").lower()

        pool = [
            link for link in candidate_links
            if not is_navigation_noise(link)
            and not _is_ad_interstitial_url(link)
            and not is_cloudflare_utility_url(link)
            and urllib.parse.urldefrag(link).url != urllib.parse.urldefrag(current_url).url
        ]
        if len(pool) != len(candidate_links) or not pool:
            telemetry_bus.record(level="DEBUG", subsystem="provider:shortlink",
                                 message="[SHORTLINK_FILTER] navigation or self links",
                                 context={"host": curr_host, "total": len(candidate_links), "eligible": len(pool)})
        if not pool:
            return None

        def priority(link: str) -> int:
            parsed = urllib.parse.urlsplit(link)
            host = (parsed.hostname or "").lower()
            if parsed.path.lower().endswith(tuple(_DIRECT_FILE_EXTENSIONS)):
                return 4
            if any(host == h or host.endswith("." + h) for h in _KNOWN_STORAGE_HOSTS):
                return 3
            if host.removeprefix("www.") == curr_host.removeprefix("www."):
                return 2 if is_download_step(parsed.path) else 0
            return 1

        return max(pool, key=priority)

    def _is_terminal_target(self, url: str) -> bool:
        """Checks if URL is already a terminal file hosting site or direct file."""
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        if host in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}:
            return True
        if _host_matches_any(host, _KNOWN_STORAGE_HOSTS | _SOCIAL_MEDIA_HOSTS):
            return True
        if host.startswith(("dl.", "cdn.", "storage.", "direct.", "downloads.")):
            return True
        from .extractor_index import lookup_url
        ext_match = lookup_url(url)
        if ext_match.get("ytdlp") or (
            ext_match.get("gallerydl") and ext_match.get("matched_host") != "blogspot.com"
        ):
            return True
        path = parsed.path.lower()
        if any(path.endswith(ext) for ext in _DIRECT_FILE_EXTENSIONS):
            if _XFILESHARING_FILE_PATH_RE.match(path):
                return False
            return True
        query = parsed.query.lower()
        if any(ext in query for ext in _DIRECT_FILE_EXTENSIONS):
            from .outgoing_links import outgoing_target
            if outgoing_target(url):
                return False
            return self._wrapped_file_host_link(url) is None
        return False

    def _wrapped_file_host_link(self, url: str) -> str | None:
        """File-host link carried by a known shortlink whose query only looks like a file.

        Link wrappers often repeat the release title (``&s=Game.rar``). Ordinary downloads may also
        carry return, login or proxy addresses, so only a catalogued shortlink host that points to a
        known file host on another site is unwrapped.
        """
        if self._shortlink_catalog is None:
            self._shortlink_catalog = load_catalog()
        if not is_catalogued(url, self._shortlink_catalog):
            return None
        target = self.param_decoder.decode(url)
        target_host = (urllib.parse.urlsplit(target).hostname or "").lower() if target else ""
        own_host = (urllib.parse.urlsplit(url).hostname or "").lower()
        reason = ("no_embedded_link" if not target_host else "same_host" if target_host == own_host
                  else "" if _host_matches_any(target_host, _KNOWN_STORAGE_HOSTS) else "unknown_file_host")
        telemetry_bus.record(
            level="INFO",
            subsystem="provider:shortlink",
            message="[SHORTLINK_QUERY_FILENAME] " + (f"kept as a file: {reason}" if reason else "unwrapping the embedded link"),
            context={"url": url, "embedded_host": target_host, "reason": reason or "known_file_host"},
            tier="engine",
        )
        return None if reason else target

    async def _fetch(self, url: str, method: str = "GET", post_data: dict[str, str] | None = None,
                     referer: str | None = None, session: HopSession | None = None) -> tuple[int, str, dict[str, str], str, str]:
        active_session = session if session is not None else self.session
        if self.http_fetcher:
            res = self.http_fetcher(url)
            if len(res) == 4:
                out = (res[0], res[1], res[2], res[3], url)
            else:
                out = res
            if active_session is not None:
                active_session.record_response(out[4] or url, out[2])
            return out

        def _do_fetch() -> tuple[int, str, dict[str, str], str, str]:
            from . import http_client
            if active_session is not None:
                headers = active_session.headers_for(url, referer=referer)
            else:
                cached_clearance = http_client.clearance_cache.get_clearance(url)
                effective_ua = (cached_clearance.user_agent if cached_clearance and cached_clearance.user_agent else self.user_agent)
                headers = {"User-Agent": effective_ua}
                if referer and (allowed := route_http.source_referer(referer, url)):
                    headers["Referer"] = allowed
            if method.upper() == "POST" and post_data is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                parsed = urllib.parse.urlsplit(url)
                if parsed.scheme and parsed.netloc:
                    headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
                    headers.setdefault("Referer", f"{parsed.scheme}://{parsed.netloc}/")

            try:
                resp = http_client.request(
                    method=method.upper(),
                    url=url,
                    data=post_data,
                    headers=headers,
                    timeout=self.request_timeout,
                    allow_redirects=False,
                    stream=True,
                )
                resp_headers = {k: v for k, v in resp.headers.items()}
                final_resp_url = resp.geturl()
                if active_session is not None:
                    active_session.record_response(final_resp_url or url, resp.headers)
                headers_lower = {k.lower(): v for k, v in resp_headers.items()}
                content_type = headers_lower.get("content-type", "").lower()
                cd = headers_lower.get("content-disposition", "").lower()

                if 300 <= resp.status < 400 and headers_lower.get("location"):
                    if hasattr(resp, "close"):
                        resp.close()
                    return resp.status, content_type, resp_headers, "", final_resp_url

                # If server returned an attachment or a binary stream, this is a DIRECT FILE,
                # NOT an HTML shortener redirect page! Close stream immediately and return.
                is_binary = (
                    "attachment" in cd
                    or any(t in content_type for t in ("application/octet-stream", "application/x-", "application/zip", "video/", "audio/"))
                )
                if is_binary:
                    if hasattr(resp, "close"):
                        resp.close()
                    return resp.status, content_type, resp_headers, "", final_resp_url

                data = resp.read(1024 * 1024).decode("utf-8", errors="ignore")
                if hasattr(resp, "close"):
                    resp.close()
                return resp.status, content_type, resp_headers, data, final_resp_url
            except Exception as http_err:
                status = getattr(http_err, "code", getattr(http_err, "status", 500))
                return status, "", {}, "", url

        return await asyncio.to_thread(_do_fetch)

    def _extract_post_response_target(self, html_text: str, page_url: str) -> str | None:
        """Extracts destination URL or hidden host tokens from dynamic form/post responses."""
        if not html_text:
            return None

        # Look for input with hidden host or destination token
        for m in re.finditer(r'<input[^>]*name=["\'](?:host|url|destination|link|target)["\'][^>]*value=["\']([^"\']+)["\']', html_text, re.I):
            token = html.unescape(m.group(1).strip())
            decoded = self.param_decoder._try_decode_token(token)
            if decoded and is_safe_external_url(decoded):
                return decoded

        for m in re.finditer(r'<input[^>]*value=["\']([^"\']+)["\'][^>]*name=["\'](?:host|url|destination|link|target)["\']', html_text, re.I):
            token = html.unescape(m.group(1).strip())
            decoded = self.param_decoder._try_decode_token(token)
            if decoded and is_safe_external_url(decoded):
                return decoded

        # A POST may return a file page with a literal URL and matching
        # filename. Never execute page scripts or follow unrelated ad URLs.
        declared = re.search(
            r"""\b(?:var|let|const)\s+DOWNLOAD_URL\s*=\s*["'](https://[^"'\s]+)["']\s*;\s*"""
            r"""(?:var|let|const)\s+FILE_NAME\s*=\s*["']([^"'/]+)["']""", html_text, re.I,
        )
        if declared:
            candidate, filename = declared.groups()
            parsed = urllib.parse.urlsplit(candidate)
            source_host = (urllib.parse.urlsplit(page_url).hostname or "").removeprefix("www.")
            host = parsed.hostname or ""
            if (source_host and (host == source_host or host.endswith("." + source_host))
                    and urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1]) == filename
                    and filename.lower().endswith(tuple(_DIRECT_FILE_EXTENSIONS))
                    and is_safe_external_url(candidate)):
                return candidate
            telemetry_bus.record(level="DEBUG", subsystem="provider:shortlink",
                                 message="[POST_FILE_REJECTED]", context={"host": host, "reason": "file binding mismatch"})

        form_parser = _FormExtractor()
        form_parser.feed(html_text)
        for form in form_parser.forms:
            inputs = form.get("inputs", {})
            for key in ("host", "url", "dest", "target", "link"):
                if key in inputs:
                    decoded = self.param_decoder._try_decode_token(html.unescape(str(inputs[key])))
                    if decoded and is_safe_external_url(decoded):
                        return decoded

        return None

