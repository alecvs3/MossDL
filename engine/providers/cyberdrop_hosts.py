from __future__ import annotations

import base64
import html
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, ClassVar

logger = logging.getLogger(__name__)

from ..errors import NeedsCaptcha, NeedsUser, ProviderMappedError, ProviderUnavailable
from ..models import ResolvedItem
from .hosted import BROWSER_USER_AGENT, MAX_RESPONSE, HostedProvider, _fetch, _headers, _json, _links, _safe_name, _selected, parse_size, raise_for_host_status, raise_if_checked, response_cookies
from .. import http_client, route_http
from ..server_down import SiteNotAnswering, raise_if_down

# Anti-storm circuit: a browser solve that is immediately rejected by the
# provider must not trigger another solve forever. After
# ``_SOLVE_REJECTION_LIMIT`` rejections within ``_SOLVE_REJECTION_WINDOW``
# seconds the host stops solving and surfaces a manual/backoff path instead.
_SOLVE_REJECTION_LIMIT = 8
_SOLVE_REJECTION_WINDOW = 600.0
_solve_rejections: dict[str, list[float]] = {}
_solve_rejections_lock = threading.Lock()


def _solve_backoff_active(host: str) -> bool:
    now = time.time()
    with _solve_rejections_lock:
        stamps = [s for s in _solve_rejections.get(host, []) if now - s < _SOLVE_REJECTION_WINDOW]
        _solve_rejections[host] = stamps
        return len(stamps) >= _SOLVE_REJECTION_LIMIT


def _note_solve_rejection(host: str) -> int:
    with _solve_rejections_lock:
        stamps = _solve_rejections.setdefault(host, [])
        stamps.append(time.time())
        return len(stamps)


def _post(url: str, data: dict[str, Any] | None = None, json_body: dict[str, Any] | None = None,
          headers: dict[str, str] | None = None, secrets: dict[str, Any] | None = None,
          timeout: float = 20.0) -> tuple[bytes, str, Any]:
    from .. import http_client
    req_headers = _headers(secrets)
    if headers:
        req_headers.update(headers)
    try:
        response = http_client.post(url, data=data, json_data=json_body, headers=req_headers, timeout=timeout)
        raise_if_checked(response, url)
        if response.status in {401, 403}:
            raise ProviderMappedError("provider authentication or access was rejected", "authentication_required", response.status)
        if response.status == 404:
            raise ProviderMappedError("provider item was not found", "not_found", response.status)
        if response.status >= 400:
            raise ProviderUnavailable(f"provider request failed with HTTP {response.status}")
        res_body = response.read(16 * 1024 * 1024 + 1)
        return res_body, response.geturl() or url, response.headers
    except (NeedsUser, ProviderUnavailable):
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"provider request failed: {exc}") from exc


def _post_json(url: str, data: dict[str, Any] | None = None, json_body: dict[str, Any] | None = None,
               headers: dict[str, str] | None = None, secrets: dict[str, Any] | None = None,
               timeout: float = 20.0) -> dict[str, Any]:
    body, _, _ = _post(url, data=data, json_body=json_body, headers=headers, secrets=secrets, timeout=timeout)
    try:
        val = json.loads(body.decode("utf-8", "replace"))
        return val if isinstance(val, dict) else {"data": val}
    except Exception as exc:
        raise ProviderUnavailable("provider returned invalid JSON") from exc


OFFLINE_PATTERN = re.compile(
    r"(?i)(?:(?:file\s+(?:not\s+found|was\s+deleted|has\s+been\s+deleted|has\s+been\s+removed|is\s+no\s+longer\s+available|does\s+not\s+exist|expired|has\s+expired|unavailable))|"
    r"(?:could\s+not\s+be\s+found|no\s+such\s+file|link\s+(?:is\s+)?dead|download\s+not\s+found)|"
    r"(?:(?:file\s+)?deleted\s+by\s+(?:administration|its\s+owner|the\s+owner))|"
    r"(?:(?:file\s+)?removed\s+due\s+to\s+copyright|(?:file\s+)?removed\s+by\s+dmca))"
)
MAINTENANCE_PATTERN = re.compile(
    r"(?i)(?:this\s+server\s+is\s+in\s+maintenance\s+mode|"
    r"server\s+is\s+(?:currently\s+)?(?:under|in)\s+maintenance|"
    r"temporarily\s+unavailable\s+due\s+to\s+maintenance)"
)


def assert_file_online(text: str, host_label: str = "Host") -> None:
    # Strip HTML tags/scripts/links so footer menus like "Report abuse / DMCA" or "Terms" don't trigger false positives
    cleaned = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<style[^>]*>.*?</style>", " ", cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<a\b[^>]*>.*?</a>", " ", cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    if OFFLINE_PATTERN.search(cleaned):
        raise ProviderMappedError(f"{host_label}: File not found or deleted on host", "not_found", 404)
    if MAINTENANCE_PATTERN.search(cleaned):
        raise ProviderMappedError(f"{host_label}: Server is in maintenance mode — try again in a few minutes", "transient_network", 503)


# ---------------------------------------------------------------------------

# 1. Vikingfile (vikingfile.com, vik1ngfile.site)
# ---------------------------------------------------------------------------
class VikingfileProvider(HostedProvider):
    id, hosts = "vikingfile", ("vikingfile.com", "vik1ngfile.site")

    @staticmethod
    def _shown(text: str) -> tuple[str, str]:
        """The name and size on the file's page; either may be empty."""
        name = re.search(r'id=["\']filename["\'][^>]*>([^<]+)<', text)
        size = re.search(r'id=["\']size["\'][^>]*>([^<]+)<', text)
        return html.unescape(name[1]).strip() if name else "", size[1].strip() if size else ""

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        file_id = [p for p in urllib.parse.urlsplit(url).path.split("/") if p][-1]
        name, size = cls._shown(_fetch(f"https://vikingfile.com/f/{file_id}", secrets)[0].decode("utf-8", "replace"))
        if not name:
            raise ProviderUnavailable("VikingFile's page does not show a file name")
        return [cls._item(url, file_id, name, None, parse_size(size), metadata={"type": "file"})]

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        secrets = secrets or {}
        parsed = urllib.parse.urlsplit(url)
        path_parts = [p for p in parsed.path.split("/") if p]
        if not path_parts:
            raise ProviderUnavailable("Invalid Vikingfile URL")

        # Direct link already resolved
        if path_parts[0] == "d" or "cloudflarestorage.com" in (parsed.hostname or ""):
            name = path_parts[-1] if path_parts else "download"
            return [cls._item(url, parsed.path, name, url, metadata={"type": "file"})]

        file_id = path_parts[1] if len(path_parts) >= 2 and path_parts[0] == "f" else path_parts[-1]
        body, final, _ = _fetch(f"https://vikingfile.com/f/{file_id}", secrets)
        text = body.decode("utf-8", "replace")

        filename, size_str = cls._shown(text)
        filename = filename or f"viking_{file_id}"

        # Check turnstile token in secrets
        token = secrets.get("turnstile_token") or secrets.get("cf-turnstile-response")
        if not token and isinstance(secrets.get("captcha_solution"), dict):
            sol = secrets["captcha_solution"]
            token = sol.get("token") or sol.get("cf-turnstile-response")
            cand_url = sol.get("link") or sol.get("direct_link") or sol.get("url") or sol.get("direct")
            if cand_url and isinstance(cand_url, str) and (cand_url.startswith("http://") or cand_url.startswith("https://")):
                return [cls._item(url, file_id, filename, cand_url, metadata={"type": "file", "size_str": size_str})]

        if token and (token.startswith("http://") or token.startswith("https://")):
            return [cls._item(url, file_id, filename, token, metadata={"type": "file", "size_str": size_str})]

        if token and token != "flaresolverr_ok":
            for host in ("vik1ngfile.site", "vikingfile.com"):
                try:
                    data = _post_json(f"https://{host}/f/{file_id}",
                                      data={"cf-turnstile-response": token},
                                      headers={"Referer": f"https://{host}/f/{file_id}"},
                                      secrets=secrets)
                    direct = data.get("direct-link") or data.get("link") or data.get("url")
                    if direct:
                        return [cls._item(url, file_id, filename, direct, metadata={"type": "file", "size_str": size_str})]
                except Exception:
                    pass

        # Check if direct link was present in page HTML
        direct_match = re.search(r'href=["\']((https?://[^"\']*(?:cloudflarestorage\.com|/d/)[^"\']+))["\']', text)
        if direct_match:
            return [cls._item(url, file_id, filename, direct_match.group(1), metadata={"type": "file"})]

        sitekey_match = re.search(r"""(?:sitekey|data-sitekey)\s*[:=]\s*['"]([^'"]+)['"]""", text)
        sitekey = sitekey_match.group(1) if sitekey_match else ""

        task_id = secrets.get("task_id")
        pfx = f"[{task_id[:8]}] " if task_id else ""
        t_ctx = {"task_id": task_id} if task_id else {}

        # Attempt automated headless solve before requesting user intervention
        if "challenges.cloudflare.com" in text or "cf-turnstile" in text or "turnstile" in text.lower():
            try:
                from ..browser_solver import solver_daemon
                from ..telemetry import telemetry_bus
                telemetry_bus.record(
                    level="INFO", subsystem="engine:captcha",
                    message=f"{pfx}[CAPTCHA_DETECTED] Cloudflare Turnstile detected on vikingfile.com — solving in background with automated browser...",
                    context={**t_ctx, "file_id": file_id, "url": url, "sitekey": sitekey},
                    tier="engine",
                )
                solve_res = solver_daemon.solve_challenge_sync(
                    f"https://vikingfile.com/f/{file_id}", timeout_seconds=25.0, task_id=task_id,
                )
                raise_if_down(solve_res)
                if solve_res.get("success"):
                    # Priority 1: Direct URL captured via response interception or DOM
                    direct = solve_res.get("direct_url")
                    if direct and isinstance(direct, str) and direct.startswith("http"):
                        dur_s = (solve_res.get("duration_ms") or 0) / 1000.0
                        telemetry_bus.record(
                            level="INFO", subsystem="engine:captcha",
                            message=f"{pfx}[CAPTCHA_BYPASSED] Challenge solved in {dur_s:.1f}s via {solve_res.get('engine')} — direct download link acquired",
                            context={**t_ctx, "direct_url": direct[:120], "engine": solve_res.get("engine"),
                                     "duration_ms": solve_res.get("duration_ms")},
                            tier="engine",
                        )
                        item = cls._item(url, file_id, filename, direct, metadata={"type": "file", "size_str": size_str})
                        if solve_res.get("cookies"):
                            item.cookies = dict(solve_res["cookies"])
                        return [item]

                    # Priority 2: Turnstile token — POST it to get download link
                    auto_token = solve_res.get("turnstile_token")
                    if auto_token:
                        for host in ("vik1ngfile.site", "vikingfile.com"):
                            try:
                                data = _post_json(f"https://{host}/f/{file_id}",
                                                  data={"cf-turnstile-response": auto_token},
                                                  headers={"Referer": f"https://{host}/f/{file_id}"},
                                                  secrets=secrets)
                                direct = data.get("direct-link") or data.get("link") or data.get("url")
                                if direct:
                                    dur_s = (solve_res.get("duration_ms") or 0) / 1000.0
                                    telemetry_bus.record(
                                        level="INFO", subsystem="engine:captcha",
                                        message=f"{pfx}[CAPTCHA_BYPASSED] Challenge solved in {dur_s:.1f}s via {solve_res.get('engine')} (token exchange) — direct link acquired",
                                        context={**t_ctx, "direct_url": direct[:120], "engine": solve_res.get("engine")},
                                        tier="engine",
                                    )
                                    item = cls._item(url, file_id, filename, direct, metadata={"type": "file", "size_str": size_str})
                                    if solve_res.get("cookies"):
                                        item.cookies = dict(solve_res["cookies"])
                                    return [item]
                            except Exception:
                                pass
                else:
                    telemetry_bus.record(
                        level="WARN", subsystem="engine:captcha",
                        message=f"{pfx}[VIKINGFILE_AUTO_FAIL] Automated solver did not resolve: {solve_res.get('error', 'unknown')}",
                        context={**t_ctx, "engine": solve_res.get("engine"), "error": solve_res.get("error")},
                        tier="engine",
                    )
            except SiteNotAnswering:
                raise
            except Exception as e:
                logger.debug("Automated solver on VikingFile failed: %s", e)

        raise NeedsUser("Cloudflare Turnstile verification required for Vikingfile", "turnstile",
                        {"sitekey": sitekey, "site_key": sitekey, "url": f"https://vikingfile.com/f/{file_id}",
                         "page_url": f"https://vikingfile.com/f/{file_id}", "file_id": file_id, "filename": filename,
                         "captcha_type": "turnstile"})


