"""Route-aware verified downloads for optional engine components."""
import hashlib
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from . import route_http

_CHUNK_BYTES = 256 * 1024


def download_verified(
    url: str,
    dest: Path,
    expected_sha256: Optional[str],
    notify: Callable[[int, str], None],
    *, label: str = "Node runtime", max_bytes: int | None = None,
) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 MossDL/1.0"})
    sha = hashlib.sha256()
    with route_http.urlopen(req, timeout=45.0) as resp, open(dest, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        dl = 0
        while True:
            chunk = resp.read(_CHUNK_BYTES)
            if not chunk:
                break
            if max_bytes and dl + len(chunk) > max_bytes:
                raise ValueError(f"{label} download exceeds size limit")
            out.write(chunk)
            sha.update(chunk)
            dl += len(chunk)
            if total > 0:
                pct = 15 + int((dl / total) * 70)
                notify(pct, f"Downloading {label}: {dl / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB")
            time.sleep(0)
    if expected_sha256 and sha.hexdigest().lower() != expected_sha256.lower():
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 mismatch downloading {url}")
