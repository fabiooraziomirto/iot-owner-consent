"""Signing service (attestor): the only process that holds the source domain admin's private
key, isolated from relayer/app/chain_relayer.py (the transport process, which only holds the
destination gas-payer key -- see settings.py's docstring for why this split exists).

Exposes exactly one capability over a local Unix socket: "sign this CrossDomainMessage". It never
touches the destination chain, never builds or pays for a transaction, and never accepts a
network connection (Unix socket only, not TCP) -- a compromise of relayer/app (the process that
talks to the destination RPC and the outside world) does not by itself yield this key.

Before signing, it re-checks two things against the source contract's own state (real on-chain
reads, never trusted from the caller):

1. The message's `sequence` against `outboundSequence()`: refuses to sign a sequence the source
   chain has not actually reached yet.
2. (Post-`paper/EXPERIMENTS_RESULTS_2026-09-12.md` Experiment A remediation) The message's claimed
   CONTENT against the source contract's own current state for the relevant object -- e.g. for a
   `BoardConsentDeclared` message, that `boardConsents(board, destinationDomainId, stackId)` is
   really `active` on the source chain and that the claimed `deviceIdPrefixes` match
   `getBoardConsentPrefixes(...)` exactly. A compromised transport process that can only call this
   service's one exposed "sign" operation (never holding the private key) can therefore no longer
   obtain a signature over fabricated board/stack/prefix/relation/identity content, even at an
   already-reached sequence -- Experiment A's fabricated-payload scenario is now rejected here.

This still cannot detect a domain admin (this process's own operator) truthfully signing a lie
about their own domain's state (Table tab:limits' "Domain Admin as trusted attestor" limit is
unchanged) -- it verifies against the CURRENT on-chain state of the object the message claims to
describe, which is exactly what a genuine relay would also observe; it does not replay the
historical event log entry-by-entry. That distinction only matters for a message describing a
transient past state that has since changed again (e.g. declare-then-revoke-then-relay-the-stale-declare):
this is already independently rejected by the sequence/replay checks in
`FederationConsent.sol` (`processedMessages` hash dedup and per-object monotonic sequence), not by
this content check, so the combination of the two checks here plus the destination's own checks
still closes the gap end-to-end.
"""
import asyncio
import json
import logging
import os
from pathlib import Path

from eth_account import Account
from web3 import Web3

from relayer.app.eip712 import (
    MSG_TYPE_BOARD_CONSENT_DECLARED,
    MSG_TYPE_BOARD_CONSENT_REVOKED,
    MSG_TYPE_DEVICE_IDENTITY_DECLARED,
    MSG_TYPE_DEVICE_IDENTITY_REVOKED,
    MSG_TYPE_DOMAIN_RELATION_DECLARED,
    MSG_TYPE_DOMAIN_RELATION_REVOKED,
    CrossDomainMessage,
    sign_cross_domain_message,
)
from relayer.attestor.settings import settings

logger = logging.getLogger(__name__)


