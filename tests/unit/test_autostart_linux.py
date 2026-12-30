"""Starting with the session on Linux: the .desktop entry engine/autostart.py writes."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import autostart


class LinuxAutostartTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.entry = Path(folder.name) / "autostart" / "transfermanager.desktop"
        for patch in (mock.patch.object(autostart.sys, "platform", "linux"),
                      mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_entry_is_written_read_and_removed(self) -> None:
        name = autostart.APP_VALUE_NAME
        self.assertEqual(autostart.get_user_autostart(name), {"enabled": False, "supported": True, "command": None})
        on = autostart.set_user_autostart(True, command='"/opt/MossDL"', value_name=name)
        self.assertEqual(on, {"enabled": True, "supported": True, "command": '"/opt/MossDL"'})
        self.assertIn('Exec="/opt/MossDL"\n', self.entry.read_text(encoding="utf-8"))
        self.assertFalse(autostart.set_user_autostart(False, value_name=name)["enabled"])
        self.assertFalse(self.entry.exists())

    def test_entry_turned_off_by_the_desktop_reads_as_off(self) -> None:
        autostart.set_user_autostart(True, command="x", value_name=autostart.APP_VALUE_NAME)
        text = self.entry.read_text(encoding="utf-8")
        self.entry.write_text(text.replace("enabled=true", "enabled=false"), encoding="utf-8")
        self.assertFalse(autostart.get_user_autostart(autostart.APP_VALUE_NAME)["enabled"])


if __name__ == "__main__":
    unittest.main()
