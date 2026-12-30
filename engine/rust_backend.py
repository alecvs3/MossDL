from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from .models import ResolvedItem
from .errors import DownloadCanceled, DownloadPaused, NeedsUser
from .reliability import TransportSignal, TransportSignalError, verify_file
from .telemetry import telemetry_bus
from . import rust_session
from .rust_session import find_transfer_core
from .route_http import proxy_url_for
from .transfer_contracts import BackendCapabilities, TransferResult, result_from_path

_CORE_ERROR_PATTERN = re.compile(r"^(QUOTA|THROTTLED|RETRYABLE|AUTH|HTTP):(\d{3}):(\d+(?:\.\d+)?)")
_CORE_ERROR_CATEGORIES = {"QUOTA": "quota", "THROTTLED": "throttle", "RETRYABLE": "retryable", "AUTH": "auth", "HTTP": "terminal"}

# Routes the kernel handles for us, where the core connects directly.
ROUTE_KINDS = ("direct", "system_vpn", "wireguard", "http_proxy", "socks5", "docker_socks5")

# Provider transforms the core can apply while the bytes are in flight.
SUPPORTED_TRANSFORMS = frozenset({"mega-ctr"})


class HlsUnsupportedError(RuntimeError):
    """Raised when transfer-core declines an HLS playlist so the engine can fall back to FFmpeg."""


_RATE_LIMIT_DETAIL_MARKERS = (
    "too many", "rate limit", "rate-limit", "quota", "slow down", "concurrent", "limit exceeded",
)


def signal_from_core_error(message: str) -> TransportSignal | None:
    """Parse a structured transfer-core error string into a transport signal.

    The Rust core emits ``THROTTLED|RETRYABLE|AUTH:<status>:<retry_after>``
    followed by optional human-readable context. Unknown messages return None
    so callers keep their existing error handling.
    """
    raw = str(message or "").strip()
    match = _CORE_ERROR_PATTERN.match(raw)
    if not match:
        return None
    kind, status_text, retry_text = match.groups()
    status_code = int(status_text)
    retry_after = float(retry_text)
    category = _CORE_ERROR_CATEGORIES[kind]
    # A plain HTTP 403 without Retry-After or rate-limit text is an expired/forbidden
    # denial, not host throttling (which would otherwise inflate retries to 20x).
    if kind == "THROTTLED" and status_code == 403 and retry_after <= 0.0:
        detail = raw[match.end():].lower()
        if not any(marker in detail for marker in _RATE_LIMIT_DETAIL_MARKERS):
            category = "terminal"
    return TransportSignal(
        category=category,
        retry_after_seconds=retry_after if retry_after > 0 else None,
        status_code=status_code,
        evidence=raw[:300],
    )



# Files up to this size stay on one connection. Far below the Python fallback's
# floor (SchedulerPolicy.min_segment_size): the core's first request is already
# the payload, so a second connection pays for itself on much smaller files.
RANGE_THRESHOLD = 2 * 1024 * 1024

# For metadata["whole_file_only"]: more than any file holds. The core then starts without asking for a range,
# and the server's Content-Length sets the real size.
_NO_RANGES = 1 << 62


def _whole_file_params(partial: Path) -> dict[str, int | bool | None]:
    """Core settings for a host that refuses any Range header and serves its link once.

    Nothing can be continued there, so an old partial goes, and a cut transfer ends here instead of asking the
    used link again.
    """
    for leftover in (partial, partial.with_name(partial.name + ".ranges.json")):
        if leftover.exists():
            telemetry_bus.record(level="INFO", subsystem="engine:transport", tier="engine",
                                 message=f"[WHOLE_FILE_RESTART] {leftover.name}: this host cannot continue a partial file")
            leftover.unlink()
    return {"size": None, "known_size": _NO_RANGES, "known_accept_ranges": True, "max_range_bytes": None,
            "min_segment_size": _NO_RANGES, "max_segments": 1, "max_retries": 0}


