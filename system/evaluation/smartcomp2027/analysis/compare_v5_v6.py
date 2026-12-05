"""v6 review: before/after table (v5 = paper/gen2, v6 = paper/gen3) for Tables II, V, VI, Fig. 3, the Besu paragraph and
the sequential-board crossover; flags qualitative changes. Usage: compare_v5_v6.py GEN2 GEN3 WS1_V5_CSV WS1_V6_CSV OUT_MD"""
import re, sys
import pandas as pd

def macros(path):
    return dict(re.findall(r"\\newcommand\{\\res([A-Za-z]+)\}\{(.*)\}", open(path).read()))

def table_cells(path):
    rows = []
    for line in open(path):
        if "&" in line and "\\\\" in line and "toprule" not in line and "multicolumn" not in line:
            cells = [c.strip() for c in line.split("\\\\")[0].split("&")]
            if not re.match(r"^\$?N_p\$?$|^RTT$|^Chain", cells[0]): rows.append(cells)
    return rows

def num(x):
    m = re.findall(r"-?[\d,]*\.?\d+", x.replace("{", "").replace("}", ""))
    return [float(v.replace(",", "")) for v in m]

def main(g2, g3, w5, w6, out):
    L = ["# Before/after: paper v5 (gen2) vs v6 (gen3)", ""]
    m5, m6 = macros(f"{g2}/macros.tex"), macros(f"{g3}/macros.tex")
    def tab(name, title, header):
        L.extend([f"## {title}", "", "| row | column | v5 | v6 | change |", "|---|---|---|---|---|"])
        a, b = table_cells(f"{g2}/{name}"), table_cells(f"{g3}/{name}")
        for ra, rb in zip(a, b):
            for j, (x, y) in enumerate(zip(ra[1:], rb[1:]), start=1):
                nx, ny = num(x), num(y)
                ch = ", ".join(f"{(q - p) / p * 100:+.0f}%" for p, q in zip(nx, ny) if p) if nx and ny else ""
                L.append(f"| {ra[0]} | {header[j] if j < len(header) else j} | {x} | {y} | {ch} |")
        L.append("")
    tab("tab-cost.tex", "Table II (placement cost, 12 s blocks)", ["N_p", "txs (local/repl)", "endpoints", "gas", "local seq/par (s)", "replicated (s)"])
    tab("tab-blocks.tex", "Table V (mean drain, s)", ["chain, relay", "1 req/s B=0", "1 req/s B=10", "1 req/s B=100", "10 req/s B=0", "10 req/s B=10", "10 req/s B=100"])
    tab("tab-netem.tex", "Table VI (netem)", ["RTT", "W 1 req/s", "drain 1 req/s", "W 10 req/s", "auth contract (ms)", "auth service (ms)"])
    L.extend(["## Fig. 3 data (mean time to apply at all providers, s)", "", "| T | placement | board | N_p | v5 | v6 | change |", "|---|---|---|---|---|---|---|"])
    a, b = pd.read_csv(w5), pd.read_csv(w6)
    key = ["mining", "block_ms", "placement", "board", "np"]
    M_ = a[key + ["t"]].merge(b[key + ["t"]], on=key, how="outer", suffixes=("_v5", "_v6"))
    for _, r in M_[M_.mining == "interval"].sort_values(key).iterrows():
        ch = f"{(r.t_v6 - r.t_v5) / r.t_v5 * 100:+.0f}%" if pd.notna(r.t_v5) and pd.notna(r.t_v6) else ""
        L.append(f"| {r.block_ms / 1000:g} s | {r.placement} | {r.board} | {int(r.np)} | {r.t_v5:.1f} | {r.t_v6:.1f} | {ch} |")
    L.append("")
    keys = [k for k in sorted(set(m5) | set(m6)) if k.startswith(("Besu", "HardDrain", "WsOneCross", "WsOneBreakEven", "WsOneReplMinus", "WsOneParFaster", "WsOneExtra",
                                                                    "WsOneTLoc", "WsOneTRepl", "NetemAuth", "NetemW", "NetemTau", "NetemRtts", "NetemPost", "AllLocalPost", "AllBasePost", "AllReplPost", "TauOne", "CalTs"))]
    L.extend(["## Paragraph numbers (macros)", "", "| macro | v5 | v6 |", "|---|---|---|"] + [f"| {k} | {m5.get(k, '—')} | {m6.get(k, '—')} |" for k in keys] + [""])
    flags = []
    if m6.get("WsOneParFasterAll") != m5.get("WsOneParFasterAll"): flags.append(f"replication vs parallel board: WsOneParFasterAll {m5.get('WsOneParFasterAll')} -> {m6.get('WsOneParFasterAll')}")
    for k in ("AllLocalPostAcc", "AllBasePostAcc", "BesuPostLocalAcc", "BesuPostBaseAcc", "NetemPostLocalAcc", "NetemPostBaseAcc"):
        if k in m6 and m6[k] not in ("0",): flags.append(f"{k} = {m6[k]} (was {m5.get(k)}): post-withdrawal requests admitted")
    L.extend(["## Qualitative flags", ""] + ([f"- {f}" for f in flags] or ["- none"]) + [""])
    open(out, "w").write("\n".join(L)); print("\n".join(L[-(len(flags) + 3):]))

if __name__ == "__main__": main(*sys.argv[1:6])
