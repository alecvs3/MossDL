"""Saving secrets at the same moment must not lose any of them."""
from __future__ import annotations

import sys
import threading
import unittest
import uuid

from engine.secrets import SecretStore


@unittest.skipUnless(sys.platform == "win32", "only Windows stores one secret per service name")
class WindowsSecretStore(unittest.TestCase):
    def setUp(self) -> None:
        import keyring
        from keyring.backends.Windows import WinVaultKeyring
        previous = keyring.get_keyring()
        self.addCleanup(keyring.set_keyring, previous)
        keyring.set_keyring(WinVaultKeyring())
        self.keyring = keyring
        self.store = SecretStore(f"mossdl-test-{uuid.uuid4()}")
        self.names = [f"item/{number}" for number in range(24)]
        self.addCleanup(lambda: [self.store.delete(name) for name in self.names])

    def test_secrets_saved_together_are_all_kept(self) -> None:
        start = threading.Barrier(len(self.names))

        def save(name: str) -> None:
            start.wait()
            self.store.set(name, f"value of {name}")

        threads = [threading.Thread(target=save, args=(name,)) for name in self.names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([self.store.get(n) for n in self.names], [f"value of {n}" for n in self.names])

    def test_secrets_of_older_versions_are_read_replaced_and_deleted(self) -> None:
        first, second = self.names[:2]
        for name in (first, second):  # as 0.4.2 saved them
            self.keyring.set_password(self.store.service, name, f"old {name}")
        self.assertEqual([self.store.get(first), self.store.get(second)], [f"old {first}", f"old {second}"])
        self.store.set(first, "new")
        self.assertEqual(self.store.get(first), "new")
        for name in (first, second):
            self.store.delete(name)
            self.assertIsNone(self.store.get(name))


if __name__ == "__main__":
    unittest.main()
