"""Static AST & policy scanners for NammaKural v2 drift guardrails (26-DRIFT-GUARDRAILS.md §5 1A & §7)."""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ALLOWLIST_PATH = Path(__file__).resolve().parent / "allowlist.yaml"

DIRECTIVE_RE = re.compile(r"\b(MUST|NEVER|do NOT)\b")
TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
HARDCODED_GEO_LITERALS = frozenset({"Zone 08", "Ward 102", "Ward 103"})
ALLOWED_NUMBERS = frozenset({0, 1, -1, 0.0, 1.0, -1.0})


def load_allowlist(path: Path = ALLOWLIST_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _iter_core_files(core_dir: Path) -> list[Path]:
    return sorted(core_dir.glob("*.py"))


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr):
                val = node.body[0].value
                if isinstance(val, ast.Constant) and isinstance(val.value, str):
                    ids.add(id(val))
    return ids


def count_core_lines(core_dir: Path) -> dict[str, int]:
    return {p.name: len(p.read_text(encoding="utf-8").splitlines()) for p in _iter_core_files(core_dir)}


def count_long_lines(core_dir: Path, max_len: int = 140) -> list[str]:
    hits: list[str] = []
    for p in _iter_core_files(core_dir):
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if len(line) > max_len:
                hits.append(f"{core_dir.name}/{p.name}:{lineno}")
    return hits