# ---------------------------------------------------------------------------
# 2. Filester (filester.me)
# ---------------------------------------------------------------------------
class FilesterProvider(HostedProvider):
    id, hosts = "filester", ("filester.me",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[0] == "f":
            return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]
        slug = parts[-1] if parts else ""
        data = _post_json("https://filester.me/v2/api/public/download", json_body={"file_slug": slug}, secrets=secrets)
        server = data.get("server", "").rstrip("/")
        file_path = data.get("file", "").lstrip("/")
        token = data.get("token", "")
        if server and file_path and token:
            direct = f"{server}/v2/{file_path}?token={token}&download=true"
            fname = file_path.rsplit("/", 1)[-1]
            return [cls._item(url, slug, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Filester download URL could not be generated")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        items: list[ResolvedItem] = []
        for match in re.finditer(r'class=["\'][^"\']*file-item[^"\']*["\'][^>]*onclick=["\'][^"\']*[\'"]([A-Za-z0-9_-]+)[\'"]', text):
            slug = match.group(1)
            items.append(cls._item(url, slug, f"filester-{slug}", f"https://filester.me/d/{slug}", metadata={"type": "file", "mode": "tree"}))
        for match in re.finditer(r'href=["\'](/f/[^"\']+)["\']', text):
            subpath = match.group(1)
            sf_slug = subpath.rsplit("/", 1)[-1]
            items.append(cls._item(url, f"folder:{sf_slug}", sf_slug, None, metadata={"type": "folder", "mode": "tree"}))
        if not items:
            return cls.resolve(url, secrets)
        return items


# ---------------------------------------------------------------------------
# 3. Koofr (koofr.eu, koofr.net, k00.fr)
# ---------------------------------------------------------------------------
class KoofrProvider(HostedProvider):
    id, hosts = "koofr", ("koofr.eu", "koofr.net", "k00.fr", "app.koofr.net")

    @staticmethod
    def _cid(url: str) -> str:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        return parts[-1] if parts else ""

    @classmethod
    def _enumerate_dir(cls, url: str, cid: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        items: list[ResolvedItem] = []

        def walk(path: str = "/"):
            data = _json(f"https://app.koofr.net/api/v2/public/links/{cid}/files/list?path={urllib.parse.quote(path)}", secrets)
            for file_node in data.get("files", []):
                fname = file_node.get("name", "file")
                is_dir = file_node.get("type") == "dir"
                fpath = f"{path.rstrip('/')}/{fname}"
                if is_dir:
                    items.append(cls._item(url, f"folder:{fpath}", fname, None, metadata={"type": "folder", "mode": "tree"}))
                    walk(fpath)
                else:
                    direct = f"https://app.koofr.net/content/links/{cid}/files/get/{urllib.parse.quote(fname)}?path={urllib.parse.quote(fpath)}&force"
                    item = cls._item(url, fpath, fname, direct, file_node.get("size"), relative=fpath.lstrip("/"),
                                     metadata={"type": "file", "mode": "tree"})
                    item.headers = {"Referer": f"https://app.koofr.net/links/{cid}"}
                    items.append(item)

        try:
            walk("/")
        except Exception:
            pass
        return items

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        cid = cls._cid(url)
        info = _json(f"https://app.koofr.net/api/v2/public/links/{cid}", secrets)
        if info.get("isOnline") is False:
            raise ProviderMappedError("Koofr link is offline or removed", "not_found", 404)
        file_info = info.get("file") if isinstance(info.get("file"), dict) else {}
        node_type = file_info.get("type") or info.get("type")
        if node_type == "file":
            fname = file_info.get("name") or info.get("name") or cid
            size = file_info.get("size") if file_info.get("size") is not None else info.get("size")
            direct = f"https://app.koofr.net/content/links/{cid}/files/get/{urllib.parse.quote(fname)}?path=%2F&force"
            item = cls._item(url, cid, fname, direct, size, metadata={"type": "file"})
            item.headers = {"Referer": f"https://app.koofr.net/links/{cid}"}
            return [item]
        items = [item for item in cls._enumerate_dir(url, cid, secrets) if (item.metadata or {}).get("type") == "file"]
        if items:
            return items
        raise ProviderUnavailable("Koofr link contains no downloadable files")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        cid = cls._cid(url)
        items = cls._enumerate_dir(url, cid, secrets)
        return items or cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 4. Fileditch / TheDitch: the hosts fileditchalbums.st names for FileDitch links
# ---------------------------------------------------------------------------
class FileditchProvider(HostedProvider):
    id, hosts = "fileditch", ("fileditch.com", "fileditchfiles.me", "fileditchfiles.st", "fileditchvids.st",
                              "itsfileditchfiles.st", "theditch.st")
    # The class of the block that holds FileDitch's own "Verifying your browser" page.
    _CHECK = "verifying-overlay"

    @classmethod
    def _open(cls, url: str, secrets: dict[str, Any] | None, asked: str | None) -> tuple[Any, str, dict[str, str]]:
        """GET url as one browser visit: follow its redirects, sending each host back the cookies it set.

        The user's own cookies go only to `asked`, the host of the link they gave."""
        secrets = secrets or {}
        anyone = {key: value for key, value in secrets.items() if key not in {"cookie", "cookies", "cf_clearance", "api_token"}}
        jar: dict[str, dict[str, str]] = {}
        current = url
        for _ in range(6):
            host = urllib.parse.urlsplit(current).hostname or ""
            headers = _headers(secrets if host == asked else anyone)
            headers["User-Agent"] = str(secrets.get("user_agent") or BROWSER_USER_AGENT)
            if jar.get(host):
                sent = [headers.get("Cookie", ""), *(f"{name}={value}" for name, value in jar[host].items())]
                headers["Cookie"] = "; ".join(filter(None, sent))
            try:
                response = http_client.get(current, headers=headers, timeout=float(secrets.get("timeout", 20)),
                                           allow_redirects=False, stream=True)
            except Exception as exc:
                raise ProviderUnavailable(f"provider request failed: {exc}") from exc
            jar.setdefault(host, {}).update(response_cookies(response))
            target = response.headers.get("Location") if response.status in {301, 302, 303, 307, 308} else None
            if not target:
                return response, current, headers
            response.close()
            current = urllib.parse.urljoin(current, target)
        raise ProviderUnavailable("FileDitch redirected too many times")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        secrets = secrets or {}
        page, asked = url, urllib.parse.urlsplit(url).hostname
        # The file address the app's browser got by sitting through the check (engine/fileditch_page.py).
        solved = secrets.get("captcha_solution")
        solved = solved if isinstance(solved, dict) else {}
        link = str(solved.get("direct_url") or "")
        checked = ""  # the page that asked for the check, once `link` is being opened instead of it
        # A short link shows a page whose button holds the file address, which is opened the same way.
        for _ in range(3):
            response, final, sent = cls._open(page, secrets, asked)
            try:
                if checked and response.status >= 400:  # the link no longer works: the page has to be asked again
                    raise cls._check(url, checked)
                raise_if_checked(response, final)
                raise_for_host_status("FileDitch", response.status)
                disposition = response.headers.get("Content-Disposition", "")
                if "text/html" not in response.headers.get("Content-Type", "").lower() or "attachment" in disposition.lower():
                    item = cls._file(url, checked or page, final, response.headers, sent)
                    named = _safe_name(urllib.parse.urlsplit(checked).path)
                    if checked and item.display_name.casefold() != named.casefold():
                        raise cls._refused(url, "another file")
                    return [item]
                if checked:
                    raise cls._refused(url, "a web page")
                body = bytearray()
                for chunk in response.iter_content():
                    body += chunk
                    if len(body) > MAX_RESPONSE:
                        raise ProviderUnavailable("provider response exceeded the safety limit")
            finally:
                response.close()
            text = body.decode("utf-8", "replace")
            if cls._CHECK in text:
                if not link.startswith("https://"):
                    raise cls._check(url, page)
                checked, page, asked = page, link, urllib.parse.urlsplit(link).hostname
                # Only what the browser would send there: the user's cookies for the page's host stay there.
                secrets = {"user_agent": secrets.get("user_agent"), "cookies": solved.get("cookies"),
                           "timeout": secrets.get("timeout", 20)}
                continue
            button = re.search(r'href=["\'](https?://[^"\']+)["\'][^>]*class=["\'][^"\']*btn-main[^"\']*["\']', text) or \
                re.search(r'class=["\'][^"\']*btn-main[^"\']*["\'][^>]*href=["\'](https?://[^"\']+)["\']', text) or \
                re.search(r'id=["\']fd-go["\'][^>]*href=["\'](https?://[^"\']+)["\']', text)
            if not button:
                break
            page = html.unescape(button.group(1))
        raise ProviderUnavailable("Fileditch direct link was not found")

    @classmethod
    def _check(cls, source: str, page: str) -> NeedsCaptcha:
        """Ask the engine to open `page` in its browser, under the user's CAPTCHA settings and browser limits."""
        return NeedsCaptcha("FileDitch checks your browser before it gives this file. Press Solve to let MossDL open "
                            "the page, or open it in Explore. Your own browser is the last resort", "browser_session",
                            {"url": page, "page_url": page, "host": urllib.parse.urlsplit(source).hostname,
                             "reason": "browser_check", "can_show_page": True})

    @staticmethod
    def _refused(url: str, got: str) -> NeedsUser:
        return NeedsUser(f"The link from FileDitch's page led to {got}, so MossDL did not take it. "
                         "Open the page in Explore to try inside MossDL; your own browser is the last resort",
                         "browser_handoff", {"url": url, "reason": "wrong_file", "can_show_page": True})

    @classmethod
    def _file(cls, source: str, page: str, direct: str, headers: Any, sent: dict[str, str]) -> ResolvedItem:
        """The file the server is sending, under its own name and size, with what this visit asked for it with."""
        parts = urllib.parse.urlsplit(direct)
        disposition = headers.get("Content-Disposition", "")
        named = re.search(r"""filename\*=(?:UTF-8'')?([^;]+)""", disposition, re.I) or \
            re.search(r"""filename="?([^";]+)""", disposition, re.I)
        name = named[1].strip(' "') if named else urllib.parse.parse_qs(parts.query).get("f", [parts.path])[-1]
        length = str(headers.get("Content-Length", ""))
        item = cls._item(source, urllib.parse.urlsplit(source).path, name, direct,
                         int(length) if length.isdigit() else None, metadata={"type": "file"})
        item.headers = {"Referer": page, **{key: sent[key] for key in ("User-Agent", "Cookie") if sent.get(key)}}
        return item


# ---------------------------------------------------------------------------
# 5 & 6. YetiShare Base (Iceyfile, Cyberfile)
# ---------------------------------------------------------------------------
class YetiShareBaseProvider(HostedProvider):
    @staticmethod
    def _cookie_header(headers: Any) -> str:
        if headers is None:
            return ""
        raw_cookies: list[str] = []
        if hasattr(headers, "get_all"):
            raw_cookies = headers.get_all("Set-Cookie") or []
        elif hasattr(headers, "items"):
            raw_cookies = [v for k, v in headers.items() if k.lower() == "set-cookie"]
        return "; ".join(c.split(";", 1)[0].strip() for c in raw_cookies if c)

    @classmethod
    def _resolve_file_id(
        cls,
        url: str,
        origin: str,
        file_id: str,
        referer: str,
        cookie_hdr: str,
        secrets: dict[str, Any] | None = None,
    ) -> ResolvedItem | None:
        ajax_headers = {"X-Requested-With": "XMLHttpRequest", "Referer": referer}
        if cookie_hdr:
            ajax_headers["Cookie"] = cookie_hdr
        try:
            data = _post_json(
                f"{origin}/account/ajax/file_details",
                data={"u": str(file_id)},
                headers=ajax_headers,
                secrets=secrets,
            )
        except Exception:
            return None
        details_html = str(data.get("html") or "")
        tok_match = (
            re.search(r"""openUrl\(\s*['"](https?://[^'"]+download_token=[^'"]+)['"]""", details_html, re.I)
            or re.search(r"""(https?://[^"'\s<>\\]+download_token=[^"'\s<>\\]+)""", details_html, re.I)
        )
        if not tok_match:
            return None
        direct = html.unescape(tok_match.group(1)).replace("\\/", "/")
        fname = urllib.parse.unquote(urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]) or f"file-{file_id}"
        item = cls._item(url, str(file_id), fname, direct, metadata={"type": "file"})
        item.headers = {"Referer": referer}
        return item

    @classmethod
    def _load_folder_files(
        cls,
        url: str,
        origin: str,
        node_id: str,
        referer: str,
        cookie_hdr: str,
        secrets: dict[str, Any] | None = None,
    ) -> tuple[list[ResolvedItem], bool]:
        ajax_headers = {"X-Requested-With": "XMLHttpRequest", "Referer": referer}
        if cookie_hdr:
            ajax_headers["Cookie"] = cookie_hdr
        data = _post_json(
            f"{origin}/account/ajax/load_files",
            data={
                "pageType": "folder",
                "nodeId": str(node_id),
                "pageStart": "1",
                "perPage": "0",
                "filterOrderBy": "",
            },
            headers=ajax_headers,
            secrets=secrets,
        )
        folder_html = str(data.get("html") or "")
        fids: list[str] = []
        seen: set[str] = set()
        for pat in (r'fileId=["\']?(\d+)["\']?', r"showFileInformation\((\d+)\)"):
            for m in re.finditer(pat, folder_html, re.I):
                fid = m.group(1)
                if fid not in seen:
                    seen.add(fid)
                    fids.append(fid)
        items: list[ResolvedItem] = []
        for fid in fids:
            resolved = cls._resolve_file_id(url, origin, fid, referer, cookie_hdr, secrets)
            if resolved:
                items.append(resolved)
        is_empty = (
            not items
            and (
                "no-results-wrapper" in folder_html
                or "No files found within this folder" in folder_html
                or bool(re.search(r'id=["\']rspFolderTotalFiles["\'][^>]*value=["\']0["\']', folder_html))
            )
        )
        return items, is_empty

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, headers = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        parsed = urllib.parse.urlsplit(final)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        cookie_hdr = cls._cookie_header(headers)

        # YetiShare folder page: loadImages('folder', '<nodeId>', ...)
        folder_m = re.search(r"""loadImages\(\s*['"]folder['"]\s*,\s*['"]?(\d+)['"]?""", text)
        if folder_m:
            items, is_empty = cls._load_folder_files(url, origin, folder_m.group(1), final, cookie_hdr, secrets)
            if items:
                return items
            if is_empty:
                raise ProviderMappedError(f"{cls.id}: Folder is empty or files were removed", "not_found", 404)

        # YetiShare single file page: showFileInformation(<file_id>)
        fid_m = re.search(r"showFileInformation\((\d+)\)", text)
        if fid_m:
            resolved = cls._resolve_file_id(url, origin, fid_m.group(1), final, cookie_hdr, secrets)
            if resolved:
                return [resolved]

        # Direct download_token link in page
        match = re.search(r'''href=["']([^"']*download_token=[^"']*)["']''', text, re.I)
        if match:
            candidate = urllib.parse.urljoin(final, html.unescape(match.group(1)))
            fname = headers.get_filename() or urllib.parse.urlsplit(candidate).path.rsplit("/", 1)[-1] or "download"
            return [cls._item(url, parsed.path, fname, candidate, metadata={"type": "file"})]

        raise ProviderUnavailable(f"{cls.id} download link could not be located")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, headers = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        parsed = urllib.parse.urlsplit(final)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        cookie_hdr = cls._cookie_header(headers)

        folder_m = re.search(r"""loadImages\(\s*['"]folder['"]\s*,\s*['"]?(\d+)['"]?""", text)
        if folder_m:
            items, is_empty = cls._load_folder_files(url, origin, folder_m.group(1), final, cookie_hdr, secrets)
            if items:
                return items
            if is_empty:
                raise ProviderMappedError(f"{cls.id}: Folder is empty or files were removed", "not_found", 404)

        items: list[ResolvedItem] = []
        for m in re.finditer(r'class=["\'][^"\']*fileItem[^"\']*["\'][^>]*fileid=["\']([^"\']+)["\']', text):
            fid = m.group(1)
            items.append(cls._item(url, fid, f"file-{fid}", None, metadata={"type": "file", "mode": "tree"}))
        return items or cls.resolve(url, secrets)


class IceyfileProvider(YetiShareBaseProvider):
    id, hosts = "iceyfile", ("iceyfile.com",)


class CyberfileProvider(YetiShareBaseProvider):
    id, hosts = "cyberfile", ("cyberfile.me",)


# ---------------------------------------------------------------------------
# 7, 8, 9. Chevereto Base (ImgLike, ImagePond, ImgBB)
# ---------------------------------------------------------------------------
class CheveretoBaseProvider(HostedProvider):
    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        # Check image viewer
        img_match = re.search(r'id=["\']image-viewer["\'][^>]*>.*?<img[^>]+src=["\']([^"\']+)["\']', text, re.DOTALL | re.I) or \
                    re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*id=["\']image-viewer-full["\']', text, re.I) or \
                    re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text, re.I)
        if img_match:
            direct = html.unescape(img_match.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable(f"{cls.id} image link was not found")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        items: list[ResolvedItem] = []
        for m in re.finditer(r'<a[^>]+class=["\'][^"\']*image-container[^"\']*["\'][^>]+href=["\']([^"\']+)["\']', text):
            cand = urllib.parse.urljoin(final, html.unescape(m.group(1)))
            fname = urllib.parse.urlsplit(cand).path.rsplit("/", 1)[-1]
            items.append(cls._item(url, cand, fname, cand, metadata={"type": "file", "mode": "tree"}))
        return items or cls.resolve(url, secrets)


class ImgLikeProvider(CheveretoBaseProvider):
    id, hosts = "imglike", ("imglike.com",)


class ImagePondProvider(CheveretoBaseProvider):
    id, hosts = "imagepond", ("imagepond.net",)


class ImgBBProvider(CheveretoBaseProvider):
    id, hosts = "imgbb", ("imgbb.com", "ibb.co")


# ---------------------------------------------------------------------------
# 10. Catbox & Litterbox (catbox.moe)
# ---------------------------------------------------------------------------
class CatboxProvider(HostedProvider):
    id, hosts = "catbox", ("catbox.moe", "litter.catbox.moe", "files.catbox.moe", "fatbox.moe")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        fname = parsed.path.rsplit("/", 1)[-1] or "catbox-download"
        return [cls._item(url, parsed.path, fname, url, metadata={"type": "file"})]


# ---------------------------------------------------------------------------
# 11. Upload.ee (upload.ee)
# ---------------------------------------------------------------------------
class UploadEEProvider(HostedProvider):
    id, hosts = "upload_ee", ("upload.ee", "www.upload.ee")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        dl = re.search(r'id=["\']d_l["\'][^>]*href=["\']([^"\']+)["\']', text) or \
             re.search(r'href=["\']([^"\']+)["\'][^>]*id=["\']d_l["\']', text)
        if dl:
            direct = html.unescape(dl.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Upload.ee download link not found")


# ---------------------------------------------------------------------------
# 12. Bunkr (bunkr.cr, bunkr.site, bunkr.ph, bunkr.is, etc.)
# ---------------------------------------------------------------------------
class BunkrProvider(HostedProvider):
    id = "bunkr"
    hosts = ("bunkr.cr", "bunkr.site", "bunkr.ph", "bunkr.is", "bunkr.black", "bunkr.media", "bunkr.red", "bunkr.ws")

    @classmethod
    def _resolve_bunkr_file_id(
        cls,
        file_id: str,
        dl_host: str = "dl.bunkr.cr",
        secrets: dict[str, Any] | None = None,
    ) -> tuple[str, str | None] | None:
        try:
            meta = _post_json(
                f"https://{dl_host}/api/_001_v2",
                json_body={"id": str(file_id)},
                headers={"Referer": f"https://{dl_host}/file/{file_id}", "Origin": f"https://{dl_host}"},
                secrets=secrets,
            )
        except Exception:
            return None

        if meta.get("mediafiles") and meta.get("path"):
            raw = str(meta["mediafiles"]).rstrip("/") + "/" + str(meta["path"]).lstrip("/")
            p = urllib.parse.urlsplit(raw)
            decoded_path = urllib.parse.unquote(p.path)
            sign_url = "https://glb-apisign.cdn.cr/sign?path=" + urllib.parse.quote(decoded_path, safe="")
            sig = _json(sign_url, secrets)
            token = sig.get("token")
            ex = sig.get("ex")
            if token and ex is not None:
                qs = urllib.parse.parse_qsl(p.query)
                original = meta.get("original")
                if original:
                    qs.append(("n", str(original)))
                qs.append(("token", str(token)))
                qs.append(("ex", str(ex)))
                signed = urllib.parse.urlunsplit((
                    p.scheme,
                    p.netloc,
                    urllib.parse.quote(decoded_path, safe="/"),
                    urllib.parse.urlencode(qs),
                    "",
                ))
                return signed, str(original) if original else None

        if meta.get("encrypted") and meta.get("url") and meta.get("timestamp"):
            key = f"SECRET_KEY_{int(meta['timestamp']) // 3600}".encode("utf-8")
            raw_bytes = base64.b64decode(meta["url"])
            dec = bytes(raw_bytes[i] ^ key[i % len(key)] for i in range(len(raw_bytes))).decode("utf-8")
            p = urllib.parse.urlsplit(dec)
            enc = urllib.parse.urlunsplit((p.scheme, p.netloc, urllib.parse.quote(p.path, safe="/%"), p.query, p.fragment))
            return enc, None
        return None

    @classmethod
    def _resolve_single_file(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")

        dl_link = re.search(r'https?://(dl\.bunkr\.[a-z0-9.-]+)/file/(\d+)', text, re.I)
        fid_attr = re.search(r'data-file-id=["\'](\d+)["\']', text)
        if dl_link or fid_attr:
            dl_host = dl_link.group(1) if dl_link else "dl.bunkr.cr"
            file_id = dl_link.group(2) if dl_link else fid_attr.group(1)
            resolved = cls._resolve_bunkr_file_id(file_id, dl_host, secrets)
            if resolved:
                direct, orig_name = resolved
                fname = orig_name or urllib.parse.unquote(urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]) or f"bunkr-{file_id}"
                item = cls._item(url, str(file_id), fname, direct, metadata={"type": "file"})
                item.headers = {"Referer": f"https://{dl_host}/"}
                return [item]

        dl = re.search(r'href=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*ic-download-01[^"\']*["\']', text) or \
             re.search(r'class=["\'][^"\']*ic-download-01[^"\']*["\'][^>]*href=["\']([^"\']+)["\']', text)
        if dl:
            direct = html.unescape(dl.group(1))
            if direct != "#":
                fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
                return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        # Check video/source
        src = re.search(r'<source[^>]+src=["\']([^"\']+)["\']', text)
        if src:
            direct = html.unescape(src.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Bunkr file download link not found")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if "/a/" in url:
            children = [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]
            resolved_items: list[ResolvedItem] = []
            for child in children:
                cand = child.direct_url or ""
                if cand and re.search(r"/(?:v|f|d|i)/", urllib.parse.urlsplit(cand).path):
                    try:
                        resolved_items.extend(cls._resolve_single_file(cand, secrets))
                        continue
                    except Exception:
                        pass
                resolved_items.append(child)
            if resolved_items:
                return resolved_items
            raise ProviderUnavailable("Bunkr album contains no downloadable files")
        return cls._resolve_single_file(url, secrets)

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        album_match = re.search(r'window\.albumFiles\s*=\s*(\[[^\]]+\]);', text)
        items: list[ResolvedItem] = []
        if album_match:
            try:
                files = json.loads(album_match.group(1))
                for f in files:
                    fname = f.get("name") or "file"
                    furl = f.get("cdn") or f.get("url")
                    items.append(cls._item(url, f.get("id", fname), fname, furl, f.get("size"),
                                           metadata={"type": "file", "mode": "tree"}))
                return items
            except Exception:
                pass
        seen: set[str] = set()
        for m in re.finditer(r'href=["\'](/(?:v|f|d|i)/[^"\']+)["\']', text):
            raw_path = html.unescape(m.group(1))
            child_url = urllib.parse.urljoin(final, raw_path)
            if child_url in seen:
                continue
            seen.add(child_url)
            fname = urllib.parse.unquote(urllib.parse.urlsplit(child_url).path.rsplit("/", 1)[-1])
            items.append(cls._item(url, child_url, fname, child_url, metadata={"type": "file", "mode": "tree"}))
        return items or cls._resolve_single_file(url, secrets)


# ---------------------------------------------------------------------------
# 13. AnonTransfer (anontransfer.com)
# ---------------------------------------------------------------------------
class AnonTransferProvider(HostedProvider):
    id, hosts = "anontransfer", ("anontransfer.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        dl = re.search(r'href=["\']([^"\']*/(?:download|uploads)/[^"\']+)["\']', text, re.I)
        if dl:
            direct = urllib.parse.urljoin(final, html.unescape(dl.group(1)))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("AnonTransfer download link not found")


# ---------------------------------------------------------------------------
# 14. PCloud (pcloud.com, pcloud.link, pc.cd, e.pc.cd, u.pc.cd)
# ---------------------------------------------------------------------------
class PCloudProvider(HostedProvider):
    id, hosts = "pcloud", ("pcloud.com", "pcloud.link", "pc.cd", "e.pc.cd", "u.pc.cd")

    @staticmethod
    def _code(url: str) -> str:
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("code"):
            return qs["code"][0].strip()
        parts = [p for p in parsed.path.split("/") if p]
        if not parts:
            raise ProviderUnavailable("Invalid pCloud URL: missing link code")
        return parts[-1]

    @staticmethod
    def _check_api_error(data: dict[str, Any]) -> None:
        result = data.get("result")
        if result in (None, 0):
            return
        err_msg = str(data.get("error") or f"pCloud API error {result}")
        lower = err_msg.lower()
        if result in {7001, 7002, 7003, 7004, 2009, 2010} or any(
            tok in lower for tok in ("invalid link", "deleted", "not found", "expired", "does not exist")
        ):
            raise ProviderMappedError(f"pCloud: {err_msg}", "not_found", 404)
        if result in {7005, 7006} or any(tok in lower for tok in ("traffic", "quota", "limit")):
            raise ProviderMappedError(f"pCloud: {err_msg}", "quota_exceeded", 509)
        if "password" in lower:
            raise NeedsUser(f"pCloud: {err_msg}", "password")
        raise ProviderUnavailable(f"pCloud API error ({result}): {err_msg}")

    @classmethod
    def _publink_download_url(cls, code: str, fileid: str | int | None = None,
                              secrets: dict[str, Any] | None = None,
                              show_data: dict[str, Any] | None = None) -> str:
        if show_data:
            hosts_list = show_data.get("hosts") or []
            path = show_data.get("path") or ""
            if hosts_list and path:
                return f"https://{hosts_list[0]}{path}"
        api_url = f"https://api.pcloud.com/getpublinkdownload?code={urllib.parse.quote(code, safe='')}"
        if fileid is not None:
            api_url += f"&fileid={urllib.parse.quote(str(fileid), safe='')}"
        dl_data = _json(api_url, secrets)
        cls._check_api_error(dl_data)
        hosts_list = dl_data.get("hosts") or []
        path = dl_data.get("path") or ""
        if hosts_list and path:
            return f"https://{hosts_list[0]}{path}"
        raise ProviderUnavailable("pCloud download link could not be resolved")

    @classmethod
    def _walk_items(cls, url: str, metadata: dict[str, Any]) -> list[ResolvedItem]:
        items: list[ResolvedItem] = []

        def walk(node: dict[str, Any], path_prefix: str = "") -> None:
            is_folder = bool(node.get("isfolder", False))
            name = node.get("name", "item")
            rel = f"{path_prefix}/{name}".strip("/")
            if is_folder:
                items.append(cls._item(url, f"folder:{rel}", name, None, relative=rel,
                                       metadata={"type": "folder", "mode": "tree"}))
                for child in node.get("contents", []) or []:
                    walk(child, rel)
            else:
                raw_fid = node.get("fileid")
                item_id = str(raw_fid) if raw_fid is not None else rel
                meta: dict[str, Any] = {"type": "file", "mode": "tree"}
                if raw_fid is not None:
                    meta["fileid"] = raw_fid
                items.append(cls._item(url, item_id, name, None, node.get("size"), relative=rel, metadata=meta))

        if metadata:
            walk(metadata)
        return items

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        code = cls._code(url)
        data = _json(f"https://api.pcloud.com/showpublink?code={urllib.parse.quote(code, safe='')}", secrets)
        cls._check_api_error(data)
        metadata = data.get("metadata") or {}
        if not metadata:
            raise ProviderUnavailable("pCloud returned no file metadata")
        selected = _selected(secrets)
        if selected is not None and not selected:
            raise NeedsUser("No pCloud files are selected", "file_selection")
        if metadata.get("isfolder"):
            file_items = [item for item in cls._walk_items(url, metadata) if (item.metadata or {}).get("type") == "file"]
            if selected is not None:
                file_items = [item for item in file_items if item.item_id in selected]
            if not file_items:
                if selected is not None:
                    raise NeedsUser("No pCloud files are selected", "file_selection")
                raise ProviderUnavailable("pCloud folder contains no downloadable files")
            for item in file_items:
                fileid = (item.metadata or {}).get("fileid") or item.item_id
                item.direct_url = cls._publink_download_url(code, fileid=fileid, secrets=secrets)
                item.metadata["mode"] = "file"
            return file_items
        if selected is not None and code not in selected and str(metadata.get("fileid", "")) not in selected:
            raise NeedsUser("No pCloud files are selected", "file_selection")
        direct = cls._publink_download_url(code, secrets=secrets, show_data=data)
        fname = metadata.get("name", code)
        item_meta: dict[str, Any] = {"type": "file"}
        if metadata.get("fileid") is not None:
            item_meta["fileid"] = metadata["fileid"]
        return [cls._item(url, code, fname, direct, metadata.get("size"), metadata=item_meta)]

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        code = cls._code(url)
        data = _json(f"https://api.pcloud.com/showpublink?code={urllib.parse.quote(code, safe='')}", secrets)
        cls._check_api_error(data)
        metadata = data.get("metadata") or {}
        if not metadata:
            raise ProviderUnavailable("pCloud returned no metadata")
        items = cls._walk_items(url, metadata)
        return items or cls.resolve(url, secrets)

    @classmethod
    def refresh(cls, item: ResolvedItem | str, reason: str = "",
                secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if isinstance(reason, dict) and secrets is None:
            secrets = reason
            reason = ""
        if isinstance(item, ResolvedItem):
            url = item.source_url
            merged_secrets = dict(secrets or {})
            fileid = (item.metadata or {}).get("fileid") or item.item_id
            if fileid and "selected_item_ids" not in merged_secrets:
                code = cls._code(url)
                if str(fileid) != code:
                    merged_secrets["selected_item_ids"] = [str(fileid)]
            try:
                return cls.resolve(url, merged_secrets)
            except NeedsUser as exc:
                if exc.action == "file_selection" and "selected_item_ids" in merged_secrets and not (secrets or {}).get("selected_item_ids"):
                    return cls.resolve(url, secrets)
                raise
        return cls.resolve(str(item), secrets)


# ---------------------------------------------------------------------------
# 15. OneDrive (1drv.ms, onedrive.live.com)
# ---------------------------------------------------------------------------
class OneDriveProvider(HostedProvider):
    id, hosts = "onedrive", ("1drv.ms", "onedrive.live.com")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        # OneDrive direct download param is &download=1
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query)
        qs["download"] = ["1"]
        direct = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(qs, doseq=True), parsed.fragment))
        name = parsed.path.rsplit("/", 1)[-1] or "onedrive-file"
        return [cls._item(url, parsed.path, name, direct, metadata={"type": "file"})]


# ---------------------------------------------------------------------------
# 16. Dropbox (dropbox.com)
# ---------------------------------------------------------------------------
class DropboxProvider(HostedProvider):
    id, hosts = "dropbox", ("dropbox.com", "www.dropbox.com")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query)
        qs["dl"] = ["1"]
        direct = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(qs, doseq=True), parsed.fragment))
        fname = parsed.path.rsplit("/", 1)[-1] or "dropbox-download"
        meta: dict[str, Any] = {"type": "file"}
        if "/scl/fo/" in parsed.path:
            meta["supports_ranges"] = False
        return [cls._item(url, parsed.path, fname, direct, metadata=meta)]


