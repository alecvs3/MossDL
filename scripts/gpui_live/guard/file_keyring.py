"""The keychain of a live check: one file that the engine and Rust (debug builds, `MOSSDL_TEST_KEYRING`) both read."""

import json
import os
from pathlib import Path

from keyring.backend import KeyringBackend


class Keyring(KeyringBackend):
    priority = 1

    def _file(self) -> Path:
        return Path(os.environ["MOSSDL_TEST_KEYRING"])

    def _all(self) -> dict[str, str]:
        return json.loads(self._file().read_text(encoding="utf-8")) if self._file().exists() else {}

    def get_password(self, service: str, username: str) -> str | None:
        return self._all().get(username)  # None once deleted

    def set_password(self, service: str, username: str, password: str) -> None:
        self._file().write_text(json.dumps(self._all() | {username: password}), encoding="utf-8")

    def delete_password(self, service: str, username: str) -> None:
        self._file().write_text(json.dumps({k: v for k, v in self._all().items() if k != username}), encoding="utf-8")
