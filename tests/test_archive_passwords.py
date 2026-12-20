"""Unit tests for verified-only per-origin archive password cache & bounded probing."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from engine.archive_passwords import (
    auto_probe_password,
    forget_origin,
    get_job_suggestions,
    list_origins,
    origin_for_task,
    save_origin_password,
    store_hint_refs,
)
from engine.errors import NeedsUser
from engine.secrets import InMemorySecretBackend, SecretManager
from engine.telemetry import redact_telemetry_data


class _MemStore:
    def __init__(self, task=None) -> None:
        self.settings: dict = {}
        self.task = task

    def get_setting(self, key: str, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key: str, value) -> None:
        self.settings[key] = value

    def get(self, task_id: str):
        return self.task if self.task and self.task.id == task_id else None


class ArchivePasswordsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.secrets = SecretManager(backend=InMemorySecretBackend())
        self.task = SimpleNamespace(
            id="t1",
            source_url="https://mirror-host.example/dl/file.rar",
            referrer="https://source-site.example/post/42",
            browser_context={"page_url": "https://source-site.example/post/42"},
        )
        self.store = _MemStore(self.task)
        self.job = SimpleNamespace(id="j1", task_id="t1", policy={})

    def test_origin_uses_page_url_not_mirror_and_forget_cleans_keyring(self) -> None:
        self.assertEqual(origin_for_task(self.task), "https://source-site.example")
        hint_ref = self.secrets.put("site-pw", kind="archive_password")
        saved_ref = save_origin_password(self.store, self.secrets, "https://source-site.example/other", hint_ref)
        self.assertIsNotNone(saved_ref)
        listed = list_origins(self.store, self.secrets)
        self.assertFalse(listed["persistent"])
        self.assertEqual([o["origin"] for o in listed["origins"]], ["https://source-site.example"])
        self.assertTrue(forget_origin(self.store, self.secrets, "https://source-site.example"))
        self.assertEqual(list_origins(self.store, self.secrets)["origins"], [])
        self.assertIsNone(self.secrets.resolve_operation(saved_ref))

    def test_suggestions_and_auto_probe_respect_no_external_and_header_encryption(self) -> None:
        refs = store_hint_refs(self.secrets, ["wrong-1", "right-2", "ignored-3"])
        self.task.browser_context["password_hint_refs"] = refs
        suggestions = get_job_suggestions(self.store, self.secrets, self.job)
        self.assertEqual(suggestions["hints"], ["wrong-1", "right-2", "ignored-3"])

        # Unencrypted headers: probe(password=None) succeeds -> skip candidate probing.
        backend_open = MagicMock()
        self.assertIsNone(auto_probe_password(backend_open, self.store, self.secrets, self.job, "x.rar"))
        self.assertEqual(backend_open.probe.call_count, 1)
        self.assertTrue(backend_open.probe.call_args.kwargs["no_external"])

        # Header-encrypted: tries candidates in order with no_external=True and stops at match.
        backend = MagicMock()

        def fake_probe(_src, password=None, **_kwargs):
            if password != "right-2":
                raise NeedsUser("archive password is wrong", action="archive_password")
            return {"format": "rar", "encrypted": True}

        backend.probe.side_effect = fake_probe
        matched = auto_probe_password(backend, self.store, self.secrets, self.job, "x.rar")
        self.assertEqual(matched, refs[1])
        self.assertEqual(backend.probe.call_count, 3)  # None + wrong-1 + right-2
        for call in backend.probe.call_args_list:
            self.assertTrue(call.kwargs["no_external"])

    def test_telemetry_redacts_password_hint_fields(self) -> None:
        scrubbed = redact_telemetry_data({
            "password_hints": ["top-secret"],
            "password_hint_refs": ["keychain://abc"],
            "forget_site_password": "secret",
            "source_origin": "https://source-site.example",
        })
        self.assertNotIn("top-secret", str(scrubbed))
        self.assertNotIn("secret", str(scrubbed.get("forget_site_password", "")))
        self.assertEqual(scrubbed["source_origin"], "https://source-site.example")


if __name__ == "__main__":
    unittest.main()
