"""Signed-request lease service core (experimental baseline, no blockchain)."""
import sqlite3, time, threading
from eth_account import Account
from eth_account.messages import encode_typed_data

LEASE_TYPES = {"FederatedLeaseRequest": [
    {"name": "deviceId", "type": "string"}, {"name": "consumerDomainId", "type": "address"},
    {"name": "providerDomainId", "type": "address"}, {"name": "nonce", "type": "uint256"},
    {"name": "issuedAt", "type": "uint64"}, {"name": "expiresAt", "type": "uint64"},
    {"name": "policyHash", "type": "bytes32"}, {"name": "policyVersion", "type": "uint64"},
    {"name": "operation", "type": "uint8"}]}
GRANT_TYPES = {"LeaseConsentGrant": [
    {"name": "board", "type": "address"}, {"name": "provider", "type": "address"},
    {"name": "consumer", "type": "address"}, {"name": "deviceIdPrefix", "type": "string"},
    {"name": "version", "type": "uint64"}, {"name": "active", "type": "bool"},
    {"name": "validUntil", "type": "uint64"}, {"name": "srcChainId", "type": "uint256"},
    {"name": "srcContract", "type": "address"}, {"name": "dstChainId", "type": "uint256"},
    {"name": "dstContract", "type": "address"}]}
GRANT_DOMAIN = {"name": "S4TLeaseConsentGrant", "version": "1"}
CREATE, RENEW, RELEASE = 0, 1, 2


class Reject(Exception):
    """Failed predicate; message equals the on-chain revert reason."""


def _recover(domain, types, primary, message, sig):
    signable = encode_typed_data(domain_data=domain, message_types=types, message_data=message)
    try:
        return Account.recover_message(signable, vrs=(sig["v"], int(sig["r"], 16), int(sig["s"], 16)))
    except Exception:
        return None


def _lc(x): return x.lower() if isinstance(x, str) else x
ADDR_FIELDS = ("board", "provider", "consumer", "srcContract", "dstContract", "consumerDomainId", "providerDomainId")
from eth_utils import to_checksum_address
def _cs(d): return {k: (to_checksum_address(v) if k in ADDR_FIELDS and isinstance(v, str) else v) for k, v in d.items()}
def _norm(d): return {k: (_lc(v) if k in ADDR_FIELDS else v) for k, v in d.items()}


