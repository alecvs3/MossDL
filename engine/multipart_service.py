"""Multipart package coordination, probe-lane staggering, and package CAPTCHA solving extracted from EngineService."""
from __future__ import annotations

import logging
from . import captcha_turn
from . import challenge_lifecycle
from . import critical_trace
from . import multipart_gate
from . import server_down
from . import task_stops
from .archive_joiner import MultiPartDetector
from .captcha import CaptchaChallenge
from .host_control import host_control
from .models import DownloadTask
from .service_common import _MULTIPART_ADMISSION_TIMEOUT_SECONDS
from .service_common import _MULTIPART_PART1_RELEASED_STATES
from .service_common import _MULTIPART_PROBE_STAGGER_COLD_MULTIPLIER
from .service_common import _MULTIPART_PROBE_STAGGER_JITTER_RATIO
from .service_common import _MULTIPART_PROBE_STAGGER_SECONDS
from .service_common import _TERMINAL_TASK_STATES
from .telemetry import spawn_thread_with_context
from .telemetry import telemetry_bus
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import asyncio
import os
import random
import re
import threading
from . import service as _svc

logger = logging.getLogger("engine.service")


def task_multipart_info(task: DownloadTask) -> tuple[bool, str, int]:
    """Detects if a task belongs to a multipart archive package and returns (is_multipart, pkg_key, part_number)."""
    bc = task.browser_context if isinstance(task.browser_context, dict) else {}
    if bc.get("package_kind") == "collection" or (
        isinstance(task.package_key, str) and task.package_key.startswith("collection:")
    ):
        return False, "", 1
    name = task.display_name or (urlsplit(task.source_url or "").path.split("/")[-1] if task.source_url else "")
    info = MultiPartDetector.detect(name) if name else None
    if not (info and info.is_multipart) and task.source_url:
        url_leaf = urlsplit(task.source_url).path.split("/")[-1]
        if url_leaf and url_leaf != name:
            url_info = MultiPartDetector.detect(url_leaf)
            if url_info and url_info.is_multipart:
                info = url_info
                name = url_leaf

    if info and info.is_multipart:
        host = (urlsplit(task.source_url or "").hostname or "").lower()
        if task.package_key and not (os.path.isabs(task.package_key) or ":\\" in task.package_key):
            key = task.package_key
        elif host:
            # Always scope multipart package keys by host so sibling mirrors
            # saved into the same game folder never collide into one package.
            key = f"{host}:{info.base_name.lower()}"
        elif task.folder_path and Path(task.folder_path).name.lower() == info.base_name.lower():
            key = task.folder_path
        else:
            key = info.base_name.lower()
        return True, key, info.part_number
    if task.package_key and not (os.path.isabs(task.package_key) or ":\\" in task.package_key):
        m = re.search(r"(?:[._\s-]|^)part\s*(\d+)", name, re.IGNORECASE) if name else None
        pnum = int(m.group(1)) if m else (task.package_part_number or 1)
        return True, task.package_key, pnum
    if task.folder_path and name:
        m = re.search(r"[._-]part(\d+)", name, re.IGNORECASE)
        if m:
            clean_base = re.sub(r"[._-]part\d+.*$", "", name, flags=re.IGNORECASE)
            host = (urlsplit(task.source_url or "").hostname or "").lower()
            if host:
                key = f"{host}:{clean_base.lower()}"
            elif Path(task.folder_path).name.lower() == clean_base.lower():
                key = task.folder_path
            else:
                key = clean_base.lower()
            return True, key, int(m.group(1))
    return False, "", 1

def package_key_base(pkey: str) -> str:
    """Return the comparison base name of a canonical, folder, or legacy package key."""
    if not pkey:
        return ""
    if ":" in pkey and not re.match(r"^[A-Za-z]:[\\/]", pkey):
        return pkey.split(":", 1)[1].lower()
    return (Path(pkey).name or pkey).lower()

def multipart_intake_identity(self, task: DownloadTask) -> tuple[bool, str, int, DownloadTask | None]:
    """Canonicalize a new task's package identity and locate its current Part 1 leader.

    Legacy absolute-path package keys are treated as read-only: they are never
    rewritten here, only interpreted, so older persisted tasks stay intact.
    """
    is_mp, pkey, pnum = self._task_multipart_info(task)
    if not is_mp or not pkey:
        return False, "", 1, None
    if not task.package_key or os.path.isabs(task.package_key) or ":\\" in task.package_key:
        task.package_key = pkey
    task.package_part_number = pnum
    pkg_tasks = [
        t for t in self.store.list()
        if t.id != task.id and (t.package_key == pkey or self._task_multipart_info(t)[1] == pkey)
    ]
    part1 = next(
        (t for t in pkg_tasks if (t.package_part_number == 1 or self._task_multipart_info(t)[2] == 1)),
        None,
    )
    if part1 is None and pnum > 1 and pkg_tasks:
        candidate = min(pkg_tasks, key=lambda t: (t.package_part_number or self._task_multipart_info(t)[2] or 999))
        candidate_pnum = candidate.package_part_number or self._task_multipart_info(candidate)[2]
        if candidate_pnum < pnum:
            part1 = candidate
    return True, pkey, pnum, part1

def usable_package_leader(self, task: DownloadTask, pkey: str, pnum: int) -> DownloadTask | None:
    """The lowest part before ``pnum`` that can still make progress, if any."""
    host = (urlsplit(task.source_url or "").hostname or "").lower()
    by_id = {t.id: t for t in self._package_members(pkey, host) if t.id != task.id}
    leader = multipart_gate.pick_leader(
        multipart_gate.Member(t.id, self._task_multipart_info(t)[2], t.state) for t in by_id.values())
    if leader is None or leader.part >= pnum or leader.state in multipart_gate.ABANDONED_STATES:
        return None
    return by_id[leader.id]

