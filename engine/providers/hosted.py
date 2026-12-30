from __future__ import annotations

import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, ClassVar

from ..errors import NeedsCaptcha, NeedsUser, ProviderMappedError, ProviderUnavailable
from ..models import ResolvedItem
from . import google_drive_listing as drive


MAX_RESPONSE = 16 * 1024 * 1024
USER_AGENT = "transfer-manager/0.1"
BROWSER_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"


def parse_size(text: str) -> int | None:
    """"4.11 GB" as bytes. Hosts round it, so use it to describe a file, never to check one."""
    found = re.search(r"([\d.,]+)\s*([KMGT]?)i?B", text, re.I)
    return int(float(found[1].replace(",", "")) * 1024 ** " KMGT".index(found[2].upper() or " ")) if found else None


def wait_seconds(text: str) -> float | None:
    """The wait a host announces, such as "wait 1 hour, 56 minutes, 3 seconds"."""
    notice = re.search(r"(?:wait|attendre)\b[^<\d.]{0,60}((?:\d+\s*(?:hours?|heures?|minutes?|seconds?|secondes?)[,\s]*(?:and|et)?\s*)+)", text, re.I)
    if not notice:
        return None
    units = {"h": 3600, "m": 60, "s": 1}
    return float(sum(int(n) * units[u.lower()] for n, u in re.findall(r"(\d+)\s*([hms])", notice[1], re.I)))


def raise_for_host_status(host: str, status: int) -> None:
    """Turn a file host's HTTP refusal into the engine's categories."""
    if status == 404:
        raise ProviderMappedError(f"{host}: file not found or deleted", "not_found", 404)
    if status in {429, 509}:
        raise ProviderMappedError(f"{host} is limiting requests (HTTP {status})", "rate_limited", status)
    if status >= 500:
        raise ProviderMappedError(f"{host} is unavailable (HTTP {status})", "transient_network", status)
    if status >= 400:
        raise ProviderUnavailable(f"{host} refused the page (HTTP {status})")


_BLOCKED = re.compile(r"you have been blocked|you are unable to access|\berror code:? 10\d\d\b", re.I)


def raise_if_checked(response: Any, url: str) -> None:
    """Report a Cloudflare browser check as one, and a site that is down as down, before the status is read as a refusal."""
    host = urllib.parse.urlsplit(url).hostname or "The site"
    status = response.status
    if status in {521, 522, 523}:
        raise ProviderMappedError(f"{host} is down: Cloudflare could not reach it (HTTP {status})", "transient_network", status)
    if status not in {401, 403, 429, 503}:
        return
    from ..page_state_detector import detect_bot_and_waf
    headers = dict(response.headers.items()) if response.headers else {}
    page = response.read(MAX_RESPONSE).decode("utf-8", "replace")
    signals, _vendor = detect_bot_and_waf(status, headers, page)
    if "cf_mitigated_header" in signals or ("cloudflare_challenge" in signals and not _BLOCKED.search(page)):
        check = NeedsCaptcha(f"{host} requires a browser check", "browser_session",
                             {"url": url, "page_url": url, "host": host})
        check.status_code = status
        raise check


def response_cookies(response: Any) -> dict[str, str]:
    """The cookies a response set, for a form whose session must outlive the plugin process."""
    pairs = [value.split(";", 1)[0].partition("=") for key, value in response.headers.items() if key.lower() == "set-cookie"]
    return {name.strip(): value for name, _, value in pairs if name.strip()}


