"""Volume-gated direct unpack state machine.

Coordinates contiguous flushed volumes (``part01``, ``part02``, ...) with
``archive_policy.direct_unpack_decision`` so unpacking never races a writer
and cleanly aborts to standard post-download extraction on corruption or PAR2 need.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .archive_policy import direct_unpack_decision


@dataclass
class DirectUnpackState:
    enabled: bool
    reason: str
    expected_start: int = 1
    next_volume: int = 1
    ready_volumes: dict[int, Path] = field(default_factory=dict)
    dispatched: list[int] = field(default_factory=list)
    aborted: bool = False
    abort_reason: str = ""

    @classmethod
    def create(
        cls,
        mode: str,
        source_dir: str | Path,
        output_dir: str | Path,
        *,
        is_hdd: bool = False,
        is_network: bool | None = None,
        has_parity_need: bool = False,
        start_part: int = 1,
    ) -> "DirectUnpackState":
        if has_parity_need:
            return cls(False, "parity_repair_required", expected_start=start_part, next_volume=start_part)
        enabled, reason = direct_unpack_decision(mode, source_dir, output_dir, is_hdd=is_hdd, is_network=is_network)
        return cls(enabled, reason, expected_start=start_part, next_volume=start_part)

    def mark_volume_flushed(self, part_number: int, path: str | Path) -> list[tuple[int, Path]]:
        """Record a volume whose bytes are synced & closed; return newly contiguous volumes to feed."""
        if not self.enabled or self.aborted:
            return []
        self.ready_volumes[int(part_number)] = Path(path)
        ready_now: list[tuple[int, Path]] = []
        while self.next_volume in self.ready_volumes:
            vol_num = self.next_volume
            ready_now.append((vol_num, self.ready_volumes[vol_num]))
            self.dispatched.append(vol_num)
            self.next_volume += 1
        return ready_now

    def abort(self, reason: str) -> None:
        """Stop streaming unpack and fall back to full post-download verify/repair/extract."""
        self.aborted = True
        self.abort_reason = str(reason or "corrupt_volume")
        self.enabled = False

    def as_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "reason": self.reason,
            "next_volume": self.next_volume,
            "dispatched": list(self.dispatched),
            "aborted": self.aborted,
            "abort_reason": self.abort_reason,
        }