def package_settled(self, pkey: str, members: list[multipart_gate.Member], now: float) -> bool:
    """Whether no part was added or changed state for a moment."""
    settled = getattr(self, "_multipart_settled", None)
    if settled is None:
        settled = self._multipart_settled = {}
    signature = tuple(sorted((m.id, m.state) for m in members))
    previous = settled.get(pkey)
    if previous is None or previous[0] != signature:
        settled[pkey] = (signature, now)
        return False
    return now - previous[1] >= multipart_gate.LEADER_SETTLE_SECONDS

def hold_package_siblings_for_leader(self, leader: DownloadTask, pkey: str) -> None:
    """Place every non-leader member of the package in pending_probe."""
    leader_host = (urlsplit(leader.source_url or "").hostname or "").lower()
    base = self._package_key_base(pkey)
    for sibling in self.store.list():
        if sibling.id == leader.id:
            continue
        s_mp, s_pkey, s_pnum = self._task_multipart_info(sibling)
        if not s_mp or s_pnum <= 1:
            continue
        s_host = (urlsplit(sibling.source_url or "").hostname or "").lower()
        same_host = not leader_host or not s_host or leader_host == s_host
        if not same_host:
            continue
        if s_pkey != pkey and sibling.package_key != pkey and self._package_key_base(s_pkey) != base:
            continue
        changed = False
        if sibling.package_leader_id != leader.id:
            sibling.package_leader_id = leader.id
            changed = True
        if sibling.state == "queued":
            sibling.state = "pending_probe"
            sibling.error = "Waiting for Part 1 to resolve"
            changed = True
        if changed:
            self.store.save(sibling)
            if sibling.state == "pending_probe":
                self.events.emit("TaskStateChanged", sibling.id,
                                 {"state": "pending_probe", "error": sibling.error})
            else:
                self.events.emit("TaskUpdated", sibling.id, {"package_leader_id": leader.id})

def package_members(self, pkey: str, host: str = "") -> list[DownloadTask]:
    """All stored members of a package, tolerating legacy folder-path keys."""
    if not pkey:
        return []
    base = self._package_key_base(pkey)
    host = (host or "").lower().strip()
    members: list[DownloadTask] = []
    for task in self.store.list():
        is_mp, task_pkey, _ = self._task_multipart_info(task)
        if not is_mp or not task_pkey:
            continue
        task_host = (urlsplit(task.source_url or "").hostname or "").lower()
        if task.package_key == pkey or task_pkey == pkey:
            members.append(task)
            continue
        if base and self._package_key_base(task_pkey) == base and (not host or not task_host or task_host == host):
            members.append(task)
    return members

def signal_multipart_transfer_events(self) -> None:
    """Wake preflight admission checks after any durable task transition."""
    events = getattr(self, "_multipart_transfer_events", None)
    loop = getattr(self, "_loop", None)
    if not events or loop is None or loop.is_closed():
        return
    pending_events = tuple(events.values())

    def signal() -> None:
        for event in pending_events:
            event.set()

    loop.call_soon_threadsafe(signal)

def requires_atomic_package_preflight(task: DownloadTask) -> bool:
    host = (urlsplit(task.source_url or "").hostname or "").lower()
    if host == "datanodes.to" or host.endswith(".datanodes.to"):
        return True
    return any((item.provider or "").lower() == "datanodes" for item in task.resolved)

async def await_multipart_transfer_admission(
    self,
    task: DownloadTask,
    package_key: str,
    host: str,
) -> None:
    """Hold DataNodes payload until every live sibling owns a direct plan.

    DataNodes permits CAPTCHA work in parallel but can reject a sibling's
    final step-two POST after payload consumption begins. Preflight is the
    durable boundary proving that a direct plan exists, so all live package
    members rendezvous here before any backend receives a URL.
    """
    if not package_key or not self._requires_atomic_package_preflight(task):
        return
    event = self._multipart_transfer_events.setdefault(package_key, asyncio.Event())
    # The rules live in engine/multipart_gate.py (deferred states never block,
    # a streaming sibling releases at once); host_control picks Python's or Rust's answer.
    ready_states = multipart_gate.PLAN_READY_STATES
    abandoned_states = multipart_gate.ABANDONED_STATES
    deferred_states = multipart_gate.DEFERRED_STATES
    admission_timeout = min(float(_MULTIPART_ADMISSION_TIMEOUT_SECONDS), 15.0)
    deadline = _svc.time.monotonic() + admission_timeout
    logged_wait = False
    while True:
        members = self._package_members(package_key, host)
        gate = host_control.package_payload(
            package_key, task.id,
            [multipart_gate.Member(m.id, self._task_multipart_info(m)[2], m.state) for m in members],
            timed_out=False,
        )
        by_id = {member.id: member for member in members}
        pending = [by_id[i] for i in gate.pending if i in by_id]
        if gate.release:
            self._log_task(task, "info", "multipart_admission",
                           "Package direct plans are ready; releasing payload transfer",
                           {"package_key": package_key, "members": len(members),
                            "abandoned": [member.id for member in members
                                          if member.state in abandoned_states]})
            critical_trace.mark(
                "multipart.transfer_barrier.released",
                event="state",
                identity=critical_trace.TraceIdentity(
                    package_id=package_key,
                    task_id=task.id,
                    part_number=task.package_part_number,
                    attempt_id=task.retry_count + 1,
                ),
                members=len(members),
                abandoned=sum(1 for member in members if member.state in abandoned_states),
            )
            return
        if not logged_wait:
            logged_wait = True
            self._log_task(task, "info", "multipart_admission",
                           "Holding payload until sibling direct plans are ready",
                           {"package_key": package_key,
                            "pending": [{"id": member.id, "state": member.state}
                                        for member in pending]})
            critical_trace.mark(
                "multipart.transfer_barrier.waiting",
                event="state",
                identity=critical_trace.TraceIdentity(
                    package_id=package_key,
                    task_id=task.id,
                    part_number=task.package_part_number,
                    attempt_id=task.retry_count + 1,
                ),
                pending=[member.id for member in pending],
            )
        event.clear()
        # Close the clear/check race: a sibling may have transitioned
        # immediately before the event was reset.
        refreshed = self._package_members(package_key, host)
        if all(member.state in ready_states | abandoned_states | deferred_states
               for member in refreshed):
            continue
        remaining = deadline - _svc.time.monotonic()
        if remaining <= 0:
            # Never wait forever. A barrier whose failure mode is "the
            # download silently never starts" is worse than one that
            # occasionally admits a payload early, so this is loud and bounded.
            self._log_task(task, "warning", "multipart_admission",
                           f"[MULTIPART_ADMISSION_TIMEOUT] Releasing payload after "
                           f"{admission_timeout:.0f}s; siblings never reached a "
                           f"direct plan",
                           {"package_key": package_key,
                            "pending": [{"id": member.id, "state": member.state}
                                        for member in pending]})
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            continue

