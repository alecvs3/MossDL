"""Providers for high-frequency mod file lockers (ModsFire, SimFileShare, ShareMods)."""
from __future__ import annotations

import html
import json
import re
import urllib.parse
from html.parser import HTMLParser
from typing import Any, ClassVar

from .. import http_client
from ..content_disposition import filename_from_disposition
from ..errors import NeedsCaptcha, NeedsUser, ProviderMappedError, ProviderUnavailable
from ..models import ResolvedItem
from ..page_state_detector import CLOUDFLARE_CHALLENGE, TURNSTILE_WIDGET
from ..reliability import has_html_prefix
from .hosted import HostedProvider, _headers, _safe_name

_MAX_HTML_BYTES = 2 * 1024 * 1024
_HTML_CTYPES = ("text/html", "application/xhtml+xml")

_NOT_FOUND_RE = re.compile(
    r"(?:file\s+not\s+found|page\s+not\s+found|file\s+(?:was|has\s+been)\s+(?:deleted|removed)|404\s+not\s+found)",
    re.I,
)
_CAPTCHA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("turnstile", TURNSTILE_WIDGET),
    ("recaptcha", re.compile(r"g-recaptcha|google\.com/recaptcha/api", re.I)),
    ("hcaptcha", re.compile(r"h-captcha|hcaptcha\.com/1/api", re.I)),
    ("cloudflare", CLOUDFLARE_CHALLENGE),
)
_COUNTDOWN_RE = re.compile(
    r"(?:please\s+wait\s+\d+\s*(?:sec|second)|seconds?\s+remaining|countdown|download\s+link\s+will\s+be\s+ready)",
    re.I,
)


