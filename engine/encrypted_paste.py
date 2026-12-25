"""Pastes that only a browser can read: the key is behind the "#" and the page's own script decrypts the text."""
from __future__ import annotations

import re

# PrivateBin, on whatever site it runs: "?" and the paste's number, "#" and the key.
# "#-" marks one that is deleted once read, so it is not opened early.
_ADDRESS = re.compile(r"^https?://[^?#]+\?(?:pasteid=)?[0-9a-f]{16}(?:&[^#]*)?#[1-9A-HJ-NP-Za-km-z]{40,50}={0,2}$")


def is_encrypted_paste(url: str) -> bool:
    return bool(_ADDRESS.match(url))
