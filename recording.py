"""Records both sides of the call to a single stereo file (left = clinic agent,
right = our patient), then converts it to mp3.

Why this approach: Twilio sends a continuous stream of inbound (agent) frames at
8 kHz, including silence, for the whole call. We treat that as the master clock.
For every inbound frame we add, we pull the same number of bytes of our patient's
audio off a pending queue (padding with silence if the patient isn't talking).
That keeps the two channels time-aligned without needing per-frame timestamps.

No numpy / audioop dependency (audioop was removed in Python 3.13), just a small
G.711 u-law decode table and the stdlib `wave` module + ffmpeg for the mp3.
"""

import os
import wave
import struct
import subprocess


def _build_ulaw_table():
    table = []
    for i in range(256):
        u = ~i & 0xFF
        sign = u & 0x80
        exponent = (u >> 4) & 0x07
        mantissa = u & 0x0F
        sample = ((mantissa << 3) + 0x84) << exponent
        sample -= 0x84
        table.append(-sample if sign else sample)
    return table


ULAW_DECODE = _build_ulaw_table()
ULAW_SILENCE = 0xFF  # decodes to ~0


class CallRecorder:
    def __init__(self):
        self.agent = bytearray()      # inbound: the clinic agent
        self.patient = bytearray()    # outbound: our bot, kept time-aligned to `agent`
        self._pending = bytearray()   # patient audio not yet placed on the timeline

    def add_agent_frame(self, ulaw_bytes: bytes):
        """One inbound Twilio frame. Advances the shared timeline by len(frame)."""
        self.agent.extend(ulaw_bytes)
        n = len(ulaw_bytes)
        take = bytes(self._pending[:n])
        del self._pending[:n]
        if len(take) < n:
            take += bytes([ULAW_SILENCE]) * (n - len(take))
        self.patient.extend(take)

    def add_patient_audio(self, ulaw_bytes: bytes):
        """Patient audio chunk we're about to send to Twilio."""
        self._pending.extend(ulaw_bytes)

    def flush_patient(self):
        """On barge-in we tell Twilio to drop buffered audio; drop it here too so
        the recording matches what was actually heard."""
        self._pending.clear()

    def save(self, path_no_ext: str):
        n = min(len(self.agent), len(self.patient))
        if n == 0:
            return None

        frames = bytearray()
        a, p = self.agent, self.patient
        for i in range(n):
            frames += struct.pack("<hh", ULAW_DECODE[a[i]], ULAW_DECODE[p[i]])

        wav_path = path_no_ext + ".wav"
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(bytes(frames))

        mp3_path = path_no_ext + ".mp3"
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", wav_path,
                 "-codec:a", "libmp3lame", "-qscale:a", "2", mp3_path],
                check=True,
            )
            os.remove(wav_path)
            return mp3_path
        except (subprocess.CalledProcessError, FileNotFoundError):
            # ffmpeg missing — keep the WAV so we never lose the recording
            print("  (ffmpeg not found; saved .wav instead of .mp3 — install ffmpeg for mp3)")
            return wav_path
