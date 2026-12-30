"""Python and Rust read each other's secrets in the Windows keychain, so nobody signs in again."""
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]


@unittest.skipUnless(os.name == "nt", "Rust uses the keychain on Windows only")
class SharedKeychain(unittest.TestCase):
    def test_each_side_reads_the_other(self):
        import keyring
        from keyring.backends.Windows import WinVaultKeyring
        from engine.secrets import SecretStore
        # The suite's runner turns the keychain off. This test needs the real one, under a name of its own.
        self.addCleanup(keyring.set_keyring, keyring.get_keyring())
        keyring.set_keyring(WinVaultKeyring())
        service = f"mossdl-shared-test-{os.getpid()}"
        store = SecretStore(service)
        store.set("from/python ü", "pässword 1")
        try:
            run = subprocess.run(
                ["cargo", "test", "-q", "-p", "mossdl-control-plane", "--lib", "shares_with_python", "--", "--ignored"],
                cwd=ROOT / "src-tauri", env={**os.environ, "MOSSDL_TEST_KEYCHAIN": service}, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
            self.assertIn("1 passed", run.stdout)
            self.assertEqual(store.get("from/rust"), "sécret 2")
        finally:
            store.delete("from/python ü")
            store.delete("from/rust")


if __name__ == "__main__":
    unittest.main()
