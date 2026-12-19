"""Unified OneDrive & SharePoint public file and folder resolver."""

from __future__ import annotations

import base64
import re
import urllib.parse
from typing import Any

from engine.errors import NeedsUser, ProviderMappedError
from engine.models import ResolvedItem

try:
    from .http_session import Session, append_query_param, check_auth_redirect, filename_from_url
except ImportError:
    from http_session import Session, append_query_param, check_auth_redirect, filename_from_url

SHARES_API_BASE = "https://api.onedrive.com/v1.0/shares"
BADGER_TOKEN_URL = "https://api-badgerp.svc.ms/v1.0/token"
BADGER_APP_ID = "5cbed6ac-a083-4e14-b191-b4ba07653de2"
SPO_PERSONAL_SHARES_BASE = "https://my.microsoftpersonalcontent.com/_api/v2.0/shares"
SP_SINGLE_FILE_RE = re.compile(r"^/:([ubviwxpt]):/", re.IGNORECASE)
SP_FOLDER_RE = re.compile(r"^/:f:/", re.IGNORECASE)
SP_SITE_PREFIX_RE = re.compile(r"^/(sites|teams|personal)/([^/]+)", re.IGNORECASE)
MAX_DEPTH = 16


def _is_sharepoint_host(host: str) -> bool:
    h = host.lower()
    return h in {"sharepoint.com", "sharepoint-df.com"} or h.endswith((".sharepoint.com", ".sharepoint-df.com"))


def _encode_share_token(url: str) -> str:
    encoded = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")
    return f"u!{encoded}"


def _safe_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _walk_onedrive_folder(
    session: Session,
    source_url: str,
    token: str,
    root_item: dict[str, Any],
    *,
    api_base: str = SHARES_API_BASE,
    headers: dict[str, str] | None = None,
) -> list[ResolvedItem]:
    items: list[ResolvedItem] = []
    visited: set[str] = set()

    def _visit(node: dict[str, Any], rel_prefix: str, parent_id: str | None, depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        node_id = str(node.get("id") or "")
        if node_id:
            if node_id in visited:
                return
            visited.add(node_id)
        name = str(node.get("name") or "folder")
        folder_rel = f"{rel_prefix}/{name}" if rel_prefix else name
        items.append(ResolvedItem(
            provider="onedrive", source_url=source_url, display_name=name,
            relative_path=folder_rel, folder_path=folder_rel,
            item_id=node_id or None, parent_id=parent_id,
            metadata={"type": "folder", "provider_kind": "onedrive", "drive_item_id": node_id},
        ))
        children = node.get("children")
        next_link = node.get("children@odata.nextLink")
        if children is None and node_id:
            url = f"{api_base}/{token}/items/{urllib.parse.quote(node_id, safe='')}/children"
            page = session.request_json(url, headers=headers, context="OneDrive Shares API")
            children = page.get("value") or []
            next_link = page.get("@odata.nextLink")
        while True:
            for child in children or []:
                cid = str(child.get("id") or "")
                cname = str(child.get("name") or "file")
                if "folder" in child:
                    _visit(child, folder_rel, node_id or parent_id, depth + 1)
                else:
                    file_rel = f"{folder_rel}/{cname}" if folder_rel else cname
                    items.append(ResolvedItem(
                        provider="onedrive", source_url=source_url, display_name=cname,
                        relative_path=file_rel, folder_path=folder_rel,
                        size=_safe_int(child.get("size")),
                        direct_url=child.get("@content.downloadUrl") or child.get("@microsoft.graph.downloadUrl"),
                        item_id=cid or None, parent_id=node_id or parent_id,
                        metadata={"type": "file", "provider_kind": "onedrive", "drive_item_id": cid},
                    ))
            if not next_link:
                break
            page = session.request_json(str(next_link), headers=headers, context="OneDrive Shares API")
            children = page.get("value") or []
            next_link = page.get("@odata.nextLink")

    _visit(root_item, "", None, 0)
    return items


def _is_migrated_personal_spo(canonical_url: str) -> bool:
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(canonical_url).query)
    migrated = (qs.get("migratedtospo") or [""])[0].strip().lower()
    return migrated in {"true", "1"} or bool((qs.get("redeem") or [""])[0].strip())


