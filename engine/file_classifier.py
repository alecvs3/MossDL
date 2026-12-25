"""Deterministic, provider-neutral file categorization."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

from . import file_types as types


FileCategory = str

# Append-only: stored tasks and settings refer to these names.
DEFAULT_CATEGORIES = (
    "video", "audio", "music", "pictures", "documents", "archives",
    "applications", "code_data", "subtitles", "other",
    "ebooks", "disk_images", "fonts", "models_3d", "torrents", "checksums",
)

_MEDIA_MAJORS = frozenset({"video", "audio", "image", "font", "model"})
# Pairs (by MIME, by name) where the name says more: an .m4r ringtone is sent as
# video/mp4, and Apache's own table calls .ass subtitles audio/aac.
_NAME_IS_FINER = frozenset({("audio", "music"), ("music", "audio"), ("video", "music"),
                            ("music", "subtitles"), ("video", "subtitles")})


@dataclass(frozen=True, slots=True)
class FileClassification:
    category: FileCategory
    source: str
    confidence: float
    extension: str | None = None
    mime: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_file(*, mime: str | None = None, filename: str | None = None,
                  source_url: str | None = None, provider_hint: str | None = None,
                  overrides: dict[str, str] | None = None, link_hints: bool = False) -> FileClassification:
    """Classify without network access or provider-specific code.

    A well-known media type (video/mp4, image/png) beats a name of another kind. Any other
    MIME type is only used when no name is recognised, because servers send
    text/plain, application/zip and octet-stream for all sorts of files. A page
    type on a file name means the link leads to a page, not to the file.

    ``overrides`` are keyed by lowercase extension. ``link_hints`` also reads
    names from a link's query and earlier path parts; use it to describe a link,
    not to decide that its address is a file.
    """
    normalized_mime = types.base_mime(mime) or None
    useful_mime = normalized_mime if normalized_mime not in types.GENERIC_MIMES else None
    mapping = {str(key).lower(): str(value) for key, value in (overrides or {}).items()}

    names: list[tuple[str, str, float]] = []
    if filename and "://" in filename:
        names += [(name, "resolved_extension", 0.9) for name in types.url_names(filename)]
    elif filename:
        names.append((types.clean_name(filename), "resolved_extension", 0.9))
    if source_url:
        plain = types.url_names(source_url)
        names += [(name, "source_extension", 0.8) for name in plain]
        if link_hints:
            names += [(name, "link_hint", 0.6) for name in types.url_names(source_url, hints=True)
                      if name not in plain]

    found: tuple[str, str, float] | None = None
    suffix = next((types.extension(name) for name, _, _ in names if types.extension(name)), None)
    for name, source, confidence in names:
        extension = types.extension(name)
        override = mapping.get(extension or "")
        category = override if override in DEFAULT_CATEGORIES else types.name_category(name)
        if not category:
            continue
        if (source == "resolved_extension" and override is None and useful_mime is None
                and types.is_domain_like(name)
                and extension not in [types.extension(n) for n in types.url_names(source_url or "")]):
            continue
        found, suffix = (category, source, confidence), extension
        break

    def result(category: str, source: str, confidence: float) -> FileClassification:
        return FileClassification(category, source, confidence, suffix, normalized_mime)

    if useful_mime in types.PAGE_MIMES:
        return result("other", "page_mime", 0.6) if found else result("documents", "mime", 1.0)
    from_mime = types.mime_category(useful_mime) if useful_mime else None
    if found:
        major = (useful_mime or "").split("/", 1)[0]
        if (major in _MEDIA_MAJORS and useful_mime in types.MIME_EXTENSIONS
                and from_mime != found[0] and (from_mime, found[0]) not in _NAME_IS_FINER):
            return result(from_mime, "mime", 1.0)
        return result(*found)
    if from_mime:
        return result(from_mime, "mime", 1.0)
    hint = (provider_hint or "").lower()
    if any(token in hint for token in ("music", "song", "album")):
        return result("music", "provider_hint", 0.5)
    if any(token in hint for token in ("video", "movie", "film")):
        return result("video", "provider_hint", 0.5)
    return result("other", "fallback", 0.0)


def category_for_item(item: Any, overrides: dict[str, str] | None = None) -> FileClassification:
    metadata = getattr(item, "metadata", {}) or {}
    filename = getattr(item, "display_name", None) or metadata.get("filename")
    return classify_file(mime=metadata.get("content_type") or metadata.get("mime"),
                         filename=filename, source_url=getattr(item, "source_url", None),
                         provider_hint=metadata.get("category") or metadata.get("type"),
                         overrides=overrides)
