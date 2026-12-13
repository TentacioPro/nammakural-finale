"""Tests for scripts/drift_check.py (26-DRIFT-GUARDRAILS.md §7)."""
from __future__ import annotations

import shutil
from pathlib import Path

from scripts.drift_check import main, run_drift_check


def test_drift_check_passes_on_repo() -> None:
    res = run_drift_check()
    assert res["ok"] is True, f"Unexpected failures: {res['failures']}"
    assert res["failures"] == []
    assert main([]) == 0


def test_drift_check_fails_on_broken_copy(tmp_path: Path) -> None:
    from tests.framework.static_checks import count_core_lines, load_allowlist

    tmp_core = tmp_path / "core"
    shutil.copytree("core", tmp_core)
    # Break ratchet + directive + magic number + Tamil + route id
    over = max(0, int(load_allowlist()["core_budget"]["max_core_lines"]) - sum(count_core_lines(tmp_core).values())) + 2
    (tmp_core / "__init__.py").write_text(
        'X = "MUST ask now"\nY = 99\nZ = "gcc_pgrs"\nT = "வணக்கம்"\n' + ("# pad\n" * over),
        encoding="utf-8",
    )
    res = run_drift_check(core_dir=tmp_core)
    assert res["ok"] is False
    joined = "\n".join(res["failures"])
    assert "budget:" in joined
    assert "directives:" in joined
    assert "magic_numbers:" in joined
    assert "tamil_in_core:" in joined
    assert "route_ids:" in joined
    assert main(["--core-dir", str(tmp_core)]) == 1


def test_drift_check_fails_on_shape_growth(tmp_path: Path) -> None:
    from tests.framework.static_checks import load_allowlist, scan_shape_metrics

    tmp_core = tmp_path / "core"
    shutil.copytree("core", tmp_core)
    state_py = tmp_core / "state.py"
    txt = state_py.read_text(encoding="utf-8")
    need = max(0, int(load_allowlist()["shape_baseline"]["draft_state_fields"]) - scan_shape_metrics(tmp_core)["draft_state_fields"]) + 1
    extra = "".join(f"    extra_fsm_flag_{i}: bool = False\n" for i in range(need))
    txt = txt.replace(
        "    previous_agent_replies: list[str] = field(default_factory=list)\n",
        f"    previous_agent_replies: list[str] = field(default_factory=list)\n{extra}",
    )
    state_py.write_text(txt, encoding="utf-8")
    res = run_drift_check(core_dir=tmp_core)
    assert res["ok"] is False
    assert any("shape_growth: draft_state_fields=" in f for f in res["failures"])
