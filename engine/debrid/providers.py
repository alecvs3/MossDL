"""Official-API debrid unlocker adapters (Real-Debrid, AllDebrid, Premiumize, TorBox, Mega-Debrid)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .. import route_http
from .base import DebridError, DebridResult

ALL_DEBRID_PROVIDERS = ("real-debrid", "alldebrid", "premiumize", "torbox", "mega-debrid")


def _json_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    hdrs = {"Accept": "application/json", "User-Agent": "MossDL/0.4", **(headers or {})}
    data: bytes | None = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with route_http.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        retryable = exc.code in {429, 500, 502, 503, 504}
        code = "auth_failed" if exc.code in {401, 403} else ("maintenance" if exc.code == 503 else "http_error")
        raise DebridError(f"debrid API returned HTTP {exc.code}", code=code, retryable=retryable) from exc
    except Exception as exc:
        raise DebridError(f"debrid request failed: {exc}", code="network_error", retryable=True) from exc


class RealDebridUnlocker:
    provider_id = "real-debrid"
    AUTH_HOSTS = frozenset({"real-debrid.com", "www.real-debrid.com"})

    def parse_response(self, data: dict[str, Any]) -> DebridResult:
        dl = str(data.get("download") or "").strip()
        if not dl.startswith(("https://", "http://")):
            raise DebridError(str(data.get("error") or "Real-Debrid returned no direct link"))
        size = data.get("filesize")
        return DebridResult(
            direct_url=dl,
            filename=data.get("filename") or None,
            size=int(size) if isinstance(size, int) and size >= 0 else None,
            host=data.get("host") or None,
        )

    def unlock(self, url: str, token: str) -> DebridResult:
        data = _json_request(
            "https://api.real-debrid.com/rest/1.0/unrestrict/link",
            method="POST",
            headers={"Authorization": f"Bearer {token}"},
            form={"link": url},
        )
        return self.parse_response(data)


class AllDebridUnlocker:
    provider_id = "alldebrid"
    AUTH_HOSTS = frozenset({"alldebrid.com", "www.alldebrid.com"})

    def parse_response(self, data: dict[str, Any]) -> DebridResult:
        if data.get("status") != "success":
            err = data.get("error") or {}
            raise DebridError(str(err.get("message") or "AllDebrid unlock failed"), code=str(err.get("code") or "api_error"))
        inner = data.get("data") or {}
        dl = str(inner.get("link") or "").strip()
        if not dl.startswith(("https://", "http://")):
            raise DebridError("AllDebrid returned no direct link")
        size = inner.get("filesize")
        return DebridResult(
            direct_url=dl,
            filename=inner.get("filename") or None,
            size=int(size) if isinstance(size, int) and size >= 0 else None,
            host=inner.get("host") or None,
        )

    def unlock(self, url: str, token: str) -> DebridResult:
        query = urllib.parse.urlencode({"agent": "MossDL", "apikey": token, "link": url})
        data = _json_request(f"https://api.alldebrid.com/v4/link/unlock?{query}")
        return self.parse_response(data)


class PremiumizeUnlocker:
    provider_id = "premiumize"
    AUTH_HOSTS = frozenset({"www.premiumize.me", "premiumize.me"})

    def parse_response(self, data: dict[str, Any]) -> DebridResult:
        if data.get("status") != "success":
            raise DebridError(str(data.get("message") or "Premiumize unlock failed"))
        dl = str(data.get("location") or "").strip()
        if not dl.startswith(("https://", "http://")):
            raise DebridError("Premiumize returned no direct link")
        size = data.get("filesize")
        return DebridResult(
            direct_url=dl,
            filename=data.get("filename") or None,
            size=int(size) if isinstance(size, int) and size >= 0 else None,
        )

    def unlock(self, url: str, token: str) -> DebridResult:
        data = _json_request(
            "https://www.premiumize.me/api/transfer/directdl",
            method="POST",
            form={"apikey": token, "src": url},
        )
        return self.parse_response(data)


class TorBoxUnlocker:
    provider_id = "torbox"
    AUTH_HOSTS = frozenset({"torbox.app", "www.torbox.app", "tor.box"})

    def parse_response(self, data: dict[str, Any]) -> DebridResult:
        if not data.get("success"):
            raise DebridError(str(data.get("detail") or data.get("error") or "TorBox unlock failed"))
        dl = str(data.get("data") or "").strip()
        if not dl.startswith(("https://", "http://")):
            raise DebridError("TorBox returned no direct link")
        return DebridResult(direct_url=dl)

    def unlock(self, url: str, token: str) -> DebridResult:
        data = _json_request(
            "https://api.torbox.app/v1/api/webdl/requestdl",
            headers={"Authorization": f"Bearer {token}"},
            json_body={"link": url},
            method="POST",
        )
        return self.parse_response(data)


class MegaDebridUnlocker:
    provider_id = "mega-debrid"
    AUTH_HOSTS = frozenset({"www.mega-debrid.eu", "mega-debrid.eu"})

    def parse_response(self, data: dict[str, Any]) -> DebridResult:
        if data.get("response_code") != "ok":
            raise DebridError(str(data.get("response_text") or "Mega-Debrid unlock failed"))
        dl = str(data.get("debridLink") or "").strip()
        if not dl.startswith(("https://", "http://")):
            raise DebridError("Mega-Debrid returned no direct link")
        return DebridResult(direct_url=dl, filename=data.get("filename") or None)

    def unlock(self, url: str, token: str) -> DebridResult:
        data = _json_request(
            f"https://www.mega-debrid.eu/api.php?action=getLink&token={urllib.parse.quote(token, safe='')}",
            method="POST",
            form={"link": url},
        )
        return self.parse_response(data)


def create_unlocker(provider_id: str) -> RealDebridUnlocker | AllDebridUnlocker | PremiumizeUnlocker | TorBoxUnlocker | MegaDebridUnlocker:
    key = (provider_id or "").strip().lower()
    mapping = {
        "real-debrid": RealDebridUnlocker,
        "alldebrid": AllDebridUnlocker,
        "premiumize": PremiumizeUnlocker,
        "torbox": TorBoxUnlocker,
        "mega-debrid": MegaDebridUnlocker,
    }
    cls = mapping.get(key)
    if cls is None:
        raise ValueError(f"unsupported debrid provider: {provider_id!r}")
    return cls()
