"""Experimental relay for board-signed consent grants (separate component, not the S4T relayer).

Assumption: the board signature authenticates the grant content, so no domain attestor is
involved. Reads GrantPublished on the source chain, imports into the provider-side store.
Persistent outbox + checkpoint (atomic writes); each message is attempted independently;
a revert 'Stale grant version' is terminal (replay/reorder), anything else is retried.
Usage: grant_relay.py SRC_RPC DST_RPC PUBLISHER STORE ABI_DIR STATE_DIR GAS_PAYER [POLL_S] [seq|pipe]
Mode seq (default, original): one import at a time, each awaited to its receipt (drain rate ~1/confirmation time).
Mode pipe (WS3): submit every pending import first, then await the receipts (drain bounded by block capacity).
"""
import json, os, sys, time
from web3 import Web3

# Reverts that can never succeed on retry (replay/reorder, or a grant not addressed to this store/provider).
PERMANENT = ("Stale grant version", "Not addressed to this provider", "Wrong destination binding", "Empty prefix", "Invalid board signature")

def atomic_write(path, obj):
    tmp = path + ".tmp"; open(tmp, "w").write(json.dumps(obj)); os.replace(tmp, path)

def load(path, default):
    try: return json.load(open(path))
    except FileNotFoundError: return default

def main(src_rpc, dst_rpc, pub_addr, store_addr, abi_dir, state, payer, poll=1.0, mode="seq"):
    ws, wd = Web3(Web3.HTTPProvider(src_rpc)), Web3(Web3.HTTPProvider(dst_rpc))
    abi = lambda n, c: json.load(open(f"{abi_dir}/contracts/eval/{n}.sol/{c}.json"))["abi"]
    pub = ws.eth.contract(address=pub_addr, abi=abi("LeaseConsentGrant", "ConsentPublisher"))
    store = wd.eth.contract(address=store_addr, abi=abi("LeaseConsentGrant", "ReplicatedConsentStore"))
    ck_path, ob_path = f"{state}/checkpoint.json", f"{state}/outbox.json"
    ck = load(ck_path, {"block": 0}); outbox = load(ob_path, [])
    log = open(f"{state}/relay.log", "a")
    def say(**k): log.write(json.dumps({"t": time.time(), **k}) + "\n"); log.flush()
    while True:
        head = ws.eth.block_number
        if head > ck["block"]:
            for ev in pub.events.GrantPublished().get_logs(from_block=ck["block"] + 1, to_block=head):
                g = ev["args"]["grant"]
                outbox.append({"id": f'{ev["blockNumber"]}-{ev["logIndex"]}', "grant": dict(g), "v": ev["args"]["v"],
                               "r": "0x" + bytes(ev["args"]["r"]).hex(), "s": "0x" + bytes(ev["args"]["s"]).hex()})
            ck["block"] = head; atomic_write(ob_path, outbox); atomic_write(ck_path, ck)
        keep = []
        def fail(m, e):
            msg = str(e)
            perm = [x for x in PERMANENT if x in msg]
            if perm: say(ev="terminal", id=m["id"], err=perm[0])
            else: say(ev="retry", id=m["id"], err=msg[:200]); keep.append(m)
        if mode == "pipe":
            sent = []
            for m in outbox:
                try: sent.append((m, store.functions.importGrant(m["grant"], m["v"], m["r"], m["s"]).transact({"from": payer})))
                except Exception as e: fail(m, e)
            if sent: say(ev="submitted", n=len(sent))
            for m, h in sent:
                try:
                    rc = wd.eth.wait_for_transaction_receipt(h, timeout=600)
                    if rc.status != 1: raise RuntimeError("reverted at mining")
                    say(ev="imported", id=m["id"], version=m["grant"]["version"], active=m["grant"]["active"])
                except Exception as e: fail(m, e)
        else:
            for m in outbox:
                try:
                    h = store.functions.importGrant(m["grant"], m["v"], m["r"], m["s"]).transact({"from": payer})
                    rc = wd.eth.wait_for_transaction_receipt(h)
                    if rc.status != 1: raise RuntimeError("reverted at mining")
                    say(ev="imported", id=m["id"], version=m["grant"]["version"], active=m["grant"]["active"])
                except Exception as e: fail(m, e)
        if len(keep) != len(outbox) or keep:
            outbox = keep; atomic_write(ob_path, outbox)
        time.sleep(poll)

if __name__ == "__main__":
    a = sys.argv[1:]
    main(*a[:7], poll=float(a[7]) if len(a) > 7 else 1.0, mode=a[8] if len(a) > 8 else "seq")
