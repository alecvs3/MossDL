"""Remove recognized attribution fields from incoming HTTP links."""

from urllib.parse import unquote_plus, urlsplit


_TRACKERS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_id", "utm_term", "utm_content",
    "utm_source_platform", "utm_creative_format", "utm_marketing_tactic",
    "fbclid", "gclid", "dclid", "yclid", "msclkid", "ttclid", "twclid",
    "gbraid", "wbraid", "mc_cid", "mc_eid", "_hsenc", "_hsmi",
})
_ACCESS_KEYS = frozenset({
    "sig", "signature", "token", "auth", "authorization", "access_token",
    "expires", "expiry", "policy", "key-pair-id", "hmac", "hash", "jwt",
    "hdnea", "hdnts", "awsaccesskeyid", "googleaccessid",
})


def strip_tracking_params(url: str) -> str:
    before_fragment, fragment_sep, fragment = url.partition("#")
    base, query_sep, query = before_fragment.partition("?")
    if not query_sep or not query or not base.lower().startswith(("http://", "https://")):
        return url
    try:
        host = urlsplit(base).hostname
    except ValueError:
        return url
    if not host:
        return url

    fields = query.split("&")
    names = [unquote_plus(field.partition("=")[0]).lower() for field in fields]
    # Modifying even an unrelated key can invalidate a signed request.
    if any(name in _ACCESS_KEYS or name.startswith(("x-amz-", "x-goog-", "__cf_chl_"))
           for name in names):
        return url
    trackers = _TRACKERS
    if host in {"www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}:
        trackers = trackers.union({"si"})
    elif host in {"instagram.com", "www.instagram.com"}:
        trackers = trackers.union({"igshid", "igsh"})
    retained = [field for field, name in zip(fields, names) if name not in trackers]
    if len(retained) == len(fields):
        return url
    return base + ("?" + "&".join(retained) if retained else "") + fragment_sep + fragment