class AttestorService:
    def __init__(self):
        self.signer = Account.from_key(settings.source_domain_admin_private_key)
        self.source_w3 = Web3(Web3.HTTPProvider(settings.source_rpc_url))
        deployment = json.loads(Path(settings.source_deployment_path).read_text())
        if self.signer.address != deployment["domainAdmin"]:
            raise ValueError(
                f"SOURCE_DOMAIN_ADMIN_PRIVATE_KEY resolves to {self.signer.address}, "
                f"but the source deployment's domainAdmin is {deployment['domainAdmin']}. "
                "This attestor instance must sign as the source domain's own admin."
            )
        abi = json.loads(Path(settings.federation_abi_path).read_text())["abi"]
        self.source_contract = self.source_w3.eth.contract(address=deployment["address"], abi=abi)

    def _check_sequence_finalized(self, claimed_sequence: int) -> None:
        current = self.source_contract.functions.outboundSequence().call()
        if claimed_sequence > current:
            raise ValueError(
                f"Refusing to sign: claimed sequence {claimed_sequence} exceeds the source "
                f"chain's current outboundSequence() ({current}) -- this event has not happened "
                "on-chain yet, from this process's own read of the source chain."
            )

    def _check_content_matches_source(self, message: CrossDomainMessage) -> None:
        """Refuses to sign a message whose claimed content does not match the source contract's
        own CURRENT state for the object it describes -- see the module docstring for scope and
        the exact gap this closes (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment A)."""
        msg_type = message["msgType"]

        if msg_type == MSG_TYPE_BOARD_CONSENT_DECLARED:
            stack_id, active = self.source_contract.functions.boardConsents(
                message["board"], message["destinationDomainId"], message["stackId"]
            ).call()
            if not active or stack_id != message["stackId"]:
                raise ValueError(
                    f"Refusing to sign: no active declareBoardConsent for board={message['board']} "
                    f"externalDomainId={message['destinationDomainId']} stackId={message['stackId']} "
                    "on the source chain -- claimed content does not match source state."
                )
            onchain_prefixes = self.source_contract.functions.getBoardConsentPrefixes(
                message["board"], message["destinationDomainId"], message["stackId"]
            ).call()
            if list(onchain_prefixes) != list(message["deviceIdPrefixes"]):
                raise ValueError(
                    "Refusing to sign: claimed deviceIdPrefixes do not match the source chain's "
                    f"own declaration for this stack (on-chain: {onchain_prefixes}, claimed: "
                    f"{message['deviceIdPrefixes']})."
                )
        elif msg_type == MSG_TYPE_BOARD_CONSENT_REVOKED:
            stack_id, active = self.source_contract.functions.boardConsents(
                message["board"], message["destinationDomainId"], message["stackId"]
            ).call()
            if active or stack_id != message["stackId"]:
                raise ValueError(
                    "Refusing to sign: claimed BoardConsentRevoked does not match source state "
                    f"(board={message['board']} stackId={message['stackId']} is not a revoked, "
                    "previously-declared consent on the source chain)."
                )
        elif msg_type in (MSG_TYPE_DOMAIN_RELATION_DECLARED, MSG_TYPE_DOMAIN_RELATION_REVOKED):
            is_provider, is_consumer, active = self.source_contract.functions.domainRelations(
                message["destinationDomainId"]
            ).call()
            expected_active = msg_type == MSG_TYPE_DOMAIN_RELATION_DECLARED
            if active != expected_active or (
                expected_active and (is_provider != message["isProvider"] or is_consumer != message["isConsumer"])
            ) or (not expected_active and not (is_provider or is_consumer)):
                raise ValueError(
                    "Refusing to sign: claimed domain relation toward "
                    f"{message['destinationDomainId']} does not match the source chain's own "
                    f"domainRelations state (on-chain: isProvider={is_provider} "
                    f"isConsumer={is_consumer} active={active})."
                )
        elif msg_type in (MSG_TYPE_DEVICE_IDENTITY_DECLARED, MSG_TYPE_DEVICE_IDENTITY_REVOKED):
            board, active = self.source_contract.functions.getDeviceIdentity(message["deviceId"]).call()
            expected_active = msg_type == MSG_TYPE_DEVICE_IDENTITY_DECLARED
            if active != expected_active or (expected_active and board != message["board"]):
                raise ValueError(
                    f"Refusing to sign: claimed device identity for deviceId={message['deviceId']} "
                    f"does not match the source chain's own state (on-chain: board={board} "
                    f"active={active})."
                )

    def handle_request(self, request: dict) -> dict:
        op = request.get("op")
        if op == "whoami":
            return {"address": self.signer.address}
        if op == "sign":
            message: CrossDomainMessage = request["message"]
            self._check_sequence_finalized(message["sequence"])
            self._check_content_matches_source(message)
            v, r, s = sign_cross_domain_message(
                message,
                chain_id=request["chain_id"],
                verifying_contract=request["verifying_contract"],
                private_key=settings.source_domain_admin_private_key,
            )
            return {"v": v, "r": r.hex(), "s": s.hex()}
        raise ValueError(f"Unknown op: {op}")

    async def _handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            line = await reader.readline()
            request = json.loads(line)
            try:
                response = self.handle_request(request)
            except Exception as e:  # noqa: BLE001 -- reported to the caller, not a crash
                response = {"error": str(e)}
            writer.write((json.dumps(response) + "\n").encode())
            await writer.drain()
        finally:
            writer.close()

    async def serve(self):
        socket_path = Path(settings.socket_path)
        if socket_path.exists():
            socket_path.unlink()
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        server = await asyncio.start_unix_server(self._handle_connection, path=str(socket_path))
        os.chmod(socket_path, 0o600)
        logger.info(f"Attestor listening on {socket_path} as {self.signer.address}")
        async with server:
            await server.serve_forever()


def main():
    logging.basicConfig(level=logging.INFO)
    asyncio.run(AttestorService().serve())


if __name__ == "__main__":
    main()
