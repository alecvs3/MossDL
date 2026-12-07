"""Collect Google Search Console stats via live API (Service Account JWT) or CSV exports."""

from __future__ import annotations

import base64
import csv
from datetime import date, timedelta
import json
import os
from pathlib import Path
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from . import DEFAULT_OUTPUT_DIR

GSC_TOKEN_URL = "https://oauth2.googleapis.com/token"
GSC_SCOPE = "https://www.googleapis.com/auth/webmasters"
GSC_API_BASE = "https://www.googleapis.com/webmasters/v3"
GSC_SITE_CANDIDATES = ("sc-domain:mossdownloader.com", "https://mossdownloader.com/")
GSC_DEFAULT_SA_PATH = DEFAULT_OUTPUT_DIR.parent / "gsc-service-account.json"
USER_AGENT = "MossDL-Analytics/1.0 (+https://mossdownloader.com)"


def _parse_int(val: Any) -> int:
    s = str(val or "").strip().replace(",", "")
    if not s:
        return 0
    try:
        return int(round(float(s)))
    except ValueError:
        return 0


def _parse_float(val: Any) -> float:
    s = str(val or "").strip().replace(",", "")
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _parse_ctr_pct(val: Any) -> float:
    """Parse CTR as percentage (e.g. '4.2%' -> 4.2, '0.042' -> 4.2)."""
    s = str(val or "").strip().replace(",", "")
    if not s:
        return 0.0
    if s.endswith("%"):
        return round(_parse_float(s[:-1]), 2)
    num = _parse_float(s)
    return round(num * 100.0 if 0.0 < num <= 1.0 else num, 2)


def _norm_key(row: dict[str, Any]) -> dict[str, Any]:
    return {str(k or "").strip().lower().lstrip("\ufeff"): v for k, v in row.items()}


