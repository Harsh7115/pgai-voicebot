# FastAPI server
"""Twilio Voice <-> OpenAI Realtime API bridge for an outbound "patient" caller.

Flow:
  caller.py -> GET /start-call?scenario=X
            -> we place an outbound Twilio call whose TwiML is
               <Connect><Stream url="wss://DOMAIN/media-stream"> with the scenario
               passed as a <Parameter>.
  Twilio answers -> opens a websocket to /media-stream and streams 8kHz u-law audio.
  We bridge that audio to the OpenAI Realtime API (GA, model `gpt-realtime`), which
  plays the patient persona for the chosen scenario. Audio is proxied both ways;
  we also record both channels and build a transcript, and hang up when the patient
  says goodbye (or after a hard time cap).

Uses the GA Realtime interface (the beta interface was removed 2026-05-12):
  - connect to wss://api.openai.com/v1/realtime?model=gpt-realtime (Bearer auth, no beta header)
  - session config nested under session.audio.{input,output}
  - telephony audio format {"type": "audio/pcmu"} (G.711 u-law, no transcoding needed)
  - output audio arrives as `response.output_audio.delta`
"""

import os
import re
import json
import glob
import base64
import asyncio
from datetime import datetime

import uvicorn
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, Query
from fastapi.responses import JSONResponse
from fastapi.websockets import WebSocketDisconnect
from twilio.rest import Client

from scenarios import SCENARIOS
from prompts import build_instructions
from recording import CallRecorder
from transcript import Transcript

load_dotenv()

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
PHONE_NUMBER_FROM = os.getenv("PHONE_NUMBER_FROM")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
TARGET_NUMBER = os.getenv("TARGET_NUMBER", "+18054398008")  # PGAI assessment line
DOMAIN = re.sub(r"(^\w+:|^)\/\/|\/+$", "", os.getenv("DOMAIN", ""))  # strip scheme/trailing slash
PORT = int(os.getenv("PORT", 6060))
VOICE = os.getenv("VOICE", "marin")
MAX_CALL_SECONDS = int(os.getenv("MAX_CALL_SECONDS", 240))
RECORD_VIA_TWILIO = os.getenv("TWILIO_RECORDING", "false").lower() == "true"

REC_DIR, TRANSCRIPT_DIR = "recordings", "transcripts"
os.makedirs(REC_DIR, exist_ok=True)
os.makedirs(TRANSCRIPT_DIR, exist_ok=True)

if not (TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and PHONE_NUMBER_FROM and OPENAI_API_KEY):
    raise ValueError("Missing required env vars. Copy .env.example to .env and fill it in.")

client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
app = FastAPI()

FAREWELL_HINTS = ("bye", "goodbye", "have a good", "take care", "have a great")
VAD = {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300,
       "silence_duration_ms": 600, "create_response": True}

REALTIME_URL = "wss://api.openai.com/v1/realtime?model=gpt-realtime"

# Events worth seeing in the console while you iterate.
LOG_EVENTS = {"error", "session.created", "session.updated",
              "input_audio_buffer.speech_started", "response.done"}


# ---------- HTTP control plane ----------

@app.get("/")
def health():
    return {"status": "ok", "target": TARGET_NUMBER, "scenarios": list(SCENARIOS.keys())}


@app.get("/scenarios")
def list_scenarios():
    return {k: v.get("label", "") for k, v in SCENARIOS.items()}


@app.get("/start-call")
def start_call(scenario: str = Query(...)):
    if scenario not in SCENARIOS:
        return JSONResponse(400, {"error": f"unknown scenario '{scenario}'",
                                  "available": list(SCENARIOS.keys())})
    if not DOMAIN:
        return JSONResponse(500, {"error": "DOMAIN not set in .env (your ngrok host)"})

    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Response><Connect>'
        f'<Stream url="wss://{DOMAIN}/media-stream">'
        f'<Parameter name="scenario" value="{scenario}"/>'
        '</Stream></Connect></Response>'
    )
    kwargs = dict(from_=PHONE_NUMBER_FROM, to=TARGET_NUMBER, twiml=twiml)
    if RECORD_VIA_TWILIO:
        kwargs.update(record=True, recording_channels="dual")

    call = client.calls.create(**kwargs)
    print(f"[call] scenario={scenario} sid={call.sid} -> {TARGET_NUMBER}")
    return {"call_sid": call.sid, "scenario": scenario}


