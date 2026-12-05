"""Verifies the signer/transport process separation (post-review remediation, see
relayer/attestor/settings.py's docstring): relayer/app never holds
SOURCE_DOMAIN_ADMIN_PRIVATE_KEY, only a signature obtained from a separate attestor process over
a local Unix socket. These tests run the real attestor service (relayer/attestor/service.py) and
the real client (relayer/attestor/client.py) against each other over an actual socket, with a
stubbed source-chain contract handle (no live Hardhat node needed for this file -- the
message-passing and the finality check's logic are what is under test here, not the RPC itself).
"""
import json
import socket
import threading
import time
from pathlib import Path

import pytest
from eth_account import Account

from relayer.app.eip712 import (
    CrossDomainMessage,
    MSG_TYPE_BOARD_CONSENT_DECLARED,
)
from relayer.attestor.client import AttestorClientError, get_signer_address, sign_cross_domain_message_remote


class _Call:
    """Mimics a web3.py bound-function call: `contract.functions.foo(a, b).call()`."""

    def __init__(self, value):
        self._value = value

    def call(self):
        return self._value


class _FakeContractFunctions:
    """Fake FederationConsent contract handle for the content-verification checks in
    relayer/attestor/service.py._check_content_matches_source. Fails CLOSED by default: any
    (board, externalDomainId, stackId)/(destinationDomainId)/(deviceId) not explicitly configured
    reads back as inactive/empty, matching real on-chain default-storage behavior for state that
    was never declared -- this is what makes the fabricated-content rejection test below work
    without special-casing "not configured"."""

    def __init__(
        self,
        outbound_sequence: int,
        board_consents: dict | None = None,
        domain_relations: dict | None = None,
        device_identities: dict | None = None,
    ):
        self._outbound_sequence = outbound_sequence
        # key: (board, externalDomainId, stackId) -> (stackId, active, [prefixes])
        self._board_consents = board_consents or {}
        # key: externalDomainId -> (isProvider, isConsumer, active)
        self._domain_relations = domain_relations or {}
        # key: deviceId -> (board, active)
        self._device_identities = device_identities or {}

    def outboundSequence(self):
        return _Call(self._outbound_sequence)

    def boardConsents(self, board, external_domain_id, stack_id):
        stack_id_onchain, active, _prefixes = self._board_consents.get(
            (board, external_domain_id, stack_id), ("", False, [])
        )
        return _Call((stack_id_onchain, active))

    def getBoardConsentPrefixes(self, board, external_domain_id, stack_id):
        _stack_id_onchain, _active, prefixes = self._board_consents.get(
            (board, external_domain_id, stack_id), ("", False, [])
        )
        return _Call(prefixes)

    def domainRelations(self, external_domain_id):
        return _Call(self._domain_relations.get(external_domain_id, (False, False, False)))

    def getDeviceIdentity(self, device_id):
        return _Call(self._device_identities.get(device_id, ("0x0000000000000000000000000000000000000000", False)))


class _FakeContract:
    def __init__(self, outbound_sequence: int, **kwargs):
        self.functions = _FakeContractFunctions(outbound_sequence, **kwargs)


def _make_service(tmp_path: Path, *, outbound_sequence: int, **fake_contract_kwargs):
    """Builds an AttestorService without needing a live Hardhat node: source_contract is
    monkeypatched onto a fake with a fixed outboundSequence() and configurable board-consent/
    domain-relation/device-identity state, since the finality/content-check logic and the socket
    protocol are under test here (the EIP-712 cross-check against a real deployed contract already
    lives in test_eip712.py's integration test)."""
    from relayer.attestor import service as service_module
    from relayer.attestor.settings import AttestorSettings

    key = Account.create()
    deployment_path = tmp_path / "deployment.json"
    deployment_path.write_text(json.dumps({"domainAdmin": key.address, "address": key.address}))
    abi_path = tmp_path / "abi.json"
    abi_path.write_text(json.dumps({"abi": []}))
    socket_path = tmp_path / "attestor.sock"

    test_settings = AttestorSettings(
        source_domain_admin_private_key=key.key.hex(),
        source_rpc_url="http://unused.invalid:1",
        source_deployment_path=str(deployment_path),
        federation_abi_path=str(abi_path),
        socket_path=str(socket_path),
        _env_file=None,
    )
    service_module.settings = test_settings
    svc = service_module.AttestorService()
    svc.source_contract = _FakeContract(outbound_sequence, **fake_contract_kwargs)
    return svc, str(socket_path), key.address