class _FormParser(HTMLParser):
    """Minimal stdlib HTML form extractor for locker POST stages."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag.lower() == "form":
            self._current = {
                "action": attr_map.get("action", ""),
                "method": attr_map.get("method", "get").lower(),
                "inputs": {},
            }
            self.forms.append(self._current)
        elif tag.lower() == "input" and self._current is not None:
            if attr_map.get("type", "").lower() == "password":
                self._current["account"] = True
                return
            name = attr_map.get("name", "").strip()
            if not name:
                return
            itype = attr_map.get("type", "text").lower()
            if itype in ("checkbox", "radio") and "checked" not in attr_map:
                return
            self._current["inputs"].setdefault(name, attr_map.get("value", ""))

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form":
            self._current = None


def _detect_captcha_or_waf(markup: str, status: int, url: str, host_label: str) -> NeedsUser | None:
    for captcha_type, pattern in _CAPTCHA_PATTERNS:
        if pattern.search(markup):
            return NeedsCaptcha(
                f"{host_label} requires {captcha_type} verification",
                captcha_type=captcha_type,
                params={"url": url},
            )
    if status in (401, 403):
        return NeedsUser(
            f"{host_label} blocked automated access (HTTP {status})",
            action="browser_handoff",
            challenge={"url": url, "status": status},
        )
    return None


def _extract_filename_from_cd(content_disposition: str) -> str | None:
    name = filename_from_disposition(content_disposition)
    return _safe_name(name) if name else None


def _extract_total_size(headers: dict[str, str]) -> int | None:
    cr = headers.get("content-range", "")
    m = re.search(r"/(\d+)\s*$", cr)
    if m:
        return int(m.group(1))
    cl = headers.get("content-length", "").strip()
    if cl.isdigit():
        return int(cl)
    return None


def _extract_title_filename(markup: str, fallback: str) -> str:
    for pat in (
        r'<h[12][^>]*class=["\'][^"\']*(?:name-file|file-name|filename|title)[^"\']*["\'][^>]*>(.*?)</h[12]>',
        r"<h1[^>]*>(.*?)</h1>",
        r"<title[^>]*>(.*?)</title>",
    ):
        m = re.search(pat, markup, re.I | re.S)
        if m:
            cleaned = re.sub(r"<[^>]+>", "", html.unescape(m.group(1))).strip()
            cleaned = re.sub(r"\s*[-|]\s*(?:ModsFire|SimFileShare|ShareMods|Download).*$", "", cleaned, flags=re.I).strip()
            cleaned = re.sub(r"^Download\s+", "", cleaned, flags=re.I).strip()
            if cleaned and len(cleaned) <= 180:
                return _safe_name(cleaned, fallback)
    return _safe_name(fallback, "download")


def _http_get_html(url: str, headers: dict[str, str], timeout: float, host_label: str) -> tuple[str, str, int]:
    try:
        resp = http_client.request("GET", url, headers=headers, timeout=timeout, stream=True)
    except Exception as exc:
        raise ProviderUnavailable(f"{host_label} request failed: {exc}") from exc
    with resp:
        status = int(getattr(resp, "status", 200))
        final_url = str(resp.geturl() or url)
        raw = resp.read(_MAX_HTML_BYTES + 1)
        if len(raw) > _MAX_HTML_BYTES:
            raise ProviderUnavailable(f"{host_label} page exceeded size limit")
        markup = raw.decode("utf-8", errors="replace")
        if status == 404:
            raise ProviderMappedError(f"{host_label} file not found", "not_found", 404)
        gate = _detect_captcha_or_waf(markup, status, final_url, host_label)
        if gate is not None:
            raise gate
        if status in (408, 425, 429, 500, 502, 503, 504):
            raise ProviderMappedError(f"{host_label} returned HTTP {status}", "retryable", status)
        if status >= 400:
            raise ProviderUnavailable(f"{host_label} returned HTTP {status}")
        if _NOT_FOUND_RE.search(markup):
            raise ProviderMappedError(f"{host_label} file not found", "not_found", 404)
        return markup, final_url, status


def _probe_direct_file(
    target_url: str,
    source_url: str,
    fallback_name: str,
    headers: dict[str, str],
    timeout: float,
    host_label: str,
) -> tuple[str, str, int | None]:
    """Probe a candidate download URL and guarantee it serves file bytes rather than HTML."""
    probe_headers = {**headers, "Referer": source_url, "Range": "bytes=0-511"}
    try:
        resp = http_client.request("GET", target_url, headers=probe_headers, timeout=timeout, stream=True)
    except Exception as exc:
        raise ProviderUnavailable(f"{host_label} probe failed: {exc}") from exc
    with resp:
        status = int(getattr(resp, "status", 200))
        final_url = str(resp.geturl() or target_url)
        resp_headers = {k.lower(): str(v) for k, v in (resp.headers or {}).items()}
        if status == 404:
            raise ProviderMappedError(f"{host_label} download target not found", "not_found", 404)
        if status in (401, 403):
            raise NeedsUser(
                f"{host_label} download requires browser verification (HTTP {status})",
                action="browser_handoff",
                challenge={"url": final_url, "status": status},
            )
        if status in (408, 425, 429, 500, 502, 503, 504):
            raise ProviderMappedError(f"{host_label} download returned HTTP {status}", "retryable", status)
        if status not in (200, 206):
            raise ProviderUnavailable(f"{host_label} download returned HTTP {status}")

        prefix = resp.read(512)
        ctype = resp_headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if not prefix or ctype in _HTML_CTYPES or has_html_prefix(prefix):
            snippet = (prefix + resp.read(8192)).decode("utf-8", errors="replace")
            gate = _detect_captcha_or_waf(snippet, status, final_url, host_label)
            if gate is not None:
                raise gate
            if _COUNTDOWN_RE.search(snippet):
                raise NeedsUser(
                    f"{host_label} requires completing a countdown gate in the browser",
                    action="browser_handoff",
                    challenge={"url": final_url, "reason": "countdown_gate"},
                )
            raise NeedsUser(
                f"{host_label} returned an HTML interstitial instead of a file",
                action="browser_handoff",
                challenge={"url": final_url, "reason": "html_response"},
            )

        cd_name = _extract_filename_from_cd(resp_headers.get("content-disposition", ""))
        url_name = _safe_name(urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1], "")
        filename = cd_name or (url_name if "." in url_name else "") or _safe_name(fallback_name, "download")
        size = _extract_total_size(resp_headers)
        return final_url, filename, size


class ModsfireProvider(HostedProvider):
    """Resolver for ModsFire (modsfire.com) two-step mod download pages."""

    id: ClassVar[str] = "modsfire"
    hosts: ClassVar[tuple[str, ...]] = ("modsfire.com",)

    @staticmethod
    def _target(markup: str, final_url: str) -> str | None:
        target: str | None = None
        for pattern in (
            r'href\s*=\s*["\'](https?://(?:www\.)?modsfire\.com/d/[^"\'\s<>]+)["\']',
            r'href\s*=\s*["\'](/d/[A-Za-z0-9_-]+)["\']',
            r'class\s*=\s*["\'][^"\']*download-button[^"\']*["\'][^>]*href\s*=\s*["\']([^"\'\s<>]+)["\']',
            r'href\s*=\s*["\']([^"\'\s<>]+)["\'][^>]*class\s*=\s*["\'][^"\']*download-button[^"\']*["\']',
        ):
            m = re.search(pattern, markup, re.I)
            if m:
                target = urllib.parse.urljoin(final_url, html.unescape(m.group(1)))
                break
        return target

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if not cls.match(url):
            raise ProviderUnavailable("URL is not a ModsFire link")
        headers = _headers(secrets)
        timeout = float((secrets or {}).get("timeout", 20))
        parsed = urllib.parse.urlsplit(url)
        slug = parsed.path.strip("/").split("/")[-1] or "modsfire_file"

        if parsed.path.startswith("/d/"):
            direct_url, filename, size = _probe_direct_file(url, url, slug, headers, timeout, "ModsFire")
            return [ResolvedItem(cls.id, url, filename, direct_url=direct_url, size=size, headers={**headers, "Referer": url})]

        markup, final_url, _ = _http_get_html(url, headers, timeout, "ModsFire")
        fallback_name = _extract_title_filename(markup, slug)

        target = cls._target(markup, final_url)
        # Generated links lead to a second HTML page. Follow only the
        # same-file, same-origin step, then require the matching file link.
        if target and urllib.parse.urlsplit(target).path.startswith("/download/"):
            step = urllib.parse.urlsplit(target)
            if (step.netloc != parsed.netloc or step.scheme != parsed.scheme
                    or not step.path.startswith(f"/download/{slug}/")):
                raise ProviderUnavailable("Unexpected ModsFire generation target")
            markup, final_url, _ = _http_get_html(target, {**headers, "Referer": final_url}, timeout, "ModsFire")
            target = cls._target(markup, final_url)
            if target and urllib.parse.urlsplit(target).path.rstrip("/") != f"/d/{slug}":
                raise ProviderUnavailable("ModsFire file identifier changed")

        if target and not cls.match(target):
            raise ProviderUnavailable("Unexpected external ModsFire target")
        if not target:
            if _COUNTDOWN_RE.search(markup):
                raise NeedsUser(
                    "ModsFire requires completing a countdown timer in the browser",
                    action="browser_handoff",
                    challenge={"url": final_url, "reason": "countdown_gate"},
                )
            raise ProviderUnavailable("ModsFire download link was not found on the page")

        direct_url, filename, size = _probe_direct_file(target, final_url, fallback_name, headers, timeout, "ModsFire")
        return [
            ResolvedItem(
                cls.id,
                url,
                filename,
                direct_url=direct_url,
                size=size,
                headers={**headers, "Referer": final_url},
            )
        ]


class SimFileShareProvider(HostedProvider):
    """Resolver for SimFileShare (simfileshare.net and simfil.es short links)."""

    id: ClassVar[str] = "simfileshare"
    hosts: ClassVar[tuple[str, ...]] = ("simfileshare.net", "simfil.es")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if not cls.match(url):
            raise ProviderUnavailable("URL is not a SimFileShare link")
        headers = _headers(secrets)
        timeout = float((secrets or {}).get("timeout", 20))
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        slug = parsed.path.strip("/").split("/")[-1] or "simfileshare_file"

        # Fast-path: /download/<id>/ or simfil.es/<id> often redirects directly to cdn.simfileshare.net
        if host == "simfil.es" or parsed.path.startswith("/download/"):
            try:
                direct_url, filename, size = _probe_direct_file(url, url, slug, headers, timeout, "SimFileShare")
                return [ResolvedItem(cls.id, url, filename, direct_url=direct_url, size=size, headers={**headers, "Referer": url})]
            except NeedsUser as exc:
                if (exc.challenge or {}).get("reason") != "html_response":
                    raise

        markup, final_url, _ = _http_get_html(url, headers, timeout, "SimFileShare")
        fallback_name = _extract_title_filename(markup, slug)

        target: str | None = None
        for pattern in (
            r'href\s*=\s*["\'](https?://(?:cdn\.)?simfileshare\.net/download/\d+/?[^"\'\s<>]*)["\']',
            r'href\s*=\s*["\'](/download/\d+/?)["\']',
        ):
            m = re.search(pattern, markup, re.I)
            if m:
                target = urllib.parse.urljoin(final_url, html.unescape(m.group(1)))
                break

        if not target:
            file_id_match = re.search(r"/(?:filedetails|download)/(\d+)", final_url)
            if file_id_match:
                target = f"https://simfileshare.net/download/{file_id_match.group(1)}/"

        if not target:
            raise ProviderUnavailable("SimFileShare download link was not found on the page")

        direct_url, filename, size = _probe_direct_file(target, final_url, fallback_name, headers, timeout, "SimFileShare")
        return [
            ResolvedItem(
                cls.id,
                url,
                filename,
                direct_url=direct_url,
                size=size,
                headers={**headers, "Referer": final_url},
            )
        ]


class ShareModsProvider(HostedProvider):
    """Resolver for ShareMods (sharemods.com) XFileSharing two-stage POST-form locker."""

    id: ClassVar[str] = "sharemods"
    hosts: ClassVar[tuple[str, ...]] = ("sharemods.com",)

    @staticmethod
    def _pick_download_form(markup: str, base_url: str) -> tuple[str, dict[str, str]] | None:
        parser = _FormParser()
        parser.feed(markup)
        for form in parser.forms:
            inputs = form["inputs"]
            op = str(inputs.get("op", "")).lower()
            if op in ("download1", "download2") or "method_free" in inputs or ("id" in inputs and "rand" in inputs):
                action = urllib.parse.urljoin(base_url, form["action"] or base_url)
                origin = urllib.parse.urlsplit(base_url)
                dest = urllib.parse.urlsplit(action)
                if form.get("account") or (dest.scheme, dest.netloc) != (origin.scheme, origin.netloc):
                    raise ProviderUnavailable("Refusing an account or cross-origin download form")
                return action, dict(inputs)
        # Never submit an unrelated account, search or newsletter form.
        return None

    @classmethod
    def _extract_direct_link(cls, markup: str, base_url: str) -> str | None:
        host_re = "|".join(re.escape(h) for h in cls.hosts)
        for pattern in (
            rf'href\s*=\s*["\'](https?://[^"\'\s<>]*(?:{host_re})[^"\'\s<>]*/(?:d|files|cgi-bin/dl\.cgi)/[^"\'\s<>]+)["\']',
            r'href\s*=\s*["\'](https?://[^"\'\s<>]+/cgi-bin/dl\.cgi/[^"\'\s<>]+)["\']',
            r'id\s*=\s*["\']downloadbtn["\'][^>]*href\s*=\s*["\']([^"\'\s<>]+)["\']',
            r'href\s*=\s*["\']([^"\'\s<>]+)["\'][^>]*id\s*=\s*["\']downloadbtn["\']',
            r'class\s*=\s*["\'][^"\']*(?:download-button|download-btn|downloadbtn|dl2-btn)[^"\']*["\'][^>]*href\s*=\s*["\'](https?://[^"\'\s<>]+)["\']',
            r'href\s*=\s*["\'](https?://[^"\'\s<>]+)["\'][^>]*class\s*=\s*["\'][^"\']*(?:download-button|download-btn|downloadbtn|dl2-btn)[^"\']*["\']',
        ):
            m = re.search(pattern, markup, re.I)
            if m:
                return urllib.parse.urljoin(base_url, html.unescape(m.group(1)))
        return None

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        label = cls.__name__.removesuffix("Provider")
        if not cls.match(url):
            raise ProviderUnavailable(f"URL is not a {label} link")
        headers = _headers(secrets)
        timeout = float((secrets or {}).get("timeout", 20))
        parsed = urllib.parse.urlsplit(url)
        slug = parsed.path.strip("/").split("/")[-1].removesuffix(".html") or f"{cls.id}_file"

        markup, current_url, _ = _http_get_html(url, headers, timeout, label)
        fallback_name = _extract_title_filename(markup, slug)

        # Follow up to 2 XFileSharing POST stages (download1 -> download2 -> direct link)
        for _ in range(2):
            direct_candidate = cls._extract_direct_link(markup, current_url)
            if direct_candidate:
                direct_url, filename, size = _probe_direct_file(
                    direct_candidate, current_url, fallback_name, headers, timeout, label
                )
                return [
                    ResolvedItem(
                        cls.id,
                        url,
                        filename,
                        direct_url=direct_url,
                        size=size,
                        headers={**headers, "Referer": current_url},
                    )
                ]

            form = cls._pick_download_form(markup, current_url)
            if not form:
                if _COUNTDOWN_RE.search(markup):
                    raise NeedsUser(
                        f"{label} requires completing a countdown gate in the browser",
                        action="browser_handoff",
                        challenge={"url": current_url, "reason": "countdown_gate"},
                    )
                raise ProviderUnavailable(f"{label} download form was not found on the page")

            action_url, form_fields = form
            encoded = urllib.parse.urlencode(form_fields).encode("utf-8")
            post_headers = {
                **headers,
                "Referer": current_url,
                "Content-Type": "application/x-www-form-urlencoded",
            }
            try:
                resp = http_client.request("POST", action_url, data=encoded, headers=post_headers, timeout=timeout, stream=True)
            except Exception as exc:
                raise ProviderUnavailable(f"{label} POST stage failed: {exc}") from exc

            with resp:
                status = int(getattr(resp, "status", 200))
                next_url = str(resp.geturl() or action_url)
                resp_headers = {k.lower(): str(v) for k, v in (resp.headers or {}).items()}
                ctype = resp_headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if status == 404:
                    raise ProviderMappedError(f"{label} file not found", "not_found", 404)
                if status in (408, 425, 429, 500, 502, 503, 504):
                    raise ProviderMappedError(f"{label} POST returned HTTP {status}", "retryable", status)

                prefix = resp.read(512)
                if status in (200, 206) and prefix and ctype not in _HTML_CTYPES and not has_html_prefix(prefix):
                    cd_name = _extract_filename_from_cd(resp_headers.get("content-disposition", ""))
                    filename = cd_name or fallback_name
                    size = _extract_total_size(resp_headers)
                    return [
                        ResolvedItem(
                            cls.id,
                            url,
                            filename,
                            direct_url=next_url,
                            size=size,
                            headers={**headers, "Referer": current_url},
                        )
                    ]

                body = prefix + resp.read(_MAX_HTML_BYTES)
                markup = body.decode("utf-8", errors="replace")
                current_url = next_url
                gate = _detect_captcha_or_waf(markup, status, current_url, label)
                if gate is not None:
                    raise gate
                if _NOT_FOUND_RE.search(markup):
                    raise ProviderMappedError(f"{label} file not found", "not_found", 404)

        direct_candidate = cls._extract_direct_link(markup, current_url)
        if direct_candidate:
            direct_url, filename, size = _probe_direct_file(
                direct_candidate, current_url, fallback_name, headers, timeout, label
            )
            return [
                ResolvedItem(
                    cls.id,
                    url,
                    filename,
                    direct_url=direct_url,
                    size=size,
                    headers={**headers, "Referer": current_url},
                )
            ]

        if _COUNTDOWN_RE.search(markup):
            raise NeedsUser(
                f"{cls.id} requires completing a countdown timer in the browser",
                action="browser_handoff",
                challenge={"url": current_url, "reason": "countdown_gate"},
            )
        raise ProviderUnavailable(f"{cls.id} did not yield a direct download link after POST stages")


class ModsbaseProvider(ShareModsProvider):
    """Resolver for ModsBase (XFileSharing Pro two-stage POST form locker)."""

    id: ClassVar[str] = "modsbase"
    hosts: ClassVar[tuple[str, ...]] = ("modsbase.com",)


class ModsfileProvider(ShareModsProvider):
    """Resolver for ModsFile (XFileSharing Pro two-stage POST form locker)."""

    id: ClassVar[str] = "modsfile"
    hosts: ClassVar[tuple[str, ...]] = ("modsfile.com",)


class ModrinthProvider(HostedProvider):
    """Official public API v2 resolver for Modrinth projects (modrinth.com)."""

    id: ClassVar[str] = "modrinth"
    hosts: ClassVar[tuple[str, ...]] = ("modrinth.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if not cls.match(url):
            raise ProviderUnavailable("URL is not a Modrinth project link")
        parsed = urllib.parse.urlsplit(url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2 or parts[0] not in {"mod", "plugin", "datapack", "shader", "resourcepack", "modpack", "project"}:
            raise ProviderUnavailable("Modrinth URL does not point to a downloadable project")
        slug = parts[1]
        api_url = f"https://api.modrinth.com/v2/project/{urllib.parse.quote(slug)}/version"
        headers = {**_headers(secrets, accept_json=True), "Accept": "application/json"}
        timeout = float((secrets or {}).get("timeout", 15))
        from .. import http_client
        resp = http_client.get(api_url, headers=headers, timeout=timeout)
        if resp.status == 404:
            raise ProviderMappedError("Modrinth project not found", "not_found", 404)
        if resp.status >= 400:
            raise ProviderUnavailable(f"Modrinth API returned HTTP {resp.status}")
        versions = json.loads(resp.read(_MAX_HTML_BYTES).decode("utf-8", errors="replace"))
        if not isinstance(versions, list) or not versions:
            raise ProviderUnavailable("Modrinth project has no published versions")
        files = versions[0].get("files") or []
        chosen = next((f for f in files if f.get("primary") and f.get("url")), None) or next((f for f in files if f.get("url")), None)
        if not chosen:
            raise ProviderUnavailable("Modrinth latest version has no downloadable file")
        return [
            ResolvedItem(
                cls.id,
                url,
                str(chosen.get("filename") or f"{slug}.jar"),
                direct_url=str(chosen["url"]),
                size=int(chosen["size"]) if isinstance(chosen.get("size"), int) else None,
                metadata={"type": "file", "version_id": versions[0].get("id")},
            )
        ]


class SourceForgeProvider(HostedProvider):
    """Resolver for SourceForge direct file download URLs via downloads.sourceforge.net."""

    id: ClassVar[str] = "sourceforge"
    hosts: ClassVar[tuple[str, ...]] = ("sourceforge.net", "downloads.sourceforge.net")
    _CLI_UA: ClassVar[str] = "curl/8.7.1"

    @classmethod
    def _to_direct_mirror_url(cls, url: str) -> tuple[str, str]:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
        if host == "downloads.sourceforge.net":
            m = re.match(r"^/project/([^/]+)/(.+)$", path)
            if not m:
                raise ProviderUnavailable("SourceForge URL does not point to a project file")
            rel = m.group(2).rstrip("/")
            return f"https://downloads.sourceforge.net/project/{m.group(1)}/{rel}", urllib.parse.unquote(rel.rsplit("/", 1)[-1])
        m = re.match(r"^/projects/([^/]+)/files/(.+?)/download/?$", path)
        if not m:
            raise ProviderUnavailable("SourceForge URL does not point to a file download")
        project = m.group(1)
        rel = m.group(2).strip("/")
        if not rel or rel.lower() == "latest":
            target = f"https://sourceforge.net/projects/{project}/files/latest/download"
            fallback = f"{project}.bin"
        else:
            target = f"https://downloads.sourceforge.net/project/{project}/{rel}"
            fallback = urllib.parse.unquote(rel.rsplit("/", 1)[-1]) or f"{project}.bin"
        return target, fallback

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        """The link itself names the file, so nothing is requested."""
        target, name = cls._to_direct_mirror_url(url)
        if target.endswith("/latest/download"):
            raise ProviderUnavailable("SourceForge names its latest file only when it is downloaded")
        return [cls._item(url, target, name, None, metadata={"type": "file"})]

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if not cls.match(url):
            raise ProviderUnavailable("URL is not a SourceForge link")
        target, fallback = cls._to_direct_mirror_url(url)
        timeout = float((secrets or {}).get("timeout", 20))
        cli_headers = {"User-Agent": cls._CLI_UA, "Accept": "*/*", "Range": "bytes=0-511"}
        try:
            resp = http_client.request("GET", target, headers=cli_headers, timeout=timeout, stream=True)
        except Exception as exc:
            raise ProviderUnavailable(f"SourceForge probe failed: {exc}") from exc
        with resp:
            status = int(getattr(resp, "status", 200))
            final_url = str(resp.geturl() or target)
            resp_headers = {str(k).lower(): str(v) for k, v in getattr(resp, "headers", {}).items()}
            sample = resp.read(512)
            if status == 404:
                raise ProviderMappedError("SourceForge file not found", "not_found", 404)
            if status in (408, 425, 429, 500, 502, 503, 504):
                raise ProviderMappedError(f"SourceForge returned HTTP {status}", "retryable", status)
            if status >= 400:
                raise ProviderUnavailable(f"SourceForge returned HTTP {status}")
            ctype = resp_headers.get("content-type", "").lower()
            if "text/html" in ctype or has_html_prefix(sample):
                raise ProviderUnavailable("SourceForge returned HTML instead of a file")
            filename = _extract_filename_from_cd(resp_headers.get("content-disposition", ""))
            if not filename:
                leaf = urllib.parse.unquote(urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1])
                filename = leaf if "." in leaf else fallback
            size = _extract_total_size(resp_headers)
        return [
            ResolvedItem(
                cls.id,
                url,
                _safe_name(filename, fallback),
                direct_url=final_url,
                size=size,
                headers={"User-Agent": cls._CLI_UA},
                metadata={"type": "file"},
            )
        ]