def resolve_package_reference(self, package_ref: str, host: str = "") -> tuple[str, list[DownloadTask]]:
    """Accept canonical keys, legacy folder paths, and bare package names from older UI builds."""
    ref = (package_ref or "").strip()
    host = (host or "").lower().strip()
    if not ref:
        return "", []
    ref_base = self._package_key_base(ref) or (Path(ref).name or ref).lower()
    ref_host_prefix = ""
    if ":" in ref and not re.match(r"^[A-Za-z]:[\\/]", ref):
        ref_host_prefix = ref.split(":", 1)[0].lower()
    canonical = ""
    members: list[DownloadTask] = []
    for task in self.store.list():
        is_mp, pkey, _ = self._task_multipart_info(task)
        if not is_mp or not pkey:
            continue
        task_host = (urlsplit(task.source_url or "").hostname or "").lower()
        base_match = self._package_key_base(pkey) == ref_base and (
            not host or not task_host or task_host == host)
        if base_match and ref_host_prefix and ":" in pkey:
            base_match = pkey.split(":", 1)[0].lower() == ref_host_prefix
        matched = (
            pkey == ref
            or task.package_key == ref
            or (task.folder_path and os.path.normcase(os.path.normpath(task.folder_path)) == os.path.normcase(os.path.normpath(ref)))
            or base_match
        )
        if not matched:
            continue
        members.append(task)
        if not canonical or (os.path.isabs(canonical) or ":\\" in canonical) and not (os.path.isabs(pkey) or ":\\" in pkey):
            canonical = pkey
    if canonical and (os.path.isabs(canonical) or ":\\" in canonical) and host:
        base = self._package_key_base(canonical)
        if base:
            canonical = f"{host}:{base}"
    if not canonical and host and ref_base:
        canonical = f"{host}:{ref_base}"
    return canonical, members

def package_host_hint(members: list[DownloadTask]) -> str:
    for member in members:
        host = (urlsplit(member.source_url or "").hostname or "").lower()
        if host:
            return host
    return ""

def package_page_url(members: list[DownloadTask], pkey: str) -> str:
    for member in members:
        challenge = member.user_challenge or {}
        url = challenge.get("page_url") or challenge.get("url")
        if url:
            return str(url)
        if member.source_url:
            return member.source_url
    return ""

def package_leader_id(self, task: DownloadTask | None, pkey: str, host: str = "") -> str | None:
    if task is not None and task.package_leader_id:
        return task.package_leader_id
    members = self._package_members(pkey, host)
    part1 = next(
        (t for t in members if t.package_part_number == 1 or self._task_multipart_info(t)[2] == 1),
        None,
    )
    if part1 is not None:
        return part1.id
    return task.id if task is not None else None

def find_package_challenge(self, pkey: str, host: str = "") -> CaptchaChallenge | None:
    """One durable challenge per (package_key, host); reuse while still pending/solving."""
    if not pkey or not hasattr(self, "captcha"):
        return None
    host = (host or "").lower().strip()
    try:
        pending = self.captcha.list_pending_challenges()
    except Exception as exc:
        logger.debug("Package challenge lookup failed for %s: %s", pkey, exc)
        return None
    for row in pending:
        params = row.get("params") or {}
        if params.get("group_id") != pkey:
            continue
        if host and params.get("origin_host") and params.get("origin_host") != host:
            continue
        challenge = self.captcha.get_challenge(row.get("id"))
        if challenge is not None:
            return challenge
    return None

def package_challenge_is_reusable(self, existing: CaptchaChallenge, task: DownloadTask,
                                   pkey: str) -> bool:
    """Whether a sibling may adopt the package's existing challenge.

    What a package genuinely shares is CLEARANCE (host cookies), not the
    per-file token. Hosts differ:

    * clearance-sharing hosts -- part 1 solves, siblings then resolve without
      challenging at all, so one challenge covers the package naturally.
    * per-file-token hosts (DataNodes) -- every part raises its own challenge
      even with valid clearance.

    Handing every sibling the same challenge object made the second kind
    indistinguishable from the first: all five parts deduped onto one
    challenge id, so exactly one solve ran while two of three solver lanes
    sat idle and the parts queued behind it.

    A challenge is only still "the same work" while nothing is solving it.
    Once a solve is in flight its token belongs to the file that requested
    it, so a sibling needs its own.
    """
    if existing.task_id == task.id:
        return True
    inflight = getattr(self, "_package_solve_inflight", None) or set()
    if f"{pkey}:{existing.id}" in inflight or pkey in inflight:
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:captcha",
            message=(
                f"[PACKAGE_CHALLENGE_FORKED] {task.display_name or task.id[:8]} needs its own "
                f"challenge: package challenge {existing.id[:8]} is already being solved for "
                f"another part"
            ),
            context={"task_id": task.id, "package_key": pkey, "existing_challenge": existing.id},
            tier="engine",
        )
        return False
    return True

