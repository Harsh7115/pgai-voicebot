"""Drives test calls against the running server.

  python caller.py --scenario refill_basic     # one call
  python caller.py --all                        # every scenario once (12 calls)
  python caller.py --all --rounds 2             # run the whole set twice (24 calls)

Each call is placed, then we poll its Twilio status until it ends before starting
the next one (so calls don't overlap and artifacts stay clean).
"""

import os
import sys
import time
import argparse

import requests
from dotenv import load_dotenv
from twilio.rest import Client

from scenarios import SCENARIOS

load_dotenv()
client = Client(os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN"))
PORT = int(os.getenv("PORT", 6060))
BASE = f"http://localhost:{PORT}"
TERMINAL = {"completed", "failed", "busy", "no-answer", "canceled"}


def place(scenario):
    r = requests.get(f"{BASE}/start-call", params={"scenario": scenario}, timeout=30)
    r.raise_for_status()
    sid = r.json()["call_sid"]
    print(f"  call_sid = {sid}")
    return sid


def wait_for(sid, timeout=300):
    start, last = time.time(), None
    while time.time() - start < timeout:
        status = client.calls(sid).fetch().status
        if status != last:
            print(f"  status: {status}")
            last = status
        if status in TERMINAL:
            return status
        time.sleep(3)
    return "timeout"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", help="run a single scenario by name")
    ap.add_argument("--all", action="store_true", help="run every scenario once")
    ap.add_argument("--rounds", type=int, default=1, help="repeat the full set N times (with --all)")
    ap.add_argument("--gap", type=int, default=8, help="seconds between calls")
    args = ap.parse_args()

    if args.scenario:
        names = [args.scenario]
    elif args.all:
        names = list(SCENARIOS.keys()) * args.rounds
    else:
        print("Pick --scenario <name> or --all. Available scenarios:\n")
        for k, v in SCENARIOS.items():
            print(f"  {k:20} {v.get('label', '')}")
        sys.exit(1)

    for i, name in enumerate(names, 1):
        print(f"\n[{i}/{len(names)}] {name}")
        try:
            sid = place(name)
        except Exception as e:
            print(f"  failed to place call: {e}")
            continue
        wait_for(sid)
        if i < len(names):
            time.sleep(args.gap)

    print("\nDone. Recordings in ./recordings, transcripts in ./transcripts")


if __name__ == "__main__":
    main()