# ---------- session helpers ----------

def _next_call_index():
    return len(glob.glob(os.path.join(TRANSCRIPT_DIR, "*.txt"))) + 1


async def _initialize_session(openai_ws, instructions):
    await openai_ws.send(json.dumps({
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": "gpt-realtime",
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcmu"},
                    "turn_detection": VAD,
                    "transcription": {"model": "whisper-1"},
                },
                "output": {
                    "format": {"type": "audio/pcmu"},
                    "voice": VOICE,
                },
            },
            "instructions": instructions,
        },
    }))


# ---------- the bridge ----------

@app.websocket("/media-stream")
async def media_stream(websocket: WebSocket):
    await websocket.accept()

    state = {
        "stream_sid": None,
        "call_sid": None,
        "scenario": "unknown",
        "transcript": None,
        "latest_media_ts": 0,        # ms, from Twilio inbound frames
        "response_start_ts": None,   # flag: True once first audio delta sent this turn
        "response_audio_bytes": 0,   # total outbound bytes sent in current response
        "last_item": None,           # current assistant item id (for truncation)
        "marks": [],                 # list[int] — bytes per unacknowledged outbound chunk
        "agent_spoke": False,
        "hanging_up": False,
    }
    recorder = CallRecorder()

    async with websockets.connect(
        REALTIME_URL,
        additional_headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
    ) as openai_ws:

        async def hang_up(reason):
            if state["hanging_up"] or not state["call_sid"]:
                return
            state["hanging_up"] = True
            print(f"[call] hanging up ({reason})")
            try:
                client.calls(state["call_sid"]).update(status="completed")
            except Exception as e:
                print(f"[call] hangup error: {e}")

        async def delayed_hangup():
            await asyncio.sleep(4.0)   # let the agent say its goodbye / audio flush
            await hang_up("patient said goodbye")

        async def max_duration_guard():
            await asyncio.sleep(MAX_CALL_SECONDS)
            await hang_up("max duration")

        async def nudge_if_silent():
            # If the clinic line doesn't greet first, have the patient open the call.
            await asyncio.sleep(4.0)
            if not state["agent_spoke"] and openai_ws.state.name == "OPEN":
                await openai_ws.send(json.dumps({"type": "response.create"}))

        async def handle_barge_in():
            if not (state["last_item"] and state["response_audio_bytes"] > 0):
                return
            try:
                await websocket.send_json({"event": "clear", "streamSid": state["stream_sid"]})
            except Exception:
                pass

            # Bytes still in Twilio's playback buffer = sum of unacknowledged mark sizes.
            # Bytes confirmed played = total sent minus buffered.
            # G.711 u-law @ 8 kHz: 8 bytes = 1 ms.
            buffered_bytes = sum(state["marks"])
            played_bytes   = state["response_audio_bytes"] - buffered_bytes
            audio_end_ms   = max(0, played_bytes // 8)

            try:
                await openai_ws.send(json.dumps({
                    "type": "conversation.item.truncate",
                    "item_id": state["last_item"],
                    "content_index": 0,
                    "audio_end_ms": audio_end_ms,
                }))
            except Exception as e:
                print(f"[barge-in] truncate failed: {e}")

            recorder.flush_patient()
            state["marks"].clear()
            state["last_item"] = None
            state["response_start_ts"] = None
            state["response_audio_bytes"] = 0

        async def from_twilio():
            try:
                async for message in websocket.iter_text():
                    data = json.loads(message)
                    ev = data.get("event")

                    if ev == "media":
                        state["latest_media_ts"] = int(data["media"]["timestamp"])
                        payload = data["media"]["payload"]
                        recorder.add_agent_frame(base64.b64decode(payload))
                        if openai_ws.state.name == "OPEN":
                            await openai_ws.send(json.dumps({
                                "type": "input_audio_buffer.append",
                                "audio": payload,
                            }))

                    elif ev == "start":
                        state["stream_sid"] = data["start"]["streamSid"]
                        state["call_sid"] = data["start"].get("callSid")
                        params = data["start"].get("customParameters") or {}
                        name = params.get("scenario", "unknown")
                        state["scenario"] = name
                        state["transcript"] = Transcript(name)
                        scenario = SCENARIOS.get(name)
                        instructions = (build_instructions(scenario) if scenario
                                        else "You are a patient calling a clinic.")
                        await _initialize_session(openai_ws, instructions)
                        print(f"[stream] started sid={state['stream_sid']} scenario={name}")
                        asyncio.create_task(nudge_if_silent())
                        asyncio.create_task(max_duration_guard())

                    elif ev == "mark":
                        if state["marks"]:
                            state["marks"].pop(0)

                    elif ev == "stop":
                        break
            except WebSocketDisconnect:
                print("[stream] twilio disconnected")

        async def from_openai():
            try:
                async for raw in openai_ws:
                    resp = json.loads(raw)
                    t = resp.get("type", "")
                    if t in LOG_EVENTS:
                        print(f"[openai] {t}")

                    if t == "response.output_audio.delta" and resp.get("delta"):
                        chunk = base64.b64decode(resp["delta"])
                        recorder.add_patient_audio(chunk)
                        state["response_audio_bytes"] += len(chunk)
                        await websocket.send_json({
                            "event": "media",
                            "streamSid": state["stream_sid"],
                            "media": {"payload": resp["delta"]},
                        })
                        if state["response_start_ts"] is None:
                            state["response_start_ts"] = True
                        if resp.get("item_id"):
                            state["last_item"] = resp["item_id"]
                        await websocket.send_json({
                            "event": "mark",
                            "streamSid": state["stream_sid"],
                            "mark": {"name": "part"},
                        })
                        state["marks"].append(len(chunk))

                    elif t == "input_audio_buffer.speech_started":
                        state["agent_spoke"] = True
                        await handle_barge_in()

                    elif t == "response.output_audio_transcript.done":
                        if state["transcript"]:
                            text = resp.get("transcript", "")
                            state["transcript"].add("PATIENT", text)
                            if any(h in text.lower() for h in FAREWELL_HINTS):
                                asyncio.create_task(delayed_hangup())

                    elif t == "conversation.item.input_audio_transcription.completed":
                        state["agent_spoke"] = True
                        if state["transcript"]:
                            state["transcript"].add("AGENT", resp.get("transcript", ""))

                    elif t == "error":
                        print(f"[openai] error payload: {resp}")
            except Exception as e:
                print(f"[openai] stream ended: {e}")

        try:
            await asyncio.gather(from_twilio(), from_openai(), return_exceptions=True)
        finally:
            idx = _next_call_index()
            stamp = datetime.now().strftime("%H%M%S-%f")
            base = f"call-{idx:02d}-{state['scenario']}-{stamp}"
            try:
                if state["transcript"]:
                    print(f"[save] transcript -> {state['transcript'].save(os.path.join(TRANSCRIPT_DIR, base))}")
            except Exception as e:
                print(f"[save] transcript FAILED: {e}")
            try:
                rpath = recorder.save(os.path.join(REC_DIR, base))
                print(f"[save] recording  -> {rpath}" if rpath else "[save] no audio captured")
            except Exception as e:
                print(f"[save] recording FAILED: {e}")


if __name__ == "__main__":
    print(f"Server on :{PORT} | from {PHONE_NUMBER_FROM} -> {TARGET_NUMBER} | voice={VOICE}")
    if not DOMAIN:
        print("WARNING: DOMAIN is empty. Start ngrok and set DOMAIN in .env before placing calls.")
    uvicorn.run(app, host="0.0.0.0", port=PORT)
