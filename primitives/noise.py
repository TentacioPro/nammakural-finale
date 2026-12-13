"""X9: room options with optional LiveKit BVC noise cancellation (data flag, default off).

BVC is a LiveKit Cloud feature; keep `noise_cancellation.enabled: false` on self-hosted LiveKit.
"""
import importlib
from typing import Any

from livekit.agents import room_io


def room_options(runtime: dict[str, Any]) -> room_io.RoomOptions:
    if not (runtime.get("noise_cancellation") or {}).get("enabled", False):
        return room_io.RoomOptions(close_on_disconnect=False)
    nc = importlib.import_module("livekit.plugins.noise_cancellation")
    return room_io.RoomOptions(close_on_disconnect=False, audio_input=room_io.AudioInputOptions(noise_cancellation=nc.BVC()))
