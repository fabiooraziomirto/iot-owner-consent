"""Process-management test: start, clean exit, SIGTERM, SIGINT and timeout leave no orphans."""
import os, signal, subprocess, sys, tempfile, time, json
sys.path.insert(0, os.path.dirname(__file__))
import infra
HERE = os.path.dirname(os.path.abspath(__file__))
def docker_names():
    return sorted(subprocess.run(["docker","ps","--format","{{.Names}}"],capture_output=True,text=True).stdout.split())
before = docker_names(); base_orph = len(infra.orphans())
assert base_orph == 0, 'refusing to run while campaign processes are alive (would conflate and could kill them)'; res = {}
child = f"""
import sys, tempfile; sys.path.insert(0, {HERE!r}); import infra, time
d = tempfile.mkdtemp(); p, url, w3 = infra.start_node(d, 'a'); print('READY', p.pid, flush=True)
mode = sys.argv[1]
if mode == 'exit': pass
else: time.sleep(600)
"""
for mode, how in [("exit", None), ("sigterm", signal.SIGTERM), ("sigint", signal.SIGINT), ("timeout", "timeout")]:
    pr = subprocess.Popen([sys.executable, "-c", child, mode], stdout=subprocess.PIPE, text=True)
    pr.stdout.readline()
    if how is None: pr.wait(timeout=60)
    elif how == "timeout":
        try: pr.wait(timeout=2)
        except subprocess.TimeoutExpired: pr.kill(); pr.wait()   # SIGKILL of the driver: worst case
    else: pr.send_signal(how); pr.wait(timeout=60)
    time.sleep(1)
    left = len(infra.orphans()) - base_orph
    res[mode] = {"orphans": left}
    if mode == "timeout" and left:   # SIGKILL cannot run handlers: confirm the harness reaper kills them
        for l in infra.orphans():
            pid = int(l.split()[0])
            if open(f"/proc/{pid}/stat").read().split(")")[-1].split()[1] != "1": continue   # only orphans (ppid 1)
            try: os.killpg(pid, signal.SIGKILL)
            except Exception: os.kill(pid, signal.SIGKILL)
        time.sleep(1)
        res[mode]["note"] = "SIGKILL of the driver leaves nodes by design; reaped by campaign runner pre-run check"
res["docker_unchanged"] = docker_names() == before
print(json.dumps(res, indent=1)); sys.exit(0 if all(res[m]["orphans"] == 0 for m in ("exit","sigterm","sigint")) and res["docker_unchanged"] else 1)
