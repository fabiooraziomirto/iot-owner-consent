"""Protocol PI amendment A1: validation of the harness-v2 session (make_session) on the idle gap that broke v1 (5.96 s).
Same structure as keepalive_gap_probe.py; reports failures and counted retries. Not a P2 measurement."""
import argparse, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from board_parallel_v2 import make_session, _CountedRetry
from web3 import Web3
ap = argparse.ArgumentParser(); ap.add_argument("--url", required=True); ap.add_argument("--gap", type=float, default=5.96)
ap.add_argument("--sessions", type=int, default=20); ap.add_argument("--reps", type=int, default=6); ap.add_argument("--v1", action="store_true")
a = ap.parse_args(); fails = []; n = [0]; lk = threading.Lock()
def w():
    w3 = Web3(Web3.HTTPProvider(a.url, request_kwargs={"timeout": 60}, **({} if a.v1 else {"session": make_session()})))
    for _ in range(a.reps):
        w3.eth.block_number; time.sleep(a.gap)
        try: w3.eth.block_number; ok = True
        except Exception as e: ok = False; 
        with lk:
            n[0] += 1
            if not ok: fails.append(1)
ts = [threading.Thread(target=w) for _ in range(a.sessions)]
[t.start() for t in ts]; [t.join() for t in ts]
print("harness", "v1-session" if a.v1 else "v2-session", "gap", a.gap, "n", n[0], "failed", len(fails), "counted_retries", _CountedRetry.count)
