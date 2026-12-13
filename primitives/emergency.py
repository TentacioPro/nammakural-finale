"""Prerecorded emergency clips with plain SHA-256 manifest verification (no RuntimeRelease dependency)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


class EmergencyClipError(RuntimeError):
    """Raised when a manifest-pinned emergency clip is missing or fails SHA-256 verification."""


@dataclass(frozen=True)
class ClipEntry:
    guidance_id: str
    language: str
    file: str
    sha256: str
    sample_rate: int = 22050
    status: str = "reviewed"


class EmergencyAudio:
    def __init__(self, clips: Mapping[tuple[str, str], bytes], sample_rate: int = 22050) -> None:
        self.clips = dict(clips)
        self.sample_rate = sample_rate

    @classmethod
    def from_manifest(
        cls,
        manifest_path: Path,
        *,
        required: Iterable[tuple[str, str]] = (),
        strict: bool = False,
    ) -> EmergencyAudio:
        """Load clips listed in a plain JSON manifest and verify every entry's SHA-256."""
        if not manifest_path.is_file():
            if strict and list(required):
                raise EmergencyClipError(f"missing emergency clip manifest: {manifest_path}")
            return cls({})
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        base = manifest_path.parent
        sample_rate = int(raw.get("sample_rate", 22050))
        entries: dict[tuple[str, str], ClipEntry] = {}
        for item in raw.get("clips", []):
            entry = ClipEntry(
                guidance_id=str(item["guidance_id"]),
                language=str(item.get("language", "ta")),
                file=str(item["file"]),
                sha256=str(item["sha256"]),
                sample_rate=int(item.get("sample_rate", sample_rate)),
                status=str(item.get("status", "reviewed")),
            )
            entries[(entry.guidance_id, entry.language)] = entry

        clips: dict[tuple[str, str], bytes] = {}
        problems: list[str] = []
        for key, entry in entries.items():
            path = base / entry.file
            if not path.is_file():
                problems.append(f"missing clip file {entry.file} for {entry.guidance_id}")
                continue
            data = path.read_bytes()
            actual = hashlib.sha256(data).hexdigest()
            if actual != entry.sha256:
                problems.append(f"sha256 mismatch for {entry.file}: got {actual}, expected {entry.sha256}")
                continue
            clips[key] = data

        if strict:
            for gid, lang in sorted(set(required)):
                if (gid, lang) not in clips:
                    problems.append(f"missing required emergency clip {gid} [{lang}]")
        if problems:
            raise EmergencyClipError("; ".join(problems))
        return cls(clips, sample_rate=sample_rate)

    def get(self, guidance_id: str, language: str = "ta") -> bytes | None:
        return self.clips.get((guidance_id, language))