def _resolve_personal_onedrive_spo(
    session: Session, source_url: str, canonical_url: str
) -> list[ResolvedItem]:
    token_resp = session.request_json(
        BADGER_TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        payload={"appId": BADGER_APP_ID},
        context="OneDrive Badger token",
    )
    badger_token = str(token_resp.get("token") or "").strip()
    if not badger_token:
        raise ProviderMappedError("OneDrive Badger token response missing token.", "retryable", 502)

    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(canonical_url).query)
    redeem = (qs.get("redeem") or [""])[0].strip()
    if redeem:
        share_token = f"u!{redeem.rstrip('=')}"
    elif (urllib.parse.urlsplit(source_url).hostname or "").lower() == "1drv.ms":
        share_token = _encode_share_token(source_url)
    else:
        share_token = _encode_share_token(canonical_url)

    spo_headers = {
        "Authorization": f"Badger {badger_token}",
        "Prefer": "autoredeem",
        "Accept": "application/json",
    }
    api_url = f"{SPO_PERSONAL_SHARES_BASE}/{share_token}/driveItem"
    data = session.request_json(api_url, headers=spo_headers, context="OneDrive Personal SPO Shares API")
    if "folder" in data:
        return _walk_onedrive_folder(
            session, source_url, share_token, data, api_base=SPO_PERSONAL_SHARES_BASE, headers=spo_headers
        )

    name = str(data.get("name") or filename_from_url(canonical_url))
    direct = data.get("@content.downloadUrl") or data.get("@microsoft.graph.downloadUrl")
    if not direct:
        raise ProviderMappedError("OneDrive Personal SPO response missing download URL.", "retryable", 502)
    item_id = str(data.get("id") or "") or None
    return [ResolvedItem(
        provider="onedrive", source_url=source_url, display_name=name,
        relative_path=name, size=_safe_int(data.get("size")), direct_url=direct,
        item_id=item_id, metadata={"type": "file", "provider_kind": "onedrive_spo", "drive_item_id": item_id},
    )]


def _resolve_personal_onedrive(session: Session, source_url: str, canonical_url: str) -> list[ResolvedItem]:
    if _is_migrated_personal_spo(canonical_url):
        return _resolve_personal_onedrive_spo(session, source_url, canonical_url)

    token = _encode_share_token(canonical_url)
    api_url = f"{SHARES_API_BASE}/{token}/driveItem?$expand=children"
    try:
        data = session.request_json(api_url, context="OneDrive Shares API")
    except ProviderMappedError as exc:
        if exc.category in {"auth_required", "not_found", "quota"}:
            raise
        parsed_canon = urllib.parse.urlsplit(canonical_url)
        if "onedrive.live.com" in parsed_canon.netloc.lower():
            if parsed_canon.path.lower().rstrip("/") == "/download":
                direct = append_query_param(canonical_url, "download", "1")
                name = filename_from_url(canonical_url)
                return [ResolvedItem(
                    provider="onedrive", source_url=source_url, display_name=name,
                    relative_path=name, direct_url=direct,
                    metadata={"type": "file", "provider_kind": "onedrive", "fallback": "download_param"},
                )]
            return _resolve_personal_onedrive_spo(session, source_url, canonical_url)
        raise

    if "folder" in data or ("children" in data and "file" not in data):
        return _walk_onedrive_folder(session, source_url, token, data)

    name = str(data.get("name") or filename_from_url(canonical_url))
    direct = data.get("@content.downloadUrl") or data.get("@microsoft.graph.downloadUrl") or append_query_param(canonical_url, "download", "1")
    item_id = str(data.get("id") or "") or None
    return [ResolvedItem(
        provider="onedrive", source_url=source_url, display_name=name,
        relative_path=name, size=_safe_int(data.get("size")), direct_url=direct,
        item_id=item_id, metadata={"type": "file", "provider_kind": "onedrive", "drive_item_id": item_id},
    )]


