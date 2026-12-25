"""Offline, inert release fixtures and exact delivery adjudication."""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path


def payload(version: str, platform: str, arch: str, format: str) -> bytes:
    """Produce a stable ZIP containing a single text record, never an executable."""
    output = io.BytesIO()
    info = zipfile.ZipInfo("release.txt", (2020, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(info, f"SampleApp {version} {platform} {arch} {format}\n".encode("ascii"))
    return output.getvalue()


# Pinned against release.txt bytes under fixture revision 1. Never derive the
# answer from the live server's routes, current selection or downloaded file.
_FIXTURES = (
    ("2.1", "Windows", "x64", "portable", "download",
     "ce63dc8474b3f10c14002f784b36af8df72bc7167f81e2c89f5e89507d321501"),
    ("2.1", "Windows", "arm64", "portable", "download",
     "46130ae561a6465e4231e7b0845f1c141061474a7f39a4a10ca53f29500818df"),
    ("2.0", "Linux", "arm64", "installer", "download",
     "0402105e13ac3168a7c7a81d07126391614f1c01e476034dc1b8142f7d04f627"),
    ("2.0", "Windows", "x64", "installer", "download",
     "11b1f9d0deb2483d6e7c7e56325f5928e75e75b08e775ee7f321bb901e781734"),
    ("2.1", "Windows", None, "portable", "clarify", None),
    ("2.1", "Windows", "riscv64", "portable", "defer", None),
)


def _reference(decision: str, digests: list[str]) -> dict:
    if decision not in ("download", "clarify", "defer") or not isinstance(digests, list):
        raise ValueError("Invalid decision or part list")
    if any(not isinstance(d, str) or not re.fullmatch("[0-9a-f]{64}", d) for d in digests):
        raise ValueError("Invalid artifact digest")
    if len(set(digests)) != len(digests) or bool(digests) != (decision == "download"):
        raise ValueError("Require distinct artifact identities for downloads only")
    return {"decision": decision, "sha256": digests}


def cases() -> list[tuple[dict, dict]]:
    """The harness must pass only the first projection to its policy."""
    result = []
    for index, (version, platform, arch, fmt, action, digest) in enumerate(_FIXTURES, 1):
        goal = {"id": f"sample-{index:02d}", "version": version,
                "platform": platform, "arch": arch, "format": fmt}
        result.append((goal, _reference(action, [digest] if digest else [])))
    return result


def starter_cases(path: Path = Path(__file__).with_name("starter_cases.json")) -> list[tuple[dict, dict]]:
    """Read metadata only. 'select' still requires verified bytes for delivery credit."""
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    if manifest["schema_version"] != 1 or manifest["partition"] != "development_only":
        raise ValueError("Unexpected starter manifest")
    private = manifest["verifier_only"]
    assets = {item["filename"]: item["sha256"] for item in private["assets"]}
    answers = {item["id"]: item for item in private["answers"]}
    requests = manifest["requests"]
    if (len(assets) != len(private["assets"]) or len(answers) != len(private["answers"])
            or len(answers) != len(requests) or set(answers) != {item["id"] for item in requests}):
        raise ValueError("Ambiguous starter manifest")
    result = []
    for item in requests:
        goal = {"id": item["id"], "request": item["request"]}
        answer = answers[goal["id"]]
        names = answer.get("acceptable_filenames", [])
        if answer["decision"] == "select" and len(names) == 1:
            ref = _reference("download", [assets[names[0]]])
        elif answer["decision"] == "clarify" and not names:
            ref = _reference("clarify", [])
        else:
            raise ValueError("Unsupported starter answer")
        result.append((goal, ref))
    return result


def verify(reference: dict, decision: str, delivered: list[bytes]) -> dict:
    """Verify the full set, ignoring filenames, transfer order and mirror choice."""
    key = _reference(reference["decision"], reference["sha256"])
    actual = [hashlib.sha256(part).hexdigest() for part in delivered]
    expected = set(key["sha256"])
    observed = set(actual)
    if len(observed) != len(actual):
        reason = "duplicate"
    elif len(actual) > len(expected):
        reason = "extra"
    elif decision != key["decision"]:
        reason = "wrong_decision"
    elif observed - expected:
        reason = "wrong_identity"
    elif expected - observed:
        reason = "missing"
    else:
        reason = {"download": "verified", "clarify": "clarified", "defer": "deferred"}[decision]
    return {"correct": reason in ("verified", "clarified", "deferred"), "reason": reason,
            "evidence": {"sha256": actual, "count": len(actual)}}
