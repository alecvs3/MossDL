"""VCR cassette dataclasses, schema v1 validation, and JSON persistence."""

from __future__ import annotations

import base64
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .scrubber import scrub_cassette_dict

CASSETTES_DIR = Path(__file__).resolve().parent / "cassettes"
SCHEMA_VERSION = 1


class CassetteSchemaError(ValueError):
    """Raised when a VCR cassette fails schema v1 validation."""


@dataclass
class VCRRequest:
    method: str
    url: str
    body_contains: str | None = None
    headers: dict[str, str] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VCRRequest":
        return cls(
            method=str(data.get("method") or "GET").upper(),
            url=str(data["url"]),
            body_contains=data.get("body_contains"),
            headers=dict(data["headers"]) if isinstance(data.get("headers"), dict) else None,
        )


@dataclass
class VCRResponse:
    status: int
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    body_text: str | None = None
    body_b64: str | None = None

    def body_bytes(self) -> bytes:
        if self.body_b64 is not None:
            return base64.b64decode(self.body_b64.encode("ascii"))
        if self.body_text is not None:
            return self.body_text.encode("utf-8")
        return b""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VCRResponse":
        return cls(
            status=int(data.get("status", 200)),
            url=str(data.get("url") or ""),
            headers={str(k).lower(): str(v) for k, v in (data.get("headers") or {}).items()},
            body_text=data.get("body_text"),
            body_b64=data.get("body_b64"),
        )


@dataclass
class VCRInteraction:
    request: VCRRequest
    response: VCRResponse

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VCRInteraction":
        return cls(
            request=VCRRequest.from_dict(data["request"]),
            response=VCRResponse.from_dict(data["response"]),
        )


@dataclass
class VCRCassette:
    schema_version: int
    plugin_id: str
    operation: str
    input_url: str
    match_urls: list[str]
    source: str
    recorded_at: str
    interactions: list[VCRInteraction] = field(default_factory=list)
    expected: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "plugin_id": self.plugin_id,
            "operation": self.operation,
            "input_url": self.input_url,
            "match_urls": list(self.match_urls),
            "source": self.source,
            "recorded_at": self.recorded_at,
            "interactions": [
                {
                    "request": {
                        "method": inter.request.method,
                        "url": inter.request.url,
                        "body_contains": inter.request.body_contains,
                        **({"headers": inter.request.headers} if inter.request.headers else {}),
                    },
                    "response": {
                        "status": inter.response.status,
                        "url": inter.response.url,
                        "headers": dict(inter.response.headers),
                        "body_text": inter.response.body_text,
                        "body_b64": inter.response.body_b64,
                    },
                }
                for inter in self.interactions
            ],
            "expected": dict(self.expected),
        }
        if self.params is not None:
            payload["params"] = dict(self.params)
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VCRCassette":
        validate_cassette_dict(data)
        return cls(
            schema_version=int(data["schema_version"]),
            plugin_id=str(data["plugin_id"]),
            operation=str(data["operation"]),
            input_url=str(data["input_url"]),
            match_urls=[str(u) for u in data.get("match_urls") or []],
            source=str(data["source"]),
            recorded_at=str(data["recorded_at"]),
            interactions=[VCRInteraction.from_dict(item) for item in data.get("interactions") or []],
            expected=dict(data.get("expected") or {}),
            params=dict(data["params"]) if isinstance(data.get("params"), dict) else None,
        )


def cassette_path(plugin_id: str, cassettes_dir: Path | None = None) -> Path:
    """Return canonical cassette file path for ``plugin_id``."""
    return (cassettes_dir or CASSETTES_DIR) / f"{plugin_id}.vcr.json"


def validate_cassette_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Validate required fields on a cassette dictionary."""
    if not isinstance(data, dict):
        raise CassetteSchemaError("cassette must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise CassetteSchemaError(f"unsupported schema_version: {data.get('schema_version')!r}")
    for key in ("plugin_id", "operation", "input_url", "source", "recorded_at"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise CassetteSchemaError(f"cassette missing required string field: {key}")
    if not isinstance(data.get("match_urls"), list) or not data["match_urls"]:
        raise CassetteSchemaError("cassette match_urls must be a non-empty list")
    if not isinstance(data.get("interactions"), list):
        raise CassetteSchemaError("cassette interactions must be a list")
    if not isinstance(data.get("expected"), dict):
        raise CassetteSchemaError("cassette expected must be an object")
    for idx, inter in enumerate(data["interactions"]):
        if not isinstance(inter, dict) or not isinstance(inter.get("request"), dict) or not isinstance(inter.get("response"), dict):
            raise CassetteSchemaError(f"interaction[{idx}] missing request/response object")
        if not inter["request"].get("url"):
            raise CassetteSchemaError(f"interaction[{idx}].request missing url")
    return data


def load_cassette(path_or_plugin_id: str | Path, cassettes_dir: Path | None = None) -> VCRCassette:
    """Load and validate a cassette from a file path or plugin_id."""
    if isinstance(path_or_plugin_id, Path) or str(path_or_plugin_id).endswith(".json") or "/" in str(path_or_plugin_id) or "\\" in str(path_or_plugin_id):
        path = Path(path_or_plugin_id)
    else:
        path = cassette_path(str(path_or_plugin_id), cassettes_dir)
    raw = json.loads(path.read_text(encoding="utf-8"))
    return VCRCassette.from_dict(raw)


def save_cassette(cassette: VCRCassette, path: str | Path | None = None, *, scrub: bool = True) -> Path:
    """Persist a cassette (scrubbing by default) in compact deterministic JSON."""
    target = Path(path) if path is not None else cassette_path(cassette.plugin_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = cassette.to_dict()
    if scrub:
        payload = scrub_cassette_dict(payload)
    validate_cassette_dict(payload)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return target
