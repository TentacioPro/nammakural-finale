
#!/usr/bin/env python3
"""Build NammaKural v2 data/tn_lgd_local_bodies.json from LGD entries.jsonl.gz.

Standard-library only (Python 3.11+). Reads the LGD Tamil Nadu entries export,
filters to the 13,221 local bodies (village_panchayat, town_panchayat,
municipality, corporation), lists district_panchayat (37) and panchayat_union
(393) separately under parent_tiers, embeds provenance and licence metadata,
and prints counts by kind and by district.

Exits with a non-zero status if the local-body count is not 13,221 or if any
lgd_code repeats among the local bodies.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXPECTED_TOTAL = 13_221
LOCAL_BODY_KINDS = (
    "village_panchayat",
    "town_panchayat",
    "municipality",
    "corporation",
)
SCHEMA_VERSION = "1.0.0"
DATA_VERSION = "2026-11-30"
SOURCE_ID = "lgd_tn_2026_11_30"
RETRIEVED_AT = "2026-11-30"

LICENCE_INFO = {
    "id": "LGD-copyright-policy",
    "url": "https://lgdirectory.gov.in/copyRightPolicy.do",
    "attribution": (
        "Local Government Directory (lgdirectory.gov.in), "
        "Ministry of Panchayati Raj, Government of India"
    ),
    "terms": (
        "reproduce accurately, not in a derogatory manner, "
        "and acknowledge the source"
    ),
}


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_official_name(
    entry: dict[str, Any], lang: str, required_source: str = "lgd"
) -> str | None:
    """Return official name text for lang from LGD, or None if absent."""
    official = entry.get("names", {}).get("official", [])
    for item in official:
        if (
            item.get("lang") == lang
            and item.get("source") == required_source
            and item.get("text")
        ):
            return str(item["text"])
    return None


def code_sort_key(row: dict[str, Any]) -> tuple[str, int, str]:
    """Deterministic sort by kind, then numeric LGD code where possible."""
    code = row["lgd_code"]
    return (row.get("kind", ""), int(code) if code.isdigit() else 0, code)


def load_entries(entries_path: Path) -> list[dict[str, Any]]:
    """Read newline-delimited JSON objects from a .jsonl.gz file."""
    rows: list[dict[str, Any]] = []
    with gzip.open(entries_path, "rt", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rows.append(json.loads(stripped))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at line {line_no}: {exc}") from exc
    return rows


def build_dataset(entries_path: Path) -> tuple[dict[str, Any], Counter[str], Counter[str]]:
    """Transform LGD pack entries into the v2 tn_lgd_local_bodies payload."""
    entries = load_entries(entries_path)
    source_sha256 = sha256_file(entries_path)

    # Index upper PRI tiers separately as parent lookup tables.
    district_panchayats_by_code: dict[str, dict[str, Any]] = {}
    panchayat_unions_by_code: dict[str, dict[str, Any]] = {}

    for entry in entries:
        kind = entry.get("kind")
        code = str(entry.get("lgd_code", "")).strip()
        if not code:
            continue
        if kind == "district_panchayat":
            district_panchayats_by_code[code] = entry
        elif kind == "panchayat_union":
            panchayat_unions_by_code[code] = entry

    parent_dp_rows: list[dict[str, Any]] = []
    for code, entry in district_panchayats_by_code.items():
        parent = entry.get("parent") or {}
        parent_dp_rows.append(
            {
                "lgd_code": code,
                "kind": "district_panchayat",
                "name_en": extract_official_name(entry, "en"),
                "name_ta": extract_official_name(entry, "ta"),
                "district": parent.get("district"),
                "district_lgd": parent.get("district_lgd"),
                "source_id": SOURCE_ID,
                "retrieved_at": RETRIEVED_AT,
            }
        )
    parent_dp_rows.sort(key=code_sort_key)

    parent_pu_rows: list[dict[str, Any]] = []
    for code, entry in panchayat_unions_by_code.items():
        parent = entry.get("parent") or {}
        dp_code = parent.get("parent_lgd")
        if dp_code not in district_panchayats_by_code:
            dp_code = None
        parent_pu_rows.append(
            {
                "lgd_code": code,
                "kind": "panchayat_union",
                "name_en": extract_official_name(entry, "en"),
                "name_ta": extract_official_name(entry, "ta"),
                "district": parent.get("district"),
                "district_lgd": parent.get("district_lgd"),
                "district_panchayat_lgd": dp_code,
                "source_id": SOURCE_ID,
                "retrieved_at": RETRIEVED_AT,
            }
        )
    parent_pu_rows.sort(key=code_sort_key)

    local_bodies: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    duplicate_codes: list[str] = []
    kind_counts: Counter[str] = Counter()
    district_counts: Counter[str] = Counter()

    for entry in entries:
        kind = entry.get("kind")
        if kind not in LOCAL_BODY_KINDS:
            continue

        lgd_code = str(entry.get("lgd_code", "")).strip()
        if not lgd_code:
            raise ValueError(f"Entry {entry.get('id')!r} has an empty lgd_code")
        if lgd_code in seen_codes:
            duplicate_codes.append(lgd_code)
        seen_codes.add(lgd_code)

        name_en = extract_official_name(entry, "en")
        if not name_en:
            raise ValueError(f"Entry lgd_code={lgd_code!r} is missing an English LGD name")
        name_ta = extract_official_name(entry, "ta")

        parent = entry.get("parent") or {}
        district = parent.get("district")
        district_lgd = parent.get("district_lgd")

        panchayat_union_lgd: str | None = None
        block_lgd: str | None = parent.get("block_lgd")
        district_panchayat_lgd: str | None = None

        if kind == "village_panchayat":
            raw_pu = parent.get("parent_lgd")
            if raw_pu in panchayat_unions_by_code:
                panchayat_union_lgd = raw_pu
                pu_parent = panchayat_unions_by_code[raw_pu].get("parent") or {}
                raw_dp = pu_parent.get("parent_lgd")
                if raw_dp in district_panchayats_by_code:
                    district_panchayat_lgd = raw_dp

        row = {
            "lgd_code": lgd_code,
            "kind": kind,
            "name_en": name_en,
            "name_ta": name_ta,
            "district": district,
            "district_lgd": district_lgd,
            "parents": {
                "panchayat_union_lgd": panchayat_union_lgd,
                "block_lgd": block_lgd,
                "district_panchayat_lgd": district_panchayat_lgd,
            },
            "source_id": SOURCE_ID,
            "retrieved_at": RETRIEVED_AT,
        }
        local_bodies.append(row)
        kind_counts[kind] += 1
        district_counts[district if district is not None else "<missing>"] += 1

    if duplicate_codes:
        sample_dups = sorted(set(duplicate_codes))[:10]
        raise ValueError(
            f"Duplicate lgd_code values detected ({len(duplicate_codes)} repeats, "
            f"e.g. {sample_dups})"
        )

    if len(local_bodies) != EXPECTED_TOTAL:
        raise ValueError(
            f"Expected {EXPECTED_TOTAL} local bodies, found {len(local_bodies)} "
            f"(by kind: {dict(sorted(kind_counts.items()))})"
        )

    local_bodies.sort(key=code_sort_key)

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "data_version": DATA_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "licence": LICENCE_INFO,
        "sources": [
            {
                "id": SOURCE_ID,
                "retrieved_at": RETRIEVED_AT,
                "sha256": source_sha256,
                "file": entries_path.name,
                "fetch": "manual",
                "origin_url": "https://lgdirectory.gov.in/downloadDirectory.do",
                "licence": LICENCE_INFO["id"],
                "attribution": LICENCE_INFO["attribution"],
            }
        ],
        "counts": {
            "local_bodies": len(local_bodies),
            "by_kind": {k: kind_counts[k] for k in LOCAL_BODY_KINDS},
            "parent_tiers": {
                "district_panchayat": len(parent_dp_rows),
                "panchayat_union": len(parent_pu_rows),
            },
        },
        "parent_tiers": {
            "district_panchayats": parent_dp_rows,
            "panchayat_unions": parent_pu_rows,
        },
        "local_bodies": local_bodies,
    }
    return payload, kind_counts, district_counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Convert LGD Tamil Nadu entries.jsonl.gz into NammaKural v2 "
            "tn_lgd_local_bodies.json."
        )
    )
    parser.add_argument(
        "entries_gz",
        type=Path,
        help="Path to input entries.jsonl.gz",
    )
    parser.add_argument(
        "output_json",
        type=Path,
        help="Path to output tn_lgd_local_bodies.json",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        payload, kind_counts, district_counts = build_dataset(args.entries_gz)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    print(f"Wrote {payload['counts']['local_bodies']} local bodies to {args.output_json}")
    print("\nCounts by kind:")
    for kind in LOCAL_BODY_KINDS:
        print(f"  {kind}: {kind_counts[kind]}")
    print(
        f"  (parent tiers listed separately: "
        f"district_panchayat={payload['counts']['parent_tiers']['district_panchayat']}, "
        f"panchayat_union={payload['counts']['parent_tiers']['panchayat_union']})"
    )
    print(f"\nCounts by district ({len(district_counts)} keys):")
    for district, count in sorted(district_counts.items()):
        print(f"  {district}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