def _pick(row: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in row and str(row[k] or "").strip() != "":
            return row[k]
    return ""


def load_gsc_csvs(gsc_dir: Path = DEFAULT_OUTPUT_DIR / "gsc") -> dict[str, Any]:
    """Auto-parse Google Search Console / Bing Webmaster CSVs in gsc_dir."""
    queries: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    files_loaded: list[str] = []

    if not gsc_dir.exists() or not gsc_dir.is_dir():
        return {"queries": queries, "pages": pages, "files_loaded": files_loaded}

    for csv_path in sorted(gsc_dir.glob("*.csv")):
        try:
            with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    continue
                headers = {str(h or "").strip().lower().lstrip("\ufeff") for h in reader.fieldnames}
                is_query = bool(headers & {"top queries", "query", "queries", "keyword", "search query"})
                is_page = bool(headers & {"top pages", "page", "pages", "url", "landing page"})
                if not is_query and not is_page:
                    fname = csv_path.name.lower()
                    is_query = "quer" in fname or "keyword" in fname
                    is_page = "page" in fname or "url" in fname
                if not is_query and not is_page:
                    continue

                loaded_any = False
                for raw_row in reader:
                    row = _norm_key(raw_row)
                    clicks = _parse_int(_pick(row, "clicks"))
                    impressions = _parse_int(_pick(row, "impressions"))
                    ctr_raw = _pick(row, "ctr")
                    ctr = _parse_ctr_pct(ctr_raw) if ctr_raw != "" else (
                        round((clicks / impressions) * 100.0, 2) if impressions > 0 else 0.0
                    )
                    position = round(_parse_float(_pick(row, "position", "avg position", "avg. position")), 1)
                    if is_query:
                        q = str(_pick(row, "top queries", "query", "queries", "keyword", "search query")).strip()
                        if not q:
                            continue
                        queries.append({
                            "query": q,
                            "clicks": clicks,
                            "impressions": impressions,
                            "ctr": ctr,
                            "position": position,
                        })
                        loaded_any = True
                    elif is_page:
                        p = str(_pick(row, "top pages", "page", "pages", "url", "landing page")).strip()
                        if not p:
                            continue
                        pages.append({
                            "page": p,
                            "clicks": clicks,
                            "impressions": impressions,
                            "ctr": ctr,
                            "position": position,
                        })
                        loaded_any = True
                if loaded_any:
                    files_loaded.append(csv_path.name)
        except (OSError, csv.Error, UnicodeDecodeError):
            continue

    queries.sort(key=lambda r: (r["clicks"], r["impressions"]), reverse=True)
    pages.sort(key=lambda r: (r["clicks"], r["impressions"]), reverse=True)
    return {"queries": queries, "pages": pages, "files_loaded": files_loaded}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _load_service_account(sa_json: str | None = None, sa_path: Path | None = None) -> dict[str, Any] | None:
    raw = (sa_json if sa_json is not None else os.environ.get("GSC_SERVICE_ACCOUNT_JSON", "")).strip()
    if raw:
        data = json.loads(raw)
        return data if isinstance(data, dict) and data.get("private_key") else None

    candidates: list[Path] = []
    if sa_path is not None:
        candidates.append(Path(sa_path))
    for env_key in ("GSC_SERVICE_ACCOUNT_PATH", "GOOGLE_APPLICATION_CREDENTIALS"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(Path(val))
    candidates.append(GSC_DEFAULT_SA_PATH)

    for path in candidates:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("private_key"):
                return data
    return None


def _mint_access_token(sa: dict[str, Any], *, timeout: int = 15) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    claims = _b64url(
        json.dumps(
            {
                "iss": sa["client_email"],
                "scope": GSC_SCOPE,
                "aud": GSC_TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claims}".encode("ascii")
    private_key = serialization.load_pem_private_key(sa["private_key"].encode("utf-8"), password=None)
    sig = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    assertion = f"{header}.{claims}.{_b64url(sig)}"

    body = urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion,
    }).encode("utf-8")
    req = Request(
        GSC_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT},
        method="POST",
    )
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    token = str(payload.get("access_token", "") or "")
    if not token:
        raise ValueError("Google OAuth token response missing access_token")
    return token


def _gsc_request(
    token: str,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    url = f"{GSC_API_BASE}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw) if raw.strip() else {}


def _resolve_gsc_site(token: str, preferred: str | None = None) -> str:
    if preferred:
        return preferred
    try:
        sites_resp = _gsc_request(token, "/sites")
        verified = [str(s.get("siteUrl", "")) for s in sites_resp.get("siteEntry", []) if s.get("siteUrl")]
        for cand in GSC_SITE_CANDIDATES:
            if cand in verified:
                return cand
        if verified:
            return verified[0]
    except (OSError, URLError, ValueError):
        pass
    return GSC_SITE_CANDIDATES[0]


def _parse_gsc_rows(rows: list[dict[str, Any]], *, key_field: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows:
        keys = r.get("keys") or []
        label = str(keys[0] if keys else "").strip()
        if not label:
            continue
        clicks = int(round(float(r.get("clicks", 0) or 0)))
        impressions = int(round(float(r.get("impressions", 0) or 0)))
        ctr = round(float(r.get("ctr", 0.0) or 0.0) * 100.0, 2)
        position = round(float(r.get("position", 0.0) or 0.0), 1)
        out.append({key_field: label, "clicks": clicks, "impressions": impressions, "ctr": ctr, "position": position})
    out.sort(key=lambda r: (r["clicks"], r["impressions"]), reverse=True)
    return out


def collect_gsc_stats(
    gsc_dir: Path = DEFAULT_OUTPUT_DIR / "gsc",
    *,
    days: int = 90,
    sa_json: str | None = None,
    sa_path: Path | None = None,
    site_url: str | None = None,
) -> dict[str, Any]:
    """Collect Google Search Console stats via Service Account API or fallback CSV exports."""
    api_err = ""
    try:
        sa = _load_service_account(sa_json=sa_json, sa_path=sa_path)
    except (OSError, ValueError) as exc:
        sa = None
        api_err = f"Invalid GSC service account: {exc}"[:180]

    if sa is not None:
        try:
            token = _mint_access_token(sa)
            target_site = _resolve_gsc_site(token, preferred=site_url)
            enc_site = quote(target_site, safe="")
            end_d = date.today()
            start_d = end_d - timedelta(days=max(1, int(days)))
            base_body = {
                "startDate": start_d.isoformat(),
                "endDate": end_d.isoformat(),
                "rowLimit": 250,
            }
            q_resp = _gsc_request(
                token,
                f"/sites/{enc_site}/searchAnalytics/query",
                method="POST",
                body={**base_body, "dimensions": ["query"]},
            )
            p_resp = _gsc_request(
                token,
                f"/sites/{enc_site}/searchAnalytics/query",
                method="POST",
                body={**base_body, "dimensions": ["page"]},
            )
            sitemaps: list[dict[str, Any]] = []
            try:
                sm_resp = _gsc_request(token, f"/sites/{enc_site}/sitemaps")
                for sm in sm_resp.get("sitemap", []) or []:
                    contents = sm.get("contents") or []
                    submitted = sum(int(c.get("submitted", 0) or 0) for c in contents)
                    indexed = sum(int(c.get("indexed", 0) or 0) for c in contents)
                    sitemaps.append({
                        "path": str(sm.get("path", "")),
                        "last_submitted": str(sm.get("lastSubmitted", "") or ""),
                        "last_downloaded": str(sm.get("lastDownloaded", "") or ""),
                        "is_pending": bool(sm.get("isPending", False)),
                        "errors": int(sm.get("errors", 0) or 0),
                        "warnings": int(sm.get("warnings", 0) or 0),
                        "submitted": submitted,
                        "indexed": indexed,
                    })
            except (OSError, URLError, ValueError):
                pass
            return {
                "source": "api",
                "site_url": target_site,
                "queries": _parse_gsc_rows(q_resp.get("rows", []) or [], key_field="query"),
                "pages": _parse_gsc_rows(p_resp.get("rows", []) or [], key_field="page"),
                "sitemaps": sitemaps,
                "files_loaded": [],
            }
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:160]
            api_err = f"HTTP {exc.code}: {detail}"
        except (OSError, URLError, ValueError, ImportError) as exc:
            api_err = str(exc)[:180]

    csv_res = load_gsc_csvs(gsc_dir)
    source = "csv" if csv_res["files_loaded"] else "none"
    res: dict[str, Any] = {
        "source": source,
        "queries": csv_res["queries"],
        "pages": csv_res["pages"],
        "sitemaps": [],
        "files_loaded": csv_res["files_loaded"],
    }
    if api_err:
        res["error"] = api_err
    return res


__all__ = ["collect_gsc_stats", "load_gsc_csvs"]
