# NammaKural (நம்ம குரல்)

A Tamil-first civic voice agent. A citizen speaks once, in Tamil, Tanglish or English. The agent finds the right office and ward from a landmark and reads the complaint back in Tamil. Once the citizen confirms twice, in their own words, it hands over a filing that is ready to send through the official public channel. The citizen fills in no form.

**Case study:** [NammaKural, from idea to finale](https://abishek.pro/writing/nammakural-idea-to-finale/). The hosted demo was switched off after the 13 December 2026 finale.

Lines it never crosses:
- Nothing is sent before the read-back and two spoken confirmations.
- A live hazard gets 1912 or 112 first.
- No logins, OTPs or CAPTCHAs on anyone's behalf.
- Nothing about the caller is stored before consent.

See `PROJECT-BRIEF.md` for the full brief.

## Stack
- **Voice:** LiveKit Agents 1.9 (worker `civic-grievance`), Sarvam speech-to-text and text-to-speech, Silero voice activity detection, LiveKit noise cancellation.
- **API:** FastAPI and uvicorn (`api.py`), which serves the call page in `web/`.
- **Logic:** `core/` (call flow, safety, routing) and `primitives/`, configured by the YAML and JSON files in `data/` (Tamil Nadu districts, local bodies, Chennai wards and landmarks).
- **Deploy:** Docker Compose (`docker-compose.yml`) on one VM, behind Caddy.
- **Tests:** pytest. Unit, behaviour, replay and static guardrail checks are in `tests/`; `harness/` holds a scripted call.

## Run the tests
```
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install uv && uv pip install -r pyproject.toml --extra dev
python -m pytest -q
```
Live API tests are opt-in: set `NK_RUN_INTEGRATION=1`.

To run the agent you need your own LiveKit and Sarvam keys in a local `.env` file. This repository contains no keys.

This repository is a single-commit snapshot of the finale build.