def _sharepoint_site_and_list(final_url: str, folder_ref: str) -> tuple[str, str]:
    parsed = urllib.parse.urlsplit(final_url)
    match = SP_SITE_PREFIX_RE.match(parsed.path)
    site_prefix = match.group(0) if match else ""
    site_base = f"{parsed.scheme}://{parsed.netloc}{site_prefix}"
    forms_idx = parsed.path.lower().find("/forms/")
    if forms_idx != -1:
        return site_base, urllib.parse.unquote(parsed.path[:forms_idx])
    rel = folder_ref[len(site_prefix):] if site_prefix and folder_ref.lower().startswith(site_prefix.lower()) else folder_ref
    first_seg = next((seg for seg in rel.split("/") if seg), "Documents")
    return site_base, f"{site_prefix}/{first_seg}"


def _walk_sharepoint_folder(
    session: Session, source_url: str, final_url: str, root_folder: str
) -> list[ResolvedItem]:
    site_base, list_path = _sharepoint_site_and_list(final_url, root_folder)
    cookies = session.cookies_dict()
    items: list[ResolvedItem] = []
    visited: set[str] = set()
    sp_headers = {"Accept": "application/json;odata=verbose", "Content-Type": "application/json;odata=verbose"}
    body_payload = {"parameters": {"RenderOptions": 2, "AllowMultipleValueFilterForTaxonomyFields": True}}

    def _visit(folder_ref: str, rel_prefix: str, parent_id: str | None, depth: int) -> None:
        if depth > MAX_DEPTH or folder_ref in visited:
            return
        visited.add(folder_ref)
        folder_name = folder_ref.rstrip("/").rsplit("/", 1)[-1] or "SharePoint"
        folder_rel = f"{rel_prefix}/{folder_name}" if rel_prefix else folder_name
        folder_id = f"sp:{folder_ref}"
        items.append(ResolvedItem(
            provider="onedrive", source_url=source_url, display_name=folder_name,
            relative_path=folder_rel, folder_path=folder_rel,
            item_id=folder_id, parent_id=parent_id, cookies=dict(cookies),
            metadata={"type": "folder", "provider_kind": "sharepoint", "server_relative_url": folder_ref},
        ))
        encoded_list = urllib.parse.quote(list_path, safe="")
        base_ep = f"{site_base}/_api/web/GetListUsingPath(DecodedUrl=@a1)/RenderListDataAsStream"
        query = f"?@a1='{encoded_list}'&RootFolder={urllib.parse.quote(folder_ref, safe='')}&TryNewExperienceSingle=TRUE"
        while query:
            data = session.request_json(
                base_ep + query, method="POST", headers=sp_headers, payload=body_payload,
                context="SharePoint RenderListDataAsStream",
            )
            list_data = data.get("ListData") if isinstance(data.get("ListData"), dict) else data
            for row in list_data.get("Row") or []:
                is_folder = str(row.get("FSObjType") or "0") == "1"
                leaf = str(row.get("FileLeafRef") or "").strip()
                file_ref = str(row.get("FileRef") or "").strip() or (f"{folder_ref.rstrip('/')}/{leaf}" if leaf else "")
                if not leaf and file_ref:
                    leaf = file_ref.rstrip("/").rsplit("/", 1)[-1]
                if is_folder and file_ref:
                    _visit(file_ref, folder_rel, folder_id, depth + 1)
                elif leaf:
                    file_rel = f"{folder_rel}/{leaf}" if folder_rel else leaf
                    uid = str(row.get("UniqueId") or row.get("ID") or "").strip("{}") or None
                    dl_url = f"{site_base}/_layouts/15/download.aspx?SourceUrl={urllib.parse.quote(file_ref, safe='')}"
                    items.append(ResolvedItem(
                        provider="onedrive", source_url=source_url, display_name=leaf,
                        relative_path=file_rel, folder_path=folder_rel,
                        size=_safe_int(row.get("File_x0020_Size")), direct_url=dl_url,
                        item_id=uid, parent_id=folder_id, cookies=dict(cookies),
                        metadata={"type": "file", "provider_kind": "sharepoint", "server_relative_url": file_ref},
                    ))
            next_href = str(list_data.get("NextHref") or "")
            query = next_href if next_href.startswith("?") else ""

    _visit(root_folder, "", None, 0)
    return items


