"""Safe Click'N'Load (CNL / CNL2) decryption, jk key extraction, and payload sanitizers."""

from __future__ import annotations

import base64
import ipaddress
import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit

from Crypto.Cipher import AES

MAX_JK_BYTES = 8 * 1024
MAX_CIPHERTEXT_BYTES = 1024 * 1024
MAX_URLS_PER_BATCH = 500
MAX_PASSWORDS = 20
MAX_PASSWORD_LEN = 256
MAX_PACKAGE_LEN = 120

_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_FAST_JK_RE = re.compile(
    r"^\s*(?:function\s+\w*\s*\(\s*\)\s*\{\s*)?return\s+(['\"])([0-9a-fA-F]{32})\1\s*;?\s*\}?\s*$"
)
_FUNC_BODY_RE = re.compile(r"function\s+\w*\s*\(\s*\)\s*\{([\s\S]*)\}\s*$")
_INLINE_SCHEME_RE = re.compile(r"[ \t]+(https?://)", re.IGNORECASE)
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_SAFE_JS_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


class CnlCryptoError(ValueError):
    """Raised when CNL2 key extraction or AES decryption fails."""


def _strip_js_comments(code: str) -> str:
    out: list[str] = []
    i, n = 0, len(code)
    quote: str | None = None
    while i < n:
        ch = code[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(code[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and code[i + 1] == "/":
            i += 2
            while i < n and code[i] not in "\r\n":
                i += 1
        elif ch == "/" and i + 1 < n and code[i + 1] == "*":
            i += 2
            while i + 1 < n and not (code[i] == "*" and code[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _decode_js_string(literal: str) -> str:
    quote = literal[0]
    body = literal[1:-1]
    out: list[str] = []
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        nxt = body[i + 1]
        if nxt == "x" and i + 3 < n:
            out.append(chr(int(body[i + 2 : i + 4], 16)))
            i += 4
        elif nxt == "u" and i + 5 < n:
            out.append(chr(int(body[i + 2 : i + 6], 16)))
            i += 6
        elif nxt in {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"'}:
            out.append({"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"'}[nxt])
            i += 2
        else:
            out.append(nxt if nxt != quote else quote)
            i += 2
    return "".join(out)


def _split_top_level(expr: str, sep: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(expr[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in "([":
            depth += 1
            buf.append(ch)
        elif ch in ")]":
            depth -= 1
            if depth < 0:
                raise CnlCryptoError("unbalanced parentheses in jk")
            buf.append(ch)
        elif ch == sep and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    if depth != 0 or quote is not None:
        raise CnlCryptoError("unterminated expression in jk")
    tail = "".join(buf).strip()
    if tail or parts:
        parts.append(tail)
    return parts


class _SafeJkEvaluator:
    """Bounded, zero-eval JS subset evaluator for obfuscated CNL2 jk functions."""

    def __init__(self, max_steps: int = 256, max_str_len: int = 1024) -> None:
        self.env: dict[str, Any] = {}
        self.steps = 0
        self.max_steps = max_steps
        self.max_str_len = max_str_len

    def _tick(self) -> None:
        self.steps += 1
        if self.steps > self.max_steps:
            raise CnlCryptoError("jk evaluation step budget exceeded")

    def _check_val(self, val: Any) -> Any:
        if isinstance(val, str) and len(val) > self.max_str_len:
            raise CnlCryptoError("jk intermediate string too large")
        return val

    def run(self, body: str) -> str:
        stmts = [s.strip() for s in _split_top_level(body, ";") if s.strip()]
        for stmt in stmts:
            self._tick()
            if stmt.startswith("return "):
                val = self.eval_expr(stmt[7:].strip())
                return str(val)
            m = re.match(r"^(?:(?:var|let|const)\s+)?([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*([\s\S]+)$", stmt)
            if m:
                if len(self.env) >= 32 and m.group(1) not in self.env:
                    raise CnlCryptoError("too many variables in jk")
                self.env[m.group(1)] = self._check_val(self.eval_expr(m.group(2)))
                continue
            raise CnlCryptoError("unsupported statement in jk")
        raise CnlCryptoError("jk function did not return a value")

    def eval_expr(self, expr: str) -> Any:
        self._tick()
        expr = expr.strip()
        if not expr:
            raise CnlCryptoError("empty jk expression")
        if expr.startswith("(") and expr.endswith(")"):
            inner = _split_top_level(expr[1:-1], ",")
            if len(inner) == 1 and self._balanced_outer(expr):
                return self.eval_expr(expr[1:-1])
        # Binary '+' (concat or integer add) at top level
        plus_parts = _split_top_level(expr, "+")
        if len(plus_parts) > 1:
            vals = [self.eval_expr(p) for p in plus_parts]
            if all(isinstance(v, int) for v in vals):
                return sum(vals)
            return self._check_val("".join(str(v) for v in vals))
        # Method chain: base.method(args)
        chain = self._split_method_call(expr)
        if chain is not None:
            base_expr, method_name, raw_args = chain
            return self._apply_method(base_expr, method_name, raw_args)
        # Standalone function call: atob(...), unescape(...), parseInt(...)
        call = re.match(r"^([A-Za-z_$][A-Za-z0-9_$]*)\(([\s\S]*)\)$", expr)
        if call and self._balanced_outer(expr[len(call.group(1)):]):
            fn, raw_args = call.group(1), call.group(2).strip()
            args = [self.eval_expr(a) for a in _split_top_level(raw_args, ",") if a] if raw_args else []
            return self._call_builtin(fn, args)
        # String literal
        if len(expr) >= 2 and expr[0] in ("'", '"') and expr[-1] == expr[0]:
            return self._check_val(_decode_js_string(expr))
        # Integer literal (decimal or 0x hex)
        if re.match(r"^(?:0x[0-9a-fA-F]+|\d+)$", expr):
            return int(expr, 0)
        # Local variable
        if _SAFE_JS_IDENT_RE.match(expr) and expr in self.env:
            return self.env[expr]
        raise CnlCryptoError(f"unsupported jk expression: {expr[:40]}")

    @staticmethod
    def _balanced_outer(text: str) -> bool:
        depth = 0
        quote: str | None = None
        for i, ch in enumerate(text):
            if quote:
                if ch == "\\" and i + 1 < len(text):
                    continue
                if ch == quote:
                    quote = None
                continue
            if ch in ("'", '"'):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(text) - 1:
                    return False
        return depth == 0

    @staticmethod
    def _split_method_call(expr: str) -> tuple[str, str, str] | None:
        if not expr.endswith(")"):
            return None
        depth = 0
        quote: str | None = None
        open_idx = -1
        for i in range(len(expr) - 1, -1, -1):
            ch = expr[i]
            if quote:
                if ch == quote and (i == 0 or expr[i - 1] != "\\"):
                    quote = None
                continue
            if ch in ("'", '"'):
                quote = ch
            elif ch == ")":
                depth += 1
            elif ch == "(":
                depth -= 1
                if depth == 0:
                    open_idx = i
                    break
        if open_idx <= 0:
            return None
        prefix = expr[:open_idx]
        dot_idx = prefix.rfind(".")
        if dot_idx <= 0:
            return None
        method = prefix[dot_idx + 1 :].strip()
        base = prefix[:dot_idx].strip()
        if not _SAFE_JS_IDENT_RE.match(method) or not base:
            return None
        return base, method, expr[open_idx + 1 : -1].strip()

    def _call_builtin(self, name: str, args: list[Any]) -> Any:
        if name == "atob" and len(args) == 1:
            return self._check_val(base64.b64decode(str(args[0])).decode("latin-1"))
        if name == "unescape" and len(args) == 1:
            text = re.sub(r"%u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), str(args[0]))
            return self._check_val(unquote(text))
        if name == "parseInt" and 1 <= len(args) <= 2:
            radix = int(args[1]) if len(args) == 2 else 10
            return int(str(args[0]).strip(), radix)
        raise CnlCryptoError(f"unsupported jk builtin: {name}")

    def _apply_method(self, base_expr: str, method: str, raw_args: str) -> Any:
        args = [self.eval_expr(a) for a in _split_top_level(raw_args, ",") if a] if raw_args else []
        if base_expr == "String" and method == "fromCharCode":
            return self._check_val("".join(chr(int(a) & 0xFFFF) for a in args))
        target = self.eval_expr(base_expr)
        if isinstance(target, str):
            if method == "split":
                sep = str(args[0]) if args else None
                return list(target) if sep == "" else (target.split(sep) if sep is not None else [target])
            if method == "toLowerCase":
                return target.lower()
            if method == "toUpperCase":
                return target.upper()
            if method == "trim":
                return target.strip()
            if method in {"slice", "substring"} and 1 <= len(args) <= 2:
                start = int(args[0])
                end = int(args[1]) if len(args) == 2 else None
                return target[start:end]
            if method == "substr" and 1 <= len(args) <= 2:
                start = int(args[0])
                length = int(args[1]) if len(args) == 2 else None
                return target[start:] if length is None else target[start : start + max(0, length)]
        if isinstance(target, list):
            if method == "reverse":
                return list(reversed(target))
            if method == "join":
                sep = str(args[0]) if args else ","
                return self._check_val(sep.join(str(x) for x in target))
        raise CnlCryptoError(f"unsupported jk method: {method}")


def extract_cnl_key(*, jk: str | None = None, k: str | None = None) -> bytes:
    """Extract a 16-byte AES key from CNL2 `k` (raw hex) or `jk` (JS function)."""
    if k is not None and str(k).strip():
        candidate = str(k).strip()
        if not _HEX32_RE.match(candidate):
            raise CnlCryptoError("invalid CNL2 raw hex key")
        return bytes.fromhex(candidate)
    if not jk or not isinstance(jk, str):
        raise CnlCryptoError("missing jk key parameter")
    if len(jk.encode("utf-8", errors="ignore")) > MAX_JK_BYTES:
        raise CnlCryptoError("jk parameter exceeds size limit")
    cleaned = _strip_js_comments(jk).strip()
    if _HEX32_RE.match(cleaned):
        return bytes.fromhex(cleaned)
    fast = _FAST_JK_RE.match(cleaned)
    if fast:
        return bytes.fromhex(fast.group(2))
    body_match = _FUNC_BODY_RE.search(cleaned)
    body = body_match.group(1) if body_match else cleaned
    result = _SafeJkEvaluator().run(body).strip()
    if not _HEX32_RE.match(result):
        raise CnlCryptoError("jk did not evaluate to a 32-character hex key")
    return bytes.fromhex(result)


def _unpad_cnl_bytes(raw: bytes) -> bytes:
    stripped = raw.rstrip(b"\x00")
    if stripped:
        pad = stripped[-1]
        if 1 <= pad <= 16 and len(stripped) >= pad and stripped.endswith(bytes([pad]) * pad):
            stripped = stripped[:-pad]
    return stripped.rstrip(b"\x00")


def _decode_b64_ciphertext(crypted: str) -> bytes:
    text = str(crypted or "").strip()
    if not text:
        raise CnlCryptoError("empty crypted payload")
    if "%" in text:
        text = unquote(text)
    text = re.sub(r"\s+", "+", text)
    text += "=" * (-len(text) % 4)
    try:
        data = base64.b64decode(text, validate=False)
    except Exception:
        try:
            data = base64.urlsafe_b64decode(text)
        except Exception as exc:
            raise CnlCryptoError("invalid base64 crypted payload") from exc
    if not data or len(data) > MAX_CIPHERTEXT_BYTES or len(data) % 16 != 0:
        raise CnlCryptoError("invalid AES-128-CBC ciphertext length")
    return data


def decrypt_cnl2(crypted: str, *, jk: str | None = None, k: str | None = None) -> str:
    """Decrypt a CNL2 AES-128-CBC payload (IV == key, with prepended-IV fallback)."""
    key = extract_cnl_key(jk=jk, k=k)
    ciphertext = _decode_b64_ciphertext(crypted)
    plain = _unpad_cnl_bytes(AES.new(key, AES.MODE_CBC, key).decrypt(ciphertext))
    try:
        return plain.decode("utf-8")
    except UnicodeDecodeError:
        if len(ciphertext) >= 32:
            alt = _unpad_cnl_bytes(AES.new(key, AES.MODE_CBC, ciphertext[:16]).decrypt(ciphertext[16:]))
            try:
                return alt.decode("utf-8")
            except UnicodeDecodeError:
                pass
        return plain.decode("cp1252", errors="replace")


def _is_blocked_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified


def extract_safe_urls(text: str, *, max_urls: int = MAX_URLS_PER_BATCH) -> tuple[list[str], int]:
    """Extract validated http(s) URLs from CNL text, rejecting dangerous schemes and loopback/link-local SSRF."""
    normalized = _INLINE_SCHEME_RE.sub(r"\n\1", str(text or ""))
    urls: list[str] = []
    seen: set[str] = set()
    skipped = 0
    for raw_line in normalized.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        for token in raw_line.strip().split():
            candidate = token.strip().strip("\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0c\x0e\x0f\x10")
            if not candidate:
                continue
            parsed = urlsplit(candidate)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
                skipped += 1
                continue
            if parsed.username or parsed.password or _is_blocked_host(parsed.hostname):
                skipped += 1
                continue
            if candidate not in seen:
                if len(urls) >= max_urls:
                    skipped += 1
                    continue
                seen.add(candidate)
                urls.append(candidate)
    return urls, skipped


def sanitize_package_name(raw: str | None) -> str | None:
    """Sanitize a CNL package label into a safe single-segment folder name (never a path)."""
    text = str(raw or "").strip()
    if not text:
        return None
    text = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]+", " ", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        return None
    stem = text.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        text = f"_{text}"
    return text[:MAX_PACKAGE_LEN].strip(" .") or None


def sanitize_http_url(raw: str | None) -> str | None:
    """Validate an optional http(s) URL (for source/referer metadata)."""
    text = str(raw or "").strip()
    if not text:
        return None
    parsed = urlsplit(text)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username or parsed.password or _is_blocked_host(parsed.hostname):
        return None
    return text[:2048]


def parse_passwords(raw_values: list[str] | str | None) -> list[str]:
    """Parse CNL passwords (single string, repeated fields, newline-delimited, or JSON array)."""
    if raw_values is None:
        return []
    items = [raw_values] if isinstance(raw_values, str) else list(raw_values)
    result: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = str(raw or "").strip()
        if not text or text.lower() in {"null", "undefined"}:
            continue
        candidates: list[str]
        if text.startswith("[") and text.endswith("]"):
            try:
                loaded = json.loads(text)
                candidates = [str(v) for v in loaded] if isinstance(loaded, list) else [text]
            except json.JSONDecodeError:
                candidates = text.splitlines()
        else:
            candidates = text.splitlines()
        for pw in candidates:
            pw = pw.strip()
            if not pw or pw.lower() in {"null", "undefined"} or len(pw) > MAX_PASSWORD_LEN:
                continue
            if pw not in seen:
                seen.add(pw)
                result.append(pw)
                if len(result) >= MAX_PASSWORDS:
                    return result
    return result