def browser_headers(
    secrets: dict[str, Any] | None = None,
    url: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build browser-like headers that adopt cached clearance UA before falling back to BROWSER_USER_AGENT."""
    sec = secrets or {}
    ua = str(sec.get("user_agent") or "")
    if not ua and url:
        try:
            from ..http_client import clearance_cache
            entry = clearance_cache.get_clearance(url)
            if entry and entry.user_agent:
                ua = entry.user_agent
        except Exception:
            pass
    headers = {"User-Agent": ua or BROWSER_USER_AGENT, "Accept-Language": "en"}
    if extra:
        headers.update(extra)
    return headers


def merged_cookies(base: dict[str, str] | None, secrets: dict[str, Any] | None) -> dict[str, str]:
    """Merge provider session cookies with clearance/login cookies from secrets."""
    jar = dict(base or {})
    sec = secrets or {}
    if isinstance(sec.get("cookies"), dict):
        for k, v in sec["cookies"].items():
            if k and v is not None:
                jar.setdefault(str(k), str(v))
    if sec.get("cf_clearance") and "cf_clearance" not in jar:
        jar["cf_clearance"] = str(sec["cf_clearance"])
    return jar


def _headers(secrets: dict[str, Any] | None = None, accept_json: bool = False) -> dict[str, str]:
    secrets = secrets or {}
    accept_val = "application/json,text/plain,*/*" if accept_json else "text/html,application/json,*/*"
    ua = str(secrets.get("user_agent") or USER_AGENT)
    value = {"User-Agent": ua, "Accept": accept_val}
    if secrets.get("referer"):
        value["Referer"] = str(secrets["referer"])
    cookies_list: list[str] = []
    if secrets.get("cookie"):
        cookies_list.append(str(secrets["cookie"]).strip("; "))
    if secrets.get("cf_clearance") and not any("cf_clearance=" in c for c in cookies_list):
        cookies_list.append(f"cf_clearance={secrets['cf_clearance']}")
    if isinstance(secrets.get("cookies"), dict):
        for ck_name, ck_val in secrets["cookies"].items():
            if not any(f"{ck_name}=" in c for c in cookies_list):
                cookies_list.append(f"{ck_name}={ck_val}")
    if cookies_list:
        value["Cookie"] = "; ".join(cookies_list)
    if secrets.get("api_token"):
        value["Authorization"] = f"Bearer {secrets['api_token']}"
    return value


def _fetch(url: str, secrets: dict[str, Any] | None = None, accept_json: bool = False) -> tuple[bytes, str, Any]:
    from .. import http_client
    headers = _headers(secrets, accept_json=accept_json)
    timeout = float((secrets or {}).get("timeout", 20))
    try:
        response = http_client.get(url, headers=headers, timeout=timeout)
        raise_if_checked(response, url)
        if response.status in {401, 403}:
            raise ProviderMappedError("provider authentication or access was rejected", "authentication_required", response.status)
        if response.status == 404:
            raise ProviderMappedError("provider item was not found", "not_found", response.status)
        if response.status in {408, 425, 429, 500, 502, 503, 504}:
            retry_after = response.headers.get("Retry-After") if response.headers else None
            raise ProviderMappedError("provider request is retryable", "retryable", response.status,
                                      float(retry_after) if retry_after and retry_after.isdigit() else None)
        if response.status >= 400:
            raise ProviderUnavailable(f"provider request failed with HTTP {response.status}")
        body = response.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            raise ProviderUnavailable("provider response exceeded the safety limit")
        return body, response.geturl() or url, response.headers
    except (NeedsUser, ProviderUnavailable):
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"provider request failed: {exc}") from exc


def _json(url: str, secrets: dict[str, Any] | None = None) -> dict[str, Any]:
    body, _, _ = _fetch(url, secrets, True)
    try:
        value = json.loads(body.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise ProviderUnavailable("provider returned malformed JSON") from exc
    if not isinstance(value, dict):
        raise ProviderUnavailable("provider returned an invalid JSON object")
    return value


def _selected(secrets: dict[str, Any] | None) -> set[str] | None:
    value = (secrets or {}).get("selected_item_ids")
    if value is None:
        return None
    if isinstance(value, str):
        return {part.strip() for part in value.split(",") if part.strip()}
    if isinstance(value, (list, tuple, set)):
        return {str(part) for part in value}
    raise ValueError("selected_item_ids must be an array or comma-separated string")


def _safe_name(value: str, fallback: str = "download") -> str:
    value = os.path.basename(urllib.parse.unquote(html.unescape(value))).strip()
    return value or fallback


def _links(body: bytes, base: str, allowed: tuple[str, ...] = ()) -> list[str]:
    text = body.decode("utf-8", errors="replace")
    result: list[str] = []
    seen: set[str] = set()
    for raw in re.findall(r"(?:href|src)\s*=\s*[\"']([^\"']+)", text, re.I):
        candidate = urllib.parse.urljoin(base, html.unescape(raw))
        parsed = urllib.parse.urlsplit(candidate)
        if parsed.scheme not in {"http", "https"}:
            continue
        if allowed and not any((parsed.hostname or "").lower().endswith(host) for host in allowed):
            continue
        if candidate not in seen:
            seen.add(candidate); result.append(candidate)
    return result


class HostedProvider:
    id: ClassVar[str] = "hosted"
    hosts: ClassVar[tuple[str, ...]] = ()
    folder_paths: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def match(cls, url: str) -> bool:
        parsed = urllib.parse.urlsplit(url)
        return parsed.scheme in {"http", "https"} and any((parsed.hostname or "").lower() == host or (parsed.hostname or "").lower().endswith("." + host) for host in cls.hosts)

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        """The file's name, and size when shown, from its page's title or heading. Requests no download."""
        from .page_details import details_from_page
        name, size = details_from_page(_fetch(url, secrets)[0].decode("utf-8", "replace"))
        if not name:
            raise ProviderUnavailable(f"{cls.id}'s page does not show a file name")
        return [cls._item(url, urllib.parse.urlsplit(url).path, name, None, size, metadata={"type": "file"})]

    @classmethod
    def _item(cls, source: str, item_id: str, name: str, direct: str | None, size: int | None = None,
              relative: str | None = None, metadata: dict[str, Any] | None = None) -> ResolvedItem:
        return ResolvedItem(cls.id, source, _safe_name(name, item_id), relative or _safe_name(name, item_id), size,
                            direct, metadata=metadata or {}, item_id=item_id)


class MediaFireProvider(HostedProvider):
    id, hosts = "mediafire", ("mediafire.com", "www.mediafire.com")

    @staticmethod
    def _parse_keys(url: str) -> tuple[str | None, str | None]:
        parsed = urllib.parse.urlsplit(url)
        path_parts = [p for p in parsed.path.split("/") if p]
        folder_key = None
        file_key = None
        if len(path_parts) >= 2 and path_parts[0] == "folder":
            folder_key = path_parts[1]
        elif len(path_parts) >= 2 and path_parts[0] in {"file", "file_premium"}:
            file_key = path_parts[1]
        elif parsed.query and not ("=" in parsed.query or "&" in parsed.query):
            file_key = parsed.query
        return folder_key, file_key

    @classmethod
    def _extract_direct_from_html(cls, body: bytes, final_url: str) -> str | None:
        text = body.decode("utf-8", "replace")
        # Check scrambled data url
        scrambled_match = re.search(r'data-scrambled-url\s*=\s*["\']([^"\']+)["\']', text, re.I)
        if scrambled_match:
            try:
                import base64
                decoded = base64.b64decode(scrambled_match.group(1)).decode("utf-8", "replace").strip()
                if decoded.startswith("http"):
                    return decoded
            except Exception:
                pass
        # Check download button href
        btn_match = re.search(r'<a[^>]+id\s*=\s*["\']downloadButton["\'][^>]+href\s*=\s*["\']([^"\']+)["\']', text, re.I)
        if not btn_match:
            btn_match = re.search(r'<a[^>]+href\s*=\s*["\']([^"\']+)["\'][^>]+id\s*=\s*["\']downloadButton["\']', text, re.I)
        if btn_match:
            direct = btn_match.group(1).strip()
            if not direct.startswith("javascript:") and not direct.startswith("#"):
                return urllib.parse.urljoin(final_url, html.unescape(direct))

        # Check regex download link pattern
        match = re.search(r"(?:download_link|downloadlink|download)\s*[:=]\s*[\"']([^\"']+)[\"']", text, re.I)
        if match:
            candidate = urllib.parse.urljoin(final_url, html.unescape(match.group(1)))
            if "mediafireusercontent" in candidate or "/download" in candidate:
                return candidate

        for candidate in _links(body, final_url, ("mediafire.com", "mediafireusercontent.com")):
            if "mediafireusercontent" in candidate.lower() or "/download" in candidate.lower():
                return candidate
        return None

    @classmethod
    def _page(cls, url: str, secrets: dict[str, Any] | None = None):
        body, final, headers = _fetch(url, secrets)
        direct = cls._extract_direct_from_html(body, final)
        return body, final, headers, direct

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        if re.match(r"^download\d+\.mediafire\.com$", host) or host.endswith(".mediafireusercontent.com") or host == "mediafireusercontent.com":
            direct_name = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1]).replace("+", " ").strip() or "download"
            return [cls._item(url, parsed.path, direct_name, url, None, metadata={"type": "file", "final_url": url})]

        folder_key, _ = cls._parse_keys(url)
        if folder_key:
            return [item for item in cls.enumerate(url, secrets) if (item.metadata or {}).get("type") == "file"]

        body, final, headers, direct = cls._page(url, secrets)
        if not direct:
            raise ProviderUnavailable("MediaFire download link was not present in the page")

        # Prioritize filename from direct download URL or page URL.
        # Do not copy the HTML landing page's Content-Type, Content-Length, or
        # Content-Disposition onto the resolved direct-file item: those headers
        # describe the landing page, not the actual download response.
        direct_name = urllib.parse.unquote(urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1]).replace("+", " ").strip()
        name = direct_name or urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1] or "download"
        return [cls._item(url, urllib.parse.urlsplit(final).path, name, direct, None,
                          metadata={"type": "file", "final_url": final})]

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        folder_key, file_key = cls._parse_keys(url)
        if folder_key or not file_key:
            return cls.enumerate(url, secrets)
        answer = _json("https://www.mediafire.com/api/1.5/file/get_info.php?response_format=json&quick_key="
                       + urllib.parse.quote(file_key), secrets)
        info = (answer.get("response") or {}).get("file_info") or {}
        if not info.get("filename"):
            raise ProviderUnavailable("MediaFire did not name the file")
        size = str(info.get("size") or "")
        return [cls._item(url, file_key, info["filename"], None, int(size) if size.isdigit() else None, metadata={"type": "file"})]

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        folder_key, _ = cls._parse_keys(url)
        if not folder_key:
            return cls.resolve(url, secrets)

        items: list[ResolvedItem] = []
        visited_folders: set[str] = set()

        def fetch_folder(fkey: str, path_prefix: str = "") -> None:
            if fkey in visited_folders or len(visited_folders) > 50:
                return
            visited_folders.add(fkey)
            chunk = 1
            while True:
                api_url = (f"https://www.mediafire.com/api/1.4/folder/get_content.php?"
                           f"folder_key={urllib.parse.quote(fkey)}&content_type=files&chunk={chunk}&chunk_size=1000&filter=public&response_format=json")
                try:
                    data = _json(api_url, secrets)
                except Exception:
                    break
                resp = data.get("response", {})
                content = resp.get("folder_content", {})
                files = content.get("files", [])
                for f in files:
                    quickkey = f.get("quickkey")
                    fname = f.get("filename") or quickkey or "file"
                    rel = f"{path_prefix}/{fname}".strip("/")
                    size = int(f["size"]) if str(f.get("size", "")).isdigit() else None
                    direct = f"https://www.mediafire.com/file/{quickkey}"
                    items.append(cls._item(url, quickkey, fname, direct, size, relative=rel,
                                           metadata={"type": "file", "mode": "tree", "hash": f.get("hash")}))
                if content.get("more_chunks") != "yes" or not files:
                    break
                chunk += 1

            # Check subfolders
            subchunk = 1
            while True:
                api_url = (f"https://www.mediafire.com/api/1.4/folder/get_content.php?"
                           f"folder_key={urllib.parse.quote(fkey)}&content_type=folders&chunk={subchunk}&chunk_size=1000&filter=public&response_format=json")
                try:
                    data = _json(api_url, secrets)
                except Exception:
                    break
                resp = data.get("response", {})
                content = resp.get("folder_content", {})
                subfolders = content.get("folders", [])
                for sf in subfolders:
                    sfkey = sf.get("folderkey")
                    sfname = sf.get("name") or sfkey
                    sub_rel = f"{path_prefix}/{sfname}".strip("/")
                    items.append(cls._item(url, f"folder:{sfkey}", sfname, None, None, relative=sub_rel,
                                           metadata={"type": "folder", "mode": "tree", "folder_key": sfkey}))
                    fetch_folder(sfkey, sub_rel)
                if content.get("more_chunks") != "yes" or not subfolders:
                    break
                subchunk += 1

        try:
            fetch_folder(folder_key)
        except Exception:
            pass

        if items:
            return items

        # Fallback to page scraping if API did not return items
        body, final, _, _ = cls._page(url, secrets)
        for index, candidate in enumerate(_links(body, final, ("mediafire.com", "mediafireusercontent.com"))):
            if "/file/" not in candidate and "download" not in candidate.lower():
                continue
            name = urllib.parse.urlsplit(candidate).path.rsplit("/", 1)[-1] or f"file-{index}"
            items.append(cls._item(url, f"mediafire:{index}:{candidate}", name, candidate, metadata={"type": "file", "mode": "tree"}))
        if not items:
            return cls.resolve(url, secrets)
        return items



class GoogleDriveProvider(HostedProvider):
    id, hosts = "google-drive", ("drive.google.com", "docs.google.com")

    @staticmethod
    def _id(url: str) -> str:
        parsed = urllib.parse.urlsplit(url)
        match = re.search(r"/(?:file/d|folders|document/d|spreadsheets/d|presentation/d|embeddedfolderview)/([A-Za-z0-9_-]+)", parsed.path)
        return match.group(1) if match else urllib.parse.parse_qs(parsed.query).get("id", [""])[0]

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        file_id = cls._id(url)
        if not file_id:
            raise NeedsUser("Please provide an accessible direct Google Drive file or folder link, not the Google Drive homepage.", "user_input")
        if "/folders/" in urllib.parse.urlsplit(url).path or "/embeddedfolderview/" in urllib.parse.urlsplit(url).path:
            return cls._folder_files(url, secrets)

        secrets = secrets or {}
        token = secrets.get("api_token") or secrets.get("access_token") or secrets.get("oauth_token")
        cookie = secrets.get("cookie")
        headers: dict[str, str] = {}
        display_name = f"google-drive-{file_id}"
        size: int | None = None

        mime = drive.native_mime_from_url(url, file_id)
        if token:
            headers["Authorization"] = f"Bearer {token}"
            # Try fetching the actual filename, size and type via Drive API metadata
            try:
                meta = _json(f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(file_id)}?fields=id,name,size,mimeType", {"api_token": token})
                mime = str(meta.get("mimeType") or mime)
                if meta.get("name"):
                    display_name = meta["name"]
                if meta.get("size") and str(meta["size"]).isdigit():
                    size = int(meta["size"])
            except ProviderUnavailable as exc:
                drive.record("INFO", "[DRIVE_METADATA_SKIPPED] Metadata lookup failed; using link defaults",
                             file_id=file_id, error=str(exc))
            reason = drive.unsupported_reason(mime)
            if reason:
                raise ProviderUnavailable(f"unsupported: {reason}")
        elif cookie:
            headers["Cookie"] = str(cookie)
        direct = drive.download_url(file_id, mime, bool(token))
        if mime in drive.EXPORTS:
            size = None  # an export's length is unknown until Google generates it

        item = cls._item(url, file_id, drive.export_name(display_name, mime), direct, size=size, metadata={"file_id": file_id, "type": "file"})
        item.headers = headers
        return [item]

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if "/folders/" in url or "embeddedfolderview" in url:
            return cls.enumerate(url, secrets)
        file_id = cls._id(url)
        if not file_id:
            raise ProviderUnavailable("This Google Drive link names no file")
        # A download link shows a warning or the file itself; the viewer page carries the name.
        return super().describe(f"https://drive.google.com/file/d/{urllib.parse.quote(file_id)}/view", secrets)

    @classmethod
    def _folder_files(cls, url: str, secrets: dict[str, Any] | None) -> list[ResolvedItem]:
        selected = _selected(secrets)
        if selected is not None and not selected:
            raise NeedsUser("No Google Drive files are selected", "file_selection")
        items = cls.enumerate(url, secrets)
        files = [item for item in items if item.metadata.get("type") == "file"]
        if selected is not None:
            files = [item for item in files if item.item_id in selected]
            missing = selected - {str(item.item_id) for item in files}
            if missing:
                drive.record("WARN", "[DRIVE_SELECTION_MISSING] Selected entries are not downloadable",
                             missing=sorted(missing)[:50], count=len(missing))
        elif any(item.metadata.get("listing") == "truncated" for item in items):
            raise ProviderUnavailable("This Google Drive folder is too large to list in full. "
                                      "Pick its files in the Add window or add its subfolders separately")
        if not files and items:
            raise ProviderUnavailable("unsupported: none of the requested Google Drive entries can be downloaded")
        return files

    @classmethod
    def _list_folder(cls, url: str, folder_id: str, secrets: dict[str, Any], *, token: str | None = None,
                     api_key: str | None = None) -> list[ResolvedItem]:
        request_secrets = {"api_token": token} if token else secrets
        return drive.FolderLister(
            url, folder_id, lambda folder, page: _json(drive.page_url(folder, page, api_key), request_secrets),
            {"Authorization": f"Bearer {token}"} if token else {},
        ).run()

    @classmethod
    def _discover_api_key(cls, url: str, folder_id: str, secrets: dict[str, Any]) -> str | None:
        """Find the public Drive web client API key embedded in the folder HTML."""
        try:
            body, _, _ = _fetch(url, secrets)
        except ProviderUnavailable as exc:
            drive.record("WARN", "[DRIVE_KEY_DISCOVERY_FAILED] Folder page could not be read",
                         folder_id=folder_id, error=str(exc))
            return None
        text = body.decode("utf-8", errors="replace")
        for index, candidate in enumerate(dict.fromkeys(re.findall(r"AIzaSy[A-Za-z0-9_-]{33}", text))):
            try:
                _json(drive.page_url(folder_id, None, candidate, page_size=1), secrets)
                return candidate
            except ProviderUnavailable as exc:
                drive.record("INFO", "[DRIVE_KEY_REJECTED] Folder page candidate rejected", folder_id=folder_id,
                             candidate=index, category=getattr(exc, "category", "unavailable"))
        return None

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        parsed_path = urllib.parse.urlsplit(url).path
        if any(marker in parsed_path for marker in ("/file/d/", "/document/d/", "/spreadsheets/d/", "/presentation/d/")):
            return cls.resolve(url, secrets)
        folder_id = cls._id(url)
        if not folder_id:
            raise NeedsUser("Please provide an accessible direct Google Drive folder link, not the Google Drive homepage.", "user_input")
        secrets = secrets or {}
        token = secrets.get("api_token") or secrets.get("access_token") or secrets.get("oauth_token")

        if token:
            # Authenticated folder listing via Google Drive v3 API using OAuth bearer token
            cause = "empty listing"
            try:
                result = cls._list_folder(url, folder_id, secrets, token=str(token))
                if result:
                    return result
            except ProviderUnavailable as exc:
                cause = str(exc)
            drive.record("WARN", "[DRIVE_ACCOUNT_LISTING_SKIPPED] Falling back to the public listing",
                         folder_id=folder_id, cause=cause)

        api_key = secrets.get("api_key") or cls._discover_api_key(url, folder_id, secrets)
        if api_key:
            return cls._list_folder(url, folder_id, secrets, api_key=str(api_key))
        body, final, _ = _fetch(url, secrets)
        result = []
        for candidate in _links(body, final, ("drive.google.com", "docs.google.com")):
            child = cls._id(candidate)
            if child:  # other links are page chrome, not folder entries
                is_folder = "/folders/" in candidate
                mime = drive.native_mime_from_url(candidate, child)
                result.append(cls._item(url, child, drive.export_name(f"google-drive-{child}", mime),
                                        None if is_folder else drive.download_url(child, mime),
                                        metadata={"type": "folder" if is_folder else "file", "parent_id": folder_id}))
        if not result:
            raise NeedsUser("Google Drive folder contents require a public listing or API key", "auth_required")
        drive.record("WARN", "[DRIVE_PAGE_SCRAPE] Listed from the folder page; entries may be missing",
                     folder_id=folder_id, listed=len(result))
        result.append(drive.notice(url, f"{folder_id}:page-scrape", folder_id,
                                   "Listed from the folder page. Some entries may be missing", listing="page-scrape"))
        return result


class PixeldrainProvider(HostedProvider):
    id, hosts = "pixeldrain", ("pixeldrain.com",)

    @staticmethod
    def _parts(url: str) -> tuple[str, bool]:
        parts = [part for part in urllib.parse.urlsplit(url).path.split("/") if part]
        if len(parts) >= 2 and parts[0] in {"u", "l"}:
            return parts[1], parts[0] == "l"
        raise ProviderUnavailable("Pixeldrain URL must contain /u/<file> or /l/<list>")

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        key, is_list = cls._parts(url)
        if is_list:
            selected = _selected(secrets)
            items = cls.enumerate(url, secrets)
            if selected is not None: items = [item for item in items if item.item_id in selected]
            if not items: raise NeedsUser("No Pixeldrain files are selected", "file_selection")
            resolved: list[ResolvedItem] = []
            for item in items:
                if (item.metadata or {}).get("type") == "file":
                    resolved.extend(cls._resolve_file(item, secrets))
            return resolved
        return cls._resolve_file(cls._item(url, key, key, f"https://pixeldrain.com/api/file/{key}?download", metadata={"type": "file"}), secrets)

    @classmethod
    def _resolve_file(cls, item: ResolvedItem, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if not item.direct_url and item.item_id:
            item.direct_url = f"https://pixeldrain.com/api/file/{item.item_id}?download"
        try:
            data = _json(f"https://pixeldrain.com/api/file/{item.item_id}/info", secrets)
            info = data.get("value", data)
            item.display_name = _safe_name(info.get("name", item.display_name), item.item_id or "download")
            item.relative_path = item.display_name
            item.size = int(info["size"]) if str(info.get("size", "")).isdigit() else item.size
            item.metadata.update({"type": "file", "checksum": info.get("hash")})
        except (NeedsUser, ProviderMappedError):
            raise
        except Exception:
            pass
        return [item]

    @classmethod
    def describe(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        key, is_list = cls._parts(url)
        return cls.enumerate(url, secrets) if is_list else cls._resolve_file(cls._item(url, key, key, None), secrets)

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        key, is_list = cls._parts(url)
        if not is_list:
            return [cls._item(url, key, key, None, metadata={"type": "file", "mode": "tree"})]
        data = _json(f"https://pixeldrain.com/api/list/{key}", secrets)
        result = []
        for index, node in enumerate(data.get("value", data).get("files", [])):
            node_id = str(node.get("id") or node.get("name") or index)
            result.append(cls._item(url, node_id, node.get("name", node_id), None, int(node["size"]) if str(node.get("size", "")).isdigit() else None,
                                    metadata={"type": "file", "parent_id": key, "mode": "tree", "checksum": node.get("hash")}))
        if not result: raise ProviderUnavailable("Pixeldrain list contains no files")
        return result


class OneFichierProvider(HostedProvider):
    id, hosts = "1fichier", ("1fichier.com",)
    _WAIT = re.compile(r"(?:vous devez attendre|you must wait)[^<]{0,40}?\d+\s*(?:minute|heure|hour)", re.I)
    _FILE_LINK = re.compile(r"""<a\b[^>]*href=["'](https?://(?!(?:www|img)\.)[\w-]+\.1fichier\.com/\w+)["']""", re.I)

    @staticmethod
    def _page_url(url: str) -> str:
        """Drop affiliate tags after the file's code: with one, 1Fichier opens its welcome page instead."""
        parts = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit(parts._replace(query=parts.query.split("&", 1)[0], fragment=""))

    @staticmethod
    def _name_and_size(text: str, page: str) -> tuple[str, int | None]:
        name = re.search(r"""class=["']tier-name["'][^>]*>\s*([^<]+?)\s*<""", text)
        size = re.search(r"""class=["']tier-feat["'][^>]*>\s*([\d.,]+)\s*([KMGT]?)o\s*<""", text)
        # 1Fichier counts in thousands, so 10.74 Go is a 10 GiB file.
        bytes_ = int(float(size[1].replace(",", ".")) * 1000 ** " KMGT".index(size[2] or " ")) if size else None
        return html.unescape(name[1]) if name else urllib.parse.urlsplit(page).query or "download", bytes_

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        page = cls._page_url(url)
        name, size = cls._name_and_size(_fetch(page, secrets)[0].decode("utf-8", "replace"), page)
        return [cls._item(url, urllib.parse.urlsplit(page).query, name, None, size, metadata={"type": "file"})]

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        page = cls._page_url(url)
        body, final, headers = _fetch(page, secrets)
        text = body.decode("utf-8", "replace")
        name, _ = cls._name_and_size(text, page)
        direct = next((candidate for candidate in _links(body, final, ("1fichier.com",)) if "/dl/" in candidate), None)
        if not direct:
            cls._raise_if_waiting(text)
            direct = cls._send_free_form(text, page, secrets)
        name = headers.get_filename() or name
        # A second connection to a free link answers 410 Gone, so the link is neither probed nor split.
        return [cls._item(url, urllib.parse.urlsplit(page).query, name, direct,
                          metadata={"final_url": final, "type": "file", "max_segments": 1})]

    @classmethod
    def _raise_if_waiting(cls, text: str) -> None:
        notice = cls._WAIT.search(text)
        if notice:
            wait = wait_seconds(notice[0]) or 0
            raise ProviderMappedError(f"1Fichier's free tier allows the next download in about {round(wait / 60)} minutes",
                                      "quota", retry_after=wait)

    @classmethod
    def _send_free_form(cls, text: str, page: str, secrets: dict[str, Any] | None) -> str:
        from .. import http_client
        form = re.search(r"""<form\b[^>]*\bid=["']f1["'].*?</form>""", text, re.I | re.S)
        if not form:
            raise ProviderUnavailable("1Fichier download link was not present")
        password = str((secrets or {}).get("password") or "")
        if re.search(r"""name=["']pass["']""", form[0]) and not password:
            raise NeedsUser("1Fichier link requires a password", "password")
        answer = http_client.request("POST", page, data={"did": "0", **({"pass": password} if password else {})},
                                     headers={**_headers(secrets), "Referer": page}, timeout=20, allow_redirects=False)
        if answer.headers.get("Location"):
            return str(answer.headers["Location"])
        reply = answer.read(MAX_RESPONSE).decode("utf-8", "replace")
        cls._raise_if_waiting(reply)
        link = cls._FILE_LINK.search(reply)
        if link:
            return html.unescape(link[1])
        raise NeedsUser("Continue the 1Fichier download form in your browser", "browser_handoff",
                        {"url": page, "reason": "download_form"})


class KrakenfilesProvider(HostedProvider):
    id, hosts = "krakenfiles", ("krakenfiles.com",)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, headers = _fetch(url, secrets)
        text = body.decode("utf-8", "replace")
        direct = next((candidate for candidate in _links(body, final, ("krakenfiles.com",)) if "/download/" in candidate or ".krakenfiles" in candidate), None)
        if not direct:
            match = re.search(r"(?:download_url|downloadUrl|file_url)\"?\s*[:=]\s*[\"']([^\"']+)", text, re.I)
            direct = urllib.parse.urljoin(final, html.unescape(match.group(1))) if match else None
        if not direct: raise ProviderUnavailable("Krakenfiles download link was not present")
        name = headers.get_filename() or urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1] or "download"
        return [cls._item(url, urllib.parse.urlsplit(final).path, name, direct, metadata={"final_url": final, "type": "file"})]


class CyberdropProvider(HostedProvider):
    id, hosts = "cyberdrop", ("cyberdrop.me", "cyberdrop.to", "cyberdrop.cr")

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        body, final, _ = _fetch(url, secrets)
        result = []
        for index, candidate in enumerate(_links(body, final, ("cyberdrop.me", "cyberdrop.to", "cyberdrop.cr", "cyberdrop.cc"))):
            if any(part in candidate.lower() for part in ("/a/", "/f/", ".jpg", ".jpeg", ".png", ".mp4", ".zip", ".mkv")):
                name = urllib.parse.urlsplit(candidate).path.rsplit("/", 1)[-1] or f"file-{index}"
                result.append(cls._item(url, f"cyberdrop:{index}:{candidate}", name, candidate, metadata={"type": "file", "mode": "tree"}))
        if not result: raise ProviderUnavailable("Cyberdrop page contains no downloadable files")
        return result

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if re.search(r"/(?:a|album)/", urllib.parse.urlsplit(url).path, re.I):
            selected = _selected(secrets)
            items = cls.enumerate(url, secrets)
            if selected is not None: items = [item for item in items if item.item_id in selected]
            if not items: raise NeedsUser("No Cyberdrop files are selected", "file_selection")
            return items
        body, final, _ = _fetch(url, secrets)
        direct = next((candidate for candidate in _links(body, final, ("cyberdrop.me", "cyberdrop.to", "cyberdrop.cr", "cyberdrop.cc")) if "/f/" in candidate or "." in urllib.parse.urlsplit(candidate).path.rsplit("/", 1)[-1]), None)
        if not direct: raise ProviderUnavailable("Cyberdrop file link was not present")
        name = urllib.parse.urlsplit(direct).path.rsplit("/", 1)[-1] or "download"
        return [cls._item(url, urllib.parse.urlsplit(direct).path, name, direct, metadata={"type": "file"})]


BUILTIN_HOSTED_PROVIDERS = [MediaFireProvider, GoogleDriveProvider, PixeldrainProvider,
                            OneFichierProvider, KrakenfilesProvider, CyberdropProvider]
