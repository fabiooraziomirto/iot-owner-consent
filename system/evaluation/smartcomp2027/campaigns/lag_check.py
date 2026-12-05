"""Chain-anchored timing validation for revocation records.
 - safety sanity: no lease admitted by the local arm is mined after its device's withdrawal block was observed;
   no lease admitted by the replicated arm is mined after its device's withdrawal import was observed
 - reports the stale window (withdrawal block at source -> import block at provider) and late-admitted counts"""
import glob, json, sys, collections, statistics as st
agg = collections.defaultdict(lambda: collections.Counter()); win = collections.defaultdict(list)
for f in glob.glob(sys.argv[1] + "/*/rep*/record.json"):
    r = json.load(open(f)); c = r["cfg"]; key = (c["O"], c["B"], c["R"], c["K"], c["mining"])
    if r["status"] != "ok": agg[key]["not_ok"] += 1; continue
    tr, ti = r["t_rev"], r.get("t_import_block", {})
    for q in r["requests"]:
        if q["outcome"] != "accepted" or q.get("t_mined") is None: continue
        d = q["dev"]
        if q["arm"] == "local" and q["t_mined"] > tr[d]: agg[key]["local_admitted_after_withdrawal(VIOLATION)"] += 1
        if q["arm"] == "repl":
            if d in ti and q["t_mined"] > ti[d]: agg[key]["repl_admitted_after_import(VIOLATION)"] += 1
            if q["t_mined"] > tr[d]: agg[key]["repl_admitted_after_withdrawal"] += 1
    rd = [d for d in tr if d.startswith("R")]
    if ti and len(ti) == len(rd): win[key].append((max(ti.values()) - min(tr[d] for d in rd)) / 1000)
for k in sorted(set(agg) | set(win)):
    w = win.get(k, []); print(k, dict(agg[k]), "window mean %.2f s (n=%d)" % (st.mean(w), len(w)) if w else "")
