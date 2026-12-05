"""Protocol PI, diagnostic of the P2 'RemoteDisconnected' failures (not a P2 measurement; run on the board).
Hypothesis under test: the Hardhat HTTP server uses Node's default keep-alive (5 s). A client that reuses a persistent
connection after ~5 s of idleness races with the server closing it and gets RemoteDisconnected. If true, failures are
concentrated at idle gaps close to 5 s and absent far from it.
Each (gap, k) thread owns one web3 session (per-thread session cache): call, idle `gap` s, call again on the same
connection. Only the second call can show the race. One JSON line per failure plus a summary table on stdout.
Usage: keepalive_gap_probe.py --url http://HOST:PORT --gaps 1,3,4.5,... --sessions 10 --reps 8 --out FILE"""
import argparse, json, threading, time
from web3 import Web3

ap = argparse.ArgumentParser()
ap.add_argument("--url", required=True)
ap.add_argument("--gaps", default="1,3,4.5,4.8,4.9,4.95,5.0,5.05,5.1,5.2,5.5,7")
ap.add_argument("--sessions", type=int, default=10)
ap.add_argument("--reps", type=int, default=8)
ap.add_argument("--out", required=True)
a = ap.parse_args()
gaps = [float(x) for x in a.gaps.split(",")]
lock = threading.Lock()
rows = []   # (gap, ok, exc, idle_ms_client_side)


def worker(gap):
    w3 = Web3(Web3.HTTPProvider(a.url, request_kwargs={"timeout": 60}))
    for _ in range(a.reps):
        try:
            w3.eth.block_number            # opens or reuses the connection, leaves it idle in the pool
        except Exception as exc:           # warm-up failure: not counted, reported separately
            with lock:
                rows.append((gap, None, type(exc).__name__, None))
            continue
        t0 = time.perf_counter()
        time.sleep(gap)
        idle = (time.perf_counter() - t0) * 1000
        try:
            w3.eth.block_number
            res = (gap, True, "", idle)
        except Exception as exc:
            res = (gap, False, type(exc).__name__ + ": " + str(exc)[:80], idle)
        with lock:
            rows.append(res)


ts = [threading.Thread(target=worker, args=(g,)) for g in gaps for _ in range(a.sessions)]
t0 = time.time()
for t in ts:
    t.start()
for t in ts:
    t.join()
summary = []
for g in gaps:
    r = [x for x in rows if x[0] == g and x[1] is not None]
    summary.append({"gap_s": g, "n": len(r), "failed": sum(1 for x in r if not x[1]),
                    "errors": sorted({x[2] for x in r if not x[1]})})
json.dump({"url": a.url, "sessions": a.sessions, "reps": a.reps, "elapsed_s": time.time() - t0,
           "summary": summary, "rows": rows}, open(a.out, "w"))
for s in summary:
    print("gap %5.2f s  n=%3d  failed=%3d  %s" % (s["gap_s"], s["n"], s["failed"], s["errors"]))