# ---------------------------------------------------------------------------
# 17. Box (box.com, app.box.com)
# ---------------------------------------------------------------------------
class BoxProvider(HostedProvider):
    id, hosts = "box", ("box.com", "app.box.com")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        dl = re.search(r'href=["\']([^"\']*/shared/static/[^"\']+)["\']', text)
        if dl:
            direct = html.unescape(dl.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]

        psd_match = re.search(r"Box\.postStreamData\s*=\s*(\{.*?\});", text)
        if psd_match:
            try:
                psd = json.loads(psd_match.group(1))
                shared_item = psd.get("/app-api/enduserapp/shared-item") or {}
                shared_name = shared_item.get("sharedName")
                item_id = shared_item.get("itemID")
                item_type = shared_item.get("itemType") or "file"
                if shared_name and item_id and item_type == "file":
                    item_blob = psd.get(f"/app-api/enduserapp/item/f_{item_id}") or {}
                    meta_items = item_blob.get("items") or []
                    meta = meta_items[0] if meta_items and isinstance(meta_items[0], dict) else {}
                    fname = meta.get("name") or f"box_{item_id}"
                    size = meta.get("itemSize")
                    parsed = urllib.parse.urlsplit(final)
                    host = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else "https://app.box.com"
                    direct = (
                        f"{host}/index.php?rm=box_download_shared_file"
                        f"&shared_name={urllib.parse.quote(str(shared_name))}&file_id=f_{item_id}"
                    )
                    item = cls._item(url, f"f_{item_id}", fname, direct, size, metadata={"type": "file"})
                    item.headers = {"Referer": final}
                    return [item]
            except Exception:
                pass
        raise ProviderUnavailable("Box direct download link not found")


# ---------------------------------------------------------------------------
# 18. PostImg (postimg.cc, postimg.org, postimages.org, i.postimg.cc)
# ---------------------------------------------------------------------------
class PostImgProvider(HostedProvider):
    id, hosts = "postimg", ("postimg.cc", "postimg.org", "postimages.org", "i.postimg.cc")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if "i.postimg.cc" in url:
            fname = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
            return [cls._item(url, url, fname, url, metadata={"type": "file"})]
        if "/gallery/" in url:
            return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        dl = re.search(r'id=["\']download["\'][^>]*href=["\']([^"\']+)["\']', text) or \
             re.search(r'href=["\']([^"\']+)["\'][^>]*id=["\']download["\']', text) or \
             re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text)
        if dl:
            direct = html.unescape(dl.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("PostImg image link not found")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        album_id = [p for p in parsed.path.split("/") if p][-1]
        try:
            resp = _post_json("https://postimg.cc/json", data={"action": "list", "album": album_id, "page": 1}, secrets=secrets)
            images = resp.get("images", [])
            items = []
            for img in images:
                link = f"https://postimg.cc/{img[0]}"
                items.append(cls._item(url, img[0], img[0], link, metadata={"type": "file", "mode": "tree"}))
            if items:
                return items
        except Exception:
            pass
        return cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 19. ImgBox (imgbox.com)
# ---------------------------------------------------------------------------
class ImgBoxProvider(HostedProvider):
    id, hosts = "imgbox", ("imgbox.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if "/g/" in url:
            return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'id=["\']img["\'][^>]*src=["\']([^"\']+)["\']', text) or \
            re.search(r'src=["\']([^"\']*(?:images2\.imgbox\.com|imgbox\.com)[^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("ImgBox image not found")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        items = []
        for m in re.finditer(r'href=["\'](/[A-Za-z0-9_-]+)["\'][^>]*>.*?<img', text, re.DOTALL):
            child_url = urllib.parse.urljoin(final, m.group(1))
            fname = child_url.rsplit("/", 1)[-1]
            items.append(cls._item(url, child_url, fname, child_url, metadata={"type": "file", "mode": "tree"}))
        return items or cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 20. ImageBam (imagebam.com)
# ---------------------------------------------------------------------------
class ImageBamProvider(HostedProvider):
    id, hosts = "imagebam", ("imagebam.com",)

    @staticmethod
    def _extract_image(text: str) -> str | None:
        m = (
            re.search(r'<img[^>]+class=["\'][^"\']*main-image[^"\']*["\'][^>]*src=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*main-image[^"\']*["\']', text, re.I)
            or re.search(r'class=["\'][^"\']*main-image[^"\']*["\'][^>]*src=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'content=["\']([^"\']+)["\'][^>]*property=["\']og:image["\']', text, re.I)
        )
        return html.unescape(m.group(1)) if m else None

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        direct = cls._extract_image(text)
        if not direct and any(tok in text for tok in ('data-shown="inter"', "sfw_inter", "nsfw_inter")):
            merged_cookies = dict((secrets or {}).get("cookies") or {})
            merged_cookies.setdefault("sfw_inter", "1")
            merged_cookies.setdefault("nsfw_inter", "1")
            body, final, _ = _fetch(final, {**(secrets or {}), "cookies": merged_cookies, "referer": final})
            text = body.decode("utf-8", "replace")
            direct = cls._extract_image(text)
        if direct:
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "image.jpg"
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]

        # Gallery pages list thumbnails at thumbs<N>.imagebam.com/.../<ID>_t.<ext>
        gallery_items: list[ResolvedItem] = []
        seen: set[str] = set()
        for m in re.finditer(r"https?://thumbs(\d+)\.imagebam\.com/([^\"'\s<>\]\[]+?)_t(\.[A-Za-z0-9]+)", text, re.I):
            full_url = f"https://images{m.group(1)}.imagebam.com/{m.group(2)}{m.group(3)}"
            if full_url in seen:
                continue
            seen.add(full_url)
            fname = urllib.parse.urlsplit(full_url).path.rsplit("/", 1)[-1] or "image.jpg"
            gallery_items.append(cls._item(url, urllib.parse.urlsplit(full_url).path, fname, full_url, metadata={"type": "file"}))
        if gallery_items:
            return gallery_items

        if "Service update" in text and "extended downtime" in text:
            raise ProviderUnavailable("ImageBam is currently experiencing a hosting outage (Service update)")
        raise ProviderUnavailable("ImageBam image not found")


# ---------------------------------------------------------------------------
# 21. Imx.to (imx.to)
# ---------------------------------------------------------------------------
class ImxToProvider(HostedProvider):
    id, hosts = "imx_to", ("imx.to",)

    @staticmethod
    def _extract_image(text: str) -> tuple[str | None, str | None]:
        for pat in (
            r'<img[^>]+class=["\'][^"\']*centred[^"\']*["\'][^>]*src=["\']([^"\']+)["\']',
            r'<img[^>]+src=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*centred[^"\']*["\']',
            r'class=["\'][^"\']*centred[^"\']*["\'][^>]*src=["\']([^"\']+)["\']',
            r'<img[^>]+src=["\'](https?://(?:image|i)\.imx\.to/[^"\']+)["\']',
            r'src=["\']([^"\']*(?:imx\.to/upload|imx\.to/i/)[^"\']+)["\']',
        ):
            m = re.search(pat, text, re.I)
            if m:
                direct = html.unescape(m.group(1))
                alt_m = re.search(r'alt=["\']([^"\']+)["\']', m.group(0), re.I)
                alt_name = html.unescape(alt_m.group(1)).strip() if alt_m else None
                return direct, alt_name
        return None, None

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, resp_headers = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        direct, alt_name = cls._extract_image(text)
        if not direct and ("imgContinue" in text or "imgToken" in text):
            form_data: dict[str, str] = {"imgContinue": "Continue to your image"}
            tok_m = re.search(r'name=["\']imgToken["\'][^>]*value=["\']([^"\']+)["\']', text, re.I)
            if tok_m:
                form_data["imgToken"] = tok_m.group(1)
            if 'name="imgJs"' in text or "name='imgJs'" in text:
                form_data["imgJs"] = ""
            post_headers: dict[str, str] = {"Referer": final}
            cookie_hdr = YetiShareBaseProvider._cookie_header(resp_headers)
            if cookie_hdr:
                post_headers["Cookie"] = cookie_hdr
            post_body, final, _ = _post(final, data=form_data, headers=post_headers, secrets=secrets)
            text = post_body.decode("utf-8", "replace")
            direct, alt_name = cls._extract_image(text)
        if direct:
            fname = (alt_name if alt_name and "." in alt_name else None) or urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "image.jpg"
            item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
            item.headers = {"Referer": final}
            return [item]
        raise ProviderUnavailable("Imx.to image not found")


# ---------------------------------------------------------------------------
# 22. ImageVenue (imagevenue.com)
# ---------------------------------------------------------------------------
class ImageVenueProvider(HostedProvider):
    id, hosts = "imagevenue", ("imagevenue.com",)

    @staticmethod
    def _extract_image(text: str) -> str | None:
        m = (
            re.search(r'<img[^>]+id=["\']main-image["\'][^>]*src=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*id=["\']main-image["\']', text, re.I)
            or re.search(r'id=["\']main-image["\'][^>]*src=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'<img[^>]+data-toggle=["\']full["\'][^>]*src=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*data-toggle=["\']full["\']', text, re.I)
            or re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'content=["\']([^"\']+)["\'][^>]*property=["\']og:image["\']', text, re.I)
        )
        return html.unescape(m.group(1)) if m else None

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, resp_headers = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        direct = cls._extract_image(text)
        if not direct and "Continue to ImageVenue" in text:
            cookie_hdr = YetiShareBaseProvider._cookie_header(resp_headers)
            retry_secrets = {**(secrets or {}), "referer": final}
            if cookie_hdr:
                existing = str(retry_secrets.get("cookie") or "").strip("; ")
                retry_secrets["cookie"] = f"{existing}; {cookie_hdr}" if existing else cookie_hdr
            body, final, _ = _fetch(final, retry_secrets)
            text = body.decode("utf-8", "replace")
            direct = cls._extract_image(text)
        if direct:
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "image.jpg"
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        if "Service update" in text and "extended downtime" in text:
            raise ProviderUnavailable("ImageVenue is currently experiencing a hosting outage (Service update)")
        raise ProviderUnavailable("ImageVenue image not found")


# ---------------------------------------------------------------------------
# 23. PixHost (pixhost.to, pixhost.cc, pixhost.org)
# ---------------------------------------------------------------------------
class PixHostProvider(HostedProvider):
    id, hosts = "pixhost", ("pixhost.to", "pixhost.cc", "pixhost.org")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if "/gallery/" in url:
            return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'id=["\']image["\'][^>]*src=["\']([^"\']+)["\']', text) or \
            re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
            item.headers = {
                "Referer": final,
                "Sec-Fetch-Dest": "image",
                "Sec-Fetch-Mode": "no-cors",
                "Sec-Fetch-Site": "same-site",
            }
            return [item]
        raise ProviderUnavailable("PixHost image not found")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        items = []
        for m in re.finditer(r'href=["\'](https?://[^"\']*(?:pixhost\.(?:to|cc|org))/show/[^"\']+)["\']', text):
            child = html.unescape(m.group(1))
            fname = child.rsplit("/", 1)[-1]
            items.append(cls._item(url, child, fname, child, metadata={"type": "file", "mode": "tree"}))
        return items or cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 24. Imgur (imgur.com, i.imgur.com)
# ---------------------------------------------------------------------------
class ImgurProvider(HostedProvider):
    id, hosts = "imgur", ("imgur.com", "i.imgur.com")
    _HEADERS: ClassVar[dict[str, str]] = {
        "Accept": "image/avif,image/webp,image/png,image/jpeg,video/*,*/*;q=0.8",
        "Referer": "https://imgur.com/",
    }

    @staticmethod
    def _clean_direct_url(candidate: str) -> str:
        parsed = urllib.parse.urlsplit(candidate)
        if (parsed.hostname or "").lower() == "i.imgur.com" and parsed.query:
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            if any(k.lower() == "fbplay" for k, _ in pairs):
                kept = [(k, v) for k, v in pairs if k.lower() != "fbplay"]
                return urllib.parse.urlunsplit(
                    (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(kept), parsed.fragment)
                )
        return candidate

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if "i.imgur.com" in url:
            direct = cls._clean_direct_url(url)
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            item = cls._item(url, url, fname, direct, metadata={"type": "file"})
            item.headers = dict(cls._HEADERS)
            return [item]
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text) or \
            re.search(r'property=["\']og:video["\'][^>]*content=["\']([^"\']+)["\']', text)
        if m:
            direct = cls._clean_direct_url(html.unescape(m.group(1)))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
            item.headers = dict(cls._HEADERS)
            return [item]
        raise ProviderUnavailable("Imgur media not found")