def ensure_package_challenge(self, task: DownloadTask, pkey: str, host: str,
                              c_params: dict[str, Any], c_type: Any, c_timeout: float,
                              challenge_id: str) -> tuple[CaptchaChallenge, bool]:
    existing = self._find_package_challenge(pkey, host)
    leader_id = self._package_leader_id(task, pkey, host)
    if existing is not None and self._package_challenge_is_reusable(existing, task, pkey):
        existing.params = {
            **(existing.params or {}),
            "group_id": pkey,
            "origin_host": host,
            "leader_task_id": (existing.params or {}).get("leader_task_id") or leader_id,
        }
        self.captcha.register_challenge(existing)
        return existing, False
    challenge = CaptchaChallenge(
        id=challenge_id,
        task_id=task.id,
        provider_id=task.provider or "generic",
        captcha_type=c_type,
        params={**c_params, "group_id": pkey, "origin_host": host, "leader_task_id": leader_id},
        timeout_seconds=c_timeout,
    )
    self.captcha.register_challenge(challenge)
    return challenge, True

def prune_multipart_probe_state(self, pkey: str | None = None,
                                 members: list[DownloadTask] | None = None) -> None:
    """Drop stagger bookkeeping once a package has no non-terminal members left."""
    keys = [pkey] if pkey else list(set(self._last_multipart_probe) | set(self._multipart_probe_delays))
    for key in keys:
        if not key:
            continue
        if members is not None and key == pkey:
            package_members = members
        else:
            package_members = self._package_members(key)
        if package_members and any(t.state not in _TERMINAL_TASK_STATES for t in package_members):
            continue
        self._last_multipart_probe.pop(key, None)
        self._multipart_probe_delays.pop(key, None)
        getattr(self, "_multipart_settled", {}).pop(key, None)

def multipart_probe_stagger(has_active_transfer: bool) -> float:
    """Single calibration point for staggered sibling probe spacing (PIPE-04)."""
    base = _MULTIPART_PROBE_STAGGER_SECONDS
    if not has_active_transfer:
        base *= _MULTIPART_PROBE_STAGGER_COLD_MULTIPLIER
    jitter = base * _MULTIPART_PROBE_STAGGER_JITTER_RATIO
    return base + random.uniform(-jitter, jitter)

def part1_proven(self, part1: DownloadTask) -> bool:
    """Whether the sentinel part has proven the package is worth committing to.

    The sentinel exists so a dead package cannot burn a CAPTCHA per part. It
    used to wait for part 1 to reach `downloading`, but that is ~53s in:
    41s solving plus 12s resolving. Siblings then spent their own ~53s of
    pre-work while part 1 downloaded for ~51s, so each one became
    download-ready at the exact moment the previous finished. That is why a
    multipart package crawled along one part at a time with a host ceiling of
    4 and only one stream ever open -- not a cap, just a pipeline whose two
    stages are the same length.

    Clearing the challenge is the real proof: it establishes the host serves
    us and the clearance works, which is everything a sibling needs. Starting
    sibling pre-work there overlaps it with part 1's transfer instead of
    queueing behind it.
    """
    if part1.state in _MULTIPART_PART1_RELEASED_STATES:
        return True
    if (
        part1.state == "preflight"
        and critical_trace.active()
        and bool(part1.resolved)
    ):
        # The resolution benchmark deliberately holds transfer admission after
        # real preflight. Persisted resolved items intentionally redact signed
        # URLs, so the completed resolution plan is the durable proof used to
        # release sibling lanes; no fake backend or state is created.
        return True
    if part1.state == "needs_user":
        challenge = part1.user_challenge or {}
        is_multipart, package_key, _ = self._task_multipart_info(part1)
        if not (is_multipart and package_key in self._armed_packages() and challenge.get("solver_active")):
            return False
        # Never pre-release siblings during an unsolved challenge on single-concurrency
        # or free-quota-limited hosters (e.g. ddownload, rapidgator, 1fichier): parallel
        # Turnstile solves immediately exhaust the host's IP quota.
        return _allows_parallel_package_solve(self, part1)
    challenge = part1.user_challenge or {}
    if challenge and not challenge.get("solved") and challenge.get("solver_active"):
        # Still mid-solve: the path is not proven yet.
        return False
    if not challenge:
        # A host-level clearance may belong to another file/session.  It is
        # not proof that this sentinel has reached its own challenge.
        return False
    host = (urlsplit(part1.source_url or "").hostname or "").lower()
    if not host:
        return False
    try:
        from .http_client import clearance_cache
        return clearance_cache.get_clearance(host) is not None
    except Exception as exc:
        logger.debug("Clearance lookup failed for %s: %s", host, exc)
        return False

def _package_manifest(service: Any, task: DownloadTask) -> dict[str, Any]:
    """Return the plugin manifest for `task`'s host/provider, if any."""
    plugins = getattr(service, "plugins", None)
    if plugins is None:
        return {}
    pid = str(task.provider or "").strip()
    if not pid or pid == "generic":
        try:
            pid = str(plugins.detect_provider(task.source_url or "") or "")
        except Exception:
            pid = ""
    manifests = getattr(plugins, "manifests", None)
    if pid and isinstance(manifests, dict):
        return dict(manifests.get(pid) or {})
    return {}


def _package_resolve_lane_cap(service: Any, task: DownloadTask) -> int:
    """Resolve-lane ceiling for a package, bounded by manifest concurrency & free-quota terms."""
    manifest = _package_manifest(service, task)
    limits = manifest.get("limits") or {}
    free_dl = manifest.get("free_download") or {}
    cap = multipart_gate.MAX_RESOLVE_LANES
    if limits.get("max_concurrent_items") is not None:
        try:
            cap = min(cap, max(1, int(limits["max_concurrent_items"])))
        except (TypeError, ValueError):
            pass
    if str(free_dl.get("quota") or "").lower() == "limited" and not task.account_ref:
        cap = 1
    return cap


def _allows_parallel_package_solve(service: Any, task: DownloadTask) -> bool:
    """True only when the package's host tolerates concurrent sibling challenge solves."""
    return _package_resolve_lane_cap(service, task) > 1


def armed_packages(self) -> set[str]:
    """Packages the user has authorised solving (lazily created).

    Accessed through a helper because the engine is also constructed without
    ``__init__`` in tests, matching how ``_package_solve_inflight`` is handled.
    """
    armed = getattr(self, "_package_autosolve_armed", None)
    if armed is None:
        armed = set()
        self._package_autosolve_armed = armed
    return armed

