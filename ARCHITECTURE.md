# Architecture

The bot places an **outbound Twilio call** to the clinic's phone agent and bridges that call,
in real time, to the **OpenAI Realtime API** (`gpt-realtime`, the GA speech-to-speech model).
When `caller.py` requests a call, the server (`server.py`) tells Twilio to dial the target and
to open a bidirectional **Media Stream** websocket back to `/media-stream`, passing the chosen
scenario as a stream parameter. Over that websocket Twilio sends the agent's audio as 8 kHz
G.711 µ-law frames and plays back whatever audio we return. The server forwards the incoming
frames to OpenAI as `input_audio_buffer.append` and forwards OpenAI's `response.output_audio.delta`
frames back to Twilio — both sides use the `audio/pcmu` format, so there is **no transcoding**.
OpenAI handles voice activity detection, speech-to-text, the patient persona (a per-scenario
system prompt built in `prompts.py`), and text-to-speech, which keeps latency low and the
conversation natural. The model plays a **patient** with a concrete goal and is told to keep
turns short and human; it waits for the clinic to greet first, and opens the call itself only if
the line stays silent for a few seconds.

Two concerns get explicit handling because they most affect realism and the deliverables.
**Turn-taking / barge-in:** when the agent starts speaking while the patient is mid-sentence,
the server truncates the patient's in-flight response (`conversation.item.truncate`) and clears
Twilio's playback buffer, so the patient yields the floor like a person would. **Recording:** the
server captures both directions itself into one stereo file (left = agent, right = patient). Twilio
streams inbound frames continuously — including silence — so they serve as a master clock: for each
inbound frame the recorder emits one frame on the patient channel too, drawn from a queue of patient
audio or padded with µ-law silence, which keeps the two channels time-aligned without per-frame
timestamps. At hang-up the µ-law is decoded (a small G.711 table, no `audioop`/`numpy`) and written
as a WAV, then converted to mp3 via ffmpeg. Transcripts are assembled in parallel from the model's
own audio-transcript events (patient) and input-transcription events (agent), and written as both
`.txt` and `.json`. A call ends when the patient says goodbye (detected in its transcript) or when a
hard duration cap is reached.

## Components

| File | Responsibility |
|------|----------------|
| `server.py` | FastAPI app. HTTP `/start-call` places the outbound call; websocket `/media-stream` bridges Twilio ↔ OpenAI, handles barge-in, drives recording + transcript, and hangs up. |
| `caller.py` | CLI that triggers calls (one, all, or repeated) and waits for each to finish before the next. |
| `scenarios.py` | The 12 patient personas (goal, details, behavior, and a bug-watch note each). |
| `prompts.py` | Base patient persona + builds the per-scenario system instructions. |
| `recording.py` | Time-aligned stereo capture, µ-law decode, WAV→mp3. |
| `transcript.py` | Two-sided transcript collection → `.txt` + `.json`. |

## Key decisions

- **Speech-to-speech (not STT→LLM→TTS):** lower latency and more natural prosody, which is what
  the agent-under-test will be judged against.
- **µ-law end to end:** Twilio and the Realtime API both speak `audio/pcmu`, so audio is proxied
  without resampling or format conversion.
- **GA Realtime interface:** the beta interface was removed in May 2026; this uses the current
  shape (config nested under `session.audio`, `response.output_audio.delta`, Bearer auth, no beta
  header).
- **Self-contained recording:** capturing both channels in-process avoids depending on Twilio
  recording behaviour with `<Connect><Stream>` and guarantees a local artifact for every call.
- **Scenario as a stream parameter:** one persistent server can run many different calls; the
  persona is selected per call via the Twilio `<Parameter>` on the stream.