# ---------------------------------------------------------------------------
# 28. Streamable (streamable.com)
# ---------------------------------------------------------------------------
class StreamableProvider(HostedProvider):
    id, hosts = "streamable", ("streamable.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        shortcode = urllib.parse.urlsplit(url).path.strip("/").split("/")[-1]
        data = _json(f"https://api.streamable.com/videos/{shortcode}", secrets)
        files = data.get("files", {})
        mp4_info = files.get("mp4") or files.get("mp4-mobile") or next(iter(files.values()), {}) or {}
        direct = mp4_info.get("url")
        if direct:
            direct = direct.strip()
            if direct.startswith("//"):
                direct = "https:" + direct
            direct = re.sub(r"^(?:https?:)+(?=https?://)", "", direct, flags=re.I)
            fname = data.get("title") or f"{shortcode}.mp4"
            if not fname.endswith(".mp4"):
                fname += ".mp4"
            return [cls._item(url, shortcode, fname, direct, mp4_info.get("size"), metadata={"type": "file"})]
        raise ProviderUnavailable("Streamable direct video URL not found")


# ---------------------------------------------------------------------------
# 30. SendVid (sendvid.com)
# ---------------------------------------------------------------------------
class SendVidProvider(HostedProvider):
    id, hosts = "sendvid", ("sendvid.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'id=["\']video_source["\'][^>]*src=["\']([^"\']+)["\']', text) or \
            re.search(r'property=["\']og:video:url["\'][^>]*content=["\']([^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("SendVid video not found")


# ---------------------------------------------------------------------------
# 32. Whyp.it (whyp.it)
# ---------------------------------------------------------------------------
class WhypItProvider(HostedProvider):
    id, hosts = "whyp_it", ("whyp.it",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        api_candidates: list[str] = []
        if len(parts) >= 2 and parts[0] == "tracks":
            track_ref = parts[1]
            if track_ref.isdigit():
                token = ""
                if len(parts) >= 3 and "-" in parts[2]:
                    token = parts[2].rsplit("-", 1)[-1]
                if token:
                    api_candidates.append(f"https://api.whyp.it/api/tracks/{track_ref}?token={urllib.parse.quote(token)}")
                api_candidates.append(f"https://api.whyp.it/api/tracks/{track_ref}")
            else:
                pub_id = track_ref.rsplit("-", 1)[-1] if "-" in track_ref else track_ref
                api_candidates.append(f"https://api.whyp.it/api/tracks/{urllib.parse.quote(pub_id)}")

        for api_url in api_candidates:
            try:
                data = _json(api_url, secrets)
                track = data.get("track") if isinstance(data.get("track"), dict) else data
                lossless = track.get("lossless_url")
                lossy = track.get("lossy_url") or track.get("audio_url")
                direct = lossless or lossy
                if direct:
                    ext = ""
                    raw_path = urllib.parse.urlsplit(direct).path
                    if "." in raw_path.rsplit("/", 1)[-1]:
                        ext = "." + raw_path.rsplit(".", 1)[-1]
                    title = str(track.get("title") or track.get("slug") or parts[-1]).strip()
                    fname = title if (ext and title.lower().endswith(ext.lower())) else f"{title}{ext}"
                    size = track.get("lossless_size") if lossless else track.get("lossy_size")
                    item = cls._item(url, str(track.get("id") or parts[-1]), fname, direct, size, metadata={"type": "file"})
                    item.headers = {"Referer": "https://whyp.it/", "Origin": "https://whyp.it"}
                    return [item]
            except Exception:
                continue

        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'audio_url\s*[:=]\s*["\']([^"\']+)["\']', text) or \
            re.search(r'<audio[^>]+src=["\']([^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Whyp.it audio track not found")


# ---------------------------------------------------------------------------
# 33. BuzzHeavier (buzzheavier.com)
# ---------------------------------------------------------------------------
class BuzzHeavierProvider(HostedProvider):
    id, hosts = "buzzheavier", ("buzzheavier.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        hx = re.search(r'class=["\'][^"\']*download-btn[^"\']*["\'][^>]*hx-get=["\']([^"\']+)["\']', text)
        if hx:
            hx_url = urllib.parse.urljoin(final, html.unescape(hx.group(1)))
            # The same client as the page: a check passed there is tied to its cookies and browser.
            headers = _headers(secrets)
            answer = http_client.get(hx_url, headers={**headers, "HX-Request": "true", "HX-Current-URL": url, "Referer": url}, timeout=15)
            raise_if_checked(answer, hx_url)
            raise_for_host_status("BuzzHeavier", answer.status)
            redirect = answer.headers.get("hx-redirect") or (answer.geturl() if answer.geturl() != hx_url else "")
            if redirect:
                direct = urllib.parse.urljoin(hx_url, redirect)
                fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "download"
                item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
                if cls.match(direct):  # the file is behind the same check; no other site gets its cookies
                    item.headers = {k: v for k, v in headers.items() if k in {"User-Agent", "Cookie"}}
                return [item]
        raise ProviderUnavailable("BuzzHeavier download link not found")


# ---------------------------------------------------------------------------
# 34. PillowCase (pillowcase.su, pillowcase.zip, pillows.su)
# ---------------------------------------------------------------------------
class PillowCaseProvider(HostedProvider):
    id, hosts = "pillowcase", ("pillowcase.su", "pillowcase.zip", "pillows.su")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        fid = [p for p in parsed.path.split("/") if p][-1]
        direct = f"https://api.pillows.su/api/download/{fid}"
        return [cls._item(url, fid, f"pillowcase-{fid}", direct, metadata={"type": "file"})]


# ---------------------------------------------------------------------------
# 35. Mixdrop (mixdrop.co, mixdrop.to, mixdrop.sx, mixdrop.bz, etc.)
# ---------------------------------------------------------------------------
class MixdropProvider(HostedProvider):
    id, hosts = "mixdrop", ("mixdrop.co", "mixdrop.to", "mixdrop.sx", "mixdrop.bz", "mixdrop.ch", "mixdrop.ag")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'(?:wurl|surl)\s*=\s*["\']([^"\']+)["\']', text) or \
            re.search(r'MDCore\.wurl\s*=\s*["\']([^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            if direct.startswith("//"):
                direct = "https:" + direct
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Mixdrop video link not found")


# ---------------------------------------------------------------------------
# 36. Doodstream (doodstream.com, dood.so, dood.to, dood.la, doods.pro, etc.)
# ---------------------------------------------------------------------------
class DoodstreamProvider(HostedProvider):
    id, hosts = "doodstream", ("doodstream.com", "dood.so", "dood.to", "dood.la", "dood.ws", "dood.sh", "doods.pro")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'/pass_md5/[^"\'\s]+', text)
        if not m:
            iframe_m = re.search(r'<iframe[^>]+src=["\'](/e/[^"\']+)["\']', text, re.I)
            if iframe_m:
                embed_url = urllib.parse.urljoin(final, html.unescape(iframe_m.group(1)))
                body, final, _ = _fetch(embed_url, {**(secrets or {}), "referer": final})
                text = body.decode("utf-8", "replace")
                m = re.search(r'/pass_md5/[^"\'\s]+', text)
        if m:
            pass_path = m.group(0)
            pass_url = urllib.parse.urljoin(final, pass_path)
            pass_body, _, _ = _fetch(pass_url, {**(secrets or {}), "referer": final})
            base_direct = pass_body.decode("utf-8", "replace").strip()
            tok_m = re.search(r'\?token=([^&"\'\s]+)', text)
            token = tok_m.group(1) if tok_m else pass_path.rsplit("/", 1)[-1]
            expiry = int(time.time() * 1000)
            direct = f"{base_direct}{'z' * 10}?token={token}&expiry={expiry}" if token else f"{base_direct}{'z' * 10}"
            parsed_final = urllib.parse.urlsplit(final)
            fname = parsed_final.path.rsplit("/", 1)[-1] or "video.mp4"
            if "." not in fname:
                fname = f"{fname}.mp4"
            item = cls._item(url, parsed_final.path, fname, direct, metadata={"type": "file"})
            item.headers = {"Referer": f"{parsed_final.scheme}://{parsed_final.netloc}/"}
            return [item]
        raise ProviderUnavailable("Doodstream stream link not found")


# ---------------------------------------------------------------------------
# 37. Streamtape (streamtape.com, streamtape.to, streamtape.net)
# ---------------------------------------------------------------------------
class StreamtapeProvider(HostedProvider):
    id, hosts = "streamtape", ("streamtape.com", "streamtape.to", "streamtape.net", "streamta.pe")

    @staticmethod
    def _eval_js_concat(expr: str) -> str | None:
        parts: list[str] = []
        for seg in expr.split("+"):
            seg = seg.strip()
            sm = re.match(r"""^\(?['"]([^'"]*)['"]\)?((?:\.substr(?:ing)?\(\d+(?:\s*,\s*\d+)?\))*)$""", seg)
            if not sm:
                return None
            val = sm.group(1)
            for sub in re.finditer(r"\.substr(?:ing)?\((\d+)(?:\s*,\s*(\d+))?\)", sm.group(2)):
                start = int(sub.group(1))
                end = int(sub.group(2)) if sub.group(2) is not None else None
                val = val[start:end] if end is not None else val[start:]
            parts.append(val)
        return "".join(parts) if parts else None

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        direct: str | None = None

        for elem_id in ("norobotlink", "robotlink"):
            js_m = re.search(
                rf"""document\.getElementById\(['"]{elem_id}['"]\)\.innerHTML\s*=\s*([^;\n]+)""",
                text,
            )
            if js_m:
                evaluated = cls._eval_js_concat(js_m.group(1).strip())
                if evaluated and "get_video" in evaluated:
                    raw = evaluated.lstrip("/")
                    direct = f"https://{raw}" if not evaluated.startswith("http") else evaluated
                    if "&stream=" not in direct:
                        direct += "&stream=1"
                    break

        if not direct:
            m = re.search(r'id=["\']videolink["\'][^>]*>([^<]+)<', text)
            if m:
                raw = m.group(1).strip()
                tok_match = re.search(r"""document\.getElementById\(['"]videolink['"]\)\.innerHTML\s*=\s*.*?['"]&token=([^'"]+)['"]""", text)
                token = tok_match.group(1) if tok_match else ""
                direct = "https:" + raw + (f"&token={token}" if token and "&token=" not in raw else "")

        if direct:
            parsed_final = urllib.parse.urlsplit(final)
            fname = urllib.parse.unquote(parsed_final.path.rsplit("/", 1)[-1]) or "video.mp4"
            if "." not in fname:
                og_m = re.search(r'name=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', text, re.I)
                fname = html.unescape(og_m.group(1)).strip() if og_m else f"{fname}.mp4"
            item = cls._item(url, parsed_final.path, fname, direct, metadata={"type": "file"})
            item.headers = {"Referer": final}
            return [item]
        raise ProviderUnavailable("Streamtape media link not found")


# ---------------------------------------------------------------------------
# 38. Voe (voe.sx)
# ---------------------------------------------------------------------------
class VoeProvider(HostedProvider):
    id, hosts = "voe", ("voe.sx",)

    @staticmethod
    def _decode_voe_payload(raw: str) -> dict[str, Any] | None:
        try:
            s = "".join(
                chr((ord(c) - 65 + 13) % 26 + 65) if "A" <= c <= "Z"
                else chr((ord(c) - 97 + 13) % 26 + 97) if "a" <= c <= "z"
                else c
                for c in raw
            )
            for tok in ("@$", "^^", "~@", "%?", "*~", "!!", "#&"):
                s = s.replace(tok, "")
            s = base64.b64decode(s).decode("utf-8", "replace")
            s = "".join(chr(ord(c) - 3) for c in s)
            s = s[::-1]
            decoded = base64.b64decode(s).decode("utf-8", "replace")
            val = json.loads(decoded)
            return val if isinstance(val, dict) else None
        except Exception:
            return None

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")

        # Follow VOE's JS redirect to its rotating worker domain
        redir = re.search(r"""window\.location\.href\s*=\s*['"](https?://[^'"]+)['"]""", text)
        if redir and "application/json" not in text and '"hls"' not in text and "'hls'" not in text:
            body, final, _ = _fetch(redir.group(1), {**(secrets or {}), "referer": final})
            text = body.decode("utf-8", "replace")

        # Decode obfuscated JSON payload script
        for jm in re.finditer(r'<script[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>', text, re.S | re.I):
            try:
                arr = json.loads(jm.group(1).strip())
            except Exception:
                continue
            if isinstance(arr, list) and arr and isinstance(arr[0], str):
                data = cls._decode_voe_payload(arr[0])
                if data:
                    direct = data.get("direct_access_url") or data.get("source")
                    if isinstance(direct, str) and direct.startswith("http"):
                        title = str(data.get("title") or "").strip()
                        ext = ".m3u8" if ".m3u8" in direct else ".mp4"
                        fname = (f"{_safe_name(title)}{ext}" if title and not title.lower().endswith(ext) else _safe_name(title)) if title else (urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1] + ext)
                        item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
                        item.headers = {"Referer": final}
                        return [item]

        m = re.search(r'["\']hls["\']\s*:\s*["\']([^"\']+)["\']', text) or \
            re.search(r'["\']mp4["\']\s*:\s*["\']([^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1] or "video.mp4"
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Voe media not found")


# ---------------------------------------------------------------------------
# 39. FuckingFast (fuckingfast.co)
# ---------------------------------------------------------------------------
class FuckingFastProvider(HostedProvider):
    id, hosts = "fuckingfast", ("fuckingfast.co",)

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        name = urllib.parse.unquote(urllib.parse.urlsplit(url).fragment).strip()  # the site's own links carry it
        return [cls._item(url, url, name, None, metadata={"type": "file"})] if "." in name else super().describe(url, secrets)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        secrets = secrets or {}
        parsed = urllib.parse.urlsplit(url)
        fragment_name = parsed.fragment.strip() if parsed.fragment else None

        text = ""
        final = url
        req_headers = _headers(secrets)
        try:
            from curl_cffi import requests as cffi_requests
            r = cffi_requests.get(url, headers=req_headers, impersonate="chrome", timeout=15, proxies=route_http.curl_proxies())
            if r.status_code == 404:
                raise ProviderMappedError("FuckingFast: File not found", "not_found", 404)
            text = r.text
            final = str(r.url)
        except ProviderMappedError:
            raise
        except Exception:
            pass

        if not text or "challenges.cloudflare.com" in text or "Just a moment..." in text:
            try:
                body, final, _ = _fetch(url, secrets)
                text = body.decode("utf-8", "replace")
            except (ProviderMappedError, Exception) as e:
                if "403" in str(e) or "turnstile" in str(e).lower() or "challenge" in str(e).lower() or getattr(e, "status_code", None) == 403:
                    raise NeedsUser("FuckingFast requires Cloudflare Turnstile clearance", "turnstile", {"url": url, "host": "fuckingfast.co"}) from e
                raise

        assert_file_online(text, "FuckingFast")

        hx = re.search(r'class=["\'][^"\']*link-button[^"\']*["\'][^>]*hx-post=["\']([^"\']+)["\']', text) or \
             re.search(r'hx-post=["\']([^"\']*(?:/go|/dl/)[^"\']*)["\']', text)
        if hx:
            hx_url = urllib.parse.urljoin(final, html.unescape(hx.group(1)))
            direct = None
            hx_headers = {**req_headers, "HX-Request": "true", "HX-Current-URL": url, "Referer": url}
            try:
                from curl_cffi import requests as cffi_requests
                post_r = cffi_requests.post(hx_url, headers=hx_headers, impersonate="chrome", timeout=15, proxies=route_http.curl_proxies())
                direct = post_r.headers.get("hx-redirect") or post_r.headers.get("location")
            except Exception:
                pass
            if not direct:
                req = urllib.request.Request(hx_url, data=b"", headers=hx_headers, method="POST")
                try:
                    with route_http.urlopen(req, timeout=15) as resp:
                        direct = resp.headers.get("hx-redirect") or resp.headers.get("location") or resp.geturl()
                except Exception:
                    pass

            if direct:
                fname = fragment_name or urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "download.zip"
                return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]

        dl_script = re.search(r'https://(?:dl\.)?fuckingfast\.co/dl/[A-Za-z0-9_\-]+', text)
        if dl_script:
            direct = dl_script.group(0)
            fname = fragment_name or urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "download.zip"
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]

        if "challenges.cloudflare.com" in text or "Just a moment..." in text:
            raise NeedsUser("FuckingFast requires Cloudflare Turnstile clearance", "turnstile", {"url": url, "host": "fuckingfast.co"})
        raise ProviderUnavailable("FuckingFast download link not found")


