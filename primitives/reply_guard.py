"""Validate model-authored speech, sentence by sentence, before passing its chunks to LiveKit."""
from collections.abc import AsyncIterator
import re
import time

from livekit.agents.llm import ChatChunk


_SENTENCE_END = re.compile(r"[.!?\u0964]")


def _text(chunk: ChatChunk | str) -> str:
    return chunk if isinstance(chunk, str) else ((chunk.delta.content or "") if chunk.delta else "")


def _tool(chunk: ChatChunk | str) -> bool:
    return not isinstance(chunk, str) and bool(chunk.delta and chunk.delta.tool_calls)


async def checked_chunks(
    stream: AsyncIterator[ChatChunk | str], patterns: list[str]
) -> AsyncIterator[tuple[ChatChunk | str, float]]:
    """Release each sentence once it is clean, so the first one reaches TTS early.

    A blocked sentence before anything was released raises (filler and retry).
    A blocked later sentence is dropped; its tool calls are kept without text.
    """
    pending: list[tuple[ChatChunk | str, float]] = []
    released, tail = False, ""

    def flush() -> list[tuple[ChatChunk | str, float]]:
        nonlocal released, tail
        items, text = list(pending), "".join(_text(c) for c, _ in pending)
        pending.clear()
        if any(re.search(pattern, tail + text, re.IGNORECASE) for pattern in patterns):
            if not released:
                raise ValueError("internal token in model reply")
            items = [(c.model_copy(update={"delta": c.delta.model_copy(update={"content": None})}), t) for c, t in items if _tool(c)]
            tail = ""
        else:
            tail = _SENTENCE_END.split(tail + text)[-1]
        released = released or any(_text(c) or _tool(c) for c, _ in items)
        return items

    async for chunk in stream:
        if _tool(chunk) and pending:
            for item in flush():
                yield item
        pending.append((chunk, time.perf_counter()))
        if _tool(chunk) or _SENTENCE_END.search(_text(chunk)):
            for item in flush():
                yield item
    for item in flush():
        yield item
