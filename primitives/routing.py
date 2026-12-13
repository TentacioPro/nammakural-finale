"""Data-driven civic router using data/place_index.json, routing.yaml, and intent_routing.json."""
from __future__ import annotations
import functools, json, re, unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import yaml
from primitives.places import Place, resolve as resolve_place

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_PUNCT_RE = re.compile(r"[^\w\s\u0B80-\u0BFF]+")

def norm_text(text: str) -> str:
    return " ".join(_PUNCT_RE.sub(" ", unicodedata.normalize("NFC", text or "")).casefold().split())

@functools.lru_cache(maxsize=1)
def _off_scope_sets() -> tuple[tuple[str, ...], tuple[str, ...]]:
    d = json.loads((DATA_DIR / "intent_routing.json").read_text(encoding="utf-8"))
    civic = tuple(norm_text(k) for it in d.get("intents") or [] for k in it.get("keywords") or [] if norm_text(k))
    return tuple(norm_text(k) for k in (d.get("off_scope") or {}).get("keywords") or [] if norm_text(k)), civic

def off_scope_hit(text: str) -> bool:
    """r2 X7: True for a non-civic request (off_scope keyword, and no civic intent keyword) from data/intent_routing.json."""
    off, civic = _off_scope_sets()
    c = f" {norm_text(text)} "
    return any(f" {k} " in c for k in off) and not any(f" {k} " in c for k in civic)

def load_locale(path: Path = DATA_DIR / "locale.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}

@dataclass(frozen=True)
class RouteDecision:
    intent_id: str | None = None
    portal_id: str = ""
    portal_name: str = ""
    portal_url: str = ""
    helpline: str = ""
    department: str = "Needs review"
    district: str | None = None
    zone: str | None = None
    ward: str | None = None
    canonical_landmark: str | None = None
    place: Place | None = None
    route_label: str = "draft route"
    resolved: bool = False
    how_to_submit: str = ""
    gcc_group_id: int | None = None; gcc_subtype_id: int | None = None

    @property
    def dedup_key(self) -> str:
        lgd = self.place.lgd_code if self.place else None
        slot = self.ward if (self.place and self.place.ward_verified) else (self.canonical_landmark or self.ward or "")
        return f"{lgd or self.district or ''}:{slot}"

@functools.lru_cache(maxsize=1)
def default_route(data_dir: Path = DATA_DIR) -> RouteDecision:
    cfg = yaml.safe_load((data_dir / "routing.yaml").read_text(encoding="utf-8")) or {}
    pid = str(cfg["default_portal"])
    pname, purl, helpline = (load_locale(data_dir / "locale.yaml").get("portals") or {})[pid]
    return RouteDecision(portal_id=pid, portal_name=pname, portal_url=purl, helpline=helpline)

class CivicRouter:
    """Data-driven LGD local-body & landmark router. Holds no portal, intent, or geo IDs."""
    def __init__(self, data_dir: Path = DATA_DIR) -> None:
        self.intents = {it["intent"]: it for it in json.loads((data_dir / "intent_routing.json").read_text(encoding="utf-8"))["intents"]}
        self._index = json.loads((data_dir / "place_index.json").read_text(encoding="utf-8"))
        self._cfg = yaml.safe_load((data_dir / "routing.yaml").read_text(encoding="utf-8")) or {}
        self.cards = yaml.safe_load((data_dir / "cards.yaml").read_text(encoding="utf-8")) or {}
        loc = load_locale(data_dir / "locale.yaml")
        self._portals: dict[str, list[str]] = loc.get("portals") or {}
        self._ward_re = re.compile(r"(?:" + "|".join(re.escape(k) for k in (loc.get("ward_keywords") or ["ward"])) + r")\s*(\d{1,3})", re.IGNORECASE)

    def valid_intents(self) -> list[str]:
        return list(self.intents.keys())

    def route(self, intent_id: str | None, landmark_spoken: str, district_hint: str | None = None, *, prev_choices: tuple[str, ...] = ()) -> RouteDecision:
        m_ward = self._ward_re.search(landmark_spoken or "")
        exp_ward = f"Ward {m_ward.group(1)}" if m_ward else None
        pl = resolve_place(self._index, norm_text, landmark_spoken, district_hint, prev_choices, exp_ward, int(self._cfg.get("max_choices", 3)))
        resolved = bool(pl and (pl.lgd_code or pl.district))
        area_type = (pl.area_type if pl and pl.area_type else None) or str(self._cfg["area_type_when_body_unknown"])
        scope, def_pid = self._cfg.get("portal_scope") or {}, str(self._cfg["default_portal"])
        intent_row = self.intents.get(intent_id or "")
        chosen = next((r for r in (intent_row.get("routes", []) if intent_row else []) if r.get("area_type") == area_type), None)
        lgd = pl.lgd_code if pl else None
        portal_id = next((c["contract_id"] for c in (chosen.get("channels", []) if chosen else []) if c.get("contract_id") in self._portals and (c["contract_id"] not in scope or (lgd and lgd in scope[c["contract_id"]]))), def_pid)
        dept = (self._cfg.get("department_by_portal") or {}).get(portal_id) or (chosen.get("department") if chosen else None) or (str(self._cfg["department_when_unknown"]).format(district=pl.district) if (pl and pl.district) else "Needs review")
        pname, purl, helpline = self._portals.get(portal_id, self._portals[def_pid])
        ch_cat = next(((c.get("category") or "").split("|")[0].strip() for c in (chosen.get("channels", []) if chosen else []) if c.get("contract_id") == portal_id and c.get("category")), "")
        how = f"Submit via {pname} ({purl}) or call {helpline}" + (f" [{ch_cat}]" if ch_cat else "")
        gid = chosen.get("gcc_group_id") if (chosen and portal_id == self._cfg.get("subtype_portal")) else None
        sid = (chosen.get("gcc_subtype_ids") or [None])[0] if gid is not None else None
        return RouteDecision(intent_id if intent_row else None, portal_id, pname, purl, helpline, dept, pl.district if pl else None, pl.zone_name if pl else None, pl.ward if pl else None, pl.canonical_landmark if pl else None, pl, resolved=resolved, how_to_submit=how, gcc_group_id=gid, gcc_subtype_id=sid)
