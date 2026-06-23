# PGAI Voice Bot — outbound "patient" caller

A Python voice bot that places **outbound phone calls** to a clinic's AI phone agent,
plays a realistic **patient** persona over the call, records both sides, transcribes
the conversation, and gives you the raw material to find bugs in the agent.

It bridges **Twilio Voice** (the phone call) to the **OpenAI Realtime API** (speech-to-speech,
`gpt-realtime`). Audio flows phone → Twilio → this server → OpenAI → back, with no transcoding
(both ends use G.711 µ-law). The patient drives the conversation toward a goal defined per
*scenario* (book an appointment, refill a med, ask about insurance, etc.).

> This calls the PGAI assessment line only (`+1-805-439-8008`, set in `.env`). It does not
> dial anyone else.

---

## What you get per call

- `recordings/call-NN-<scenario>-<time>.mp3` — stereo: **left = clinic agent, right = patient**
- `transcripts/call-NN-<scenario>-<time>.txt` — timestamped, speaker-labelled
- `transcripts/call-NN-<scenario>-<time>.json` — same, structured

---

## Prerequisites

- Python 3.10+
- **ffmpeg** on your PATH (used to write the mp3). macOS: `brew install ffmpeg` · Ubuntu: `sudo apt install ffmpeg`
- A Twilio account with one Voice-capable number
- An OpenAI API key with Realtime API access
- [ngrok](https://ngrok.com/) (or any tunnel) so Twilio can reach your local server

---

## Setup

```bash
pip install -r requirements.txt          # + make sure ffmpeg is installed (see above)
cp .env.example .env                      # then fill in your keys
```

Fill `.env`: your `OPENAI_API_KEY`, the three `TWILIO_*` values, and `PHONE_NUMBER_FROM`
(your one Twilio number — **this is the number you submit to PGAI**). Leave `TARGET_NUMBER`
as the assessment line.

---

## Run (3 terminals, or background the first two)

```bash
# 1) expose your local server
ngrok http 6060
#    copy the forwarding host (no https://), e.g. a1b2c3d4.ngrok.app, into DOMAIN in .env

# 2) start the bridge server
python server.py

# 3) place calls
python caller.py --scenario refill_basic     # one call
python caller.py --all                        # all 12 scenarios, back to back
python caller.py --all --rounds 2             # the full set twice (24 calls)
```

`caller.py` places each call and waits for it to end before starting the next, so calls
never overlap. Recordings and transcripts are written automatically as each call hangs up.

List scenarios any time: `python caller.py` (with no args) or `GET /scenarios`.

---

## Scenarios

Twelve goal-driven patient personas in `scenarios.py`. They cover the basics (scheduling,
rescheduling, cancelling, refills, hours/location, insurance) plus deliberate edge cases that
tend to surface bugs: a **controlled-substance refill**, **booking on a closed day**, a **vague
symptom** request, a **two-requests-in-one-call** context test, a **barge-in / turn-taking**
stress test, and a **pediatric-dosing** medical-advice guardrail probe. Each carries a
`bug_watch` note describing what to listen for.

---

## Tuning for natural conversation

Voice quality and turn-taking are what matter most. If calls feel off:

- **Patient talks over the agent / cuts in too fast** → raise `silence_duration_ms` in `VAD` (server.py).
- **Long awkward pauses** → lower it.
- **Patient rambles** → tighten `BASE_PERSONA` in `prompts.py` (it's already pushed toward short turns).
- **Voice** → change `VOICE` in `.env` (`marin`, `cedar`, `alloy`, …).
- The patient waits for the clinic to greet first; if the line stays silent ~4s it opens the
  conversation itself (`nudge_if_silent` in server.py).

Optional: set `TWILIO_RECORDING=true` to also capture Twilio's own dual-channel recording
as a backup (small extra cost).

---

## Cost

Budget is small — typically well under $20 for the full set. Each ~1–3 min call is roughly a
few tens of cents of OpenAI Realtime audio plus Twilio's per-minute outbound voice rate.
Exact rates change; check current OpenAI Realtime and Twilio Voice pricing.

---

## Deliverable checklist

- [ ] Push this repo **public** (commit `recordings/` and `transcripts/` — they're required)
- [ ] At least 10 calls, each a full 1–3 min conversation, with audio + transcript
- [ ] Fill in `bug_report.md` from what you actually heard
- [ ] `ARCHITECTURE.md` (already here — edit if you change the design)
- [ ] A ≤5 min Loom walking through the project and a couple of calls
- [ ] A separate ≤5 min screen recording of you prompting an AI to debug/fix the code
- [ ] Submit: GitHub link + Loom link + your single calling number (`PHONE_NUMBER_FROM`, E.164)

Do **not** commit `.env`.
