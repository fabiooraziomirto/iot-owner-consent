"""WS3 network emulation: three domain containers (S = board's home/source chain + relay, P = provider chain,
D = consumer driver) on two Docker bridge networks.
  fednet : inter-domain traffic; every container applies `tc netem` on its fednet interface (one-way delay = RTT/2,
           jitter, loss), so any pair on fednet sees the configured RTT;
  monnet : no emulation; used only for process control and block observation (measurement plane).
Traffic placement (who uses which network) is recorded in topology.json and read by campaigns/infra.py:
  driver -> P (consumer requests, board transactions to the provider chain, local placement): fednet
  relay in S -> P (imports): fednet;  driver -> S (board actions at its home domain): monnet (home-local).
Usage:
  topology.py up --rtt 50 --jitter 5 --loss 0 --mount PATH [--mount PATH ...] --python PY [--image IMG] --out topology.json
  topology.py netem --rtt 100 --jitter 10 --loss 1 --topo topology.json      (re-shape a running topology)
  topology.py down
Only resources named ws3-* / s4t-ws3-* are created or removed."""
import argparse, json, subprocess, sys, time, urllib.request

NET = {"fed": ("s4t-ws3-fed", "10.231.0"), "mon": ("s4t-ws3-mon", "10.232.0")}
NODES = {"S": 11, "P": 12, "D": 13}
IMAGE = "s4t-ws3-base:2"
DOCKERFILE = "FROM ubuntu:24.04\nRUN apt-get update && apt-get install -y --no-install-recommends iproute2 iputils-ping ca-certificates python3 && rm -rf /var/lib/apt/lists/*\n"

def sh(*a, check=True, inp=None):
    r = subprocess.run(list(a), capture_output=True, text=True, input=inp)
    if check and r.returncode: raise RuntimeError(f"{' '.join(a)}: {r.stderr.strip()}")
    return r.stdout.strip()

def down():
    for n in NODES: sh("docker", "rm", "-f", f"ws3-{n}", check=False)
    for name, _ in NET.values(): sh("docker", "network", "rm", name, check=False)

def netem_cmd(rtt, jitter, loss):
    args = ["delay", f"{rtt / 2:g}ms"]
    if jitter: args += [f"{jitter / 2:g}ms", "distribution", "normal"]
    if loss: args += ["loss", f"{loss:g}%"]
    return args

def fed_iface(c):
    out = sh("docker", "exec", c, "/usr/sbin/ip", "-o", "-4", "addr")
    for l in out.splitlines():
        if f" {NET['fed'][1]}." in l: return l.split()[1]
    raise RuntimeError(f"no fednet interface in {c}")

def set_netem(rtt, jitter, loss):
    for n in NODES:
        c = f"ws3-{n}"; i = fed_iface(c)
        sh("docker", "exec", c, "/usr/sbin/tc", "qdisc", "del", "dev", i, "root", check=False)
        if rtt or loss: sh("docker", "exec", c, "/usr/sbin/tc", "qdisc", "add", "dev", i, "root", "netem", *netem_cmd(rtt, jitter, loss))
    return {n: sh("docker", "exec", f"ws3-{n}", "/usr/sbin/tc", "qdisc", "show", "dev", fed_iface(f"ws3-{n}")) for n in NODES}

def up(a):
    down()
    if not sh("docker", "images", "-q", a.image): sh("docker", "build", "-t", a.image, "-", inp=DOCKERFILE)
    for name, pre in NET.values(): sh("docker", "network", "create", "--subnet", f"{pre}.0/24", name)
    agent = __file__.replace("topology.py", "agent.py")
    for n, k in NODES.items():
        mounts = sum([["-v", f"{m}:{m}"] for m in a.mount], [])
        sh("docker", "run", "-d", "--name", f"ws3-{n}", "--hostname", f"ws3-{n}", "--cap-add", "NET_ADMIN", "--ulimit", "nofile=65536:65536",
           "--network", NET["fed"][0], "--ip", f"{NET['fed'][1]}.{k}", *mounts, "-e", f"PATH={a.path}", a.image, a.python, agent, "9100")
        sh("docker", "network", "connect", "--ip", f"{NET['mon'][1]}.{k}", NET["mon"][0], f"ws3-{n}")
    topo = {"nodes": {n: {"fed": f"{NET['fed'][1]}.{k}", "mon": f"{NET['mon'][1]}.{k}", "agent": f"http://{NET['mon'][1]}.{k}:9100"} for n, k in NODES.items()},
            "traffic": {"S": "mon", "P": "fed", "S->P": "fed"}, "image": a.image, "mounts": a.mount, "python": a.python}
    for n in NODES:
        for _ in range(100):
            try: urllib.request.urlopen(topo["nodes"][n]["agent"] + "/alive", timeout=1); break
            except Exception: time.sleep(0.2)
        else: raise RuntimeError(f"agent in ws3-{n} not reachable")
    topo["netem"] = {"rtt_ms": a.rtt, "jitter_ms": a.jitter, "loss_pct": a.loss, "qdisc": set_netem(a.rtt, a.jitter, a.loss)}
    json.dump(topo, open(a.out, "w"), indent=1); print(json.dumps(topo["netem"]))

def main():
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    u = sp.add_parser("up"); u.add_argument("--rtt", type=float, default=0); u.add_argument("--jitter", type=float, default=0); u.add_argument("--loss", type=float, default=0)
    u.add_argument("--mount", action="append", required=True); u.add_argument("--python", required=True); u.add_argument("--path", default="/usr/local/bin:/usr/bin:/bin")
    u.add_argument("--image", default=IMAGE); u.add_argument("--out", required=True)
    n = sp.add_parser("netem"); n.add_argument("--rtt", type=float, default=0); n.add_argument("--jitter", type=float, default=0); n.add_argument("--loss", type=float, default=0); n.add_argument("--topo", required=True)
    sp.add_parser("down")
    a = ap.parse_args()
    if a.cmd == "up": up(a)
    elif a.cmd == "down": down()
    else:
        t = json.load(open(a.topo)); t["netem"] = {"rtt_ms": a.rtt, "jitter_ms": a.jitter, "loss_pct": a.loss, "qdisc": set_netem(a.rtt, a.jitter, a.loss)}
        json.dump(t, open(a.topo, "w"), indent=1); print(json.dumps(t["netem"]))

if __name__ == "__main__": main()
