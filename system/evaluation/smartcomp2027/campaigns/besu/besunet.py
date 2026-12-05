"""WS3.3: one Besu QBFT consortium chain per domain chain (S, P and, since v6, L) (4 validators, 2 s block period, zero base fee, chainId 31337 as
in the Hardhat runs), each on its own Docker network; the domain containers ws3-S / ws3-P of campaigns/netem are
attached to their domain's network and reach validator 1's RPC. Validators of one domain talk over the domain-local
network (no emulation); inter-domain traffic still crosses fednet.
Usage: besunet.py up --workdir DIR --topo topology.json [--period 2]   |   besunet.py down
Writes the RPC endpoints into topology.json under "besu" (read by campaigns/infra.py). Only ws3-besu* resources."""
import argparse, json, os, shutil, subprocess, time, urllib.request

IMAGE = "hyperledger/besu:24.12.2"
DOMAINS = {"S": "10.241.0", "P": "10.242.0", "L": "10.243.0"}
# v6 review: L is the provider chain of the local arm (harness v3/v4); it belongs to the provider domain, so the
# provider container ws3-P is attached to it (infra.ALIAS maps L -> P)
HOST = {"S": "ws3-S", "P": "ws3-P", "L": "ws3-P"}
HERE = os.path.dirname(os.path.abspath(__file__))

def sh(*a, check=True):
    r = subprocess.run(list(a), capture_output=True, text=True)
    if check and r.returncode: raise RuntimeError(f"{' '.join(a)}: {r.stderr.strip()[-400:]}")
    return r.stdout.strip()

def down():
    for d in DOMAINS:
        for i in range(1, 5): sh("docker", "rm", "-f", f"ws3-besu{d}{i}", check=False)
        for n in set(HOST.values()): sh("docker", "network", "disconnect", "-f", f"s4t-ws3-besu{d}", n, check=False)
        sh("docker", "network", "rm", f"s4t-ws3-besu{d}", check=False)

def rpc(url, method, params=()):
    req = urllib.request.Request(url, data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=5).read())["result"]

def up(a):
    a.workdir, a.topo = os.path.abspath(a.workdir), os.path.abspath(a.topo)    # docker -v needs absolute host paths
    down(); cfg = json.load(open(os.path.join(HERE, "qbftConfig.json"))); cfg["genesis"]["config"]["qbft"]["blockperiodseconds"] = a.period
    topo = json.load(open(a.topo)); topo["besu"] = {"period_s": a.period, "image": IMAGE, "domains": {}, "stagger_s": a.stagger}
    for k, (d, pre) in enumerate(DOMAINS.items()):
        # v6: --stagger delays the start of every domain after the first, which moves the block grids of P and L against S
        # (QBFT blocks fall on a grid fixed by the start of each network); the offsets are measured per repetition, not assumed
        if k and a.stagger: time.sleep(a.stagger)
        # a unique directory per start: files written by the container are owned by root (not removable here), and old configs are kept
        wd = os.path.join(a.workdir, f"besu-{d}-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}"); os.makedirs(wd)
        json.dump(cfg, open(os.path.join(wd, "qbftConfig.json"), "w"))
        # the image's entrypoint reports "Output directory already exists" after writing the files: accept the run
        # only if the genesis and four key pairs are present
        gen = subprocess.run(["docker", "run", "--rm", "-v", f"{wd}:/w", IMAGE, "operator", "generate-blockchain-config", "--config-file=/w/qbftConfig.json",
                              "--to=/w/networkFiles", "--private-key-file-name=key"], capture_output=True, text=True)
        if not os.path.exists(os.path.join(wd, "networkFiles", "genesis.json")) or len(os.listdir(os.path.join(wd, "networkFiles", "keys"))) != 4:
            raise RuntimeError(f"besu config generation failed for {d}: rc={gen.returncode} {gen.stderr.strip()[-300:]}")
        keys = sorted(os.listdir(os.path.join(wd, "networkFiles", "keys")))
        sh("docker", "network", "create", "--subnet", f"{pre}.0/24", f"s4t-ws3-besu{d}")
        pub1 = open(os.path.join(wd, "networkFiles", "keys", keys[0], "key.pub")).read().strip().replace("0x", "")
        for i, k in enumerate(keys, start=1):
            ip = f"{pre}.{10 + i}"
            args = ["--data-path=/tmp/data", "--genesis-file=/w/networkFiles/genesis.json", f"--node-private-key-file=/w/networkFiles/keys/{k}/key",
                    "--rpc-http-enabled", "--rpc-http-host=0.0.0.0", "--rpc-http-api=ETH,NET,QBFT,WEB3,TXPOOL", "--host-allowlist=*",
                    "--rpc-ws-enabled", "--rpc-ws-host=0.0.0.0", "--rpc-ws-api=ETH,NET,WEB3", "--min-gas-price=0", f"--p2p-host={ip}",
                    "--rpc-http-max-active-connections=1000", "--rpc-ws-max-active-connections=1000"]
            if i > 1: args.append(f"--bootnodes=enode://{pub1}@{pre}.11:30303")
            sh("docker", "run", "-d", "--name", f"ws3-besu{d}{i}", "--network", f"s4t-ws3-besu{d}", "--ip", ip, "-v", f"{wd}:/w", IMAGE, *args)
        sh("docker", "network", "connect", "--ip", f"{pre}.2", f"s4t-ws3-besu{d}", HOST[d])
        topo["besu"]["domains"][d] = {"http": f"http://{pre}.11:8545", "ws": f"ws://{pre}.11:8546", "validators": keys}
    for d, pre in DOMAINS.items():          # wait until blocks are produced
        url = f"http://{pre}.11:8545"; t = time.time()
        while time.time() - t < 180:
            try:
                if int(rpc(url, "eth_blockNumber"), 16) >= 2: break
            except Exception: pass
            time.sleep(1)
        else: raise RuntimeError(f"besu {d} produces no blocks")
        topo["besu"]["domains"][d]["peers"] = int(rpc(url, "net_peerCount"), 16)
    json.dump(topo, open(a.topo, "w"), indent=1); print(json.dumps(topo["besu"]))

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    u = sp.add_parser("up"); u.add_argument("--workdir", required=True); u.add_argument("--topo", required=True); u.add_argument("--period", type=int, default=2); u.add_argument("--stagger", type=float, default=0.0)
    sp.add_parser("down"); a = ap.parse_args()
    up(a) if a.cmd == "up" else down()
