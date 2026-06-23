"""Collects the two-sided transcript from the Realtime API events and writes a
human-readable .txt plus a structured .json per call.

Speaker mapping (important): OpenAI is playing OUR patient, so the model's own
speech transcript is the PATIENT, and the transcribed input audio is the AGENT.
"""

import json
import time


class Transcript:
    def __init__(self, scenario_name: str):
        self.scenario = scenario_name
        self.turns = []          # {"t": secs, "speaker": "AGENT"|"PATIENT", "text": str}
        self._t0 = time.monotonic()

    def add(self, speaker: str, text: str):
        text = (text or "").strip()
        if not text:
            return
        self.turns.append({
            "t": round(time.monotonic() - self._t0, 1),
            "speaker": speaker,
            "text": text,
        })

    def save(self, path_no_ext: str):
        ordered = sorted(self.turns, key=lambda x: x["t"])

        txt_path = path_no_ext + ".txt"
        with open(txt_path, "w") as f:
            f.write(f"Scenario: {self.scenario}\n")
            f.write("=" * 60 + "\n\n")
            for turn in ordered:
                mm, ss = int(turn["t"] // 60), int(turn["t"] % 60)
                f.write(f"[{mm:02d}:{ss:02d}] {turn['speaker']}: {turn['text']}\n\n")

        with open(path_no_ext + ".json", "w") as f:
            json.dump({"scenario": self.scenario, "turns": ordered}, f, indent=2)

        return txt_path
