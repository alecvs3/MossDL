"""Provider workers must start in both source runs and the frozen engine.

The v0.1.1 installer relaunched its PyInstaller executable with
``-m engine.plugin_worker``; the executable booted a second engine and every
provider call failed with ``unknown engine method: match``.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import unittest

import engine_entrypoint
from engine import plugins
from engine.plugin_worker import FROZEN_WORKER_FLAG

GENERIC = _ROOT / "plugins" / "generic"
ENTRYPOINT = _ROOT / "engine_entrypoint.py"
_REAL_WORKER_COMMAND = plugins.plugin_worker_command


def _frozen_command_via_entrypoint(plugin_dir: Path | str) -> list[str]:
    """The frozen command, with the interpreter + entrypoint standing in for the exe."""
    with mock.patch.object(sys, "frozen", True, create=True):
        command = _REAL_WORKER_COMMAND(plugin_dir)
    return [sys.executable, str(ENTRYPOINT), *command[1:]]


class WorkerCommandTests(unittest.TestCase):
    def test_source_run_uses_module_mode(self) -> None:
        with mock.patch.object(sys, "frozen", False, create=True):
            command = plugins.plugin_worker_command(GENERIC)
        self.assertEqual(command, [sys.executable, "-m", "engine.plugin_worker", "--plugin-dir", str(GENERIC)])

    def test_frozen_run_uses_dedicated_worker_mode(self) -> None:
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"C:\MossDL\transfer-engine.exe"):
            command = plugins.plugin_worker_command(GENERIC)
        self.assertEqual(command, [r"C:\MossDL\transfer-engine.exe", FROZEN_WORKER_FLAG,
                                   "--plugin-dir", str(GENERIC)])
        self.assertNotIn("-m", command)


class FrozenDispatchTests(unittest.TestCase):
    def test_non_worker_argv_falls_through_to_engine_startup(self) -> None:
        with mock.patch("engine.plugin_worker.main") as worker_main:
            self.assertIsNone(engine_entrypoint.run_provider_worker(["transfer-engine.exe", "C:/data"]))
            self.assertIsNone(engine_entrypoint.run_provider_worker(["transfer-engine.exe"]))
        worker_main.assert_not_called()

    def test_worker_flag_dispatches_to_plugin_worker(self) -> None:
        with mock.patch("engine.plugin_worker.main", return_value=0) as worker_main:
            code = engine_entrypoint.run_provider_worker(
                ["transfer-engine.exe", FROZEN_WORKER_FLAG, "--plugin-dir", str(GENERIC)])
        self.assertEqual(code, 0)
        worker_main.assert_called_once_with()

    def test_entrypoint_answers_provider_rpc_in_worker_mode(self) -> None:
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "match",
                              "params": {"url": "http://127.0.0.1:9/file.bin"}}) + "\n"
        completed = subprocess.run(_frozen_command_via_entrypoint(GENERIC), input=request, cwd=_ROOT,
                                   capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout.splitlines()[0]), {"jsonrpc": "2.0", "id": 1, "result": True})


class FrozenLaunchAndRestartTests(unittest.TestCase):
    def test_initial_launch_and_restart_share_the_worker_command(self) -> None:
        url = {"url": "http://127.0.0.1:9/file.bin"}
        with mock.patch.object(plugins, "plugin_worker_command",
                               side_effect=_frozen_command_via_entrypoint) as builder:
            process = plugins.PluginProcess(GENERIC, timeout=60)
            try:
                self.assertIs(process.call("match", url), True)
                process.process.kill()
                process.process.wait(timeout=15)
                self.assertIs(process.call("match", url), True)
            finally:
                process.close()
        self.assertEqual(builder.call_count, 2)
        self.assertEqual({str(call.args[0]) for call in builder.call_args_list}, {str(GENERIC.resolve())})


if __name__ == "__main__":
    unittest.main()
