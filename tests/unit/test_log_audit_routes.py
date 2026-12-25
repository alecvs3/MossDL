"""MEGA width, host cooldowns across a core restart, and VPN route checks (log audit, 2026-12-22)."""
import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from engine import route_http
from engine.host_control import HostControl
from engine.limits import ResourceManager, SchedulerPolicy
from engine.models import ResolvedItem
from engine.routes import RouteManager
from engine.service import EngineService
from engine.vpn_providers import expressvpn
from tests.e2e.faults import isolated_auditor
from tests.unit.test_host_control import HOST, FakeRust

VPN = "sys-expressvpn-usa-anchorage"


class AccountWidthTests(unittest.TestCase):
    def peak(self, provider: str, files: int, widen_to: int = 0, **policy) -> int:
        async def exercise() -> int:
            resources = ResourceManager(SchedulerPolicy(**policy))
            active = peak = 0

            async def job(index: int) -> None:
                nonlocal active, peak
                item = ResolvedItem(provider, f"https://node{index}.example/f", f"f{index}", metadata={"account_ref": "me"})
                async with resources.item_slot(item):
                    active += 1
                    peak = max(peak, active)
                    await asyncio.sleep(0.15)
                    active -= 1

            jobs = [asyncio.create_task(job(n)) for n in range(files)]
            await asyncio.sleep(0.05)
            if widen_to:
                resources.resize_item_slot(provider, widen_to)
            await asyncio.gather(*jobs)
            return peak

        return asyncio.run(exercise())

    def test_a_signed_in_mega_account_runs_two_files(self):
        self.assertEqual(self.peak("mega", 4, provider_limits={"mega": 2}), 2)

    def test_widening_a_provider_reaches_files_waiting_on_the_account(self):
        self.assertEqual(self.peak("mega", 4, widen_to=3, provider_limits={"mega": 1}), 3)

    def test_providers_limited_to_one_or_saying_nothing_stay_at_one(self):
        self.assertEqual(self.peak("rapidgator", 3, provider_limits={"rapidgator": 1}), 1)
        self.assertEqual(self.peak("unstated", 3, provider_limits={}), 1)


class RestartTests(unittest.TestCase):
    def test_a_restarted_core_is_told_which_hosts_still_asked_us_to_wait(self):
        with tempfile.TemporaryDirectory() as root, isolated_auditor(Path(root), HOST), \
                patch("engine.host_control._record"):
            rust = FakeRust()
            control = HostControl(request=rust)
            control.configure(lambda: "rust")
            control.pressure_failure(HOST, "t1", stage="data", status_code=429, retry_after=30.0)
            rust.calls.clear()
            rust.generation = 2
            control.resolve_success("other.example")
            sent = [p for m, p in rust.calls if m == "orchestrator_host_signal" and p["host"] == HOST]
            self.assertEqual(len(sent), 1)
            self.assertTrue(sent[0]["pressure"])
            self.assertAlmostEqual(sent[0]["retry_after_s"], 30.0, delta=3.0)


class RouteCheckTests(unittest.TestCase):
    def manager(self) -> RouteManager:
        store = MagicMock()
        store.list_route_profiles.return_value = [{"id": VPN, "kind": "system_vpn"}, {"id": "direct", "kind": "direct"}]
        return RouteManager(store)

    def test_checks_of_one_route_at_the_same_time_share_the_work(self):
        routes, calls = self.manager(), []

        class Client:
            def __init__(self, **_): pass
            def __enter__(self): return self
            def __exit__(self, *_): return False

            def get(self, url):
                calls.append(url)
                time.sleep(0.2)
                return SimpleNamespace(raise_for_status=lambda: None, headers={}, json=dict)

        with patch("httpx.Client", Client):
            threads = [threading.Thread(target=routes.health, args=("direct",)) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(len(calls), 1)

    def test_a_brief_status_skips_lookups_nobody_reads(self):
        ran = []

        def run(args, timeout=0):
            ran.append(" ".join(args))
            return 0, "Connected to usa-anchorage" if args == ["status"] else "203.0.113.9", ""

        with patch.object(expressvpn, "find_cli", return_value="cli"), patch.object(expressvpn, "_run", run):
            status = expressvpn.status(include_regions=False, brief=True)
        self.assertEqual(ran, ["status", "get pubip"])
        self.assertEqual((status["connected"], status["pub_ip"]), (True, "203.0.113.9"))

    def connect(self, *checks, vpn_required=True):
        service = MagicMock(spec=EngineService)
        service._vpn_required.return_value = vpn_required
        for name in ("store", "routes", "tunnels", "vpn_orchestrator"):
            setattr(service, name, MagicMock())
        service.store.get_setting.return_value = "direct"
        service.routes.profiles.return_value = [{"id": VPN, "kind": "system_vpn"}]
        service.routes.health.side_effect = list(checks)
        with patch.object(expressvpn, "connect_saved_with_status", return_value=("usa-anchorage", {})), \
                patch("engine.service.time.sleep"), patch.object(route_http, "set_active_route") as active:
            result = EngineService._dispatch_internal(service, "vpn_connect", {"profile_id": VPN})
        return result, active

    def test_one_missed_check_after_a_switch_is_tried_again(self):
        miss = {"healthy": False, "error": "VPN adapter active but internet check failed: getaddrinfo failed"}
        result, active = self.connect(miss, miss, {"healthy": True, "public_ip": "203.0.113.9"})
        self.assertTrue(result["connected"])
        active.assert_not_called()

    def test_a_route_that_would_leak_is_blocked_not_active(self):
        result, active = self.connect({"healthy": False, "error": "ExpressVPN split-tunnel leak detected: ..."})
        self.assertFalse(result["connected"])
        active.assert_called_once()
        self.assertIn("leak", active.call_args.kwargs["error"])

    def test_without_the_vpn_required_a_failed_check_blocks_nothing(self):
        result, active = self.connect({"healthy": False, "error": "System VPN adapter is disconnected"}, vpn_required=False)
        self.assertFalse(result["connected"])
        active.assert_not_called()

    def test_a_blocked_route_opens_again_when_a_check_passes(self):
        service = MagicMock(spec=EngineService)
        service.routes = MagicMock()
        service.routes.health.return_value = {"healthy": True}
        with patch.object(route_http, "blocked_route", return_value=VPN):
            EngineService._dispatch_internal(service, "route_health", {"profile_id": VPN})
        service._sync_active_route.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