# ---------------------------------------------------------------------------
# 39b. DataNodes (datanodes.to)
# ---------------------------------------------------------------------------
class DatanodesProvider(HostedProvider):
    id, hosts = "datanodes", ("datanodes.to",)

    @staticmethod
    def _fname_candidates(html: str) -> list[str]:
        return re.findall(r'name=["\']fname["\']\s+value=["\']([^"\']+)["\']', html)

    @classmethod
    def _select_step1_fname(cls, html: str, file_name: str) -> str:
        """Pick the real ``fname`` input, ignoring DataNodes' decoy.

        DataNodes injects a decoy hidden input before the real one
        (``<input name="fname" value="Download">``) so a naive first-match
        scrape sends ``fname="Download"`` and the step-1 POST is rejected,
        which prevents step 2 (countdown/rand/dl-token) from ever loading.
        """
        candidates = cls._fname_candidates(html)
        if file_name and file_name in candidates:
            return file_name
        real_names = [c for c in candidates if c.strip().lower() not in ("", "download")]
        if real_names:
            return real_names[-1]
        if file_name:
            return file_name
        if candidates:
            return candidates[-1]
        return file_name

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        secrets = secrets or {}
        parsed = urllib.parse.urlsplit(url)
        path_parts = [p for p in parsed.path.split("/") if p]
        if not path_parts:
            raise ProviderUnavailable("Invalid DataNodes URL")

        file_code = path_parts[0]
        file_name = path_parts[1] if len(path_parts) > 1 else f"datanodes_{file_code}.rar"
        if len(path_parts) >= 3 and path_parts[0] in ("d", "f"):
            file_code = path_parts[1]
            file_name = path_parts[2]

        task_id = secrets.get("task_id")
        pfx = f"[{task_id[:8]}] " if task_id else ""
        t_ctx = {"task_id": task_id} if task_id else {}

        def _trace(message: str, level: str = "INFO", **ctx: Any) -> None:
            try:
                from ..telemetry import telemetry_bus
                telemetry_bus.record(
                    level=level, subsystem="engine:resolve",
                    message=f"{pfx}[DN] {message}", context={**t_ctx, **ctx}, tier="engine",
                )
            except Exception:
                pass

        # A challenge can suspend this operation after step one. The engine keeps
        # the opaque state in memory and returns it only to this provider on the
        # exact task retry, allowing step two to continue in the original session.
        continuation = secrets.get("_provider_continuation")
        if continuation is not None:
            from .datanodes_resume import resume as resume_datanodes, validate_continuation
            continuation_valid, continuation_reason = validate_continuation(
                continuation, url=url, file_code=file_code,
            )
            if continuation_valid:
                try:
                    direct, resume_cookies, resume_size = resume_datanodes(
                        url=url, file_code=file_code, file_name=file_name,
                        secrets=secrets, state=continuation, trace=_trace,
                    )
                except ProviderUnavailable as exc:
                    if type(exc) is not ProviderUnavailable:
                        raise
                    _trace("continuation_invalidated", level="WARN", reason=str(exc))
                else:
                    result = cls._item(url, file_code, file_name, direct, size=resume_size,
                                       metadata={"type": "file"})
                    result.cookies = resume_cookies
                    return [result]
            else:
                _trace("continuation_invalidated", level="WARN", reason=continuation_reason)
            try:
                from ..critical_trace import mark
                excluded = ("url", "code", "name", "body", "snippet", "candidate", "chosen",
                            "rand", "token", "cookie", "sitekey")
                safe_ctx = {
                    key: value for key, value in ctx.items()
                    if not any(term in key.lower() for term in excluded)
                    and isinstance(value, (str, int, float, bool, type(None)))
                }
                mark(f"provider.datanodes.{message}", event="observation", **safe_ctx)
            except Exception:
                pass

        # 1. Check Official API Key if provided in secrets or environment
        api_key = (secrets.get("api_key") or secrets.get("datanodes_api_key") or os.environ.get("MOON_DN_API_KEY") or os.environ.get("DATANODES_API_KEY") or "").strip()
        if api_key:
            try:
                api_url = f"https://datanodes.to/api/file/direct_link?file_code={file_code}&key={api_key}"
                api_req = urllib.request.Request(api_url, headers=_headers(secrets))
                with route_http.urlopen(api_req, timeout=12) as api_resp:
                    payload = json.loads(api_resp.read().decode("utf-8", "replace"))
                    if isinstance(payload, dict) and payload.get("status") == 200:
                        direct = (payload.get("result") or {}).get("url")
                        size = (payload.get("result") or {}).get("size")
                        if direct:
                            from ..timer_scheduler import timer_scheduler
                            timer_scheduler.skip("datanodes.to", file_code, "api_key", telemetry_ctx={"task_id": task_id} if task_id else {})
                            return [cls._item(url, file_code, file_name, direct, size=size, metadata={"type": "file"})]
            except Exception:
                pass

        # 1b. Check if direct_url already acquired in secrets (e.g. via solver or UI)
        if secrets.get("direct_url"):
            from ..timer_scheduler import timer_scheduler
            timer_scheduler.skip("datanodes.to", file_code, "direct_url", telemetry_ctx={"task_id": task_id} if task_id else {})
            res_item = cls._item(url, file_code, file_name, secrets["direct_url"], metadata={"type": "file"})
            if isinstance(secrets.get("cookies"), dict):
                res_item.cookies = secrets["cookies"]
            return [res_item]

        # 2. Fast dead-link probe (curl_cffi Chrome impersonation with urllib fallback)
        # Always isolate the HTTP cookie jar per file_code so concurrent DataNodes
        # parts never contaminate each other's pending download session.
        jar_key = f"datanodes:{file_code}"
        _cookie_attrs = frozenset({
            "path", "domain", "expires", "max-age", "samesite",
            "secure", "httponly", "priority", "partitioned",
        })
        t_start = time.time()
        probe_cookies: dict[str, str] = {}
        text = ""
        try:
            from .. import http_client
            from ..critical_trace import span
            with span("provider.datanodes.landing_get", resource="http", resource_id="datanodes.to"):
                r = http_client.get(url, headers=_headers(secrets), timeout=15, session_key=jar_key)
            if r.status == 404:
                raise ProviderMappedError("DataNodes: File not found (HTTP 404)", "not_found", 404)
            text = r.read(2 * 1024 * 1024).decode("utf-8", "replace")
            set_cookie = r.headers.get("set-cookie", "") if r.headers else ""
            cookie_match = re.findall(r"(?:^|[,; ])\s*([A-Za-z0-9_-]+)=([^;]+)", set_cookie)
            probe_cookies = {key: value for key, value in cookie_match if key.lower() not in _cookie_attrs}
            if r.status >= 400:
                logger.warning("DataNodes probe returned HTTP %s for %s", r.status, file_code)
        except ProviderMappedError:
            raise
        except Exception:
            try:
                req = urllib.request.Request(url, headers={
                    **_headers(secrets),
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                })
                with route_http.urlopen(req, timeout=15) as resp:
                    raw_body = resp.read(2 * 1024 * 1024)
                    text = raw_body.decode("utf-8", "replace")
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    err_text = exc.read(65536).decode("utf-8", "replace")
                    if OFFLINE_PATTERN.search(err_text):
                        raise ProviderMappedError("DataNodes: File was deleted or expired by owner/administration", "not_found", 404) from exc
                    raise ProviderMappedError("DataNodes: File not found (HTTP 404)", "not_found", 404) from exc
            except Exception:
                text = ""

        if text:
            assert_file_online(text, "DataNodes")

        # Extract estimated or declared file size from HTML if present
        discovered_size: Optional[int] = None
        if text:
            m_size = re.search(r'data-scan-size=["\']([^"\']+)["\']', text) or re.search(r'\(([\d.]+\s*[KMGT]?B)\)', text)
            if m_size:
                size_str = m_size.group(1).strip()
                sm = re.search(r'([\d.]+)\s*([KMGT]?B|bytes)', size_str, re.IGNORECASE)
                if sm:
                    val = float(sm.group(1))
                    unit = sm.group(2).upper()
                    mult = {"B": 1, "BYTES": 1, "KB": 1024, "MB": 1024 * 1024, "GB": 1024 * 1024 * 1024, "TB": 1024 * 1024 * 1024 * 1024}.get(unit, 1)
                    discovered_size = int(val * mult)

        def _probe_direct_size(direct_candidate: str) -> Optional[int]:
            if not direct_candidate:
                return discovered_size
            try:
                from .. import http_client
                h_resp = http_client.head(direct_candidate, timeout=5)
                cl = h_resp.headers.get("content-length") or h_resp.headers.get("Content-Length")
                if cl and str(cl).isdigit():
                    return int(cl)
            except Exception:
                pass
            return discovered_size

        # 3. Advance from Step 1 landing page to Step 2 (<download-countdown>) if necessary
        # DataNodes uses a 2-step flow: landing page has op=download1 and button #method_free
        is_step1 = ('name="op" value="download1"' in text or 'id="method_free"' in text or 'name="method_free"' in text)
        if is_step1:
            form_fname = cls._select_step1_fname(text, file_name)
            _trace("step1_fname", candidates=cls._fname_candidates(text), chosen=form_fname)
            m_rand1 = re.search(r'name=["\']rand["\']\s+value=["\']([^"\']+)["\']', text)
            form_rand = m_rand1.group(1) if m_rand1 else ""

            step1_data = {
                "op": "download1",
                "usr_login": "",
                "id": file_code,
                "fname": form_fname,
                "referer": "",
                "method_free": "Free Download >>",
            }
            if form_rand:
                step1_data["rand"] = form_rand

            cookie_parts_1 = [f"lang=english; file_name={form_fname}; file_code={file_code};"]
            for ck, cv in probe_cookies.items():
                if ck.lower() not in {"lang", "file_name", "file_code"}:
                    cookie_parts_1.append(f"{ck}={cv};")
            if secrets.get("cf_clearance"):
                cookie_parts_1.append(f"cf_clearance={secrets['cf_clearance']};")
            if isinstance(secrets.get("cookies"), dict):
                for ck, cv in secrets["cookies"].items():
                    if ck.lower() not in {"lang", "file_name", "file_code", "cf_clearance"}:
                        cookie_parts_1.append(f"{ck}={cv};")

            step1_headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": " ".join(cookie_parts_1),
                "Origin": "https://datanodes.to",
                "Referer": url,
                "Host": "datanodes.to",
                "User-Agent": str(secrets.get("user_agent") or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            }
            try:
                from .. import http_client
                from ..critical_trace import span
                with span("provider.datanodes.step1_post", resource="http", resource_id="datanodes.to"):
                    r_step1 = http_client.post(
                        "https://datanodes.to/download",
                        data=step1_data,
                        headers=step1_headers,
                        timeout=15,
                        session_key=jar_key,
                    )
                step2_html = r_step1.read(2 * 1024 * 1024).decode("utf-8", "replace")
                set_cookie_2 = r_step1.headers.get("set-cookie", "") if r_step1.headers else ""
                for k, v in re.findall(r"(?:^|[,; ])\s*([A-Za-z0-9_-]+)=([^;]+)", set_cookie_2):
                    if k.lower() not in _cookie_attrs:
                        probe_cookies[k] = v
                if step2_html and ("download-countdown" in step2_html or "challenges.cloudflare.com" in step2_html or "dl-token" in step2_html):
                    text = step2_html
            except Exception as exc:
                logger.debug("DataNodes Step 1 advance error: %s", exc)

        # 4. Extract Vue download component parameters from Step 2
        m_rand = re.search(r'rand=["\']([^"\']+)["\']', text)
        rand_val = m_rand.group(1) if m_rand else ""
        m_dl_token = re.search(r'dl-token=["\']([^"\']+)["\']', text)
        dl_token_val = m_dl_token.group(1) if m_dl_token else ""
        from ..timer_detector import TimerDetector
        timer_candidates = TimerDetector.detect_candidates(text)
        timer_observed_at = time.monotonic()
        best_timer = TimerDetector.best_candidate(timer_candidates)
        countdown_sec = best_timer.seconds if best_timer is not None else 10
        m_key = re.search(r'data-sitekey=["\']([^"\']+)["\']', text) or re.search(r'sitekey:\s*["\']([^"\']+)["\']', text)
        site_key = m_key.group(1) if m_key else "0x4AAAAAAD8U9nktqncPIkBM"
        needs_turnstile = is_step1 or ("challenges.cloudflare.com" in text or "cf-turnstile" in text or "data-sitekey" in text or "method_free" in text)

        harvested_cookies: dict[str, str] = {}
        freshly_solved = False
        solver_direct_url: Optional[str] = None
        fresh_timer_info: dict[str, Any] = {}

        from ..browser_solver import solver_daemon
        if task_id:
            if best_timer is not None and best_timer.seconds:
                solver_daemon._notify_stage(task_id, "countdown", {"countdown_seconds": countdown_sec})
            elif needs_turnstile:
                solver_daemon._notify_stage(task_id, "turnstile_detected", {})

        def _do_solve() -> tuple[str, dict[str, str]]:
            nonlocal freshly_solved, solver_direct_url, fresh_timer_info
            from ..telemetry import telemetry_bus
            if task_id:
                solver_daemon._notify_stage(task_id, "turnstile_detected", {})
            telemetry_bus.record(
                level="INFO", subsystem="engine:captcha",
                message=f"{pfx}[CAPTCHA_DETECTED] Cloudflare Turnstile detected on datanodes.to — solving in background with automated browser...",
                context={**t_ctx, "file_code": file_code, "url": url, "sitekey": site_key},
                tier="engine",
            )
            initial_cookies = {"lang": "english", "file_code": file_code}
            initial_cookies.update(probe_cookies)
            if isinstance(secrets.get("cookies"), dict):
                for ck, cv in secrets["cookies"].items():
                    if ck.lower() not in {"file_code", "file_name", "download_link", "task_id"}:
                        initial_cookies[ck] = cv
            solve_res = solver_daemon.solve_challenge_sync(url, timeout_seconds=50.0, initial_cookies=initial_cookies, task_id=task_id)
            raise_if_down(solve_res)
            if solve_res.get("success"):
                freshly_solved = True
                fresh_timer_info = dict(solve_res.get("timer") or {})
                if task_id:
                    solver_daemon._notify_stage(task_id, "turnstile_solved", {})
                tok = str(solve_res.get("turnstile_token") or "")
                cks = solve_res.get("cookies", {})
                if solve_res.get("direct_url"):
                    solver_direct_url = solve_res.get("direct_url")
                dur_s = (solve_res.get("duration_ms") or 0) / 1000.0
                telemetry_bus.record(
                    level="INFO", subsystem="engine:captcha",
                    message=f"{pfx}[CAPTCHA_BYPASSED] Challenge solved in {dur_s:.1f}s via {solve_res.get('engine')} — {'direct URL captured' if solver_direct_url else 'token acquired'}",
                    context={**t_ctx, "engine": solve_res.get("engine"), "duration_ms": solve_res.get("duration_ms"), "has_direct_url": bool(solver_direct_url)},
                    tier="engine",
                )
                return tok, cks
            return "", {}

        turnstile_tok = secrets.get("turnstile_token") or secrets.get("cf-turnstile-response") or ""

        # If solver is active from a background task, wait for the token
        is_bg_active = secrets.get("user_challenge", {}).get("solver_active", False)
        _trace("decision", has_token=bool(turnstile_tok), is_bg_active=bool(is_bg_active),
               needs_turnstile=bool(needs_turnstile), is_step1=bool(is_step1),
               has_timer=bool(best_timer is not None), timer_candidates=len(timer_candidates),
               countdown_sec=countdown_sec,
               has_rand=bool(rand_val), has_dl_token=bool(dl_token_val),
               cf_clearance=bool(secrets.get("cf_clearance")))

        # If Turnstile is required and no token yet, solve headlessly. Multipart
        # package members defer to the engine's package challenge coordinator so
        # the package solves once instead of one browser solve per part; a host
        # whose fresh solves keep getting rejected enters a bounded solve backoff.
        multipart_member = bool(secrets.get("multipart_package"))
        solve_backoff = _solve_backoff_active("datanodes.to")
        if needs_turnstile and not turnstile_tok:
            if is_bg_active or multipart_member or solve_backoff:
                if solve_backoff:
                    from ..telemetry import telemetry_bus
                    telemetry_bus.record(
                        level="WARN", subsystem="engine:captcha",
                        message=f"{pfx}[SOLVER_BACKOFF] DataNodes solve budget exhausted after repeated rejections; deferring",
                        context={**t_ctx, "file_code": file_code, "multipart": multipart_member},
                        tier="engine",
                    )
            else:
                try:
                    turnstile_tok, harvested_cookies = _do_solve()
                except SiteNotAnswering:
                    raise
                except Exception as e:
                    logger.debug("Automated solver on DataNodes failed: %s", e)

        # If solver captured direct link directly, return it immediately
        if solver_direct_url:
            actual_url = urllib.parse.unquote(solver_direct_url)
            final_size = _probe_direct_size(actual_url)
            res_item = cls._item(url, file_code, file_name, actual_url, size=final_size, metadata={"type": "file"})
            if harvested_cookies:
                res_item.cookies = harvested_cookies
            return [res_item]

        # If still missing, request user intervention with accurate metadata
        if needs_turnstile and not turnstile_tok:
            challenge_meta = {"url": url, "host": "datanodes.to", "page_url": url, "site_key": site_key, "cookies": {"file_code": file_code}}
            from .datanodes_resume import CONTINUATION_KEY, build_continuation
            challenge_meta[CONTINUATION_KEY] = build_continuation(
                url=url,
                file_code=file_code,
                file_name=file_name,
                rand=rand_val,
                dl_token=dl_token_val,
                cookies=probe_cookies,
                countdown_seconds=float(countdown_sec),
                site_key=site_key,
                discovered_size=discovered_size,
            )
            if is_bg_active:
                challenge_meta["solver_active"] = True
                challenge_meta["solver_engine"] = secrets.get("user_challenge", {}).get("solver_engine", "Clearcote")
                
            raise NeedsUser(
                "DataNodes requires Cloudflare Turnstile verification",
                "turnstile",
                challenge_meta,
            )

        # Ensure mandatory server-side countdown has elapsed before requesting download link.
        # Deadlines are owned by the cross-part TimerScheduler so multipart packages run
        # their waits down concurrently and only the final POST is serialized per host.
        from ..timer_scheduler import timer_scheduler
        host_label = "datanodes.to"
        part_key = file_code
        timer_ctx = {**t_ctx, "host": host_label, "file_code": file_code}
        satisfied_reason = None
        if freshly_solved and fresh_timer_info.get('detected') and int(fresh_timer_info.get('remaining') or 0) <= 0:
            satisfied_reason = "fresh_solve_countdown_elapsed"
        timer_scheduler.note_candidates(host_label, part_key, timer_candidates, telemetry_ctx=timer_ctx)
        if satisfied_reason:
            timer_scheduler.skip(host_label, part_key, satisfied_reason, telemetry_ctx=timer_ctx)
        else:
            elapsed = time.monotonic() - timer_observed_at
            remain = max(0.0, float(countdown_sec) - elapsed)
            if remain > 0:
                wait_secs = remain
                timer_scheduler.arm(
                    host_label, part_key, wait_secs,
                    source=(best_timer.source if best_timer is not None else "default"),
                    confidence=(best_timer.confidence if best_timer is not None else 0.2),
                    telemetry_ctx=timer_ctx, reason="pre_post_wait",
                )
                _trace("countdown_wait", seconds=wait_secs, parsed_seconds=countdown_sec,
                       elapsed=round(elapsed, 2),
                       source=(best_timer.source if best_timer is not None else "default"))
                timer_scheduler.wait_for_sync(host_label, part_key, telemetry_ctx=timer_ctx)
            else:
                timer_scheduler.satisfied(host_label, part_key, "already_elapsed", telemetry_ctx=timer_ctx)

        post_observation: dict[str, Any] = {"status": None, "final_url": None, "error": None}

        def _send_post(curr_tok: str, curr_cookies: dict[str, str]) -> str:
            from ..provider_wait import check_control
            check_control()
            post_data = {
                "op": "download2",
                "id": file_code,
                "rand": rand_val,
                "referer": "",
                "method_free": "",
                "method_premium": "",
                "g_captch__a": "1",
            }
            if dl_token_val:
                post_data["dl_token"] = dl_token_val
            if curr_tok:
                post_data["cf-turnstile-response"] = curr_tok

            cookie_parts = [f"lang=english; file_name={file_name}; file_code={file_code};"]
            if secrets.get("cf_clearance"):
                cookie_parts.append(f"cf_clearance={secrets['cf_clearance']};")
            if curr_cookies.get("cf_clearance"):
                cookie_parts.append(f"cf_clearance={curr_cookies['cf_clearance']};")
            if secrets.get("cookie"):
                cookie_parts.append(f"{secrets['cookie']};")
            if isinstance(secrets.get("cookies"), dict):
                for ck_k, ck_v in secrets["cookies"].items():
                    if ck_k.lower() not in ("lang", "file_name", "file_code", "cf_clearance"):
                        cookie_parts.append(f"{ck_k}={ck_v};")
            for ck_k, ck_v in curr_cookies.items():
                if ck_k.lower() not in ("lang", "file_name", "file_code", "cf_clearance"):
                    cookie_parts.append(f"{ck_k}={ck_v};")

            post_headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": " ".join(cookie_parts),
                "Host": "datanodes.to",
                "Origin": "https://datanodes.to",
                "Referer": "https://datanodes.to/download",
                "X-Dn-Dl": "1",
                "User-Agent": str(secrets.get("user_agent") or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            }

            resp_text = ""
            try:
                from .. import http_client
                from ..critical_trace import span as trace_span
                with trace_span("provider.datanodes.step2_request", resource="http", resource_id="datanodes.to"):
                    r_post = http_client.post(
                        "https://datanodes.to/download",
                        data=post_data,
                        headers=post_headers,
                        timeout=15,
                        session_key=jar_key,
                    )
                post_observation["status"] = int(r_post.status)
                post_observation["final_url"] = r_post.geturl()
                with trace_span("provider.datanodes.step2_response", resource="http_body",
                                resource_id="datanodes.to", status=int(r_post.status)):
                    resp_text = r_post.read(1024 * 1024).decode("utf-8", "replace")
            except Exception as exc:
                post_observation["error"] = f"{type(exc).__name__}: {exc}"

            if not resp_text:
                try:
                    req_post = urllib.request.Request(
                        "https://datanodes.to/download",
                        data=urllib.parse.urlencode(post_data).encode("utf-8"),
                        headers=post_headers,
                        method="POST",
                    )
                    with route_http.urlopen(req_post, timeout=15) as post_resp:
                        post_observation["status"] = int(getattr(post_resp, "status", 200))
                        post_observation["final_url"] = post_resp.geturl()
                        resp_text = post_resp.read(1024 * 1024).decode("utf-8", "replace")
                except urllib.error.HTTPError as exc:
                    post_observation["status"] = int(exc.code)
                    post_observation["final_url"] = exc.geturl()
                    post_observation["error"] = f"HTTPError: {exc.code}"
                    try:
                        resp_text = exc.read(1024 * 1024).decode("utf-8", "replace")
                    except Exception:
                        resp_text = ""
                except Exception as exc:
                    post_observation["error"] = f"{type(exc).__name__}: {exc}"
            return resp_text

        def _extract_direct_url(resp_text: str) -> str | None:
            if not resp_text:
                return None
            if resp_text.strip().startswith("{") and resp_text.strip().endswith("}"):
                try:
                    data = json.loads(resp_text)
                    direct_url = data.get("url")
                    if direct_url:
                        return urllib.parse.unquote(direct_url)
                except Exception:
                    pass
            m_direct = re.search(r'https?://[a-zA-Z0-9_\-\.]+\.datanodes\.to/[^\s"\'<>]+', resp_text) or re.search(r'https?://[a-zA-Z0-9_\-\.]+\.dlproxy\.uk/[^\s"\'<>]+', resp_text)
            if m_direct:
                return m_direct.group(0)
            return None

        from ..critical_trace import mark, span
        mark("provider.datanodes.final_post.queued", event="state",
             resource="host_post", resource_id=host_label)
        with timer_scheduler.host_gate(host_label):
            with span("provider.datanodes.final_post", resource="host_post", resource_id=host_label):
                resp_str = _send_post(turnstile_tok, harvested_cookies)
        found_url = _extract_direct_url(resp_str)
        mark("provider.datanodes.direct_link_capture", event="state",
             resource="provider", resource_id=host_label,
             status=post_observation.get("status"), captured=bool(found_url),
             body_bytes=len((resp_str or "").encode("utf-8")))
        _trace("post_result", status=post_observation.get("status"),
               final_url=post_observation.get("final_url"),
               transport_error=post_observation.get("error"),
               found_direct=bool(found_url), body_len=len(resp_str or ""),
               body_snippet=(resp_str or "")[:180],
               body_has_challenge=any(m in (resp_str or "").lower() for m in (
                   "cf-turnstile", "challenges.cloudflare.com", "bm-site-verification",
                   "challenge-platform", "verify you are human")),
               level="WARN" if not found_url else "INFO")

        # If direct link not found and we haven't freshly solved yet, retry ONCE with fresh solve
        if not found_url and not freshly_solved and needs_turnstile and not _solve_backoff_active("datanodes.to"):
            try:
                from ..telemetry import telemetry_bus
                telemetry_bus.record(
                    level="WARN", subsystem="engine:captcha",
                    message=f"{pfx}[CAPTCHA_RETRY] DataNodes rejected token from secrets — attempting fresh background solve...",
                    context={**t_ctx, "file_code": file_code},
                    tier="engine",
                )
                fresh_tok, fresh_cookies = _do_solve()
                if solver_direct_url:
                    actual_url = urllib.parse.unquote(solver_direct_url)
                    final_size = _probe_direct_size(actual_url)
                    res_item = cls._item(url, file_code, file_name, actual_url, size=final_size, metadata={"type": "file"})
                    if harvested_cookies:
                        res_item.cookies = harvested_cookies
                    return [res_item]
                if fresh_tok:
                    turnstile_tok = fresh_tok
                    harvested_cookies = fresh_cookies
                    # The fresh solve re-navigated the step-2 flow, which restarts the
                    # server-side wait: re-arm the scheduler and honor the new countdown
                    # before retrying the final POST.
                    retry_detected = bool(fresh_timer_info.get("detected"))
                    retry_remaining = int(fresh_timer_info.get("remaining") or 0) if retry_detected else 0
                    if retry_detected and retry_remaining <= 0:
                        timer_scheduler.satisfied(
                            host_label, part_key, "fresh_solve_countdown_elapsed", telemetry_ctx=timer_ctx,
                        )
                    else:
                        if not retry_detected and best_timer is not None:
                            retry_remaining = int(best_timer.seconds)
                        if retry_remaining > 0:
                            timer_scheduler.rearm(
                                host_label, part_key,
                                seconds=retry_remaining + 1,
                                reason="fresh_solve_retry",
                                telemetry_ctx={**timer_ctx, "timer_source": str(fresh_timer_info.get("source") or "fresh_solve")},
                            )
                            timer_scheduler.wait_for_sync(host_label, part_key, telemetry_ctx=timer_ctx)
                        else:
                            timer_scheduler.skip(
                                host_label, part_key, "no_timer_after_fresh_solve", telemetry_ctx=timer_ctx,
                            )
                    with timer_scheduler.host_gate(host_label):
                        resp_str = _send_post(turnstile_tok, harvested_cookies)
                    found_url = _extract_direct_url(resp_str)
                    mark("provider.datanodes.direct_link_capture", event="state",
                         resource="provider", resource_id=host_label,
                         status=post_observation.get("status"), captured=bool(found_url),
                         body_bytes=len((resp_str or "").encode("utf-8")), retry=True)
            except Exception as e:
                logger.debug("Retry solve on DataNodes failed: %s", e)

        if found_url:
            actual_url = urllib.parse.unquote(found_url)
            final_size = _probe_direct_size(actual_url)
            res_item = cls._item(url, file_code, file_name, actual_url, size=final_size, metadata={"type": "file"})
            if harvested_cookies:
                res_item.cookies = harvested_cookies
            return [res_item]

        if resp_str:
            from ..telemetry import telemetry_bus
            response_lower = resp_str.lower()
            challenge_markers = (
                "bm-site-verification",
                "challenges.cloudflare.com",
                "challenge-platform",
                "cf-turnstile",
                "verify you are human",
                "checking your browser",
            )
            telemetry_bus.record(
                level="WARN", subsystem="engine:resolve",
                message=f"{pfx}[PROVIDER_REJECTED] DataNodes POST did not yield download link: {resp_str[:160]}",
                context={
                    **t_ctx,
                    "file_code": file_code,
                    "resp_snippet": resp_str[:400],
                    "http_status": post_observation.get("status"),
                    "final_url": post_observation.get("final_url"),
                    "transport_error": post_observation.get("error"),
                },
                tier="engine",
            )
            resp_clean = re.sub(r'(?is)<script[^>]*>.*?</script>', '', resp_str)
            is_rate_limit = (
                post_observation.get("status") in {429, 509} or
                bool(re.search(r'\b(?:please\s+wait|wait\s+\d+\s*(?:sec|min|second|minute)|download\s+limit|limit\s+reached|parallel\s+download|bandwidth\s+limit)\b', resp_clean, re.I))
            )
            if is_rate_limit:
                rate_candidates = TimerDetector.detect_candidates(resp_clean)
                rate_best = TimerDetector.best_candidate(rate_candidates)
                timer_scheduler.note_rate_limited(
                    host_label, part_key,
                    seconds=(rate_best.seconds if rate_best is not None else None),
                    status=int(post_observation.get("status") or 429),
                    telemetry_ctx=timer_ctx,
                )
                raise ProviderMappedError("DataNodes: Download limit or wait time enforced by host", "rate_limited", int(post_observation.get("status") or 429))
            if any(marker in response_lower for marker in challenge_markers):
                if freshly_solved:
                    rejection_count = _note_solve_rejection("datanodes.to")
                    from ..telemetry import telemetry_bus as _tb
                    _tb.record(
                        level="WARN", subsystem="engine:captcha",
                        message=f"{pfx}[SOLVER_REJECTED] DataNodes rejected a freshly solved token "
                                f"({rejection_count} in window)",
                        context={**t_ctx, "file_code": file_code, "rejections_in_window": rejection_count,
                                 "http_status": post_observation.get("status")},
                        tier="engine",
                    )
                raise NeedsUser(
                    "DataNodes rejected the download request with a browser challenge",
                    "turnstile",
                    {
                        "url": url,
                        "host": "datanodes.to",
                        "page_url": url,
                        "site_key": site_key,
                        "response_status": post_observation.get("status"),
                        "response_reason": "provider_challenge_after_token",
                    },
                )

        if post_observation.get("status") in {403, 503}:
            raise ProviderMappedError(
                f"DataNodes: provider rejected download request (HTTP {post_observation['status']})",
                "retryable", int(post_observation["status"]),
            )

        if resp_str:
            stripped_resp = resp_str.strip()
            if stripped_resp.startswith("{") and stripped_resp.endswith("}"):
                try:
                    payload = json.loads(stripped_resp)
                except Exception:
                    payload = None
                if isinstance(payload, dict):
                    err_text = str(payload.get("error") or payload.get("message") or "").strip()
                    if err_text:
                        raise ProviderUnavailable(f"DataNodes rejected the download request: {err_text}")

        detail = post_observation.get("error") or (
            f"HTTP {post_observation.get('status') or 'unknown'} without download link"
            if resp_str
            else f"HTTP {post_observation.get('status') or 'unknown'} with empty response"
        )
        raise ProviderUnavailable(f"DataNodes download link not found ({detail})")


