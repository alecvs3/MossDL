"""Shared authentication & cookie helper for Explore crawls, follows, and media extraction.

Single source of truth for normalizing optional user credentials (HTTP Basic Auth,
raw Cookie headers, or Netscape cookies.txt) and applying them across route_http,
Clearcote/Patchright contexts, and yt-dlp without ever logging secret values.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
import urllib.parse

from .http_client import clearance_cache

if TYPE_CHECKING:
    from .explore_session import HopSession


@dataclass
class ExploreAuth:
    username: str = ""
    password: str = ""
    cookies: str = ""
    save_for_domain: bool = False
    use_saved: bool = True
    visit: HopSession | None = None  # the visit this page continues; its cookies go only where a browser would send them

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> ExploreAuth:
        if not isinstance(raw, dict):
            return cls()
        return cls(
            username=str(raw.get("username") or "").strip(),
            password=str(raw.get("password") or ""),
            cookies=str(raw.get("cookies") or "").strip(),
            save_for_domain=bool(raw.get("save_for_domain", False)),
            use_saved=bool(raw.get("use_saved", True)),
        )

    @property
    def has_credentials(self) -> bool:
        return bool(self.username or self.password)

    @property
    def has_cookies(self) -> bool:
        return bool(self.cookies)

    @property
    def is_empty(self) -> bool:
        return not self.has_credentials and not self.has_cookies

    def basic_auth_header(self) -> str | None:
        if not self.has_credentials:
            return None
        token = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    def parse_cookie_records(self) -> list[dict[str, Any]]:
        """Parse raw `Cookie` headers or Netscape `cookies.txt` preserving domain/path/secure."""
        records: list[dict[str, Any]] = []
        raw = self.cookies.strip()
        if not raw:
            return records
        # Strip optional leading "Cookie:" prefix if pasted from DevTools
        if raw.lower().startswith("cookie:"):
            raw = raw.split(":", 1)[1].strip()
        lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith("#")]
        is_netscape = any("\t" in line and len(line.split("\t")) >= 7 for line in lines)
        if is_netscape:
            for line in lines:
                parts = line.split("\t")
                if len(parts) >= 7:
                    name, value = parts[5].strip(), parts[6].strip()
                    if not name:
                        continue
                    domain = parts[0].strip()
                    path = parts[2].strip() or "/"
                    secure = parts[3].strip().upper() == "TRUE"
                    records.append({
                        "name": name,
                        "value": value,
                        "domain": domain,
                        "path": path,
                        "secure": secure,
                    })
            return records
        for chunk in ";".join(lines).split(";"):
            part = chunk.strip()
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            if name:
                records.append({"name": name, "value": value.strip(), "domain": "", "path": "/", "secure": False})
        return records

    def parse_cookies(self) -> dict[str, str]:
        """Parse either a raw `Cookie` header (`a=1; b=2`) or Netscape `cookies.txt` lines."""
        return {rec["name"]: rec["value"] for rec in self.parse_cookie_records()}

    def merged_cookies(self, target_url: str, extra_cookies: dict[str, str] | None = None) -> dict[str, str]:
        """Merge clearance_cache cookies, extra cookies, and explicit user cookies (user wins)."""
        merged: dict[str, str] = {}
        clearance = clearance_cache.get_clearance(target_url)
        if clearance and clearance.cookies:
            merged.update({k: v for k, v in clearance.cookies.items() if k})
        if self.visit is not None:
            ours = self.visit.cookies_for(target_url)
            merged = {**ours, **merged} if self._clearance_is_newer(clearance) else {**merged, **ours}
        if extra_cookies:
            merged.update({k: v for k, v in extra_cookies.items() if k})
        merged.update(self.parse_cookies())
        return merged

    def _clearance_is_newer(self, clearance: Any) -> bool:
        """A check passed after the visit's last answer gave fresher cookies than the visit has."""
        return clearance is not None and self.visit is not None and clearance.created_at > self.visit.cookies_set_at

    def http_headers(
        self,
        target_url: str,
        base_headers: dict[str, str] | None = None,
        extra_cookies: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers = dict(base_headers or {})
        clearance = clearance_cache.get_clearance(target_url)
        if clearance and clearance.user_agent and "User-Agent" in headers:
            headers["User-Agent"] = clearance.user_agent
        merged = self.merged_cookies(target_url, extra_cookies=extra_cookies)
        if merged:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in merged.items())
        auth_hdr = self.basic_auth_header()
        if auth_hdr:
            headers["Authorization"] = auth_hdr
        return headers

    def playwright_credentials(self) -> dict[str, str] | None:
        if not self.has_credentials:
            return None
        return {"username": self.username, "password": self.password}

    def playwright_cookies(
        self,
        target_url: str,
        extra_cookies: dict[str, str] | None = None,
        *, verified_url: str = "",
    ) -> list[dict[str, Any]]:
        parsed = urllib.parse.urlsplit(target_url)
        host = (parsed.hostname or "").lower()
        if not host:
            return []
        default_domain = f".{host[4:]}" if host.startswith("www.") and host.count(".") >= 2 else host
        by_name: dict[str, dict[str, Any]] = {}

        clearance = clearance_cache.get_clearance(target_url)
        if clearance and clearance.cookies:
            for k, v in clearance.cookies.items():
                if k:
                    by_name[k] = {"name": k, "value": v, "domain": default_domain, "path": "/"}
        if extra_cookies:
            for k, v in extra_cookies.items():
                if k:
                    by_name[k] = {"name": k, "value": v, "domain": default_domain, "path": "/"}
        for rec in self.parse_cookie_records():
            entry: dict[str, Any] = {
                "name": rec["name"],
                "value": rec["value"],
                "domain": rec["domain"] or default_domain,
                "path": rec["path"] or "/",
            }
            if rec.get("secure"):
                entry["secure"] = True
            by_name[rec["name"]] = entry
        records = list(by_name.values())
        if self.visit is not None:
            ours = self.visit.browser_cookies()
            newer = self._clearance_is_newer(clearance)
            old = {r["name"] for r in (records if newer else ours)}
            records = ([r for r in ours if r["name"] not in old] + records if newer
                       else [r for r in records if r["name"] not in old] + ours)
        # A redirect may have challenged a different host. Keep its cookies scoped
        # to that host without copying the original site's login into the redirect.
        if verified_url and urllib.parse.urlsplit(verified_url).hostname != host:
            records.extend(ExploreAuth().playwright_cookies(verified_url))
        return records

    def ytdlp_options(self, target_url: str) -> dict[str, Any]:
        opts: dict[str, Any] = {}
        if self.username:
            opts["username"] = self.username
        if self.password:
            opts["password"] = self.password
        merged = self.merged_cookies(target_url)
        headers: dict[str, str] = {}
        if merged:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in merged.items())
        auth_hdr = self.basic_auth_header()
        if auth_hdr:
            headers["Authorization"] = auth_hdr
        if headers:
            opts["http_headers"] = headers
        return opts


def domain_key(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return f"explore:{host}" if host else ""


def resolve_effective_auth(
    url: str,
    raw_auth: dict[str, Any] | None,
    secrets_manager: Any | None = None,
) -> ExploreAuth:
    """Resolve effective auth by merging optional saved domain credentials with per-request input."""
    auth = ExploreAuth.from_dict(raw_auth)
    key = domain_key(url)
    if secrets_manager and key:
        if auth.save_for_domain and not auth.is_empty:
            payload: dict[str, str] = {}
            if auth.username:
                payload["username"] = auth.username
            if auth.password:
                payload["password"] = auth.password
            if auth.cookies:
                payload["cookies"] = auth.cookies
            try:
                secrets_manager.set_provider_secrets(key, payload)
            except Exception:
                pass
        elif auth.use_saved and auth.is_empty:
            try:
                saved = secrets_manager.get_provider_secrets(key) or {}
                if saved:
                    auth = ExploreAuth(
                        username=str(saved.get("username") or ""),
                        password=str(saved.get("password") or ""),
                        cookies=str(saved.get("cookies") or ""),
                        save_for_domain=False,
                        use_saved=True,
                    )
            except Exception:
                pass
    return auth
