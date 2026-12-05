"""Client for the attestor signing service, used by relayer/app/chain_relayer.py. This module
never imports or reads SOURCE_DOMAIN_ADMIN_PRIVATE_KEY -- that key lives only in the attestor
process (relayer/attestor/service.py), reachable solely over a local Unix socket.

Blocking (not asyncio) deliberately: chain_relayer.py's relay pipeline (_forward/_sign_and_submit)
is synchronous -- only its outer polling loop is async -- so a plain blocking Unix-socket
round-trip fits without restructuring that pipeline to async.
"""
import json
import socket

from relayer.app.eip712 import CrossDomainMessage


class AttestorClientError(RuntimeError):
    pass


def _request(socket_path: str, payload: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(socket_path)
        sock.sendall((json.dumps(payload) + "\n").encode())
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            if chunk.endswith(b"\n"):
                break
        response = json.loads(b"".join(chunks))
    if "error" in response:
        raise AttestorClientError(response["error"])
    return response


def get_signer_address(socket_path: str) -> str:
    return _request(socket_path, {"op": "whoami"})["address"]


def sign_cross_domain_message_remote(
    socket_path: str, message: CrossDomainMessage, *, chain_id: int, verifying_contract: str
) -> tuple[int, bytes, bytes]:
    response = _request(
        socket_path,
        {
            "op": "sign",
            "message": message,
            "chain_id": chain_id,
            "verifying_contract": verifying_contract,
        },
    )
    return response["v"], bytes.fromhex(response["r"]), bytes.fromhex(response["s"])