def autosolve_armed_package(self, pkey: str, host: str, page_url: str,
                             *, challenge_id: str | None = None) -> None:
    """Solve a sibling challenge on a package the user already authorised.

    Runs off the caller's thread because a solve takes ~40s. The challenge id
    is passed through so siblings are deduped individually: hosts that issue
    a Turnstile per file raise one challenge per part, and they are solved
    concurrently across the solver daemon's 3 lanes (spaced 1.2s apart)
    rather than collapsing into a single run.
    """

    def _give_up(reason: str) -> None:
        challenge = self.captcha.get_challenge(challenge_id) if challenge_id else None
        task = self.store.get(challenge.task_id) if challenge is not None and challenge.task_id else None
        captcha_turn.give_up(self, task, challenge, reason)

    def _run() -> None:
        try:
            started = self._solve_package_captcha(pkey, host, page_url, challenge_id=challenge_id)
            if not started.get("success") and started.get("outcome") != "closed":
                _give_up(str(started.get("error") or "Automated solve did not start"))
        except Exception as exc:
            _give_up(str(exc))
            # Never silent: the user is not watching for a click any more, so
            # a failed auto-solve must say so or the package looks hung.
            telemetry_bus.record(
                level="WARNING",
                subsystem="engine:captcha",
                message=(
                    f"[PACKAGE_AUTOSOLVE_FAILED] Armed auto-solve for package {pkey} failed: {exc}; "
                    f"the challenge stays parked for a manual solve"
                ),
                context={"package_key": pkey, "host": host, "error": str(exc)},
                tier="engine",
            )

    telemetry_bus.record(
        level="INFO",
        subsystem="engine:captcha",
        message=f"[PACKAGE_AUTOSOLVE_ARMED] Auto-solving sibling challenge for package {pkey} (no further clicks needed)",
        context={"package_key": pkey, "host": host},
        tier="engine",
    )
    spawn_thread_with_context(_run, daemon=True, name="captcha-solve")