def _resolve_sharepoint(session: Session, source_url: str, url: str) -> list[ResolvedItem]:
    parsed = urllib.parse.urlsplit(url)
    if "/_layouts/15/download.aspx" in parsed.path.lower():
        name = filename_from_url(url, "sharepoint-file")
        return [ResolvedItem(
            provider="onedrive", source_url=source_url, display_name=name,
            relative_path=name, direct_url=url, cookies=session.cookies_dict(),
            metadata={"type": "file", "provider_kind": "sharepoint"},
        )]

    final_url, resp_headers, _ = session.request(url, method="GET", context="SharePoint")
    check_auth_redirect(final_url)
    final_parsed = urllib.parse.urlsplit(final_url)
    qs = urllib.parse.parse_qs(final_parsed.query)
    is_folder = bool(SP_FOLDER_RE.match(parsed.path)) or (
        not SP_SINGLE_FILE_RE.match(parsed.path)
        and ("allitems.aspx" in final_parsed.path.lower() or "onedrive.aspx" in final_parsed.path.lower())
    )
    if is_folder:
        root_folder = urllib.parse.unquote((qs.get("id") or qs.get("RootFolder") or [""])[0])
        if not root_folder:
            raise NeedsUser("Unable to determine SharePoint folder path from share link.", "user_input")
        return _walk_sharepoint_folder(session, source_url, final_url, root_folder)

    site_match = SP_SITE_PREFIX_RE.match(final_parsed.path)
    site_base = f"{final_parsed.scheme}://{final_parsed.netloc}{site_match.group(0) if site_match else ''}"
    source_rel = (qs.get("id") or qs.get("SourceUrl") or [""])[0]
    unique_id = (qs.get("UniqueId") or qs.get("sourcedoc") or [""])[0].strip("{}")
    if unique_id:
        direct_url = f"{site_base}/_layouts/15/download.aspx?UniqueId={urllib.parse.quote(unique_id, safe='')}"
    elif source_rel:
        direct_url = f"{site_base}/_layouts/15/download.aspx?SourceUrl={urllib.parse.quote(urllib.parse.unquote(source_rel), safe='')}"
    else:
        direct_url = append_query_param(url, "download", "1")
    cd = resp_headers.get("content-disposition", "")
    cd_match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.IGNORECASE)
    name = urllib.parse.unquote(cd_match.group(1)) if cd_match else filename_from_url(final_url, filename_from_url(url, "sharepoint-file"))
    return [ResolvedItem(
        provider="onedrive", source_url=source_url, display_name=name,
        relative_path=name, direct_url=direct_url, cookies=session.cookies_dict(),
        item_id=unique_id or None, metadata={"type": "file", "provider_kind": "sharepoint"},
    )]


class OneDriveSharePointProvider:
    """Unified OneDrive + SharePoint resolver with folder enumeration."""

    @classmethod
    def enumerate(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        if not url or not isinstance(url, str):
            raise NeedsUser("A valid OneDrive or SharePoint URL is required.", "user_input")
        session = Session(secrets)
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        canonical_url = url
        if host == "1drv.ms":
            canonical_url, _, _ = session.request(url, method="GET", context="OneDrive shortlink")
            check_auth_redirect(canonical_url)
            host = (urllib.parse.urlsplit(canonical_url).hostname or "").lower()
        if _is_sharepoint_host(host):
            return _resolve_sharepoint(session, url, canonical_url)
        return _resolve_personal_onedrive(session, url, canonical_url)

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        items = cls.enumerate(url, secrets)
        files = [item for item in items if (item.metadata or {}).get("type") != "folder"]
        return files or items

    @classmethod
    def refresh(cls, url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
        return cls.resolve(url, secrets)