def _readable(message: str, whole_file: bool = False) -> str:
    """A bare core code, in words a download's row can show."""
    if whole_file and message.startswith(("RETRYABLE:body_read_error", "RETRYABLE:size_mismatch")):
        return "The transfer stopped before the end, and this host cannot continue a download. Retry to start over"
    if message.strip() in {"HTTP:404:0.000", "HTTP:410:0.000"}:
        return f"HTTP {message.strip()[5:8]}: the file is not on the server any more"
    if message.strip() == "HTTP:400:0.000":
        return "HTTP 400: the file server did not accept the request. Retry to get a new link, or pick another mirror"
    return message


class RustTransferBackend:
    def __init__(self, max_segments: int = 8, min_segment_size: int = RANGE_THRESHOLD, max_retries: int = 4,
                 bandwidth_rate: int = 0, *, planner_mode: str = "static",
                 planner_global_limit: int = 16, planner_origin_limit: int = 8) -> None:
        self.max_segments = max_segments
        self.min_segment_size = min_segment_size
        self.max_retries = max_retries
        self._bandwidth_rate = max(0, int(bandwidth_rate))
        self.planner_mode = planner_mode
        self.planner_global_limit = planner_global_limit
        self.planner_origin_limit = planner_origin_limit
        # Ranges used by the most recent transfer, as reported by transfer-core.
        self.last_segments = 1

    @property
    def bandwidth_rate(self) -> int:
        return self._bandwidth_rate

    @bandwidth_rate.setter
    def bandwidth_rate(self, rate: int) -> None:
        """Cap every transfer together, including those already running."""
        rate = max(0, int(rate))
        changed, self._bandwidth_rate = rate != self._bandwidth_rate, rate
        if changed:
            rust_session.session().set_bandwidth(rate)

    def available(self) -> bool:
        return find_transfer_core() is not None

    def capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(
            "rust",
            supports_ranges=True,
            supports_dynamic_ranges=True,
            supports_postprocess=True,
            supports_streaming_transform=False,
            supports_media_segments=False,
            supports_refresh=True,
            available=self.available(),
            availability_reason=None if self.available() else "Rust transfer-core binary is unavailable",
            supported_route_kinds=ROUTE_KINDS,
        )

    @staticmethod
    def route_proxy(route_profile: dict | None) -> str | None:
        """The proxy URL a route profile implies, or None for kernel-routed routes."""
        return proxy_url_for(route_profile)

    @staticmethod
    def _request_headers(item: ResolvedItem) -> dict[str, str]:
        """Build the wire headers every in-process backend already preserves."""
        headers = dict(item.headers or {})
        if item.cookies and not any(str(key).lower() == "cookie" for key in headers):
            headers["Cookie"] = "; ".join(
                f"{key}={value}" for key, value in item.cookies.items()
            )
        return headers

    @staticmethod
    def _known_probe_metadata(item: ResolvedItem) -> tuple[int | None, bool | None]:
        """Extract verified size and Accept-Ranges support for skip-probe fast start."""
        metadata = item.metadata or {}

        known_accept_ranges: bool | None = None
        if isinstance(metadata.get("known_accept_ranges"), bool):
            known_accept_ranges = metadata["known_accept_ranges"]
        elif "accept_ranges" in metadata:
            raw_ranges = metadata["accept_ranges"]
            if isinstance(raw_ranges, bool):
                known_accept_ranges = raw_ranges
            elif isinstance(raw_ranges, str):
                lowered = raw_ranges.strip().lower()
                if lowered == "bytes":
                    known_accept_ranges = True
                elif lowered == "none":
                    known_accept_ranges = False
        elif isinstance(metadata.get("supports_ranges"), bool):
            known_accept_ranges = metadata["supports_ranges"]
        else:
            for key, value in (item.headers or {}).items():
                if str(key).lower() == "accept-ranges":
                    lowered = str(value).strip().lower()
                    if lowered == "bytes":
                        known_accept_ranges = True
                    elif lowered == "none":
                        known_accept_ranges = False
                    break

        raw_size = metadata.get("known_size")
        if raw_size is None:
            raw_size = item.size
        known_size: int | None = None
        if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size > 0:
            known_size = raw_size

        return known_size, known_accept_ranges

    def download_result(self, item, root, progress=None, control=None, max_segments: int | None = None,
                        route_profile: dict | None = None) -> TransferResult:
        relative_target = item.relative_path or item.display_name
        if item.relative_path and item.display_name and Path(item.relative_path).name != item.display_name:
            relative_target = str(Path(item.relative_path) / item.display_name)
        destination = Path(root).resolve() / relative_target
        resumed = destination.with_name(destination.name + ".part").exists()
        path = self.download(item, root, progress, control, max_segments=max_segments,
                             route_profile=route_profile)
        algorithm, _, expected = item.checksum.partition(":") if item.checksum else ("sha256", "", None)
        report = verify_file(path, expected_size=item.size, expected_checksum=expected,
                             algorithm=algorithm or "sha256",
                             content_type=(item.metadata or {}).get("content_type"))
        return result_from_path(path, "rust", resumed=resumed, integrity=report)

    def download(self, item: ResolvedItem, root: str | Path, progress: Callable[[int], None] | None = None,
                 control=None, max_segments: int | None = None, route_profile: dict | None = None,
                 *, planner_priority: int = 0,
                 origin_queue_files: int | None = None,
                 origin_queue_bytes: int | None = None) -> Path:
        if control and control.cancel.is_set():
            raise RuntimeError("canceled before Rust transfer started")
        transform = dict(item.postprocess or {})
        if transform.get("type") == "media_mux":
            # Engine-side post-download FFmpeg mux/convert (not an in-flight cipher transform).
            transform = {}
        if transform and transform.get("type") not in SUPPORTED_TRANSFORMS:
            # Fail before starting rather than part way through a large file;
            # the engine's fallback then hands this to the Python transport.
            raise RuntimeError(f"Rust transfer-core cannot apply the {transform.get('type')!r} transform")

        root_path = Path(root).resolve()
        relative_target = item.relative_path or item.display_name
        if item.relative_path and item.display_name and Path(item.relative_path).name != item.display_name:
            relative_target = str(Path(item.relative_path) / item.display_name)
        destination = root_path / relative_target
        destination.parent.mkdir(parents=True, exist_ok=True)

        strategy = str((item.metadata or {}).get("duplicate_strategy", "skip"))
        if destination.exists() and item.size is not None and destination.stat().st_size == item.size:
            if strategy == "skip":
                if progress:
                    progress(item.size)
                return destination
            if strategy == "rename":
                stem, suffix = destination.stem, destination.suffix
                counter = 1
                while True:
                    candidate = destination.with_name(f"{stem} ({counter}){suffix}")
                    if not candidate.exists():
                        destination = candidate
                        relative_target = str(destination.relative_to(root_path))
                        break
                    counter += 1
            elif strategy == "overwrite":
                try:
                    destination.unlink()
                except OSError:
                    pass

        request_headers = self._request_headers(item)

        # No Python-side size preflight: the core's first request is an open
        # `Range: bytes=0-` GET that learns size and range support and then
        # streams segment 0, so a separate probe here only added a TLS handshake
        # and a round trip before the first payload byte.
        resolved_size = item.size
        known_size, known_accept_ranges = self._known_probe_metadata(item)
        requested_width = max(1, int(max_segments or self.max_segments))
        provider_width = (item.metadata or {}).get("max_segments")
        if provider_width is not None:
            requested_width = min(requested_width, max(1, int(provider_width)))

        raw_max_range = (item.metadata or {}).get("max_range_bytes")
        try:
            max_range_bytes = int(raw_max_range) if raw_max_range is not None else None
        except (TypeError, ValueError):
            max_range_bytes = None
        if max_range_bytes is not None and max_range_bytes <= 0:
            max_range_bytes = None

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "download",
            "params": {
                "url": item.direct_url,
                "root": str(root_path),
                "relative_path": relative_target,
                "headers": request_headers,
                "size": resolved_size,
                "known_size": known_size,
                "known_accept_ranges": known_accept_ranges,
                "max_range_bytes": max_range_bytes,
                "checksum": item.checksum,
                "max_segments": requested_width,
                "min_segment_size": self.min_segment_size,
                "max_retries": self.max_retries,
                "bandwidth_bytes_per_second": self.bandwidth_rate,
                "proxy": self.route_proxy(route_profile),
                "transform": transform or None,
                "planner_mode": self.planner_mode,
                "planner_global_limit": self.planner_global_limit,
                "planner_origin_limit": self.planner_origin_limit,
                "planner_priority": max(0, min(255, int(planner_priority))),
                "planner_route": (route_profile or {}).get("id"),
                "origin_queue_files": origin_queue_files,
                "origin_queue_bytes": origin_queue_bytes,
            },
        }
        if (item.metadata or {}).get("whole_file_only"):
            payload["params"].update(_whole_file_params(destination.with_name(destination.name + ".part")))
        corrected_total_logged = False
        last_reported_bytes = -1
        halted: NeedsUser | None = None
        transfer_id, inbox = rust_session.session().start_download(payload["params"])

        def _note_total(total: int) -> None:
            nonlocal corrected_total_logged
            if total > 0 and item.size != total:
                if not corrected_total_logged:
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:transport",
                        message=(f"[REMOTE_SIZE_CORRECTED] {item.display_name}: "
                                 f"transport probe established {total} bytes"),
                        context={"declared_bytes": item.size, "actual_bytes": total},
                        tier="engine",
                    )
                    corrected_total_logged = True
                item.size = total

        def _track_progress(count: int) -> None:
            nonlocal last_reported_bytes, halted
            last_reported_bytes = count
            if progress is not None:
                try:
                    progress(count)
                except NeedsUser as exc:
                    # Raised once the core has stopped and saved what it has.
                    halted = exc

        register_wakeup = getattr(control, "register_wakeup", None) if control is not None else None
        try:
            response = rust_session.wait_for_result(
                inbox,
                progress=_track_progress if progress is not None else None,
                on_total=_note_total,
                should_pause=lambda: halted is not None or bool(control and control.pause.is_set()),
                should_cancel=lambda: bool(control and control.cancel.is_set()),
                request_stop=lambda cancel: rust_session.session().stop(transfer_id, cancel=cancel),
                register_wakeup=register_wakeup,
            )
        finally:
            rust_session.session().finish(transfer_id)

        if not response:
            raise RuntimeError(rust_session.session().stderr_tail().strip()
                               or "Rust transfer-core returned no response")
        error = response.get("error") or {}
        # Stopping is the engine's own instruction coming back, not a failure.
        if error.get("code") == "PAUSED":
            raise halted or DownloadPaused("transfer paused")
        if error.get("code") == "CANCELED":
            raise DownloadCanceled("transfer canceled")
        if response.get("error"):
            message = response["error"].get("message", "Rust transfer failed")
            evidence = response["error"].get("response_evidence") or {}
            if isinstance(evidence, dict):
                from .challenge_classifier import observe_received_response
                observe_received_response(
                    source="rust_transfer.error", status=evidence.get("status"),
                    headers=evidence.get("headers") if isinstance(evidence.get("headers"), dict) else {},
                    final_url=str(evidence.get("final_url") or item.direct_url or ""),
                    body_prefix=str(evidence.get("body_prefix") or "").encode("utf-8")[:65536],
                )
            signal = signal_from_core_error(message)
            message = _readable(message, bool((item.metadata or {}).get("whole_file_only")))
            if signal is not None:
                raise TransportSignalError(signal, message)
            raise RuntimeError(message)
        result = response.get("result") or {}
        path = Path(result.get("path", ""))
        if not path.is_file():
            raise RuntimeError("Rust transfer-core reported a missing output")
        actual_bytes = int(result.get("bytes", path.stat().st_size if path.exists() else 0))
        if item.size != actual_bytes:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:transport",
                message=f"[REMOTE_SIZE_CORRECTED] {item.display_name}: transport probe established {actual_bytes} bytes",
                context={"declared_bytes": item.size, "actual_bytes": actual_bytes},
                tier="engine",
            )
            item.size = actual_bytes
        # Record how many ranges the core ACTUALLY used. This was discarded, so
        # nothing downstream could tell a segmented transfer from a single
        # connection -- and the download log's "streams_allocated" reported the
        # resolved-item count instead, which is always 1 for a package part. A
        # run that fluctuated between 80 MB/s and near-zero was indistinguishable
        # from a healthy one.
        try:
            self.last_segments = max(1, int(result.get("segments") or 1))
        except (TypeError, ValueError):
            self.last_segments = 1
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:transport",
            message=(
                f"[RUST_TRANSFER_SEGMENTS] {item.display_name or path.name}: "
                f"{self.last_segments} range(s), {actual_bytes} bytes"
            ),
            context={"segments": self.last_segments, "bytes": actual_bytes,
                     "requested_max_segments": payload["params"].get("max_segments")},
            tier="engine",
        )
        verified_digest = str(result.get("verified_digest") or "").strip().lower()
        verified_algo = str(result.get("verified_algorithm") or "").strip().lower()
        html_checked = bool(result.get("html_checked"))
        if (verified_digest and verified_algo) or html_checked:
            item.metadata = dict(item.metadata or {})
            if verified_digest and verified_algo:
                item.metadata["_rust_verified_checksum"] = {
                    "path": str(path),
                    "size": actual_bytes,
                    "algorithm": verified_algo,
                    "digest": verified_digest,
                }
            if html_checked:
                item.metadata["_rust_html_checked"] = True
        if progress and last_reported_bytes != actual_bytes:
            progress(actual_bytes)
        return path

    def download_hls(
        self,
        url: str,
        root: Path,
        relative_path: str,
        *,
        headers: dict[str, str] | None = None,
        route_profile: dict | None = None,
        max_segments: int | None = None,
        preferred_bandwidth: int | None = None,
        progress: Callable[[int], None] | None = None,
        control=None,
    ) -> tuple[Path, dict]:
        """Download a VOD HLS playlist concurrently via transfer-core with full route/pause/cancel support."""
        if control and control.cancel.is_set():
            raise DownloadCanceled("transfer canceled")
        root_path = Path(root).resolve()
        params = {
            "url": url,
            "root": str(root_path),
            "relative_path": relative_path,
            "headers": dict(headers or {}),
            "proxy": self.route_proxy(route_profile),
            "max_segments": max(1, int(max_segments or self.max_segments)),
            "max_retries": self.max_retries,
            "bandwidth_bytes_per_second": self.bandwidth_rate,
            "preferred_bandwidth": preferred_bandwidth,
        }
        transfer_id, inbox = rust_session.session().start_download(params, method="hls_download")
        register_wakeup = getattr(control, "register_wakeup", None) if control is not None else None
        try:
            response = rust_session.wait_for_result(
                inbox,
                progress=progress,
                should_pause=lambda: bool(control and control.pause.is_set()),
                should_cancel=lambda: bool(control and control.cancel.is_set()),
                request_stop=lambda cancel: rust_session.session().stop(transfer_id, cancel=cancel),
                register_wakeup=register_wakeup,
            )
        finally:
            rust_session.session().finish(transfer_id)
        if not response:
            raise RuntimeError(rust_session.session().stderr_tail().strip()
                               or "Rust transfer-core returned no response for HLS download")
        error = response.get("error") or {}
        code = error.get("code")
        message = error.get("message", "Rust HLS transfer failed")
        if code == "PAUSED":
            raise DownloadPaused("transfer paused")
        if code == "CANCELED":
            raise DownloadCanceled("transfer canceled")
        if code == "HLS_UNSUPPORTED":
            raise HlsUnsupportedError(message)
        if error:
            signal = signal_from_core_error(message)
            if signal is not None:
                raise TransportSignalError(signal, message)
            raise RuntimeError(message)
        result = response.get("result") or {}
        out_path = Path(result.get("path", ""))
        if not out_path.is_file():
            raise RuntimeError("Rust transfer-core reported a missing HLS output")
        return out_path, result