def solve_package_captcha(self, package_ref: str, host: str = "", page_url: str = "",
                           *, solution: dict[str, Any] | str | None = None,
                           solver_id: str = "clearcote",
                           challenge_id: str | None = None) -> dict[str, Any]:
    """Idempotent package-level solve shared by captcha_solve and solve_multipart_captcha.

    Accepts canonical package keys, legacy folder paths, and bare package names.
    Repeated clicks cannot spawn parallel Clearcote runs for the same package.
    """
    pkey, members = self._resolve_package_reference(package_ref, host)
    if not members:
        # UI host hints are provider ids (e.g. "datanodes"), not origin hosts.
        pkey, members = self._resolve_package_reference(package_ref, "")
    if not members:
        fallback_base = self._package_key_base(package_ref)
        if fallback_base and fallback_base != (package_ref or "").strip().lower():
            pkey, members = self._resolve_package_reference(fallback_base, "")
    page_host = (urlsplit(page_url).hostname or "").lower() if page_url else ""
    host = page_host or self._package_host_hint(members) or (host or "").lower().strip()
    canonical = pkey or (
        f"{host}:{self._package_key_base(package_ref)}"
        if host and self._package_key_base(package_ref) else (package_ref or "").strip()
    )
    if not canonical and not members:
        return {"success": False, "started": False, "group_id": package_ref,
                "error": "unknown multipart package"}
    leader_id = self._package_leader_id(members[0] if members else None, canonical, host)
    page_url = page_url or self._package_page_url(members, canonical)
    # Solving this package once authorises solving it again: every later
    # sibling challenge on the same package solves itself instead of parking.
    if canonical:
        self._armed_packages().add(canonical)
    named = self.captcha.get_challenge(challenge_id) if challenge_id else None
    if named is not None and task_stops.drop_answer(self, named.task_id, named):
        return {"success": False, "started": False, "group_id": canonical, "outcome": "closed"}
    if solution is not None:
        applied = self._apply_package_captcha_clearance(
            canonical, host, solution, solver_id, members=members, leader_id=leader_id)
        return {"success": applied, "started": False, "manual": True, "group_id": canonical}
    inflight = getattr(self, "_package_solve_inflight", None)
    if inflight is None:
        inflight = set()
        self._package_solve_inflight = inflight
    lock = getattr(self, "_package_solve_lock", None)
    if lock is None:
        lock = threading.Lock()
        self._package_solve_lock = lock
    # A user-triggered package solve may omit the challenge id while the
    # armed-package path supplies it. Resolve the omission before keying so
    # those two routes cannot race into duplicate browser lanes.
    if not challenge_id:
        pending_challenge = self._find_package_challenge(canonical, host)
        if pending_challenge is not None:
            challenge_id = pending_challenge.id
    # Dedupe per CHALLENGE, not per package. Repeated clicks on the same
    # challenge must collapse into one Clearcote run, but hosts that issue a
    # Turnstile per file raise a distinct challenge for every sibling, and
    # keying on the package alone silently dropped all but the first --
    # leaving the rest parked forever. Distinct challenges proceed in
    # parallel and are spaced by the solver daemon's own lane semaphore
    # (3 lanes) and 1.2s launch stagger.
    solve_key = f"{canonical}:{challenge_id}" if challenge_id else canonical
    with lock:
        if solve_key in inflight:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:captcha",
                message=f"[PACKAGE_CAPTCHA_SOLVE_DEDUPED] package={canonical} host={host} challenge={challenge_id or '-'}",
                context={"pkey": canonical, "host": host, "challenge_id": challenge_id},
                tier="engine",
            )
            return {"success": True, "started": False, "deduped": True, "group_id": canonical}
        inflight.add(solve_key)
    target_challenge_owner_id = None
    if challenge_id:
        target_ch = self.captcha.get_challenge(challenge_id)
        if target_ch is not None and target_ch.task_id:
            target_challenge_owner_id = target_ch.task_id
    for member in members:
        if member.state != "needs_user" and not member.user_challenge:
            continue
        if target_challenge_owner_id and member.id != target_challenge_owner_id:
            continue
        member.user_challenge = {
            **(member.user_challenge or {}),
            "solver_active": True,
            "solver_engine": None, "solver_stage": "solver_queued", "solver_error": None,
        }
        self.store.save(member)
        self.events.emit("TaskUpdated", member.id, {"user_challenge": member.user_challenge})

    def _worker() -> None:
        challenge: CaptchaChallenge | None = None
        try:
            from .browser_solver import solver_daemon
            # An armed sibling names its own challenge; only fall back to the
            # package-wide lookup when no specific one was given.
            challenge = None
            if challenge_id:
                challenge = self.captcha.get_challenge(challenge_id)
            if challenge is None:
                challenge = self._find_package_challenge(canonical, host)
            if challenge is not None:
                challenge.params = {
                    **(challenge.params or {}),
                    "group_id": canonical,
                    "origin_host": host,
                    "leader_task_id": (challenge.params or {}).get("leader_task_id") or leader_id,
                    "coordinator_state": "clearcote_active",
                    "solver": solver_id,
                }
                self.captcha.register_challenge(challenge)
            cookies = (challenge.params or {}).get("cookies") if challenge else None
            # Attribute the solve to the part that raised the challenge; a
            # package leader fallback covers challenge-less invocations.
            solve_task_id = (challenge.task_id if challenge is not None else "") or leader_id
            solve_task = next((member for member in members if member.id == solve_task_id), None)
            if solve_task is None and solve_task_id:
                stored_solve_task = self.store.get(solve_task_id)
                solve_task = stored_solve_task if isinstance(stored_solve_task, DownloadTask) else None
            self._bind_route_of(solve_task)
            solve_part = self._task_multipart_info(solve_task)[2] if solve_task else None
            with critical_trace.bind(
                package_id=canonical,
                task_id=solve_task_id or None,
                part_number=solve_part,
                attempt_id=(solve_task.retry_count + 1) if solve_task else None,
            ):
                completion_mode = (
                    "token"
                    if challenge is not None
                    and bool((challenge.params or {}).get("provider_resume"))
                    else "direct_or_token_wait"
                )
                if completion_mode == "token":
                    res = solver_daemon.solve_challenge_sync(
                        page_url, 90.0, cookies, solve_task_id,
                        completion_mode="token",
                    )
                else:
                    # Preserve the established four-argument solver contract
                    # for all providers that do not advertise continuation.
                    res = solver_daemon.solve_challenge_sync(
                        page_url, 90.0, cookies, solve_task_id,
                    )
            if task_stops.drop_answer(self, solve_task_id, challenge):
                return
            if res.get("server_status"):  # every part of this host would meet the same dead server
                for member in self._package_members(canonical, host):
                    server_down.hand_over(self, member.id, res["server_status"])
                return
            if not res.get("success"):
                reason = str(res.get("error") or "Automated solve failed")
                self._fail_package_captcha(canonical, host, reason,
                                           challenge=challenge, members=members, leader_id=leader_id)
                return
            harvested = res.get("cookies") if isinstance(res.get("cookies"), dict) else {}
            token_val = res.get("turnstile_token") or harvested.get("cf_clearance") or "cleared"
            sol: dict[str, Any] = {
                "token": token_val,
                "turnstile_token": res.get("turnstile_token"),
                "cf-turnstile-response": token_val,
                "cf_clearance": harvested.get("cf_clearance"),
                "cookies": harvested,
                "user_agent": res.get("user_agent") or "",
                "engine": res.get("engine", "Clearcote"),
            }
            if res.get("direct_url"):
                sol["direct_url"] = res["direct_url"]
            self._apply_package_captcha_clearance(
                canonical, host, sol, "clearcote",
                members=members, leader_id=leader_id, challenge=challenge)
        except Exception as exc:
            logger.warning("Package CAPTCHA solve worker failed for %s: %s", canonical, exc)
            self._fail_package_captcha(canonical, host, str(exc),
                                       challenge=challenge, members=members, leader_id=leader_id)
        finally:
            with lock:
                inflight.discard(solve_key)

    spawn_thread_with_context(_worker, daemon=True, name="MultipartSolverWorker")
    return {"success": True, "started": True, "group_id": canonical}

def apply_package_captcha_clearance(self, pkey: str, host: str, solution: dict[str, Any] | str,
                                     solver_id: str, *, members: list[DownloadTask] | None = None,
                                     leader_id: str | None = None,
                                     challenge: CaptchaChallenge | None = None) -> bool:
    """Persist clearance, clear the shared banner, and resume only this package's members."""
    solution_dict = solution if isinstance(solution, dict) else {"token": solution}
    challenge = challenge or self._find_package_challenge(pkey, host)
    solved = False
    if challenge is not None:
        solved = self.captcha.solve_challenge(challenge.id, solution_dict, solver_id)
    # Nothing is shared yet: clearance reaches siblings (same route only) when
    # the site accepts this answer (_share_verified_clearance, MULTI-02).
    member_snapshots = members if members is not None else self._package_members(pkey, host)
    fresh_members: list[DownloadTask] = []
    for snapshot in member_snapshots:
        stored = self.store.get(snapshot.id)
        fresh_members.append(stored if isinstance(stored, DownloadTask) else snapshot)
    challenge_owner_id = challenge.task_id if challenge is not None else None
    resumed: list[str] = []
    for member in fresh_members:
        member_challenge_id = str((member.user_challenge or {}).get("challenge_id") or "")
        solved_challenge_id = str(challenge.id if challenge is not None else "")
        if challenge is None or (member_challenge_id and member_challenge_id == solved_challenge_id):
            member.user_challenge = {}
            member.user_action = None
            self.store.save(member)
            self.events.emit("TaskUpdated", member.id, {"user_challenge": {}})
        # Challenge response tokens are file/session bound. Apply a solved
        # challenge only to its owner; armed siblings will raise and solve
        # their own challenge. Always re-read the task because concurrent
        # solver workers may hold stale snapshots from before preflight.
        if member.state != "needs_user":
            continue
        if challenge_owner_id and member.id != challenge_owner_id:
            continue
        # The answer is this member's alone (token, form state, direct URL).
        resumed.append(member.id)
        self._resume_after_answer(member, challenge, solution_dict)
    if leader_id is None:
        leader_id = resumed[0] if resumed else (fresh_members[0].id if fresh_members else None)
    self.events.emit("CaptchaChallengeResolved", leader_id, {
        "groupId": pkey,
        "group_id": pkey,
        "challenge_id": challenge.id if challenge else None,
        "host": host,
        "resolved": True,
        "solver": solver_id,
        "solved": bool(solved),
        "resumed_task_ids": resumed,
    }, dedupe_key=f"package_captcha_resolved:{pkey}")
    return True