# ---------------------------------------------------------------------------

# 40. Webmshare (webmshare.com)
# ---------------------------------------------------------------------------
class WebmshareProvider(HostedProvider):
    id, hosts = "webmshare", ("webmshare.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'<source[^>]+src=["\']([^"\']+)["\']', text) or \
            re.search(r'property=["\']og:video["\'][^>]*content=["\']([^"\']+)["\']', text)
        if m:
            direct = urllib.parse.urljoin(final, html.unescape(m.group(1)))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Webmshare video not found")


# ---------------------------------------------------------------------------
# 41. SendNow (send.now)
# ---------------------------------------------------------------------------
class SendNowProvider(HostedProvider):
    id, hosts = "send_now", ("send.now", "send.cm")

    @classmethod
    def _page(cls, url: str, secrets: dict[str, Any] | None) -> tuple[str, str]:
        """The file page. After several quick requests Send.now puts a Turnstile form in front of it."""
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        key = cls._check_key(text)
        token = str((secrets or {}).get("turnstile_token") or "")
        if key and token:
            form = {"op": "download1", "id": urllib.parse.urlsplit(final).path.strip("/").split("/")[0], "rand": "",
                    "referer": "", "cf-turnstile-response": token, "download_a": "CONTINUE"}
            answer = http_client.post(final, data=form, headers={**_headers(secrets), "Referer": final}, timeout=20.0)
            text = answer.read(2 * 1024 * 1024).decode("utf-8", "replace")
            key = cls._check_key(text)
        if key:
            raise NeedsUser("Send.now wants its security check completed", "turnstile",
                            {"url": final, "page_url": final, "host": "send.now", "site_key": key})
        assert_file_online(text, "SendNow")
        return text, final

    @staticmethod
    def _check_key(text: str) -> str | None:
        key = re.search(r"""class=["']cf-turnstile["'][^>]*data-sitekey=["']([^"']+)""", text, re.I)
        return key[1] if key and re.search(r"""name=["']op["'] value=["']download1["']""", text) else None

    @staticmethod
    def _name_and_size(text: str) -> tuple[str, int] | None:
        shared = re.search(r"\[URL=[^\]]+\]([^\[]+?)\s+-\s+(\d+)\s*\[/URL\]", text)
        return (html.unescape(shared[1]), int(shared[2])) if shared else None

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        text, final = cls._page(url, secrets)
        known = cls._name_and_size(text)
        if not known:
            raise ProviderUnavailable("SendNow file details not found")
        file_id = urllib.parse.urlsplit(final).path.strip("/").split("/")[0]
        return [cls._item(url, file_id, known[0], None, known[1], metadata={"type": "file"})]

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        text, final = cls._page(url, secrets)
        size = (cls._name_and_size(text) or ("", None))[1]

        form_data: dict[str, str] = {}
        for m in re.finditer(r'<input[^>]+type=["\']hidden["\'][^>]*>', text, re.I):
            tag = m.group(0)
            nm = re.search(r'name=["\']([^"\']+)["\']', tag, re.I)
            vm = re.search(r'value=["\']([^"\']*)["\']', tag, re.I)
            if nm:
                form_data[nm.group(1)] = html.unescape(vm.group(1)) if vm else ""

        if form_data.get("op") in ("download2", "download1") and form_data.get("id"):
            req_headers = _headers(secrets)
            req_headers["Referer"] = final
            try:
                resp = http_client.post(final, data=form_data, headers=req_headers, timeout=20.0, allow_redirects=False)
                loc = resp.headers.get("Location") if resp.status in (301, 302, 303, 307, 308) else None
                if loc:
                    direct = urllib.parse.urljoin(final, loc)
                    fname = urllib.parse.unquote(urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]) or "download"
                    item = cls._item(url, form_data["id"], fname, direct, size, metadata={"type": "file"})
                    item.headers = {"Referer": final}
                    return [item]
                post_text = resp.read(2 * 1024 * 1024).decode("utf-8", "replace")
                if re.search(r"reached your download limit", post_text, re.I):
                    raise ProviderMappedError("Send.now's free daily download limit is used up on this connection", "quota")
                cdn = re.search(r'href=["\'](https?://[^"\']+/d/[^"\']+)["\']', post_text, re.I)
                if cdn:
                    direct = html.unescape(cdn.group(1))
                    fname = urllib.parse.unquote(urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]) or "download"
                    return [cls._item(url, form_data["id"], fname, direct, size, metadata={"type": "file"})]
            except ProviderMappedError:
                raise
            except Exception as exc:
                logger.warning("[SENDNOW_FORM_FAILED] %s: %s", type(exc).__name__, exc)

        dl = re.search(r'href=["\'](https?://[^"\']*(?:/d/|download)[^"\']+)["\']', text, re.I)
        if dl:
            direct = html.unescape(dl.group(1))
            if urllib.parse.urlsplit(direct).path != urllib.parse.urlsplit(final).path:
                fname = urllib.parse.unquote(urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]) or "download"
                return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("SendNow download link not found")


