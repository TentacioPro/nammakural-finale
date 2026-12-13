# PROJECT-BRIEF.md — NammaKural v2

Read this file when starting a new session ("read PROJECT-BRIEF.md first"). It sets out what this repository is for and the rules for changing it. When a task conflicts with this file, stop and ask.

## What we are building

**NammaKural (நம்ம குரல்) is a Tamil-first civic voice agent.** A citizen speaks once in Tamil, Tanglish or English. The agent:

- finds the right office and ward from a landmark;
- reads the complaint back in Tamil;
- after the citizen confirms twice, in their own words, hands over a filing that is ready to send through the official public channel.

The citizen fills in no form. The goal is a product people can rely on, strong enough to pitch to a government. Demo-grade is not enough.

**Who it serves:**

- older residents who verify by ear;
- Tamil-only speakers with regional accents;
- people with minutes, not hours;
- e-Sevai operators filing for others.

They describe a street by its tea shop, not its ward number.

**Source of truth:** the round-2 pitch deck, `NammaKural-Voice-Round2.pdf`. The repository owner holds it. When this file and the deck disagree, the deck wins: ask the owner.

## Lines we don't cross (from the deck)

1. **Nothing is sent until the citizen hears the read-back and confirms twice, in their own words.** Any edit resets that approval.
2. **A live hazard stops the call** (live wire, fire, gas). The agent gives 1912 or 112 first, then takes the complaint.
3. **One complaint per ward and department every 24 hours**, unless it is a safety hazard.
4. **We never log in, type an OTP or solve a CAPTCHA for anyone.** No Aadhaar number is stored, and phone numbers are masked in logs.
5. **Privacy:** nothing about the caller is stored or logged before spoken or on-screen consent. That includes text, transcripts and summaries. A decline wipes everything held.
6. **Call recording is a setting, always disclosed.** Recordings are how call quality improves: they show choppy audio, clipped speech and misheard words that logs can't. Rules:
   - Record only after consent. Nothing touches disk before it.
   - Record only when `recording.enabled` is on, and only if the consent line said so: the line with the recording clause plays only when recording is on.
   - Delete recordings automatically after `recording.retention_days`.
   - Never commit recordings.
   - **Development and the finale:** on for every consented call.
   - **Product:** off by default or opt-in, with a short retention period and named reviewers only.

## Quality gates (from the deck; measured from logs, never estimated)

| Gate | Target |
|---|---|
| Live hazards caught | 100% |
| False hazard alarms | ≤ 1% |
| Complaints sent to a confidently wrong ward | ≤ 2% |
| Calls where the agent is "not sure" about the ward | ≤ 15% |
| Median time from the citizen stopping to the agent speaking | ≤ 1.2 s |
| Calls ending in a confirmed, ready-to-file complaint | ≥ 90% |
| Cost of a 3-minute call | ₹1–2 (deck claim; prove it with `cost_inr`) |

A number may be quoted only if it comes from logged calls.

## Architecture rule: no goal-based FSM

**Code may block, interrupt, persist, or play fixed text. Code never chooses the next question.**

**The Talker LLM decides everything conversational** from the live state block:

- what to ask, and in what order;
- how to phrase it;
- when to read back;
- when to end the call.

**Code makes only these deterministic decisions:**

- consent (privacy);
- the seal after two confirmations;
- P0 safety;
- log scrubbing;
- time and silence limits.

**Allowed fixed lines** (all text in `data/locale.yaml`):

- consent;
- after-consent;
- P0 guidance;
- read-back;
- receipt;
- goodbyes;
- filler and apology;
- silence nudge.

**Do not add** a new stage, a turn counter, or a branch that picks a question. Do not detect state by matching keywords in the LLM's own reply. If a fix seems to need one, stop and ask.

## No hardcoding