def package_challenge_summary(self, pkey: str) -> dict[str, Any]:
    """One view of a package's challenges (MULTI-01), built from each member's
    own challenge, generation and state; nothing is merged or shared."""
    members = self._package_members(pkey)
    rows = []
    for member in members:
        challenge_id = str((member.user_challenge or {}).get("challenge_id") or "")
        challenge = self.captcha.get_challenge(challenge_id) if challenge_id else None
        if challenge is None:
            continue
        rows.append({"task_id": member.id, "part": self._task_multipart_info(member)[2],
                     **challenge_lifecycle.projection(challenge)})
    waiting_on_user = [r for r in rows if r["next_action"] == "answer"]
    return {"group_id": pkey, "members": len(members), "challenged": rows,
            "needs_you": len(waiting_on_user),
            "next_action": "answer" if waiting_on_user else ("wait" if rows else "none")}

def fail_package_captcha(self, pkey: str, host: str, reason: str, *,
                          challenge: CaptchaChallenge | None = None,
                          members: list[DownloadTask] | None = None,
                          leader_id: str | None = None) -> None:
    challenge = challenge or self._find_package_challenge(pkey, host)
    if challenge is not None:
        if task_stops.drop_answer(self, challenge.task_id, challenge):
            return
        challenge.error = reason
        challenge.params = {
            **(challenge.params or {}),
            "group_id": pkey,
            "origin_host": host,
            "leader_task_id": (challenge.params or {}).get("leader_task_id") or leader_id,
            "coordinator_state": "manual_required",
            "manual_reason": reason,
            "manual_solver_active": False,
        }
        self.captcha.register_challenge(challenge)
    fresh_members = members if members is not None else self._package_members(pkey, host)
    failed_owner_id = challenge.task_id if challenge is not None else None
    for member in fresh_members:
        if member.state != "needs_user":
            continue
        # Scope solver_active=False to the specific challenge's owner so one
        # failed sibling never clobbers another sibling's active Clearcote solve.
        if failed_owner_id and member.id != failed_owner_id:
            continue
        member.user_challenge = {
            **(member.user_challenge or {}),
            "solver_active": False,
            "solver_error": reason,
        }
        self.store.save(member)
        self.events.emit("TaskUpdated", member.id, {"user_challenge": member.user_challenge})
    if leader_id is None:
        leader_id = fresh_members[0].id if fresh_members else None
    self.events.emit("CaptchaChallengeFailed", leader_id, {
        "groupId": pkey,
        "group_id": pkey,
        "challenge_id": challenge.id if challenge else None,
        "host": host,
        "resolved": False,
        "reason": reason,
    }, dedupe_key=f"package_captcha_failed:{pkey}")

def is_shortlink_part(self, task: DownloadTask) -> bool:
    if not self._task_multipart_info(task)[0]:
        return False
    if (task.browser_context or {}).get("behind_page"):
        return True
    from .shortlinks import is_catalogued, load_catalog
    catalog = getattr(self, "_shortlink_catalog_cache", None)
    if catalog is None:
        catalog = self._shortlink_catalog_cache = load_catalog()
    return is_catalogued(task.source_url or "", catalog)

def propagate_multipart_size(self, task: DownloadTask) -> None:
    """Propagates discovered file size and folder path of a multipart part to all siblings."""
    is_mp, pkey, _ = self._task_multipart_info(task)
    if not is_mp or not pkey:
        return
    for sibling in self.store.list():
        if sibling.id == task.id:
            continue
        s_mp, s_pkey, s_pnum = self._task_multipart_info(sibling)
        if s_mp and (s_pkey == pkey or sibling.package_key == pkey):
            changed = False
            if task.size and task.size > 0 and (sibling.size is None or sibling.size == 0):
                sibling.size = task.size
                changed = True
            if task.folder_path and not sibling.folder_path:
                sibling.folder_path = task.folder_path
                changed = True
            if not sibling.package_key or os.path.isabs(sibling.package_key) or ":\\" in sibling.package_key:
                sibling.package_key = pkey
                changed = True
            if not sibling.package_part_number:
                sibling.package_part_number = s_pnum
                changed = True
            if changed:
                self.store.save(sibling)
                self.events.emit("TaskUpdated", sibling.id, {
                    "size": sibling.size,
                    "package_key": pkey,
                    "package_part_number": s_pnum,
                    "folder_path": sibling.folder_path,
                })

