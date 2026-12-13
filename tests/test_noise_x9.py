"""X9: optional LiveKit BVC noise cancellation behind a data flag (default off)."""
import sys
import types

from core.state import load_runtime
from primitives.routing import DATA_DIR


def test_x9_flag_off_passes_no_noise_cancellation():
    from primitives.noise import room_options

    opts = room_options({"noise_cancellation": {"enabled": False}})
    assert opts.close_on_disconnect is False
    assert getattr(opts.audio_input, "noise_cancellation", None) is None  # default audio input, as before X9


def test_r2_x9_on_data_flag_is_on():
    runtime = load_runtime(DATA_DIR / "runtime.yaml")
    assert (runtime.get("noise_cancellation") or {}).get("enabled") is True


def test_x9_flag_on_passes_bvc(monkeypatch):
    from primitives.noise import room_options

    marker = object()
    stub = types.ModuleType("livekit.plugins.noise_cancellation")
    stub.BVC = lambda: marker
    monkeypatch.setitem(sys.modules, "livekit.plugins.noise_cancellation", stub)
    opts = room_options({"noise_cancellation": {"enabled": True}})
    assert opts.close_on_disconnect is False
    assert opts.audio_input.noise_cancellation is marker


def test_x9_agent_uses_flagged_room_options():
    src = (DATA_DIR.parent / "core" / "agent.py").read_text(encoding="utf-8")
    assert "room_options=room_options(runtime)" in src


def test_r2_x9_real_plugin_imports_and_builds_bvc():
    import livekit.plugins.noise_cancellation as nc
    from primitives.noise import room_options

    assert callable(nc.BVC)
    opts = room_options({"noise_cancellation": {"enabled": True}})
    assert opts.audio_input.noise_cancellation is not None