class LeaseService:
    def __init__(self, path, provider, service_id, max_ttl=3600, clock=time.time, chain_id=31337):
        self.provider, self.service_id, self.max_ttl, self.clock = _lc(provider), _lc(service_id), max_ttl, clock
        self._provider_cs, self._service_cs = provider, service_id
        self.chain_id = chain_id
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL"); self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS signer(consumer TEXT PRIMARY KEY, addr TEXT);
        CREATE TABLE IF NOT EXISTS relation(consumer TEXT PRIMARY KEY, is_provider INT, active INT);
        CREATE TABLE IF NOT EXISTS identity(device TEXT PRIMARY KEY, board TEXT, active INT);
        CREATE TABLE IF NOT EXISTS onboarding(device TEXT PRIMARY KEY, approved INT);
        CREATE TABLE IF NOT EXISTS policy(id INT PRIMARY KEY CHECK(id=1), hash TEXT, version INT);
        CREATE TABLE IF NOT EXISTS grants(board TEXT, consumer TEXT, prefix TEXT, version INT, active INT, valid_until INT,
                                          PRIMARY KEY(board, consumer, prefix));
        CREATE TABLE IF NOT EXISTS nonce(consumer TEXT, n TEXT, PRIMARY KEY(consumer, n));
        CREATE TABLE IF NOT EXISTS lease(device TEXT PRIMARY KEY, holder TEXT, expires INT);
        """)

    # ---- administration (provider-side, trusted operator) ----
    def _x(self, sql, *a):
        return self.db.execute(sql, a)

    # administration writes take the same lock as lease(), so they never join a request's transaction
    def set_signer(self, consumer, addr):
        with self.lock: self._x("INSERT OR REPLACE INTO signer VALUES(?,?)", _lc(consumer), _lc(addr))
    def set_relation(self, consumer, is_provider, active):
        with self.lock: self._x("INSERT OR REPLACE INTO relation VALUES(?,?,?)", _lc(consumer), int(is_provider), int(active))
    def set_identity(self, device, board, active=True):
        with self.lock: self._x("INSERT OR REPLACE INTO identity VALUES(?,?,?)", device, _lc(board), int(active))
    def set_onboarding(self, device, approved=True):
        with self.lock: self._x("INSERT OR REPLACE INTO onboarding VALUES(?,?)", device, int(approved))
    def set_policy(self, h, version):
        with self.lock: self._x("INSERT OR REPLACE INTO policy VALUES(1,?,?)", _lc(h), version)

    def apply_grant(self, g, sig):
        """Board-signed consent declaration; revocation is a higher version with active=false."""
        g_orig = _cs(g); g = _norm(g)
        with self.lock:
            if not (0 < g["version"] < 2**64): raise Reject("Invalid grant")
            if g["provider"] != self.provider: raise Reject("Not addressed to this provider")
            if g["dstChainId"] != self.chain_id or g["dstContract"] != self.service_id: raise Reject("Wrong destination binding")
            if not g["deviceIdPrefix"]: raise Reject("Empty prefix")
            who = _recover(GRANT_DOMAIN, GRANT_TYPES, "LeaseConsentGrant", g_orig, sig)
            if who is None or _lc(who) != g["board"]: raise Reject("Invalid board signature")
            row = self._x("SELECT version FROM grants WHERE board=? AND consumer=? AND prefix=?", g["board"], g["consumer"], g["deviceIdPrefix"]).fetchone()
            if row and g["version"] <= row[0]: raise Reject("Stale grant version")
            self._x("INSERT OR REPLACE INTO grants VALUES(?,?,?,?,?,?)", g["board"], g["consumer"], g["deviceIdPrefix"], g["version"], int(g["active"]), g["validUntil"])

    # ---- lease path ----
    def _consent(self, board, consumer, device, now):
        for i in range(1, len(device) + 1):
            r = self._x("SELECT active, valid_until FROM grants WHERE board=? AND consumer=? AND prefix=?", board, consumer, device[:i]).fetchone()
            if r and r[0] and now <= r[1]: return True
        return False

    def lease(self, req, sig, op):
        """op in {CREATE, RENEW, RELEASE}. Mirrors LeasingRegistry order and reasons."""
        with self.lock:
            self._x("BEGIN IMMEDIATE")
            try:
                out = self._lease(req, sig, op)
                self._x("COMMIT"); return out
            except BaseException:
                self._x("ROLLBACK"); raise

    def _lease(self, r, sig, op):
        r_orig = _cs(r); r = _norm(r)
        for k in ("nonce", "issuedAt", "expiresAt", "policyVersion"):
            if not (0 <= int(r[k]) < 2**64 if k != "nonce" else 0 <= int(r[k]) < 2**256): raise Reject("Invalid request")
        now = int(self.clock()); c, d = r["consumerDomainId"], r["deviceId"]
        if r["operation"] != op: raise Reject("Wrong operation for this call")
        if r["providerDomainId"] != self.provider: raise Reject("Not addressed to this provider")
        if r["issuedAt"] > now + 30: raise Reject("issuedAt too far in the future")
        pol = self._x("SELECT hash, version FROM policy WHERE id=1").fetchone()
        if not pol or _lc(r["policyHash"]) != pol[0] or r["policyVersion"] != pol[1]: raise Reject("Policy is not active")
        if self._x("SELECT 1 FROM nonce WHERE consumer=? AND n=?", c, str(r["nonce"])).fetchone(): raise Reject("Nonce already used")
        s = self._x("SELECT addr FROM signer WHERE consumer=?", c).fetchone()
        if not s: raise Reject("Consumer domain not trusted")
        dom = {"name": "S4TFederatedLease", "version": "1", "chainId": self.chain_id, "verifyingContract": self._service_cs}
        who = _recover(dom, LEASE_TYPES, "FederatedLeaseRequest", r_orig, sig)
        if who is None or _lc(who) != s[0]: raise Reject("Invalid signature")
        ob = self._x("SELECT approved FROM onboarding WHERE device=?", d).fetchone()
        if ob is None: raise Reject("Device not found")
        if not ob[0]: raise Reject("Node not approved")
        rel = self._x("SELECT is_provider, active FROM relation WHERE consumer=?", c).fetchone()
        if not (rel and rel[0] and rel[1]): raise Reject("Provider relation toward consumer is inactive")
        idt = self._x("SELECT board, active FROM identity WHERE device=?", d).fetchone()
        if not (idt and idt[1]): raise Reject("Provider board-device identity is not active")
        if not self._consent(idt[0], c, d, now): raise Reject("Provider board consent toward consumer is inactive")
        self._x("INSERT INTO nonce VALUES(?,?)", c, str(r["nonce"]))
        lease = self._x("SELECT holder, expires FROM lease WHERE device=?", d).fetchone()
        if op == CREATE:
            if lease and lease[1] and lease[1] <= now:  # expired lease is released lazily, on create only (as on-chain)
                self._x("DELETE FROM lease WHERE device=?", d); lease = None
            if lease: raise Reject("Node already leased")
            if r["expiresAt"] <= now: raise Reject("Lease already expired")
            if r["expiresAt"] - now > self.max_ttl: raise Reject("TTL exceeds protocol cap")
            self._x("INSERT INTO lease VALUES(?,?,?)", d, c, r["expiresAt"]); return "created"
        if op == RENEW:
            if not lease: raise Reject("Node not leased")
            if lease[0] != c: raise Reject("Not the current leaser")
            if not lease[1]: raise Reject("Lease has no expiry")
            if lease[1] <= now: raise Reject("Lease expired")
            if r["expiresAt"] <= now: raise Reject("Lease already expired")
            if r["expiresAt"] - now > self.max_ttl: raise Reject("TTL exceeds protocol cap")
            self._x("UPDATE lease SET expires=? WHERE device=?", r["expiresAt"], d); return "renewed"
        if not lease: raise Reject("Node not leased")
        if lease[0] != c: raise Reject("Not the current leaser")
        self._x("DELETE FROM lease WHERE device=?", d); return "released"