def scan_stage_literals(core_dir: Path) -> set[str]:
    state_py = core_dir / "state.py"
    tree = ast.parse(state_py.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "Stage":
                    if isinstance(node.value, ast.Subscript):
                        sl = node.value.slice
                        elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
                        return {e.value for e in elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return set()


def scan_directives(core_dir: Path) -> dict[str, list[str]]:
    """Return { 'core/<file>:<line>': [matched_snippet, ...] } for non-docstring directive strings."""
    found: dict[str, list[str]] = {}
    for p in _iter_core_files(core_dir):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                if DIRECTIVE_RE.search(node.value):
                    key = f"core/{p.name}:{node.lineno}"
                    found.setdefault(key, []).append(node.value[:72])
    return dict(sorted(found.items()))


def scan_tamil(core_dir: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for p in _iter_core_files(core_dir):
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if TAMIL_RE.search(line):
                found[f"core/{p.name}:{lineno}"] = [line.strip()[:72]]
    return dict(sorted(found.items()))


def _load_route_tokens(data_dir: Path = DATA_DIR) -> tuple[set[str], set[str]]:
    locale = yaml.safe_load((data_dir / "locale.yaml").read_text(encoding="utf-8")) or {}
    portal_ids = set((locale.get("portals") or {}).keys())
    intents_data = json.loads((data_dir / "intent_routing.json").read_text(encoding="utf-8"))
    intent_ids = {it["intent"] for it in intents_data.get("intents", []) if it.get("intent")}
    return portal_ids, intent_ids


def scan_route_ids(core_dir: Path, data_dir: Path = DATA_DIR) -> dict[str, list[str]]:
    """Return { 'core/<file>:<line>': [literal, ...] } for hardcoded portal/intent/geo IDs in core/."""
    portal_ids, intent_ids = _load_route_tokens(data_dir)
    exact_tokens = portal_ids | intent_ids | HARDCODED_GEO_LITERALS
    substr_tokens = portal_ids | HARDCODED_GEO_LITERALS
    found: dict[str, list[str]] = {}
    for p in _iter_core_files(core_dir):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                val = node.value
                if val in exact_tokens or any(tok in val for tok in substr_tokens):
                    key = f"core/{p.name}:{node.lineno}"
                    found.setdefault(key, []).append(val[:72])
    return dict(sorted(found.items()))


def scan_magic_numbers(core_dir: Path) -> dict[str, list[int | float]]:
    """Return { 'core/<file>:<line>': [num, ...] } for numeric literals outside {0, 1, -1}."""
    found: dict[str, list[int | float]] = {}
    for p in _iter_core_files(core_dir):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        parent: dict[int, ast.AST] = {}
        for n in ast.walk(tree):
            for ch in ast.iter_child_nodes(n):
                parent[id(ch)] = n
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                val: int | float = node.value
                par = parent.get(id(node))
                if isinstance(par, ast.UnaryOp) and isinstance(par.op, ast.USub):
                    val = -val
                if val not in ALLOWED_NUMBERS:
                    key = f"core/{p.name}:{node.lineno}"
                    vals = found.setdefault(key, [])
                    if val not in vals:
                        vals.append(val)
    return dict(sorted(found.items()))


def scan_config_key_refs(core_dir: Path) -> dict[str, set[str]]:
    """Extract literal keys read from fixed_lines, card_text, and runtime.yaml in core/."""
    refs: dict[str, set[str]] = {"fixed_lines": set(), "card_text": set(), "runtime_sections": set(), "runtime_pairs": set()}
    fixed_names = {"fixed", "fl"}
    card_names = {"ct"}
    section_vars: dict[str, str] = {}

    def _is_named(expr: ast.AST, names: set[str]) -> bool:
        return (isinstance(expr, ast.Name) and expr.id in names) or (
            isinstance(expr, ast.Attribute) and expr.attr in names
        )

    def _runtime_section_from_expr(expr: ast.AST) -> str | None:
        if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.Or) and expr.values:
            expr = expr.values[0]
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "get"
            and _is_named(expr.func.value, {"runtime"})
            and expr.args
            and isinstance(expr.args[0], ast.Constant)
            and isinstance(expr.args[0].value, str)
        ):
            return expr.args[0].value
        return None

    for p in _iter_core_files(core_dir):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        section_vars.clear()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    sec = _runtime_section_from_expr(node.value)
                    if sec:
                        section_vars[node.targets[0].id] = sec
                elif (
                    len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Tuple)
                    and isinstance(node.value, ast.Tuple)
                    and len(node.targets[0].elts) == len(node.value.elts)
                ):
                    for t, v in zip(node.targets[0].elts, node.value.elts):
                        if isinstance(t, ast.Name) and (sec := _runtime_section_from_expr(v)):
                            section_vars[t.id] = sec

        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                if _is_named(node.value, fixed_names):
                    refs["fixed_lines"].add(node.slice.value)
                elif _is_named(node.value, card_names):
                    refs["card_text"].add(node.slice.value)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    k = node.args[0].value
                    recv = node.func.value
                    if _is_named(recv, fixed_names):
                        refs["fixed_lines"].add(k)
                    elif _is_named(recv, card_names):
                        refs["card_text"].add(k)
                    elif _is_named(recv, {"runtime"}):
                        refs["runtime_sections"].add(k)
                    elif isinstance(recv, ast.Name) and recv.id in section_vars:
                        refs["runtime_pairs"].add(f"{section_vars[recv.id]}.{k}")
                    elif (sec := _runtime_section_from_expr(recv)) is not None:
                        refs["runtime_sections"].add(sec)
                        refs["runtime_pairs"].add(f"{sec}.{k}")
    return refs


def scan_shape_metrics(core_dir: Path) -> dict[str, int]:
    """Count DraftState fields, is_* classifiers in core/state.py, and to_talker_state_block lines."""
    state_tree = ast.parse((core_dir / "state.py").read_text(encoding="utf-8"))
    draft_fields = 0
    is_classifiers = 0
    state_block_lines = 0
    for node in state_tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("is_"):
            is_classifiers += 1
        elif isinstance(node, ast.ClassDef) and node.name == "DraftState":
            for item in node.body:
                if isinstance(item, ast.AnnAssign):
                    draft_fields += 1
                elif isinstance(item, ast.FunctionDef) and item.name == "to_talker_state_block":
                    state_block_lines = (item.end_lineno or item.lineno) - item.lineno + 1
    return {
        "draft_state_fields": draft_fields,
        "is_classifiers": is_classifiers,
        "state_block_lines": state_block_lines,
    }
