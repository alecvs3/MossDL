"""Webshare.cz native provider (files, folders, anonymous & VIP accounts)."""
from __future__ import annotations

import hashlib
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from engine import route_http
from engine.errors import NeedsUser, ProviderMappedError
from engine.models import ResolvedItem

API_BASE = "https://webshare.cz/api/"
_ITOA64 = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_MD5CRYPT_MAGIC = "$1$"
_PATH_ROUTE_RE = re.compile(r"^/(file|folder)/([A-Za-z0-9]+)(?:/|$)")
_FRAG_ROUTE_RE = re.compile(r"^/(file|folder)/([A-Za-z0-9]+)(?:[/?&#]|$)")
_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: dict[tuple[str, str], str] = {}


def _to64(value: int, count: int) -> str:
    out: list[str] = []
    for _ in range(count):
        out.append(_ITOA64[value & 0x3F])
        value >>= 6
    return "".join(out)


def md5crypt(password: str, salt: str) -> str:
    """Pure-Python Unix crypt(3) MD5-crypt ($1$<salt>$<22-char hash>)."""
    pw = str(password).encode("utf-8")
    salt_str = str(salt)
    if salt_str.startswith(_MD5CRYPT_MAGIC):
        salt_str = salt_str[len(_MD5CRYPT_MAGIC) :]
    if "$" in salt_str:
        salt_str = salt_str.split("$", 1)[0]
    salt_str = salt_str[:8]
    sl = salt_str.encode("utf-8")

    ctx = bytearray(pw + _MD5CRYPT_MAGIC.encode("ascii") + sl)
    alt = hashlib.md5(pw + sl + pw).digest()
    left = len(pw)
    while left > 0:
        ctx.extend(alt[: min(16, left)])
        left -= 16

    i = len(pw)
    while i:
        ctx.append(0 if (i & 1) else pw[0])
        i >>= 1

    final = hashlib.md5(ctx).digest()
    for r in range(1000):
        buf = bytearray(pw if (r & 1) else final)
        if r % 3:
            buf.extend(sl)
        if r % 7:
            buf.extend(pw)
        buf.extend(final if (r & 1) else pw)
        final = hashlib.md5(buf).digest()

    f = final
    digest = (
        _to64((f[0] << 16) | (f[6] << 8) | f[12], 4)
        + _to64((f[1] << 16) | (f[7] << 8) | f[13], 4)
        + _to64((f[2] << 16) | (f[8] << 8) | f[14], 4)
        + _to64((f[3] << 16) | (f[9] << 8) | f[15], 4)
        + _to64((f[4] << 16) | (f[10] << 8) | f[5], 4)
        + _to64(f[11], 2)
    )
    return f"{_MD5CRYPT_MAGIC}{salt_str}${digest}"


def hash_file_password(file_password: str, salt: str) -> str:
    """Return sha1(md5crypt(file_password, salt)) for Webshare password-protected files."""
    return hashlib.sha1(md5crypt(file_password, salt).encode("ascii")).hexdigest()


def hash_password(username: str, password: str, salt: str) -> tuple[str, str]:
    """Return (sha1(md5crypt(password, salt)), md5(username:Webshare:hashed))."""
    hashed = hash_file_password(password, salt)
    digest = hashlib.md5(f"{username}:Webshare:{hashed}".encode("utf-8")).hexdigest()
    return hashed, digest


def is_webshare_host(host: str) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    return h == "webshare.cz" or h.endswith(".webshare.cz")


def parse_webshare_url(url: str) -> tuple[str, str] | None:
    """Return ('file'|'folder', ident) for supported webshare.cz URLs, else None."""
    parts = urllib.parse.urlsplit((url or "").strip())
    if parts.scheme.lower() not in {"http", "https"} or not is_webshare_host(parts.hostname or ""):
        return None
    path_match = _PATH_ROUTE_RE.match(parts.path or "")
    if path_match:
        return path_match.group(1), path_match.group(2)
    frag = re.sub(r"^!?", "", parts.fragment or "")
    frag_match = _FRAG_ROUTE_RE.match(frag)
    if frag_match:
        return frag_match.group(1), frag_match.group(2)
    return None


def is_free_link(url: str) -> bool:
    host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return host.startswith("free.")


