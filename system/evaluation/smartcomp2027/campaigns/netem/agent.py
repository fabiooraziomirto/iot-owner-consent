"""Process agent run inside each domain container (WS3 network emulation). Stdlib only.
POST /spawn {cmd:[...], log, cwd, env} -> {id, pid}; POST /signal {id, sig}; POST /kill {id}; GET /poll?id=N -> {rc};
GET /alive. Processes run in their own session so that /kill terminates the whole group."""
import json, os, signal, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
PROCS = {}
def killpg(p, grace=3.0):
    if p.poll() is not None: return
    try: os.killpg(p.pid, signal.SIGCONT); os.killpg(p.pid, signal.SIGTERM)
    except ProcessLookupError: return
    t = time.time()
    while p.poll() is None and time.time() - t < grace: time.sleep(0.05)
    if p.poll() is None:
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
class H(BaseHTTPRequestHandler):
    def _out(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def log_message(self, *a): pass
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/alive": return self._out(200, {"ok": True})
        if u.path == "/poll":
            p = PROCS.get(int(parse_qs(u.query)["id"][0])); return self._out(200, {"rc": None if p is None else p.poll()})
        self._out(404, {})
    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        try:
            if self.path == "/spawn":
                f = open(q["log"], "ab")
                p = subprocess.Popen(q["cmd"], stdout=f, stderr=subprocess.STDOUT, cwd=q.get("cwd"), env={**os.environ, **q.get("env", {})}, start_new_session=True)
                PROCS[p.pid] = p; return self._out(200, {"id": p.pid, "pid": p.pid})
            p = PROCS[int(q["id"])]
            if self.path == "/signal": os.killpg(p.pid, int(q["sig"])); return self._out(200, {"ok": True})
            if self.path == "/kill": killpg(p); return self._out(200, {"rc": p.poll()})
        except Exception as e: return self._out(500, {"error": repr(e)})
        self._out(404, {})
if __name__ == "__main__":
    import resource; s, h = resource.getrlimit(resource.RLIMIT_NOFILE); resource.setrlimit(resource.RLIMIT_NOFILE, (min(65536, h), h))
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 9100), H).serve_forever()
