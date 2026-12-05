"""Protocol PI: macros and table of the physical-board results, generated from raw data only.
Reads results/pi/{emul,parallel-v2,isolation} and paper/gen4/macros*.tex (container reference values).
Writes paper/gen5/macros-pi.tex and paper/gen5/tab-pi-par.tex. Usage: python3 analysis/pi_macros.py"""
import json, os, re, statistics as st
H = os.path.dirname(os.path.abspath(__file__)); R = os.path.join(H, "..", "results", "pi")
PAPER = os.path.join(H, "..", "..", "..", "..", "paper"); OUT = os.path.join(PAPER, "gen5"); os.makedirs(OUT, exist_ok=True)
M = {}

def put(name, val): M["resPi" + name] = val
def ms(x):                                    # 1 decimal below 10, else integer with thousands comma
    return f"{x:.1f}" if x < 10 else f"{round(x):,}"
def sec(x): return f"{x/1000:.1f}"

# container reference values of v8
ref = {}
for fn in ("macros.tex", "macros-v8.tex"):
    t = open(os.path.join(PAPER, "gen4", fn)).read()
    ref.update(re.findall(r"\\newcommand\{\\(res\w+)\}\{([^}]*)\}", t)); ref.update(re.findall(r"\\csname (res\w+)\\endcsname\{([^}]*)\}", t))
num = lambda k: float(ref[k].replace(",", ""))

# P1 (Lightning-Rod root = the registered run; non-root = descriptive repeat)
for tag, d in (("", "p1-20261205T093545Z"), ("NR", "results-pi-p1b-20261205T094814Z")):
    j = json.load(open(os.path.join(R, "emul", d, "emul.json"))); o = j["ops"]
    put(tag + "SignGrant", ms(o["sign_grant"]["median_ms"])); put(tag + "SignGrantP", ms(o["sign_grant"]["p95_ms"]))
    put(tag + "SignTx", ms(o["sign_tx"]["median_ms"])); put(tag + "SignTxP", ms(o["sign_tx"]["p95_ms"]))
    put(tag + "AgentOp", ms(o["agent_op"]["median_ms"])); put(tag + "AgentOpP", ms(o["agent_op"]["p95_ms"]))
    put(tag + "Cold", ms(o["cold_start"]["median_ms"]))
    if tag == "":
        put("P1N", str(o["sign_grant"]["n"])); put("Backend", j["ecdsa_backend"])
        put("RatioGrant", f"{o['sign_grant']['median_ms']/num('resBoardGrantQuarter'):.0f}")
        put("RatioTx", f"{o['sign_tx']['median_ms']/num('resBoardTxQuarter'):.0f}")
        put("RatioAgent", f"{o['agent_op']['median_ms']/num('resBoardAgentQuarter'):.0f}")
        put("RatioCold", f"{o['cold_start']['median_ms']/num('resBoardColdQuarter'):.1f}")
        put("ContainerGrant", ref["resBoardGrantQuarter"])

# P2 (harness v2 run)
D = os.path.join(R, "parallel-v2"); rows = []; tot = fail = retries = 0; rss = []
for n in (1, 2, 5, 10, 20):
    j = json.load(open(os.path.join(D, f"board_np{n}.json"))); t = j["trials"]
    ok = sum(1 for x in t if not x["errors"] and x["n_ok"] == n); tot += len(t); fail += len(t) - ok; retries += j["stale_retries_total"]
    rss += [j["maxrss_kb_worker"], j["maxrss_kb_agent"]]
    def q(mode, key="submit_all_ms", p=0.5):
        v = sorted(x[key] for x in t if x["mode"] == mode); return v[min(len(v) - 1, int(p * len(v)))] if p != .5 else st.median(v)
    seq, par = q("seq"), q("par"); rows.append((n, seq, par, q("seq", p=.95), q("par", p=.95), ok, len(t)))
    if n == 20:
        put("SeqTwenty", ms(seq)); put("ParTwenty", ms(par)); put("SeqTwentyS", sec(seq)); put("ParTwentyS", sec(par))
        put("ParPTwenty", ms(q("par", p=.95))); put("SeqPTwenty", ms(q("seq", p=.95)))
        put("SpeedupTwenty", f"{seq/par:.1f}"); put("PerProvTwenty", ms(seq / 20)); put("OkTwenty", f"{ok}/{len(t)}")
        put("ReceiptsParTwenty", ms(q("par", "receipts_all_ms")))
    if n == 1: put("PerProvOne", ms(rows[-1][1]))
    if n == 5: put("SeqFive", ms(seq)); put("ParFive", ms(par))
put("Trials", str(tot)); put("Failed", str(fail)); put("Retries", str(retries)); put("Reps", "30")
put("MaxRssMB", f"{max(rss)/1024:.0f}")
rt = json.load(open(os.path.join(D, "rtt-before.json")))
put("RpcMs", f"{json.loads(rt['rpc_block_number'])['median_ms']:.0f}")
m = re.search(r"= ([\d.]+)/([\d.]+)/", rt["icmp"]); put("IcmpMs", f"{float(m.group(2)):.0f}")
temps = []
for f in os.listdir(D):
    if f.startswith("board-state"):
        mm = re.search(r"temp=([\d.]+)", open(os.path.join(D, f)).read()); temps.append(float(mm.group(1))) if mm else None
put("TempMax", f"{max(temps):.0f}")
thr = {l.strip() for f in os.listdir(D) if f.startswith("board-state") for l in open(os.path.join(D, f)) if l.startswith("throttled")}
assert thr == {"throttled=0x0"}, thr
put("Throttled", "0")

# P3
for cfg, f in (("A", "p3a-call.log"), ("B", "p3b-call.log")):
    txt = open(os.path.join(R, "isolation", f)).read(); put("Probe" + cfg + "Calls", str(txt.count("read_key")))
put("UidRoot", "0"); put("UidLR", "999")

with open(os.path.join(OUT, "macros-pi.tex"), "w") as f:
    for k in sorted(M): f.write("\\expandafter\\def\\csname %s\\endcsname{%s}\n" % (k, M[k]))
with open(os.path.join(OUT, "tab-pi-par.tex"), "w") as f:
    f.write("\\begin{tabular}{@{}rrrrrr@{}}\n\\toprule\n$N_p$ & seq. & par. & seq.\\ p95 & par.\\ p95 & ok \\\\\n\\midrule\n")
    for n, s, p, sp, pp, ok, nt in rows: f.write(f"{n} & {ms(s)} & {ms(p)} & {ms(sp)} & {ms(pp)} & {ok}/{nt} \\\\\n")
    f.write("\\bottomrule\n\\end{tabular}\n")
print(open(os.path.join(OUT, "tab-pi-par.tex")).read()); print(len(M), "macros")