def _serve_in_background(svc) -> threading.Thread:
    import asyncio

    def _run():
        asyncio.run(svc.serve())

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread


def _wait_for_socket(socket_path: str, timeout: float = 2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if Path(socket_path).exists():
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.connect(socket_path)
                return
            except OSError:
                pass
        time.sleep(0.02)
    raise TimeoutError(f"Attestor socket {socket_path} never became ready")


@pytest.fixture
def attestor(tmp_path):
    svc, socket_path, address = _make_service(tmp_path, outbound_sequence=10)
    _serve_in_background(svc)
    _wait_for_socket(socket_path)
    return socket_path, address


def test_whoami_returns_the_configured_domain_admin_address(attestor):
    socket_path, address = attestor
    assert get_signer_address(socket_path) == address


def test_sign_returns_a_signature_recovering_to_the_attestor_address(tmp_path):
    dest_domain = Account.create().address
    board = Account.create().address
    verifying_contract = Account.create().address
    message: CrossDomainMessage = {
        "msgType": MSG_TYPE_BOARD_CONSENT_DECLARED,
        "sourceDomainId": "",  # filled below once we know the attestor's own address
        "destinationDomainId": dest_domain,
        "board": board,
        "stackId": "stack-1",
        "deviceId": "",
        "deviceIdPrefixes": ["device-"],
        "isProvider": False,
        "isConsumer": False,
        "sequence": 5,
    }
    # Content-verification fix (Experiment A remediation): the fake source contract must reflect
    # a REAL declareBoardConsent for (board, dest_domain, stack-1) with these exact prefixes,
    # matching what a genuine relay would observe -- this is what distinguishes this happy-path
    # test from test_refuses_to_sign_fabricated_board_consent_content below.
    svc, socket_path, address = _make_service(
        tmp_path,
        outbound_sequence=10,
        board_consents={(board, dest_domain, "stack-1"): ("stack-1", True, ["device-"])},
    )
    message["sourceDomainId"] = address
    _serve_in_background(svc)
    _wait_for_socket(socket_path)

    v, r, s = sign_cross_domain_message_remote(
        socket_path, message, chain_id=1337, verifying_contract=verifying_contract
    )
    from eth_account.messages import encode_typed_data
    from relayer.app.eip712 import _typed_data

    typed_data = _typed_data(message, chain_id=1337, verifying_contract=verifying_contract)
    signable = encode_typed_data(full_message=typed_data)
    recovered = Account.recover_message(signable, vrs=(v, int.from_bytes(r, "big"), int.from_bytes(s, "big")))
    assert recovered == address


def test_refuses_to_sign_fabricated_board_consent_content(tmp_path):
    """Experiment A remediation (paper/EXPERIMENTS_RESULTS_2026-09-12.md): a fabricated
    BoardConsentDeclared -- arbitrary board/stackId/prefixes that were never really declared on
    the source chain -- must now be rejected even at an otherwise-valid (already-reached)
    sequence. Before this fix, the attestor signed this unconditionally (see
    evaluation/experiments-2026-09-12/expA-attestor-fake-payload/)."""
    dest_domain = Account.create().address
    fake_board = Account.create().address
    message: CrossDomainMessage = {
        "msgType": MSG_TYPE_BOARD_CONSENT_DECLARED,
        "sourceDomainId": "",
        "destinationDomainId": dest_domain,
        "board": fake_board,
        "stackId": "fabricated-stack-never-declared",
        "deviceId": "",
        "deviceIdPrefixes": ["fabricated-prefix-"],
        "isProvider": False,
        "isConsumer": False,
        "sequence": 1,
    }
    # Deliberately NO board_consents configured for this (board, dest, stackId) -- the fake
    # contract fails closed (inactive/empty), matching real on-chain default storage for state
    # that was never declared.
    svc, socket_path, address = _make_service(tmp_path, outbound_sequence=10)
    message["sourceDomainId"] = address
    _serve_in_background(svc)
    _wait_for_socket(socket_path)

    with pytest.raises(AttestorClientError, match="does not match source state"):
        sign_cross_domain_message_remote(
            socket_path, message, chain_id=1337, verifying_contract=Account.create().address
        )


def test_refuses_to_sign_board_consent_with_prefixes_not_matching_source(tmp_path):
    """A stackId that IS genuinely active on the source chain, but with different prefixes than
    what was actually declared, must also be rejected -- content verification checks every
    claimed field, not just existence/activity."""
    dest_domain = Account.create().address
    board = Account.create().address
    message: CrossDomainMessage = {
        "msgType": MSG_TYPE_BOARD_CONSENT_DECLARED,
        "sourceDomainId": "",
        "destinationDomainId": dest_domain,
        "board": board,
        "stackId": "stack-1",
        "deviceId": "",
        "deviceIdPrefixes": ["device-", "extra-prefix-not-really-declared-"],
        "isProvider": False,
        "isConsumer": False,
        "sequence": 1,
    }
    svc, socket_path, address = _make_service(
        tmp_path,
        outbound_sequence=10,
        board_consents={(board, dest_domain, "stack-1"): ("stack-1", True, ["device-"])},
    )
    message["sourceDomainId"] = address
    _serve_in_background(svc)
    _wait_for_socket(socket_path)

    with pytest.raises(AttestorClientError, match="do not match the source chain's own declaration"):
        sign_cross_domain_message_remote(
            socket_path, message, chain_id=1337, verifying_contract=Account.create().address
        )


def test_client_process_never_needs_the_private_key(attestor):
    """The whole point of the split: relayer/app/chain_relayer.py signs a message using only the
    socket path, never a private key. This asserts that at the call-site level: sign_and_submit's
    replacement, sign_cross_domain_message_remote, takes no private_key parameter at all."""
    import inspect

    from relayer.attestor.client import sign_cross_domain_message_remote

    params = inspect.signature(sign_cross_domain_message_remote).parameters
    assert "private_key" not in params


def test_refuses_to_sign_a_declare_for_a_board_consent_that_was_declared_then_revoked(tmp_path):
    """Task point 5, item 3: a consent that WAS genuinely declared but has since been revoked
    (board_consents reflects active=False, not merely 'never configured') must not be re-signable
    as a fresh BoardConsentDeclared -- the content check reads the CURRENT state, so a revoked
    consent looks exactly like one that was never declared from this check's point of view, and
    is rejected the same way."""
    dest_domain = Account.create().address
    board = Account.create().address
    message: CrossDomainMessage = {
        "msgType": MSG_TYPE_BOARD_CONSENT_DECLARED,
        "sourceDomainId": "",
        "destinationDomainId": dest_domain,
        "board": board,
        "stackId": "stack-1",
        "deviceId": "",
        "deviceIdPrefixes": ["device-"],
        "isProvider": False,
        "isConsumer": False,
        "sequence": 1,
    }
    # Explicitly modeling "declared, then revoked" (active=False with a real stackId on file),
    # not "never declared" (empty stackId) -- both are rejected, but for a distinct reason worth
    # asserting separately: this is a REPLAY of a stale declare against state that has since moved
    # on, not a pure fabrication.
    svc, socket_path, address = _make_service(
        tmp_path,
        outbound_sequence=10,
        board_consents={(board, dest_domain, "stack-1"): ("stack-1", False, ["device-"])},
    )
    message["sourceDomainId"] = address
    _serve_in_background(svc)
    _wait_for_socket(socket_path)

    with pytest.raises(AttestorClientError, match="does not match source state"):
        sign_cross_domain_message_remote(
            socket_path, message, chain_id=1337, verifying_contract=Account.create().address
        )


def test_signs_a_real_revocation_matching_the_source_chains_own_revoked_state(tmp_path):
    """Task point 5, item 4: a genuine BoardConsentRevoked -- the source chain's own state for
    that (board, destinationDomainId, stackId) really is inactive, matching what a real revoke
    transaction would leave behind -- must be signed, not just declares."""
    from relayer.app.eip712 import MSG_TYPE_BOARD_CONSENT_REVOKED

    dest_domain = Account.create().address
    board = Account.create().address
    message: CrossDomainMessage = {
        "msgType": MSG_TYPE_BOARD_CONSENT_REVOKED,
        "sourceDomainId": "",
        "destinationDomainId": dest_domain,
        "board": board,
        "stackId": "stack-1",
        "deviceId": "",
        "deviceIdPrefixes": [],
        "isProvider": False,
        "isConsumer": False,
        "sequence": 2,
    }
    svc, socket_path, address = _make_service(
        tmp_path,
        outbound_sequence=10,
        # The consent WAS declared (stackId on file) and is now inactive -- exactly the state a
        # real revokeBoardConsent() transaction leaves on-chain.
        board_consents={(board, dest_domain, "stack-1"): ("stack-1", False, ["device-"])},
    )
    message["sourceDomainId"] = address
    _serve_in_background(svc)
    _wait_for_socket(socket_path)

    v, r, s = sign_cross_domain_message_remote(
        socket_path, message, chain_id=1337, verifying_contract=Account.create().address
    )
    assert isinstance(v, int) and r and s  # signed without raising -- the assertion under test


def test_accepts_a_message_whose_CONTENT_matches_current_state_but_whose_sequence_belongs_to_a_different_event(tmp_path):
    """Task point 5, item 5 -- documented distinction, not a bug: the content check validates
    against the source contract's CURRENT state for the object described (exactly what a genuine
    relay would also observe), it does NOT prove that the claimed `sequence` number is the one
    that specific declare/revoke actually produced. A message describing a real, currently-active
    consent, but carrying a `sequence` value that in truth belongs to a DIFFERENT event on the same
    source domain (e.g. an unrelated board's declare that happened to land at that same sequence
    number, or a sequence the caller picked arbitrarily within the reached range), is ACCEPTED
    here: current-state validation is not the same guarantee as historical-event provenance.

    This is not a silent gap: the module docstring (relayer/attestor/service.py) states this
    limit explicitly, and CLAUDE.md sez. 5 already treats "Domain Admin as trusted attestor" as a
    known, accepted limit of this design, not a vulnerability -- the residual risk is bounded by
    FederationConsent.sol's OWN destination-side defenses (processedMessages hash dedup and the
    strictly-increasing per-object sequence check), which reject a message whose (content,
    sequence) pairing does not correspond to what the destination has already applied, independent
    of what the attestor was willing to sign. See the follow-up experiments doc (task point 6) for
    the classification: (a) validation against current source state -- YES, enforced here; (b)
    proof of the specific historical event -- NO, not attempted by this check; (c) freshness
    guarantee -- only via the sequence-reached check, not via re-validating past events; (d)
    residual risk -- bounded by the destination's own independent sequence/dedup checks, not by
    this service."""
    dest_domain = Account.create().address
    board = Account.create().address
    # A real, currently-active consent -- content is entirely truthful.
    real_state = {(board, dest_domain, "stack-1"): ("stack-1", True, ["device-"])}
    message: CrossDomainMessage = {
        "msgType": MSG_TYPE_BOARD_CONSENT_DECLARED,
        "sourceDomainId": "",
        "destinationDomainId": dest_domain,
        "board": board,
        "stackId": "stack-1",
        "deviceId": "",
        "deviceIdPrefixes": ["device-"],
        "isProvider": False,
        "isConsumer": False,
        # Deliberately an arbitrary sequence within the reached range (<= outboundSequence),
        # standing in for "a sequence number that in truth belongs to some other event on this
        # source domain" -- this check has no way to know that, and is documented as such.
        "sequence": 7,
    }
    svc, socket_path, address = _make_service(tmp_path, outbound_sequence=10, board_consents=real_state)
    message["sourceDomainId"] = address
    _serve_in_background(svc)
    _wait_for_socket(socket_path)

    v, r, s = sign_cross_domain_message_remote(
        socket_path, message, chain_id=1337, verifying_contract=Account.create().address
    )
    assert isinstance(v, int) and r and s  # signed: current-state check passes, provenance is out of scope here


def test_refuses_to_sign_a_sequence_the_source_chain_has_not_reached_yet(attestor):
    socket_path, address = attestor
    message: CrossDomainMessage = {
        "msgType": MSG_TYPE_BOARD_CONSENT_DECLARED,
        "sourceDomainId": address,
        "destinationDomainId": "0x0000000000000000000000000000000000dEaD",
        "board": "0x0000000000000000000000000000000000bEEF",
        "stackId": "stack-1",
        "deviceId": "",
        "deviceIdPrefixes": ["device-"],
        "isProvider": False,
        "isConsumer": False,
        "sequence": 999,  # attestor fixture is stubbed at outboundSequence()==10
    }
    with pytest.raises(AttestorClientError, match="exceeds the source chain's current"):
        sign_cross_domain_message_remote(
            socket_path, message, chain_id=1337, verifying_contract="0x0000000000000000000000000000000000cafe"
        )