class WebshareApiError(RuntimeError):
    def __init__(self, message: str, code: str = "", status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _xml_text(root: ET.Element, tag: str) -> str:
    node = root.find(tag)
    return (node.text or "").strip() if node is not None else ""


def _xml_int(root: ET.Element, tag: str) -> int:
    raw = _xml_text(root, tag)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _call_api(method: str, params: dict[str, Any], *, api_base: str = API_BASE, timeout: float = 20.0) -> ET.Element:
    encoded = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""}).encode("utf-8")
    req = urllib.request.Request(
        f"{api_base}{method}/",
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "text/xml; charset=UTF-8",
            "User-Agent": "MossDL/1.0",
        },
        method="POST",
    )
    try:
        with route_http.urlopen(req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", 200) or 200)
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        if code == 429:
            raise ProviderMappedError("Webshare rate-limited the request", "rate_limited", 429) from exc
        if code >= 500:
            raise ProviderMappedError(f"Webshare server returned HTTP {code}", "transient_network", code) from exc
        raise WebshareApiError(f"Webshare returned HTTP {code} for {method}", status_code=code) from exc
    except urllib.error.URLError as exc:
        raise ProviderMappedError(f"Could not reach Webshare ({method}): {exc.reason}", "transient_network") from exc

    if status_code >= 500:
        raise ProviderMappedError(f"Webshare server returned HTTP {status_code}", "transient_network", status_code)
    if "<!DOCTYPE" in body.upper() or "<!ENTITY" in body.upper():
        raise ProviderMappedError(f"Webshare returned unsafe XML for {method}", "provider_broken")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ProviderMappedError(f"Webshare returned malformed XML for {method}", "provider_broken") from exc

    status = _xml_text(root, "status")
    if status == "OK":
        return root
    message = _xml_text(root, "message") or "Unknown Webshare API error."
    code = _xml_text(root, "code")
    raise WebshareApiError(message, code=code, status_code=status_code)


def _map_api_error(exc: WebshareApiError, *, source_url: str = "", has_account: bool = False) -> Exception:
    code = (exc.code or "").upper()
    msg = str(exc)
    if code.startswith(("SALT_FATAL_", "LOGIN_FATAL_")) or code == "GET_USER_DATA_1" or msg == "Access denied.":
        return ProviderMappedError(f"Webshare login failed: {msg}", "auth_failed", 401)
    if code in {"FILE_LINK_FATAL_3", "FILE_INFO_FATAL_2"} or "password" in msg.lower():
        return NeedsUser(
            f"Webshare file requires a password ({msg})",
            action="password",
            challenge={"action": "password", "url": source_url, "message": f"Webshare file requires a password ({msg})"},
        )
    if code == "FILE_LINK_FATAL_4" or "temporarily unavailable" in msg.lower():
        hint = (
            "Webshare free download is temporarily unavailable; add a Webshare.cz VIP account in Settings -> Accounts or retry later."
            if not has_account
            else f"Webshare: {msg}"
        )
        return ProviderMappedError(hint, "transient_network", 503)
    if code == "FILE_LINK_FATAL_5" or "too many" in msg.lower() or "limit" in msg.lower():
        return ProviderMappedError(f"Webshare rate/slot limit reached: {msg}", "rate_limited", 429)
    if code.startswith(("FILE_INFO_FATAL_", "FILE_LINK_FATAL_", "FOLDER_FATAL_")):
        return ProviderMappedError(f"Webshare: {msg}", "file_not_found", 404)
    return ProviderMappedError(f"Webshare error ({code or 'API'}): {msg}", "provider_broken")


def _extract_credentials(secrets: dict[str, Any] | None) -> tuple[str, str, str, str]:
    """Return (username, account_password, wst_token, file_password) without mixing account & file passwords."""
    s = secrets or {}
    username = str(s.get("username") or s.get("webshare_username") or "").strip()
    wst = str(s.get("wst") or "").strip()
    explicit_account_pw = str(s.get("account_password") or s.get("webshare_password") or "")
    if username:
        if explicit_account_pw:
            account_password = explicit_account_pw
            file_password = str(s.get("file_password") or s.get("password") or "")
        else:
            account_password = str(s.get("password") or "")
            file_password = str(s.get("file_password") or "")
    else:
        account_password = ""
        file_password = str(s.get("file_password") or s.get("password") or "")
    return username, account_password, wst, file_password


def _cache_key(username: str, password: str) -> tuple[str, str]:
    return (username.lower(), hashlib.sha256(password.encode("utf-8")).hexdigest())


def _fresh_login(username: str, password: str, *, api_base: str = API_BASE) -> str:
    salt_xml = _call_api("salt", {"username_or_email": username}, api_base=api_base)
    salt = _xml_text(salt_xml, "salt")
    if not salt:
        raise ProviderMappedError("Webshare did not return a login salt.", "auth_failed", 401)
    hashed, digest = hash_password(username, password, salt)
    login_xml = _call_api(
        "login",
        {"username_or_email": username, "password": hashed, "digest": digest, "keep_logged_in": 1},
        api_base=api_base,
    )
    token = _xml_text(login_xml, "token")
    if not token:
        raise ProviderMappedError("Webshare did not return a session token.", "auth_failed", 401)
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE[_cache_key(username, password)] = token
    return token


def _user_data(wst: str, *, api_base: str = API_BASE) -> dict[str, Any]:
    xml = _call_api("user_data", {"wst": wst}, api_base=api_base)
    return {
        "id": _xml_text(xml, "id"),
        "username": _xml_text(xml, "username"),
        "email": _xml_text(xml, "email"),
        "vip": _xml_text(xml, "vip") == "1",
        "vip_days": _xml_int(xml, "vip_days"),
        "vip_until": _xml_text(xml, "vip_until"),
    }


def _ensure_session(
    username: str, password: str, wst: str, *, force_refresh: bool = False, api_base: str = API_BASE
) -> tuple[str, dict[str, Any] | None]:
    if wst and not force_refresh:
        try:
            return wst, _user_data(wst, api_base=api_base)
        except WebshareApiError:
            if not (username and password):
                raise
    if not (username and password):
        return "", None
    key = _cache_key(username, password)
    if not force_refresh:
        with _TOKEN_CACHE_LOCK:
            cached = _TOKEN_CACHE.get(key)
        if cached:
            try:
                return cached, _user_data(cached, api_base=api_base)
            except WebshareApiError:
                with _TOKEN_CACHE_LOCK:
                    _TOKEN_CACHE.pop(key, None)
    token = _fresh_login(username, password, api_base=api_base)
    return token, _user_data(token, api_base=api_base)


def authenticate(secrets: dict[str, Any] | None, *, api_base: str = API_BASE) -> dict[str, Any]:
    """Validate Webshare credentials and return public account status (never secrets)."""
    username, password, wst, _ = _extract_credentials(secrets)
    if not wst and not (username and password):
        raise ProviderMappedError("Webshare account requires both username and password.", "auth_failed", 401)
    try:
        _token, user = _ensure_session(username, password, wst, force_refresh=bool(username and password), api_base=api_base)
    except WebshareApiError as exc:
        raise _map_api_error(exc) from exc
    return {
        "authenticated": True,
        "provider": "webshare",
        "username": (user or {}).get("username") or username,
        "vip": bool((user or {}).get("vip")),
        "vip_days": int((user or {}).get("vip_days") or 0),
        "vip_until": (user or {}).get("vip_until") or "",
    }


def _file_password_hash(ident: str, wst: str, file_password: str, *, api_base: str = API_BASE) -> str:
    if not file_password:
        return ""
    salt_xml = _call_api("file_password_salt", {"ident": ident, "wst": wst}, api_base=api_base)
    salt = _xml_text(salt_xml, "salt")
    if not salt:
        raise ProviderMappedError("Webshare did not return a file password salt.", "provider_broken")
    return hash_file_password(file_password, salt)


def _file_info(ident: str, wst: str, file_password: str, *, api_base: str = API_BASE) -> dict[str, Any]:
    xml = _call_api("file_info", {"ident": ident, "wst": wst, "password": file_password}, api_base=api_base)
    return {
        "name": _xml_text(xml, "name") or ident,
        "size": _xml_int(xml, "size") or None,
        "type": _xml_text(xml, "type") or None,
        "available": _xml_text(xml, "available") != "0",
        "removed": _xml_text(xml, "removed") == "1",
        "removal_reason": _xml_text(xml, "removal_reason"),
        "password_protected": _xml_text(xml, "password") == "1",
    }


def _file_link(ident: str, wst: str, file_password: str, *, api_base: str = API_BASE) -> str:
    xml = _call_api(
        "file_link",
        {
            "ident": ident,
            "wst": wst,
            "password": file_password,
            "download_type": "file_download",
            "force_https": 1,
        },
        api_base=api_base,
    )
    link = _xml_text(xml, "link")
    if not link:
        raise ProviderMappedError("Webshare did not return a download link.", "provider_broken")
    return link


def _resolve_file(
    url: str, ident: str, secrets: dict[str, Any] | None, *, include_link: bool, api_base: str = API_BASE
) -> list[ResolvedItem]:
    username, password, wst_in, file_password = _extract_credentials(secrets)
    try:
        wst, user = _ensure_session(username, password, wst_in, api_base=api_base)
        info = _file_info(ident, wst, "", api_base=api_base)
        if info["removed"]:
            reason = f" ({info['removal_reason']})" if info["removal_reason"] else ""
            raise ProviderMappedError(f"Webshare file has been removed{reason}.", "file_not_found", 404)
        if not info["available"]:
            raise ProviderMappedError("Webshare file is temporarily unavailable.", "transient_network", 503)
        if info["password_protected"] and not file_password:
            raise NeedsUser(
                "Webshare file is password-protected.",
                action="password",
                challenge={"action": "password", "url": url, "message": "Webshare file is password-protected."},
            )

        direct_url: str | None = None
        if include_link:
            hashed_file_pw = (
                _file_password_hash(ident, wst, file_password, api_base=api_base)
                if info["password_protected"] and file_password
                else ""
            )
            direct_url = _file_link(ident, wst, hashed_file_pw, api_base=api_base)
            # If the account has active VIP but Webshare returned an anonymous free.*
            # mirror, drop the cached token and re-authenticate once.
            if user and user.get("vip") and is_free_link(direct_url) and username and password:
                with _TOKEN_CACHE_LOCK:
                    _TOKEN_CACHE.pop(_cache_key(username, password), None)
                wst, user = _ensure_session(username, password, "", force_refresh=True, api_base=api_base)
                direct_url = _file_link(ident, wst, hashed_file_pw, api_base=api_base)
                if user and user.get("vip") and is_free_link(direct_url):
                    raise ProviderMappedError(
                        "Webshare returned a free download mirror despite active VIP.",
                        "auth_failed",
                        401,
                    )
    except WebshareApiError as exc:
        raise _map_api_error(exc, source_url=url, has_account=bool((username and password) or wst_in)) from exc

    return [
        ResolvedItem(
            provider="webshare",
            source_url=url,
            display_name=info["name"],
            direct_url=direct_url,
            size=info["size"],
            metadata={
                "ident": ident,
                "content_type": info["type"],
                "vip": bool(user and user.get("vip")),
                "password_protected": bool(info["password_protected"]),
            },
        )
    ]


def _enumerate_folder(
    url: str, ident: str, secrets: dict[str, Any] | None, *, api_base: str = API_BASE
) -> list[ResolvedItem]:
    username, password, wst_in, file_password = _extract_credentials(secrets)
    page_size = 500
    max_pages = 20
    items: list[ResolvedItem] = []
    seen_idents: set[str] = set()
    try:
        wst, _user = _ensure_session(username, password, wst_in, api_base=api_base)
        for page in range(max_pages):
            offset = page * page_size
            xml = _call_api(
                "folder",
                {"ident": ident, "wst": wst, "password": file_password, "offset": offset, "limit": page_size},
                api_base=api_base,
            )
            nodes = xml.findall(".//file")
            added = 0
            for node in nodes:
                child_ident = _xml_text(node, "ident")
                if not child_ident or child_ident in seen_idents:
                    continue
                seen_idents.add(child_ident)
                name = _xml_text(node, "name") or child_ident
                size = _xml_int(node, "size") or None
                child_url = f"https://webshare.cz/#/file/{child_ident}"
                items.append(
                    ResolvedItem(
                        provider="webshare",
                        source_url=child_url,
                        display_name=name,
                        direct_url=None,
                        size=size,
                        metadata={"ident": child_ident, "folder_ident": ident},
                    )
                )
                added += 1
            if len(nodes) < page_size or added == 0:
                break
    except WebshareApiError as exc:
        raise _map_api_error(exc, source_url=url, has_account=bool((username and password) or wst_in)) from exc

    if not items:
        raise ProviderMappedError("Webshare folder contains no downloadable files.", "file_not_found", 404)
    return items


def describe(url: str, secrets: dict[str, Any] | None = None, *, api_base: str = API_BASE) -> list[ResolvedItem]:
    parsed = parse_webshare_url(url)
    if not parsed:
        raise ProviderMappedError("Unsupported Webshare URL (expected /file/<id> or /folder/<id>).", "unsupported_url")
    kind, ident = parsed
    if kind == "folder":
        return _enumerate_folder(url, ident, secrets, api_base=api_base)
    return _resolve_file(url, ident, secrets, include_link=False, api_base=api_base)


def enumerate_items(url: str, secrets: dict[str, Any] | None = None, *, api_base: str = API_BASE) -> list[ResolvedItem]:
    return describe(url, secrets, api_base=api_base)


def resolve(url: str, secrets: dict[str, Any] | None = None, *, api_base: str = API_BASE) -> list[ResolvedItem]:
    parsed = parse_webshare_url(url)
    if not parsed:
        raise ProviderMappedError("Unsupported Webshare URL (expected /file/<id> or /folder/<id>).", "unsupported_url")
    kind, ident = parsed
    if kind == "folder":
        return _enumerate_folder(url, ident, secrets, api_base=api_base)
    return _resolve_file(url, ident, secrets, include_link=True, api_base=api_base)


def clear_token_cache() -> None:
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE.clear()
