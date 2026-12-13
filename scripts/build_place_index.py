#!/usr/bin/env python3
"""Build data/place_index.json deterministically from LGD + aliases + routing + landmarks (stdlib only)."""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

_PUNCT_RE = re.compile(r"[^\w\s\u0B80-\u0BFF]+")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")


def norm_text(text: str) -> str:
    return " ".join(_PUNCT_RE.sub(" ", unicodedata.normalize("NFC", text or "")).casefold().split())


def _parse_routing_yaml(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {"area_type_by_lgd": {}, "name_match_kinds": [], "area_type_when_body_unknown": "corporation"}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        k, v = (p.strip() for p in line.split(":", 1))
        if k == "area_type_by_lgd" and v.startswith("{"):
            for m in re.finditer(r'"?(\w+)"?\s*:\s*"?(\w+)"?', v):
                out["area_type_by_lgd"][m.group(1)] = m.group(2)
        elif k == "name_match_kinds" and v.startswith("["):
            out["name_match_kinds"] = [x.strip().strip('"\'') for x in v.strip("[]").split(",") if x.strip()]
        elif k == "area_type_when_body_unknown" and v:
            out["area_type_when_body_unknown"] = v.strip('"\'')
    return out


def _parse_aliases_yaml(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        m = re.match(r'^"(\d+)"\s*:\s*(\[.*\])$', line)
        if m:
            out[m.group(1)] = json.loads(m.group(2))
    return out


def build_index(data_dir: Path) -> dict[str, Any]:
    routing = _parse_routing_yaml((data_dir / "routing.yaml").read_text(encoding="utf-8"))
    body_aliases = _parse_aliases_yaml((data_dir / "local_body_aliases.yaml").read_text(encoding="utf-8"))
    lgd_rows = json.loads((data_dir / "tn_lgd_local_bodies.json").read_text(encoding="utf-8"))["local_bodies"]
    districts = json.loads((data_dir / "tn_38_districts.json").read_text(encoding="utf-8"))["districts"]
    geo = json.loads((data_dir / "tn_chennai_wards_landmarks.json").read_text(encoding="utf-8"))

    area_by_lgd: dict[str, str] = routing["area_type_by_lgd"]
    allowed_kinds = set(routing["name_match_kinds"])
    unknown_area = routing["area_type_when_body_unknown"]

    bodies: dict[str, dict[str, Any]] = {}
    for row in lgd_rows:
        code = str(row["lgd_code"])
        ta = row.get("name_ta")
        if not ta:
            ta = next((a for a in body_aliases.get(code, []) if _TAMIL_RE.search(a)), None)
        bodies[code] = {
            "lgd_code": code,
            "kind": row["kind"],
            "area_type": area_by_lgd.get(code, row["kind"]),
            "name_en": row["name_en"],
            "name_ta": ta,
            "district": row.get("district"),
            "district_lgd": row.get("district_lgd"),
        }

    aliases: dict[str, list[dict[str, Any]]] = {}

    def _add(alias: str, entry: dict[str, Any]) -> None:
        key = norm_text(alias)
        if not key:
            return
        bucket = aliases.setdefault(key, [])
        sig = (entry["tier"], entry.get("lgd_code"), entry.get("district_lgd"), entry.get("label"))
        if not any((x["tier"], x.get("lgd_code"), x.get("district_lgd"), x.get("label")) == sig for x in bucket):
            bucket.append(entry)

    # Tier 0: landmarks
    for lm in geo.get("landmarks", []):
        b = bodies[str(lm["lgd_code"])]
        entry = {
            **b,
            "label": lm["name"],
            "zone_name": lm.get("zone_name") or lm.get("zone"),
            "ward": lm.get("ward"),
            "ward_verified": bool(lm.get("ward_verified", False)),
            "canonical_landmark": lm["name"],
            "choices": [],
            "tier": 0,
        }
        for a in list(lm.get("aliases", [])) + [lm["name"]]:
            _add(a, entry)

    # Tier 1: areas (multi-ward neighbourhoods / suburbs mapped to a body by lgd_code)
    for area in geo.get("areas", []):
        b = bodies[str(area["lgd_code"])]
        entry = {
            **b,
            "label": area["name"],
            "zone_name": None,
            "ward": None,
            "ward_verified": False,
            "canonical_landmark": None,
            "choices": list(area.get("choices", [])),
            "tier": 1,
        }
        for a in list(area.get("aliases", [])) + [area["name"]]:
            _add(a, entry)

    # Tier 2: urban LGD local bodies (never village_panchayat)
    for code, b in sorted(bodies.items(), key=lambda kv: (kv[1]["kind"], int(kv[0]) if kv[0].isdigit() else 0)):
        if b["kind"] not in allowed_kinds:
            continue
        label = f"{b['name_en']} {b['kind'].replace('_', ' ')}, {b['district']} district"
        entry = {
            **b,
            "label": label,
            "zone_name": None,
            "ward": None,
            "ward_verified": False,
            "canonical_landmark": None,
            "choices": [],
            "tier": 2,
        }
        names = [b["name_en"]] + ([b["name_ta"]] if b["name_ta"] else []) + body_aliases.get(code, [])
        for a in names:
            _add(a, entry)

    # Tier 3: districts (fallback when only a district is spoken) + district_hint map
    dist_map: dict[str, str] = {}
    for d in districts:
        d_lgd = str(d["district_lgd"])
        entry = {
            "lgd_code": None,
            "kind": None,
            "area_type": unknown_area,
            "name_en": None,
            "name_ta": None,
            "district": d["name"],
            "district_lgd": d_lgd,
            "label": f"{d['name']} district",
            "zone_name": None,
            "ward": None,
            "ward_verified": False,
            "canonical_landmark": None,
            "choices": [],
            "tier": 3,
        }
        for a in [d["name"]] + list(d.get("aliases", [])):
            na = norm_text(a)
            if na:
                dist_map.setdefault(na, d_lgd)
                _add(a, entry)

    sorted_aliases = {
        k: sorted(v, key=lambda e: (e["tier"], str(e.get("lgd_code") or ""), str(e.get("label") or "")))
        for k, v in sorted(aliases.items())
    }
    sorted_dists = dict(sorted(dist_map.items(), key=lambda kv: (-len(kv[0]), kv[0])))
    return {"schema_version": 1, "aliases": sorted_aliases, "districts": sorted_dists}


def main(argv: list[str] | None = None) -> int:
    data_dir = Path(argv[0]) if argv else Path(__file__).resolve().parent.parent / "data"
    index = build_index(data_dir)
    out = data_dir / "place_index.json"
    out.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {out} ({out.stat().st_size:,} bytes, {len(index['aliases'])} aliases, {len(index['districts'])} district keys)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