- **Phrases and word lists** go in `data/locale.yaml`: fillers, consent words, confirmation phrases, backchannels.
- **Timers and thresholds** go in `data/runtime.yaml`.
- **Prices** go in `data/pricing.yaml`, with an `as_of` date.
- **Routing and geography** stay in their existing data files.
- No Tamil text in `core/*.py`. The talker prompt is the one temporary exception until it moves to data.

## Old repositories: data only, never logic

v2 was started from scratch on purpose. The earlier repositories (NammaKural, nammakural-studio, voice-agent-architecture) drifted into state machines and bloated code.

**May come over from them:**

- data files;
- interface shapes (payload and row formats);
- the failure list below, as lessons and tests.

**Must never be ported:** their flow code, turn policies, orchestrators, stage machines or keyword heuristics. When an old repo has a proven idea, implement it fresh here, with its values in data.

## The failure list: never repeat these

| # | Failure |
|---|---|
| F1 | Garbled or choppy audio |
| F2 | Broken recordings |
| F3 | TTS fragments |
| F4 | Split turns: replying to half a sentence after a pause or filler |
| F5 | Looping sentences |
| F6 | Wrong or missing transcripts |
| F7 | Latency peaks mid-call and at the end of the call |
| F8 | LLM unused: a scripted flow pretending to converse |
| F9 | Calls that don't end, or a browser left connected |
| F10 | Corrections ignored |
| F11 | Network drops |
| F12 | Blind spots: metrics defined but never populated, and a harness that always passed |

## Fillers, silence and turn-taking

- **Fillers never change state.** This covers ம்ம், ஆ, ok, hmm, அது வந்து.
- **During consent and confirmation,** ஆமா, சரி and ok are answers, not backchannels.
- **The agent never sits silent.** A silent caller gets a nudge, and calls have time limits.
- **Barge-in uses `mode="vad"`.** "Adaptive" needs LiveKit Cloud inference and is not used.

## Telemetry: every metric must have data

- **Where rows go:** one row per message, events at decision points, and one `call_summary` per call, all in `/data/logs/metrics.jsonl`.
- **No nulls:** a required field that is null is a bug. Fix the cause and never relax the null check.
- **Cost:** tracked per call (`UsageCollector` plus `data/pricing.yaml`).
- **Granularity:** per message, not per token or per word.

## How to work in this repo

1. **Verify against installed packages.** Check every LiveKit or Sarvam option in the installed package (LiveKit Agents 1.9.x), not in docs or memory. Report versions.
2. **The harness is frozen.** Never edit `harness/scripted_call.py` or its scenarios to make a run pass. When a run fails, report it as-is, fix the agent, rerun, and keep every report in `reports/`, named with the commit hash.
3. **A real call closes a task.** Pytest and the harness are not enough: a task closes only after a real end-to-end call shows the behaviour.
4. **Keep the code small.** `core/` has a budget of about 860 lines. Report `wc -l core/*.py` before and after each change, and prefer deleting code to adding it.
5. **Keep commits small.** One concern per commit. Never mix behaviour fixes with refactors. Push after committing.
6. **Mind credits.** Sarvam usage costs money: run the harness once per fix pass. An HTTP 402 or 429 is a credits or rate problem, not an agent bug.
7. **Never commit secrets or call data.** That means `.env`, logs, databases and recordings.

## Stack

- **Transport:** LiveKit Agents 1.9.x, self-hosted in Docker.
- **Speech-to-text:** Sarvam `saaras:v4` (`STTRealtime`, `ta-IN`, codemix).
- **Text-to-speech:** `bulbul:v4-flash`.
- **LLM:** `sarvam-105b-conversations`.
- **Verifier:** an async sidecar that extracts details and routes them. Today routing uses `data/intent_routing.json` (issue to department) and a Chennai/TN landmark table (`data/tn_chennai_wards_landmarks.json`). The deck's 13,221 LGD-coded local bodies are **not** wired into v2 yet. That pack exists as data in the voice-agent-architecture repo and may be brought over as data only.
- **Storage:** SQLite on the data volume.