def multipart_package_map(self, tasks: list[DownloadTask]) -> dict[str, list[DownloadTask]]:
    """Bucket multipart tasks by canonical package key, merging leader-linked strays."""
    pkg_map: dict[str, list[DownloadTask]] = {}
    for t in tasks:
        is_mp, pkey, _ = self._task_multipart_info(t)
        if is_mp and pkey:
            pkg_map.setdefault(pkey, []).append(t)

    # Merge packages that share a leader_id to prevent any split buckets
    leader_to_key: dict[str, str] = {}
    for pkey, ptasks in pkg_map.items():
        for t in ptasks:
            if t.package_part_number == 1 or self._task_multipart_info(t)[2] == 1:
                leader_to_key[t.id] = pkey
    for t in tasks:
        if t.package_leader_id and t.package_leader_id in leader_to_key:
            correct_pkey = leader_to_key[t.package_leader_id]
            is_mp, cur_pkey, _ = self._task_multipart_info(t)
            if cur_pkey != correct_pkey:
                if cur_pkey in pkg_map and t in pkg_map[cur_pkey]:
                    pkg_map[cur_pkey].remove(t)
                    if not pkg_map[cur_pkey]:
                        del pkg_map[cur_pkey]
                pkg_map.setdefault(correct_pkey, []).append(t)
                # Legacy absolute-path keys are accepted read-only: bucket them
                # under the canonical key without rewriting persisted state.
                if not (os.path.isabs(t.package_key or "") or ":\\" in (t.package_key or "")):
                    t.package_key = correct_pkey
                    self.store.save(t)
    return pkg_map

def release_multipart_probe_lanes(self, pkg_map: dict[str, list[DownloadTask]], now: float) -> None:
    """Release sibling probe lanes only after Part 1 has left resolution, with stagger.

    Part 1 must not be challenged (needs_user) or still resolving before any
    sibling is admitted, otherwise siblings create their own challenges and
    the user sees multiple prompts for one package.
    """
    for pkey, ptasks in pkg_map.items():
        members = [multipart_gate.Member(t.id, self._task_multipart_info(t)[2], t.state) for t in ptasks]
        leader = multipart_gate.pick_leader(members)
        if leader is None:
            continue
        part1 = next(t for t in ptasks if t.id == leader.id)
        if all(t.state in _TERMINAL_TASK_STATES for t in ptasks):
            self._prune_multipart_probe_state(pkey, members=ptasks)
            continue
        part1_pnum = self._task_multipart_info(part1)[2]
        by_id = {t.id: t for t in ptasks}
        has_active_transfer = any(t.state in multipart_gate.STREAMING_STATES for t in ptasks)
        last_probe = self._last_multipart_probe.get(pkey, 0.0)
        delay = self._multipart_probe_delays.get(pkey)
        if delay is None:
            delay = self._multipart_probe_stagger(has_active_transfer)
            self._multipart_probe_delays[pkey] = delay
        # The rules (hold behind part 1, then one release per stagger within the
        # host's resolve lanes; a streamed sibling unlocks the package for good) live
        # in engine/multipart_gate.py; host_control picks Python's or Rust's answer.
        pkg_max_lanes = _package_resolve_lane_cap(self, part1)
        decision = host_control.package_siblings(
            pkey,
            members,
            part1.id,
            part1_proven=self._part1_proven(part1),
            since_last_release=now - last_probe,
            stagger=delay,
            leader_settled=self._package_settled(pkey, members, now),
            max_lanes=pkg_max_lanes,
        )
        if part1.state == "pending_probe" and multipart_gate.out_of_leaders(members):
            from .other_hosts import failover_package_siblings, host_of
            switched = failover_package_siblings(self, pkey, host_of(part1.source_url or ""), "leaders_exhausted")
            if switched:
                continue
            notice = "Other parts failed. Press Start to try this one."
            for held in (t for t in ptasks if t.state == "pending_probe" and t.error != notice):
                self._transition(held, "pending_probe", "TaskStateChanged", notice)
                self._log_task(held, "warn", "multipart_admission",
                               "[PACKAGE_LEADERS_EXHAUSTED] Two parts failed; not starting another by itself",
                               {"package_key": pkey})
        active_resolving, max_resolve_lanes = decision.active_lanes, decision.max_lanes
        if not decision.part1_released:
            for other in (by_id[i] for i in decision.hold if i in by_id):
                if other.state == "queued":
                    _, _, other_pnum = self._task_multipart_info(other)
                    critical_trace.mark(
                        "multipart.sibling_held",
                        event="state",
                        identity=critical_trace.TraceIdentity(
                            package_id=pkey, task_id=other.id, part_number=other_pnum,
                            attempt_id=other.retry_count + 1,
                        ),
                        leader_task_id=part1.id,
                        leader_state=part1.state,
                    )
                    self._transition(other, "pending_probe", "TaskStateChanged",
                                     f"Waiting for Part {part1_pnum} to start")
                    self.store.save(other)
        if decision.release:
            next_pending = by_id.get(decision.release)
            if next_pending and next_pending.state == "pending_probe":
                next_pnum = self._task_multipart_info(next_pending)[2]
                self._last_multipart_probe[pkey] = now
                self._multipart_probe_delays[pkey] = self._multipart_probe_stagger(has_active_transfer)
                if part1.size and (next_pending.size is None or next_pending.size == 0):
                    next_pending.size = part1.size
                self._transition(next_pending, "queued", "TaskQueued",
                                 f"Released for parallel pre-resolution (lane {active_resolving + 1}/{max_resolve_lanes})")
                self.store.save(next_pending)
                critical_trace.mark(
                    "multipart.sibling_released",
                    event="state",
                    identity=critical_trace.TraceIdentity(
                        package_id=pkey, task_id=next_pending.id, part_number=next_pnum,
                        attempt_id=next_pending.retry_count + 1,
                    ),
                    leader_task_id=part1.id,
                    leader_state=part1.state,
                    active_lanes=active_resolving + 1,
                    max_lanes=max_resolve_lanes,
                    stagger_seconds=round(delay, 6),
                )
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:multipart",
                    message=(
                        f"[PACKAGE_PROBE_RELEASED] package={pkey} part={next_pnum} "
                        f"reason=leader_{part1_pnum}_{part1.state} active_lanes={active_resolving + 1}/{max_resolve_lanes}"
                    ),
                    context={
                        "pkey": pkey,
                        "part": next_pnum,
                        "reason": f"part1_{part1.state}",
                        "active_lanes": active_resolving + 1,
                        "max_lanes": max_resolve_lanes,
                        "stagger_seconds": round(delay, 3),
                    },
                    tier="engine",
                )
                if next_pending.size:
                    self.events.emit("TaskUpdated", next_pending.id, {"size": next_pending.size})
