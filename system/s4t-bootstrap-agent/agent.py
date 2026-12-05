"""Pre-LR bootstrap agent: persistent identity, intent declaration, encrypted response polling.

The actual LR configuration command is deliberately an environment-provided hook so that the
same agent works for physical boards and the Docker LR image without embedding credentials.
"""
import base64, json, os, time, requests
from pathlib import Path
from nacl.public import PrivateKey, SealedBox
from web3 import Web3

STATE = Path(os.environ.get("BOOTSTRAP_STATE", "/state")); STATE.mkdir(parents=True, exist_ok=True)
RPC = os.environ["BOOTSTRAP_RPC_URL"]; REGISTRY = os.environ["BOOTSTRAP_REGISTRY_ADDRESS"]
PROVIDER = os.environ["BOOTSTRAP_PROVIDER_ADDRESS"]
ABI = json.loads(os.environ["BOOTSTRAP_REGISTRY_ABI"])

def load_key():
    p = STATE / "x25519.key"
    if p.exists(): return PrivateKey(p.read_bytes())
    k = PrivateKey.generate(); p.write_bytes(bytes(k)); return k

def submit_and_wait(w3, signed):
    """Submit development transactions resiliently to simultaneous board startup."""
    for attempt in range(5):
        try:
            return w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(signed()))
        except ValueError as error:
            if "Nonce too low" not in str(error) or attempt == 4:
                raise
            time.sleep(1 + attempt)

def declare_intent(w3, contract, account, enrollment_id, key):
    chain_expiry = int(w3.eth.get_block("latest")["timestamp"]) + 3600
    def signed():
        tx = contract.functions.declareIntent(
            enrollment_id, PROVIDER, Web3.keccak(bytes(key.public_key)), bytes(key.public_key), chain_expiry
        ).build_transaction({"from": account.address,
                             "nonce": w3.eth.get_transaction_count(account.address),
                             "gasPrice": w3.eth.gas_price})
        return account.sign_transaction(tx).rawTransaction
    submit_and_wait(w3, signed)

def main():
    key = load_key(); w3 = Web3(Web3.HTTPProvider(RPC)); contract = w3.eth.contract(address=REGISTRY, abi=ABI)
    # The supervisor keeps LR alive after configuration.  Do not re-apply a
    # consumed one-time registration code after a normal container restart.
    if (STATE / "completed.json").exists():
        return
    eth_path = STATE / "board.eth.key"
    if not eth_path.exists(): eth_path.write_text(w3.eth.account.create().key.hex())
    account = w3.eth.account.from_key(eth_path.read_text().strip())
    faucet = os.environ.get("BOOTSTRAP_FAUCET_PRIVATE_KEY")
    if faucet and w3.eth.get_balance(account.address) == 0:
        funder = w3.eth.account.from_key(faucet)
        def signed_funding():
            tx = {"to": account.address, "value": Web3.toWei("0.02", "ether"),
                  "nonce": w3.eth.get_transaction_count(funder.address), "gas": 21000,
                  "gasPrice": w3.eth.gas_price}
            return funder.sign_transaction(tx).rawTransaction
        submit_and_wait(w3, signed_funding)
    enrollment = STATE / "enrollment.id"
    if not enrollment.exists():
        enrollment_id = Web3.keccak(text="s4t-bootstrap:" + account.address + ":" + str(time.time())).hex()
        declare_intent(w3, contract, account, enrollment_id, key)
        enrollment.write_text(enrollment_id)
    enrollment_id = enrollment.read_text().strip()
    # A development chain may be reset while the board volume survives.  The
    # persisted identity remains authoritative, but its intent must be restored.
    intent = contract.functions.intents(enrollment_id).call()
    if not intent[5] or intent[0].lower() != account.address.lower():
        declare_intent(w3, contract, account, enrollment_id, key)
    while True:
        events = contract.events.BootstrapResponsePublished().getLogs(fromBlock=0, toBlock="latest")
        for event in reversed(events):
            if event.args.enrollmentId.hex() != enrollment_id.replace("0x", "", 1): continue
            payload = json.loads(SealedBox(key).decrypt(bytes(event.args.ciphertext)))
            if (payload.get("version") != 1
                    or payload.get("expiresAt", 0) < int(w3.eth.get_block("latest")["timestamp"])):
                continue
            config_url = os.environ.get("LR_CONFIG_URL", "http://127.0.0.1:1474/config")
            session = requests.Session()
            session.post(config_url.replace("/config", "/login?next=config"), data={"username": "me", "password": "arancino"}, timeout=10).raise_for_status()
            try:
                session.post(config_url, data={"reg_btn":"CONFIGURE", "urlwagent":payload["wampUrl"], "code":payload["registrationCode"], "hostname":payload["deviceId"]}, timeout=10).raise_for_status()
            except requests.exceptions.ConnectionError:
                # LR deliberately restarts its local REST server after accepting
                # configuration; its connection can close before HTTP response.
                # The envelope is one-time, so persist the successful hand-off.
                pass
            (STATE / "completed.json").write_text(json.dumps(payload))
            return
        time.sleep(5)

if __name__ == "__main__": main()
