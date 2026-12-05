"""Second review, point 5: the Lightning-Rod process cannot read the board key; it can only use the agent's socket.
The Lightning-Rod user is simulated by a forked child that drops to another uid/gid (needs root; skipped otherwise)."""
import configparser, json, os, socket, stat, sys, time
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agent import BoardAgent, InsecureState, serve
from eth_account import Account

OWNER = Account.create()
UNIT = os.path.join(os.path.dirname(__file__), "..", "deploy", "s4t-board-agent.service")
LR_UID = LR_GID = 65534          # nobody / nogroup: stands for the Lightning-Rod user

def test_state_directory_and_key_are_private(tmp_path):
    st = tmp_path / "state"; BoardAgent(str(st), OWNER.address)
    assert stat.S_IMODE(os.stat(st).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(st / "board_key.json").st_mode) == 0o600

@pytest.mark.parametrize("target,mode", [("board_key.json", 0o640), ("board_key.json", 0o604), (".", 0o750)])
def test_agent_refuses_to_start_when_key_or_state_is_exposed(tmp_path, target, mode):
    st = tmp_path / "state"; BoardAgent(str(st), OWNER.address)
    os.chmod(st / target, mode)
    with pytest.raises(InsecureState): BoardAgent(str(st), OWNER.address)

def as_other_user(fn):
    """Run fn() in a child with uid/gid LR_UID/LR_GID; return its result (or the exception name)."""
    r, w = os.pipe(); pid = os.fork()
    if pid == 0:
        os.close(r)
        try:
            os.setgroups([]); os.setgid(LR_GID); os.setuid(LR_UID); out = fn()
        except Exception as e: out = type(e).__name__
        os.write(w, json.dumps(out).encode()); os._exit(0)
    os.close(w); data = os.read(r, 65536); os.waitpid(pid, 0); return json.loads(data)

@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to switch to another uid")
def test_lightning_rod_user_cannot_read_key_but_can_use_socket(tmp_path):
    import tempfile, pathlib
    base = pathlib.Path(tempfile.mkdtemp(prefix="s4t-iso-", dir="/tmp")); os.chmod(base, 0o755)   # traversable, as /var/lib and /run are
    st = base / "state"; a = BoardAgent(str(st), OWNER.address)
    run = base / "run"; run.mkdir(mode=0o755); sock = str(run / "agent.sock")
    srv = serve(a, sock, group=LR_GID)
    import threading; threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert stat.S_IMODE(os.stat(sock).st_mode) == 0o660 and os.stat(sock).st_gid == LR_GID
        def read_key(): return open(st / "board_key.json").read()
        def list_state(): return os.listdir(st)
        def ask_address():
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(sock); f = s.makefile("rw"); f.write('{"op": "address"}\n'); f.flush(); return json.loads(f.readline())
        def ask_digest_signature():
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(sock); f = s.makefile("rw"); f.write(json.dumps({"op": "sign_digest", "digest": "0x" + "00" * 32}) + "\n"); f.flush(); return json.loads(f.readline())
        assert as_other_user(read_key) == "PermissionError"
        assert as_other_user(list_state) == "PermissionError"
        assert as_other_user(ask_address) == {"ok": True, "address": a.address}
        assert as_other_user(ask_digest_signature) == {"ok": False, "error": "unknown op"}
    finally:
        srv.shutdown(); srv.server_close()

@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to switch to another uid")
def test_user_outside_the_socket_group_cannot_connect(tmp_path):
    import tempfile, pathlib
    base = pathlib.Path(tempfile.mkdtemp(prefix="s4t-iso-", dir="/tmp")); os.chmod(base, 0o755)
    a = BoardAgent(str(base / "state"), OWNER.address)
    sock = str(base / "agent.sock"); srv = serve(a, sock, group=0)          # group root: the simulated LR user is not in it
    try:
        def connect():
            with socket.socket(socket.AF_UNIX) as s: s.connect(sock); return "connected"
        assert as_other_user(connect) == "PermissionError"
    finally: srv.server_close()

def test_systemd_unit_isolates_the_agent():
    c = configparser.ConfigParser(strict=False, interpolation=None); c.optionxform = str; c.read(UNIT); s = c["Service"]
    assert s["User"] == "s4t-agent" and s["Group"] == "s4t-agent"
    assert s["UMask"] == "0077" and s["StateDirectoryMode"] == "0700"
    assert s["NoNewPrivileges"] == "yes" and s["CapabilityBoundingSet"] == ""
    assert s["RestrictAddressFamilies"] == "AF_UNIX" and s["PrivateNetwork"] == "yes"
    assert "--socket-group s4t-agent-clients" in s["ExecStart"] and s["ProtectSystem"] == "strict"