# ---------------------------------------------------------------------------
# 42. Giphy (giphy.com)
# ---------------------------------------------------------------------------
class GiphyProvider(HostedProvider):
    id, hosts = "giphy", ("giphy.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'property=["\']og:video["\'][^>]*content=["\']([^"\']+)["\']', text) or \
            re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
            item.headers = {"Accept": "*/*", "Referer": final}
            return [item]
        raise ProviderUnavailable("Giphy media not found")


# ---------------------------------------------------------------------------
# 43. Clyp.it (clyp.it)
# ---------------------------------------------------------------------------
class ClypItProvider(HostedProvider):
    id, hosts = "clyp_it", ("clyp.it",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        cid = [p for p in parsed.path.split("/") if p][-1]
        data = _json(f"https://api.clyp.it/{cid}", secrets)
        direct = data.get("Mp3Url") or data.get("SecureMp3Url")
        if direct:
            fname = data.get("Title") or f"{cid}.mp3"
            if not fname.endswith(".mp3"):
                fname += ".mp3"
            return [cls._item(url, cid, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Clyp audio not found")


# ---------------------------------------------------------------------------
# 44. Bandcamp (bandcamp.com)
# ---------------------------------------------------------------------------
class BandcampProvider(HostedProvider):
    id, hosts = "bandcamp", ("bandcamp.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        if "<title>Client Challenge</title>" in text or "/_fs-ch-" in text:
            raise NeedsUser("Bandcamp requires interactive browser verification (Client Challenge)", "captcha")
        m = re.search(r'data-tralbum=["\']([^"\']+)["\']', text)
        if m:
            tralbum = json.loads(html.unescape(m.group(1)))
            items: list[ResolvedItem] = []
            for idx, trackinfo in enumerate(tralbum.get("trackinfo") or []):
                if not isinstance(trackinfo, dict):
                    continue
                fileinfo = trackinfo.get("file") or {}
                if not isinstance(fileinfo, dict):
                    continue
                direct = fileinfo.get("mp3-128") or next(iter(fileinfo.values()), None)
                if direct:
                    fname = str(trackinfo.get("title") or f"track_{idx + 1}").strip()
                    if not fname.lower().endswith(".mp3"):
                        fname += ".mp3"
                    items.append(cls._item(url, str(trackinfo.get("id", f"track-{idx + 1}")), fname, direct, metadata={"type": "file"}))
            if items:
                return items
        raise ProviderUnavailable("Bandcamp track not found")


# ---------------------------------------------------------------------------
# 45. Vipr (vipr.im)
# ---------------------------------------------------------------------------
class ViprProvider(HostedProvider):
    id, hosts = "vipr", ("vipr.im",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = (
            re.search(r'<source[^>]+src=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'property=["\']og:video["\'][^>]*content=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'<img[^>]+class=["\'][^"\']*\bpic\b[^"\']*["\'][^>]*src=["\']([^"\']+)["\']', text, re.I)
            or re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*\bpic\b[^"\']*["\']', text, re.I)
            or re.search(r'<img[^>]+src=["\'](https?://[^"\']*vipr\.im/i/[^"\']+)["\']', text, re.I)
            or re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text, re.I)
        )
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.unquote(urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]) or "vipr-media"
            item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
            item.headers = {"Referer": final}
            return [item]
        raise ProviderUnavailable("Vipr media not found")


# ---------------------------------------------------------------------------
# 47. WeTransfer (wetransfer.com, we.tl)
# ---------------------------------------------------------------------------
class WeTransferProvider(HostedProvider):
    id, hosts = "wetransfer", ("wetransfer.com", "we.tl")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        # Handle short link redirect if we.tl
        if "we.tl" in (parsed.hostname or ""):
            _, final, _ = _fetch(url, secrets)
            url = final
            parsed = urllib.parse.urlsplit(url)

        parts = [p for p in parsed.path.split("/") if p]
        # downloads/<file_id>/<security_hash> or downloads/<file_id>/<recipient_id>/<security_hash>
        if len(parts) >= 3 and parts[0] == "downloads":
            file_id = parts[1]
            security_hash = parts[-1]
            recipient_id = parts[2] if len(parts) >= 4 else None
            payload: dict[str, Any] = {"intent": "entire_transfer", "security_hash": security_hash}
            if recipient_id:
                payload["recipient_id"] = recipient_id
            api_url = f"https://wetransfer.com/api/v4/transfers/{file_id}/download"
            resp = _post_json(api_url, json_body=payload, secrets=secrets)
            direct = resp.get("direct_link")
            if direct:
                fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or f"wetransfer-{file_id}.zip"
                return [cls._item(url, file_id, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("WeTransfer direct download link could not be generated")


# ---------------------------------------------------------------------------
# 48. Cloud.mail.ru (cloud.mail.ru)
# ---------------------------------------------------------------------------
class CloudMailRuProvider(HostedProvider):
    id, hosts = "cloud_mail_ru", ("cloud.mail.ru",)

    @classmethod
    def _dispatcher(cls, secrets: dict[str, Any] | None = None) -> str:
        data = _json("https://cloud.mail.ru/api/v3/dispatcher", secrets)
        return data["body"]["weblink_get"][0]["url"].rstrip("/")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        weblink = "/".join(parts[1:]) if len(parts) > 1 and parts[0] == "public" else "/".join(parts)
        dispatcher = cls._dispatcher(secrets)
        info_url = f"https://cloud.mail.ru/api/v4/public/list?weblink={urllib.parse.quote(weblink)}&sort=name&order=asc&offset=0&limit=500&version=4"
        data = _json(info_url, secrets)
        if data.get("type") == "file":
            fname = data.get("name") or "mailru_file"
            direct = f"{dispatcher}/{weblink.lstrip('/')}"
            return [cls._item(url, weblink, fname, direct, data.get("size"), metadata={"type": "file"})]
        return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        weblink = "/".join(parts[1:]) if len(parts) > 1 and parts[0] == "public" else "/".join(parts)
        dispatcher = cls._dispatcher(secrets)
        items: list[ResolvedItem] = []

        def walk(current_path: str, prefix: str = ""):
            info_url = f"https://cloud.mail.ru/api/v4/public/list?weblink={urllib.parse.quote(current_path)}&sort=name&order=asc&offset=0&limit=500&version=4"
            data = _json(info_url, secrets)
            for node in data.get("list", []):
                name = node.get("name") or "item"
                node_weblink = node.get("weblink", "")
                rel = f"{prefix}/{name}".strip("/")
                if node.get("type") == "folder":
                    items.append(cls._item(url, f"folder:{node_weblink}", name, None, metadata={"type": "folder", "mode": "tree"}))
                    walk(node_weblink, rel)
                else:
                    direct = f"{dispatcher}/{node_weblink.lstrip('/')}"
                    items.append(cls._item(url, node_weblink, name, direct, node.get("size"), relative=rel, metadata={"type": "file", "mode": "tree"}))

        try:
            walk(weblink)
        except Exception:
            pass
        return items or cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 49. Yandex.Disk (disk.yandex.com, disk.yandex.ru, disk.yandex.com.tr, yadi.sk)
# ---------------------------------------------------------------------------
class YandexDiskProvider(HostedProvider):
    id = "yandex_disk"
    hosts = ("disk.yandex.com", "disk.yandex.ru", "disk.yandex.com.tr", "yadi.sk")

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        info = _json(f"https://cloud-api.yandex.net/v1/disk/public/resources?public_key={urllib.parse.quote(url)}&limit=100", secrets)
        if info.get("type") == "dir":
            return cls.enumerate(url, secrets)
        if not info.get("name"):
            raise ProviderUnavailable("Yandex Disk did not name the file")
        return [cls._item(url, info.get("resource_id", url), info["name"], None, info.get("size"), metadata={"type": "file"})]

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        dl_api = f"https://cloud-api.yandex.net/v1/disk/public/resources/download?public_key={urllib.parse.quote(url)}"
        try:
            res = _json(dl_api, secrets)
            direct = res.get("href")
            if direct:
                info_api = f"https://cloud-api.yandex.net/v1/disk/public/resources?public_key={urllib.parse.quote(url)}"
                info = _json(info_api, secrets)
                fname = info.get("name") or "yandex_file"
                return [cls._item(url, info.get("resource_id", url), fname, direct, info.get("size"), metadata={"type": "file"})]
        except Exception:
            pass
        return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        info_api = f"https://cloud-api.yandex.net/v1/disk/public/resources?public_key={urllib.parse.quote(url)}&limit=100"
        data = _json(info_api, secrets)
        items: list[ResolvedItem] = []
        embedded = data.get("_embedded", {})
        for node in embedded.get("items", []):
            name = node.get("name") or "item"
            is_dir = node.get("type") == "dir"
            item_url = node.get("public_url") or url
            if is_dir:
                items.append(cls._item(url, f"folder:{name}", name, None, metadata={"type": "folder", "mode": "tree"}))
            else:
                items.append(cls._item(url, node.get("resource_id", name), name, node.get("file"), node.get("size"), relative=name, metadata={"type": "file", "mode": "tree"}))
        return items or cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 50. Rootz (rootz.so, www.rootz.so)
# ---------------------------------------------------------------------------
class RootzProvider(HostedProvider):
    id, hosts = "rootz", ("rootz.so", "www.rootz.so")
    _SITE = "https://www.rootz.so"

    @classmethod
    def _file(cls, url: str, secrets: dict[str, Any] | None) -> tuple[str, dict[str, Any], dict[str, str]]:
        """The file's id, its record and the headers its page sends. A short link's record needs the page's token."""
        file_id = [p for p in urllib.parse.urlsplit(url).path.split("/") if p][-1]
        if "-" in file_id:
            return file_id, _json(f"{cls._SITE}/api/files/download/{file_id}", secrets).get("data") or {}, {}
        page = f"{cls._SITE}/d/{file_id}"
        token = re.search(r'pageToken\\?"\s*:\s*\\?"([^"\\]+)', _fetch(page, secrets)[0].decode("utf-8", "replace"))
        if not token:
            raise ProviderUnavailable("Rootz's page did not carry its download token")
        headers = {"X-Page-Token": token[1], "Referer": page}
        api = f"{cls._SITE}/api/files/download-by-short?shortId={file_id}"
        response = http_client.request("GET", api, headers={**_headers(secrets, True), **headers}, timeout=20)
        if response.status != 200:
            raise ProviderUnavailable(f"Rootz refused the file's details (HTTP {response.status})")
        return file_id, json.loads(response.read(1024 * 1024)).get("data") or {}, headers

    @classmethod
    def _describe(cls, url: str, file_id: str, data: dict[str, Any], direct: str | None) -> ResolvedItem:
        name = data.get("filename") or data.get("fileName") or f"rootz-{file_id}"
        return cls._item(url, file_id, name, direct, data.get("size"), metadata={"type": "file"})

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        file_id, data, _ = cls._file(url, secrets)
        return [cls._describe(url, file_id, data, None)]

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        file_id, data, headers = cls._file(url, secrets)
        if data.get("status") == "deleted":
            raise ProviderMappedError("Rootz: file not found or deleted", "not_found", 404)
        direct = data.get("url")
        if not direct and data.get("fileId"):
            if data.get("passwordProtected"):
                raise NeedsUser("This Rootz file needs a password. Enter it in your browser", "browser_handoff",
                                {"url": url, "reason": "password"})
            cooldown = float(data.get("cooldownRemaining") or 0)
            if cooldown > 0:
                raise ProviderMappedError("Rootz asks for a pause between downloads", "rate_limited", 429, cooldown)
            answer = http_client.request("GET", f"{cls._SITE}/api/files/proxy-download/{data['fileId']}",
                                         headers={**_headers(secrets), **headers}, timeout=20, allow_redirects=False)
            direct = str(answer.headers.get("Location") or answer.headers.get("location") or "")
            target = urllib.parse.urlsplit(direct)
            if not target.hostname or target.hostname.removeprefix("www.") == "rootz.so":
                query = dict(urllib.parse.parse_qsl(target.query))
                if query.get("error") == "rate_limited" or answer.status == 429:
                    raise ProviderMappedError("Rootz asks for a pause between downloads", "rate_limited", 429,
                                              float(query.get("retry_after") or 60))
                raise ProviderUnavailable(f"Rootz did not return the file ({query.get('error') or f'HTTP {answer.status}'})")
        if not direct:
            raise ProviderUnavailable("Rootz download link not found")
        return [cls._describe(url, file_id, data, direct)]


# ---------------------------------------------------------------------------
# 51. GUpload (gupload.xyz, gupload.to)
# ---------------------------------------------------------------------------
class GUploadProvider(HostedProvider):
    id, hosts = "gupload", ("gupload.xyz", "gupload.to")
    _XOR_KEY = b"G7#kP!2qZxV9mRwL"

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r"var\s+_cfg\s*=\s*['\"]([^'\"]+)['\"]", text)
        if m:
            raw_cfg = m.group(1)
            payload = raw_cfg.split("~", 1)[-1]
            import itertools
            decrypted_bytes = bytearray(b ^ k for b, k in zip(base64.b64decode(payload), itertools.cycle(cls._XOR_KEY)))
            cfg = json.loads(decrypted_bytes.decode("utf-8", "ignore"))
            video_url = cfg.get("videoUrl")
            if video_url:
                fname = urllib.parse.urlsplit(video_url).path.rsplit("/", 1)[-1] or "video.mp4"
                return [cls._item(url, urllib.parse.urlsplit(final).path, fname, video_url, metadata={"type": "file"})]
        raise ProviderUnavailable("GUpload stream link not found")


# ---------------------------------------------------------------------------
# 52. Archive.org (archive.org)
# ---------------------------------------------------------------------------
class ArchiveOrgProvider(HostedProvider):
    id, hosts = "archive_org", ("archive.org",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "download" and len(parts) >= 3:
            # Direct file download link: /download/<identifier>/<filename>
            fname = parts[-1]
            return [cls._item(url, parsed.path, fname, url, metadata={"type": "file"})]
        return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        identifier = parts[1] if len(parts) >= 2 else (parts[0] if parts else "")
        meta = _json(f"https://archive.org/metadata/{identifier}", secrets)
        items: list[ResolvedItem] = []
        for f in meta.get("files", []):
            fname = f.get("name") or "file"
            size = int(f["size"]) if str(f.get("size", "")).isdigit() else None
            direct = f"https://archive.org/download/{identifier}/{urllib.parse.quote(fname.lstrip('/'))}"
            items.append(cls._item(url, fname, fname, direct, size, relative=fname.lstrip("/"), metadata={"type": "file", "mode": "tree", "md5": f.get("md5")}))
        return items or cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 53. Nova Storage (nova.storage)
# ---------------------------------------------------------------------------
class NovaStorageProvider(HostedProvider):
    id, hosts = "nova_storage", ("nova.storage",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        file_id = parts[1] if len(parts) >= 2 and parts[0] == "d" else parts[-1]
        direct = f"https://nova.storage/api/file/{file_id}"
        try:
            info = _json(f"https://nova.storage/api/file/{file_id}/info", secrets)
            fname = info.get("name") or f"nova-{file_id}"
            size = int(info["size"]) if str(info.get("size", "")).isdigit() else None
            return [cls._item(url, file_id, fname, direct, size, metadata={"type": "file"})]
        except Exception:
            return [cls._item(url, file_id, f"nova-{file_id}", direct, metadata={"type": "file"})]


# ---------------------------------------------------------------------------
# 54. Flickr (flickr.com, www.flickr.com)
# ---------------------------------------------------------------------------
class FlickrProvider(HostedProvider):
    id, hosts = "flickr", ("flickr.com", "www.flickr.com")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', text) or \
            re.search(r'href=["\'](https?://live\.staticflickr\.com/[^"\']+)["\']', text)
        if m:
            direct = html.unescape(m.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Flickr photo link not found")


# ---------------------------------------------------------------------------
# 55. VSCO (vsco.co)
# ---------------------------------------------------------------------------
class VSCOProvider(HostedProvider):
    id, hosts = "vsco", ("vsco.co",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'window\.__PRELOADED_STATE__\s*=\s*({.+?});</script>', text)
        if m:
            try:
                state = json.loads(m.group(1))
                medias = state.get("medias", {}).get("byId", {})
                for item_dict in medias.values():
                    media = item_dict.get("media", {})
                    direct = media.get("videoUrl") or ("https://" + media["responsiveUrl"] if "responsiveUrl" in media else None)
                    if direct:
                        fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "vsco_media"
                        return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
            except Exception:
                pass
        og = re.search(r'property=["\']og:(?:video|image)["\'][^>]*content=["\']([^"\']+)["\']', text)
        if og:
            direct = html.unescape(og.group(1))
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("VSCO media not found")


# ---------------------------------------------------------------------------
# 56. Twitter / X (twitter.com, x.com, fxtwitter.com, vxtwitter.com)
# ---------------------------------------------------------------------------
class TwitterProvider(HostedProvider):
    id, hosts = "twitter", ("twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        status_id = parts[2] if len(parts) >= 3 and parts[1] == "status" else parts[-1]
        data = _json(f"https://api.fxtwitter.com/2/status/{status_id}", secrets)
        tweet = data.get("status") or data.get("tweet") or {}
        media = tweet.get("media") or {}
        items: list[ResolvedItem] = []
        seen: set[str] = set()

        def _add_video(vid: dict[str, Any], idx: int) -> None:
            direct = vid.get("url")
            if not direct and isinstance(vid.get("formats"), list):
                mp4s = [f for f in vid["formats"] if isinstance(f, dict) and f.get("container") == "mp4" and f.get("url")]
                if mp4s:
                    mp4s.sort(key=lambda f: int(f.get("bitrate") or 0), reverse=True)
                    direct = mp4s[0]["url"]
            if direct and direct not in seen:
                seen.add(direct)
                vid_id = str(vid.get("id") or f"{status_id}_{idx}")
                fname = f"{status_id}.mp4" if idx == 0 else f"{status_id}_{idx + 1}.mp4"
                items.append(cls._item(url, f"vid:{vid_id}", fname, direct, metadata={"type": "file"}))

        def _add_photo(photo: dict[str, Any]) -> None:
            direct = photo.get("url")
            if direct and direct not in seen:
                seen.add(direct)
                fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or f"{status_id}.jpg"
                items.append(cls._item(url, f"photo:{fname}", fname, direct, metadata={"type": "file"}))

        vid_idx = 0
        for vid in media.get("videos") or []:
            if isinstance(vid, dict):
                _add_video(vid, vid_idx)
                vid_idx += 1
        for photo in media.get("photos") or []:
            if isinstance(photo, dict):
                _add_photo(photo)
        for entry in media.get("all") or []:
            if not isinstance(entry, dict):
                continue
            mtype = str(entry.get("type") or "").lower()
            if mtype in ("video", "gif"):
                _add_video(entry, vid_idx)
                vid_idx += 1
            elif mtype == "photo":
                _add_photo(entry)
        if items:
            return items
        raise ProviderUnavailable("Twitter media not found in tweet")


# ---------------------------------------------------------------------------
# 57. TikTok (tiktok.com, www.tiktok.com, vm.tiktok.com, vt.tiktok.com)
# ---------------------------------------------------------------------------
class TikTokProvider(HostedProvider):
    id = "tiktok"
    hosts = ("tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        try:
            data = _json(f"https://www.tikwm.com/api/?url={urllib.parse.quote(url)}", secrets).get("data", {})
            direct = data.get("play") or data.get("wmplay")
            if direct:
                fname = f"tiktok_{data.get('id', 'video')}.mp4"
                return [cls._item(url, str(data.get("id", "video")), fname, direct, data.get("size"), metadata={"type": "file"})]
        except Exception:
            pass
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        og = re.search(r'property=["\']og:video["\'][^>]*content=["\']([^"\']+)["\']', text)
        if og:
            direct = html.unescape(og.group(1))
            return [cls._item(url, urllib.parse.urlsplit(final).path, "tiktok_video.mp4", direct, metadata={"type": "file"})]
        raise ProviderUnavailable("TikTok video not found")


# ---------------------------------------------------------------------------
# 58. Pinterest (pinterest.com, www.pinterest.com, pin.it)
# ---------------------------------------------------------------------------
class PinterestProvider(HostedProvider):
    id, hosts = "pinterest", ("pinterest.com", "www.pinterest.com", "pin.it")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        direct: str | None = None
        for prop in ("og:video", "og:image"):
            for tag_m in re.finditer(r"<meta\b[^>]+>", text, re.I):
                tag = tag_m.group(0)
                if re.search(rf'''(?:property|name)=["']{re.escape(prop)}["']''', tag, re.I):
                    cm = re.search(r'''content=["']([^"']+)["']''', tag, re.I)
                    if cm:
                        direct = html.unescape(cm.group(1))
                        break
            if direct:
                break
        if direct:
            # Prefer full-resolution original if the same pinimg hash appears under /originals/
            hash_m = re.search(r"i\.pinimg\.com/\d+x/([0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]+)\.", direct, re.I)
            if hash_m:
                orig_m = re.search(
                    rf"https://i\.pinimg\.com/originals/{re.escape(hash_m.group(1))}\.[a-z0-9]+",
                    text,
                    re.I,
                )
                if orig_m:
                    direct = orig_m.group(0)
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Pinterest pin media not found")


# ---------------------------------------------------------------------------
# 59. Odysee (odysee.com)
# ---------------------------------------------------------------------------
class OdyseeProvider(HostedProvider):
    id, hosts = "odysee", ("odysee.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        direct: str | None = None
        ld = re.search(r'"contentUrl"\s*:\s*"([^"]+)"', text)
        if ld:
            direct = html.unescape(ld.group(1).replace("\\/", "/"))
        if not direct:
            og = re.search(r'property=["\']og:video(?::url)?["\'][^>]*content=["\']([^"\']+)["\']', text)
            if og:
                cand = html.unescape(og.group(1))
                if "/$/embed/" not in cand:
                    direct = cand
        if direct:
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "odysee_video.mp4"
            item = cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})
            item.headers = {
                "Referer": "https://odysee.com/",
                "Origin": "https://odysee.com",
                "Accept": "*/*",
            }
            return [item]
        raise ProviderUnavailable("Odysee video stream not found")


# ---------------------------------------------------------------------------
# 60. Rumble (rumble.com)
# ---------------------------------------------------------------------------
class RumbleProvider(HostedProvider):
    id, hosts = "rumble", ("rumble.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        m = re.search(r'"embedUrl":\s*"https://rumble\.com/embed/([^/"]+)', text) or \
            re.search(r'/embedJS/u3\?.*?v=([^"&]+)', text) or \
            re.search(r'https://rumble\.com/embed/([a-zA-Z0-9]+)', text)
        embed_id = m.group(1) if m else None
        if embed_id:
            api_url = f"https://rumble.com/embedJS/u3?request=video&ver=2&v={embed_id}"
            data = _json(api_url, secrets)
            ua = data.get("ua", {})
            mp4_dict = ua.get("mp4", {})
            best = next(iter(reversed(list(mp4_dict.values()))), None)
            if best and isinstance(best, dict) and best.get("url"):
                fname = f"{data.get('title', 'rumble')}.mp4"
                return [cls._item(url, embed_id, fname, best["url"], metadata={"type": "file"})]
        og = re.search(r'property=["\']og:video["\'][^>]*content=["\']([^"\']+)["\']', text)
        if og:
            direct = html.unescape(og.group(1))
            return [cls._item(url, urllib.parse.urlsplit(final).path, "rumble_video.mp4", direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Rumble video link not found")


# ---------------------------------------------------------------------------
# 61. DailyMotion (dailymotion.com, dai.ly)
# ---------------------------------------------------------------------------
class DailyMotionProvider(HostedProvider):
    id, hosts = "dailymotion", ("dailymotion.com", "dai.ly")
    _HEADERS: ClassVar[dict[str, str]] = {
        "Referer": "https://www.dailymotion.com/",
        "Origin": "https://www.dailymotion.com",
        "Accept": "*/*",
    }

    @classmethod
    def _build_item(cls, url: str, vid_id: str, name: str, direct: str) -> ResolvedItem:
        meta: dict[str, Any] = {"type": "file"}
        if ".m3u8" in urllib.parse.urlsplit(direct).path.lower() or ".m3u8" in direct.lower():
            meta["supports_ranges"] = False
        item = cls._item(url, vid_id, name, direct, metadata=meta)
        item.headers = dict(cls._HEADERS)
        return item

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        vid_id = [p for p in parsed.path.split("/") if p][-1]
        try:
            meta = _json(f"https://www.dailymotion.com/player/metadata/video/{vid_id}", secrets)
            qualities = meta.get("qualities", {})
            for q_list in qualities.values():
                for item in q_list:
                    if item.get("url"):
                        title = meta.get("title") or f"dailymotion_{vid_id}"
                        return [cls._build_item(url, vid_id, f"{title}.mp4", item["url"])]
        except Exception:
            pass
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        og = re.search(r'property=["\']og:video["\'][^>]*content=["\']([^"\']+)["\']', text)
        if og:
            direct = html.unescape(og.group(1))
            return [cls._build_item(url, vid_id, f"dailymotion_{vid_id}.mp4", direct)]
        raise ProviderUnavailable("DailyMotion video not found")


# ---------------------------------------------------------------------------
# 62. Twitch (twitch.tv, www.twitch.tv, clips.twitch.tv)
# ---------------------------------------------------------------------------
class TwitchProvider(HostedProvider):
    id, hosts = "twitch", ("twitch.tv", "www.twitch.tv", "clips.twitch.tv")
    _GQL_CLIENT_ID: ClassVar[str] = "kimne78kx3ncx6brgo4mv6wki5h1ko"
    _CLIP_QUERY_HASH: ClassVar[str] = "36b89d2507fce29e5ca551df756d27c1cfe079e2609642b4390aa4c35796eb11"

    @staticmethod
    def _clip_slug(url: str) -> str | None:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        parts = [p for p in parsed.path.split("/") if p]
        if host == "clips.twitch.tv" and parts:
            if parts[0] == "embed":
                return urllib.parse.parse_qs(parsed.query).get("clip", [None])[0]
            return parts[0]
        for idx, part in enumerate(parts):
            if part == "clip" and idx + 1 < len(parts):
                return parts[idx + 1]
        return None

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        slug = cls._clip_slug(url)
        if slug:
            try:
                gql_resp = _post_json(
                    "https://gql.twitch.tv/gql",
                    json_body={
                        "operationName": "VideoAccessToken_Clip",
                        "variables": {"slug": slug},
                        "extensions": {
                            "persistedQuery": {
                                "version": 1,
                                "sha256Hash": cls._CLIP_QUERY_HASH,
                            }
                        },
                    },
                    headers={"Client-ID": cls._GQL_CLIENT_ID, "Content-Type": "application/json"},
                    secrets=secrets,
                )
                clip = (gql_resp.get("data") or {}).get("clip") or {}
                qualities = clip.get("videoQualities") or []
                access = clip.get("playbackAccessToken") or {}
                sig = access.get("signature") or ""
                token = access.get("value") or ""
                if qualities and isinstance(qualities[0], dict) and qualities[0].get("sourceURL"):
                    source_url = qualities[0]["sourceURL"]
                    if sig and token:
                        sep = "&" if "?" in source_url else "?"
                        direct = f"{source_url}{sep}{urllib.parse.urlencode({'sig': sig, 'token': token})}"
                    else:
                        direct = source_url
                    fname = urllib.parse.urlsplit(source_url).path.rsplit("/", 1)[-1] or f"{slug}.mp4"
                    return [cls._item(url, slug, fname, direct, metadata={"type": "file"})]
            except Exception:
                pass
        body, final, _ = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        src = re.search(r'<source[^>]+src=["\']([^"\']+)["\']', text)
        direct: str | None = html.unescape(src.group(1)) if src else None
        if not direct:
            og = re.search(r'property=["\']og:video(?::url)?["\'][^>]*content=["\']([^"\']+)["\']', text)
            if og:
                cand = html.unescape(og.group(1))
                cand_split = urllib.parse.urlsplit(cand)
                if "clips.twitch.tv/embed" not in cand and "player.twitch.tv" not in cand and "/embed" not in cand_split.path:
                    direct = cand
        if direct:
            fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "twitch_clip.mp4"
            return [cls._item(url, urllib.parse.urlsplit(final).path, fname, direct, metadata={"type": "file"})]
        raise ProviderUnavailable("Twitch clip or video not found")


# ---------------------------------------------------------------------------
# 63. Chevereto Generic (pattern crawler for independent Chevereto instances)
# ---------------------------------------------------------------------------
class CheveretoGenericProvider(CheveretoBaseProvider):
    id = "chevereto_generic"
    hosts = ("*chevereto*",)

    @classmethod
    def match_path(cls, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in ("/a/", "/album/", "/i/", "/img/", "/image/", "/video/", "/videos/"))


# ---------------------------------------------------------------------------
# 64. OwnCloud / Nextcloud (pattern crawler for self-hosted instances)
# ---------------------------------------------------------------------------
class OwnCloudProvider(HostedProvider):
    id = "owncloud"
    hosts = ("*owncloud*", "*nextcloud*")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        parts = [p for p in parsed.path.split("/") if p]
        share_token = parts[-1] if parts else ""
        if len(parts) >= 2 and parts[-2] == "s":
            share_token = parts[-1]
        direct = f"{origin}/index.php/s/{share_token}/download"
        return [cls._item(url, share_token, f"owncloud_{share_token}", direct, metadata={"type": "file"})]

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        return cls.resolve(url, secrets)


# ---------------------------------------------------------------------------
# 65. Discourse (pattern crawler for Discourse forums)
# ---------------------------------------------------------------------------
class DiscourseProvider(HostedProvider):
    id = "discourse"
    hosts = ("*discourse*", "forums.plex.tv", "meta.discourse.org")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        # Direct attachment in /uploads/
        if "/uploads/" in parsed.path:
            fname = parsed.path.rsplit("/", 1)[-1]
            return [cls._item(url, parsed.path, fname, url, metadata={"type": "file"})]
        parts = [p for p in parsed.path.split("/") if p]
        topic_id = None
        if len(parts) >= 2 and parts[0] == "t":
            topic_id = parts[2] if len(parts) >= 3 else parts[1]
        if not topic_id:
            raise ProviderUnavailable("Discourse topic ID could not be identified")
        data = _json(f"{origin}/t/{topic_id}.json", secrets)
        posts = data.get("post_stream", {}).get("posts", [])
        items = []
        for p in posts:
            cooked = p.get("cooked", "")
            for m in re.finditer(r'href=["\']([^"\']*(?:/uploads/|/original/)[^"\']+)["\']', cooked):
                direct = urllib.parse.urljoin(origin, html.unescape(m.group(1)))
                fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]
                items.append(cls._item(url, direct, fname, direct, metadata={"type": "file"}))
        if items:
            return items
        raise ProviderUnavailable("No downloadable attachments found in Discourse topic")


# ---------------------------------------------------------------------------
# 66. WordPress Media (pattern crawler for WP instances)
# ---------------------------------------------------------------------------
class WordPressMediaProvider(HostedProvider):
    id = "wordpress_media"
    hosts = ("*wordpress*",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if "/wp-content/uploads/" in parsed.path:
            fname = parsed.path.rsplit("/", 1)[-1]
            return [cls._item(url, parsed.path, fname, url, metadata={"type": "file"})]
        try:
            from . import hosted as _hosted_mod
            api_url = f"{origin}/wp-json/wp/v2/media?per_page=20"
            if _json is not _hosted_mod._json:
                data = _json(api_url, secrets)
            else:
                body, _, _ = _fetch(api_url, secrets, True)
                data = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                data = data.get("data") or ([data] if any(k in data for k in ("source_url", "guid", "media_details")) else [])
            items = []
            for m in data:
                if not isinstance(m, dict):
                    continue
                guid = m.get("guid") if isinstance(m.get("guid"), dict) else {}
                media_details = m.get("media_details") if isinstance(m.get("media_details"), dict) else {}
                sizes = media_details.get("sizes") if isinstance(media_details.get("sizes"), dict) else {}
                full_size = sizes.get("full") if isinstance(sizes.get("full"), dict) else {}
                direct = m.get("source_url") or guid.get("rendered") or full_size.get("source_url")
                if direct:
                    direct = html.unescape(str(direct).strip())
                    fname = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or f"wp-media-{m.get('id', 'file')}"
                    items.append(cls._item(url, str(m.get("id", fname)), fname, direct, metadata={"type": "file"}))
            if items:
                return items
        except Exception:
            pass
        raise ProviderUnavailable("WordPress media could not be resolved")


CYBERDROP_PROVIDERS = [
    VikingfileProvider, FilesterProvider, KoofrProvider, FileditchProvider,
    IceyfileProvider, CyberfileProvider, ImgLikeProvider, ImagePondProvider,
    ImgBBProvider, CatboxProvider, UploadEEProvider, BunkrProvider,
    AnonTransferProvider, PCloudProvider, OneDriveProvider, DropboxProvider,
    BoxProvider, PostImgProvider, ImgBoxProvider, ImageBamProvider,
    ImxToProvider, ImageVenueProvider, PixHostProvider, ImgurProvider,
    StreamableProvider,
    SendVidProvider, WhypItProvider,
    BuzzHeavierProvider, PillowCaseProvider, MixdropProvider, DoodstreamProvider,
    StreamtapeProvider, VoeProvider, FuckingFastProvider, DatanodesProvider, WebmshareProvider,
    SendNowProvider, GiphyProvider, ClypItProvider, BandcampProvider,
    ViprProvider, WeTransferProvider, CloudMailRuProvider,
    YandexDiskProvider, RootzProvider, GUploadProvider, ArchiveOrgProvider,
    NovaStorageProvider, FlickrProvider, VSCOProvider, TwitterProvider,
    TikTokProvider, PinterestProvider, OdyseeProvider, RumbleProvider,
    DailyMotionProvider, TwitchProvider, CheveretoGenericProvider,
    OwnCloudProvider, DiscourseProvider, WordPressMediaProvider,
    ]
