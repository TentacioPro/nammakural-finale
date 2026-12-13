"""Async sidecar Verifier: extracts typed civic slots, routes to TN portals, persists SQLite & nk.card."""
from __future__ import annotations

import asyncio, json, logging, os, re, time
from collections.abc import Awaitable, Callable
from typing import Any
import httpx

from core.state import DATA_DIR, CivicRouter, DraftState, norm_text
from primitives.dedup_store import DedupStore
from primitives.draft_store import SQLiteDraftStore
from primitives.forms import extra_slots_prompt, extra_verifier_slots, p5

log = logging.getLogger("nammakural.verifier")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
VERIFIER_SYSTEM = (DATA_DIR / "verifier_prompt.md").read_text(encoding="utf-8").strip()

def parse_verifier_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    m = _JSON_FENCE_RE.search(text)
    text = m.group(1) if m else (text[text.find("{") : text.rfind("}") + 1] if "{" in text and "}" in text else text)
    data = json.loads(text)
    return data if isinstance(data, dict) else {}

class SidecarVerifier:
    def __init__(self, *, state: DraftState, router: CivicRouter, store: SQLiteDraftStore, dedup: DedupStore, publish_card: Callable[[dict[str, Any]], Awaitable[None]], model: str = "sarvam-105b-conversations", api_key: str | None = None, metrics: Any = None, timeout_s: float = 4.0) -> None:
        self.state, self.router, self.store, self.dedup, self.publish_card, self.metrics = state, router, store, dedup, publish_card, metrics
        self.model, self.api_key = model, api_key or os.environ.get("SARVAM_API_KEY", "")
        self._queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
        self._idle = asyncio.Event(); self._idle.set()
        self._task: asyncio.Task[None] | None = None
        self._client = httpx.AsyncClient(timeout=timeout_s)
        self._extra_slots = extra_verifier_slots()
        self._prompt = VERIFIER_SYSTEM.format(intents=", ".join(router.valid_intents()), extra_slots=extra_slots_prompt())

    def start(self) -> None:
        if self._task is None: self._task = asyncio.create_task(self._loop(), name="nk-verifier")

    def is_idle(self) -> bool: return self._idle.is_set()

    def enqueue(self, scrubbed_text: str) -> None:
        if scrubbed_text.strip():
            self.state.last_turn_extraction_pending = True; self._idle.clear()
            self._queue.put_nowait((scrubbed_text.strip(), self.state.stage))

    async def wait_idle(self, timeout: float | None = 2.0) -> None:
        try:
            await asyncio.wait_for(self._idle.wait(), timeout=timeout)
        except TimeoutError:
            pass

    async def flush_and_close(self) -> None:
        if self._task is not None:
            await self._queue.put(None)
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                self._task.cancel()
        await self._client.aclose()

    def persist_if_consented(self, *, sealed: bool = False) -> None:
        if not self.state.consent: return
        rec = self.store.get_or_create(self.state.call_id)
        self.state.draft_id = rec.draft_id
        self.store.save_revision(rec.draft_id, self.state.rev, self.state.to_draft_payload(), sealed=sealed)

    async def _extract(self, text: str) -> dict[str, Any]:
        if not self.api_key: return {}
        msg = f"current_issue={self.state.issue_spoken!r}, landmark={self.state.landmark_spoken!r}, duration={self.state.duration!r}, extra={self.state.form.values!r}, intent={self.state.route.intent_id!r}, choices={list(self.state.route.place.choices) if self.state.route.place else []}\nUtterance: {text}"
        resp = await self._client.post(
            "https://api.sarvam.ai/v1/chat/completions",
            headers={"api-subscription-key": self.api_key, "Content-Type": "application/json"},
            json={"model": self.model, "messages": [{"role": "system", "content": self._prompt}, {"role": "user", "content": msg}], "temperature": 0.0, "max_tokens": 220},
        )
        resp.raise_for_status()
        return parse_verifier_json(resp.json()["choices"][0]["message"].get("content") or "{}")

    async def process_one(self, scrubbed_text: str, *, enqueued_stage: str = "collecting") -> None:
        t0, err = time.perf_counter(), None
        try:
            ex = await self._extract(scrubbed_text)
        except Exception as exc:
            log.warning("verifier extraction failed: %s", exc)
            ex, err = {}, str(exc)[:120]
        finally:
            self.state.last_turn_extraction_pending = False
        if self.state.stage in ("confirming", "sealed", "closed") and enqueued_stage == "collecting": return
        if self.state.stage == "confirming":
            toks = set(norm_text(scrubbed_text).split())
            core_k = ("issue", "issue_delta", "landmark_spoken", "duration")
            checks = [(k, getattr(self.state, "issue_spoken" if k.startswith("issue") else k)) for k in core_k]
            checks += [(vk, self.state.form.values.get(sk, "")) for sk, vk in self._extra_slots]
            for k, cur in checks:
                if (v := ex.get(k)) and not ((set(norm_text(str(v)).split()) - set(norm_text(cur).split())) & toks): ex[k] = None
            if not any(ex.get(k) for k, _ in checks): return
        intent_id, landmark = p5.resolve_multi_issue(self.state, self.router, scrubbed_text, ex), p5.lm_add(self.state, ex, scrubbed_text)
        route = self.router.route(intent_id, landmark or self.state.landmark_spoken, ex.get("district_hint"), prev_choices=(self.state.route.place.choices if self.state.route.place else ()))
        merged_issue = ex.get("issue")
        extra = {sk: ex.get(vk) for sk, vk in self._extra_slots if ex.get(vk)}
        self.state.apply_extraction(issue=merged_issue, issue_delta=None if merged_issue else ex.get("issue_delta"), landmark_spoken=landmark, duration=ex.get("duration"), route=route, extra=extra)
        chk = self.dedup.check(route.dedup_key, route.department, is_hazard=bool(self.state.hazard_type), is_test=self.state.is_test)
        self.state.dedup_duplicate_of = chk.existing_draft_id if chk.duplicate else None
        self.persist_if_consented(sealed=self.state.stage == "sealed")
        if self.metrics is not None and callable(getattr(self.metrics, "event", None)):
            slots, pl = [k for k in ("issue_spoken", "landmark_spoken", "duration") if getattr(self.state, k)], route.place
            self.metrics.event("verifier_result", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1), slots_filled=slots, route=route.portal_id, place=(pl.lgd_code if pl and pl.lgd_code else "none"), area=(pl.area_type if pl and pl.area_type else "none"), ward_ok=bool(pl and pl.ward_verified), choices=len(pl.choices) if pl else 0, subtype=(route.gcc_subtype_id or 0), issue_en=p5.issue_label_en(route), error=err)
        await self.publish_card(self.state.to_card_payload())

    async def _loop(self) -> None:
        while (item := await self._queue.get()) is not None:
            try:
                await self.process_one(item[0], enqueued_stage=item[1])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("verifier loop error: %s", type(exc).__name__)
                self.state.last_turn_extraction_pending = False
                if self.metrics is not None and callable(getattr(self.metrics, "event", None)):
                    self.metrics.event("verifier_result", latency_ms=0.0, slots_filled=[], route=self.state.route.portal_id, place="none", area="none", ward_ok=False, choices=0, subtype=0, issue_en=None, error=f"loop:{type(exc).__name__}")
            finally:
                if self._queue.empty(): self._idle.set()
