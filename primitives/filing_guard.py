"""FilingGuard: blocks generated speech clauses that imply a government filing."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "filing_claims.yaml"


@dataclass(frozen=True)
class GuardResult:
    ok: bool
    reason: str = ""
    offending: str = ""


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").casefold().split())


class FilingGuard:
    """Holds any clause that implies the draft has already been filed/submitted."""

    def __init__(self, phrases: Mapping[str, list[str]], version: str = "") -> None:
        self.phrases = {k: list(v) for k, v in phrases.items()}
        self.version = version
        self._all = sorted({_norm(p) for v in self.phrases.values() for p in v}, key=len, reverse=True)

    @classmethod
    def from_data(cls, path: Path = DEFAULT_DATA_PATH) -> FilingGuard:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls(raw.get("phrases", {}), str(raw.get("version", "")))

    def check(self, clause: str, language: str = "ta") -> GuardResult:
        text = _norm(clause)
        hit = next((p for p in self._all if p and p in text), None)
        return GuardResult(False, "filing_claim", hit) if hit else GuardResult(True)
