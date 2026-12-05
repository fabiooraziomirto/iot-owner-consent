"""Regression tests for durable relayer state handling."""

from pathlib import Path

import pytest

from relayer.app.chain_relayer import ChainRelayer, RelayerStateCorruptionError
from relayer.app.eip712 import MSG_TYPE_BOARD_CONSENT_REVOKED


def _relayer_with_outbox(path: Path) -> ChainRelayer:
    """Use only the persistence method under test; no RPC configuration is needed."""
    relayer = ChainRelayer.__new__(ChainRelayer)
    relayer.outbox_file = path
    return relayer


def test_missing_outbox_is_a_new_empty_queue(tmp_path):
    assert _relayer_with_outbox(tmp_path / "outbox.json")._load_outbox() == []


@pytest.mark.parametrize("contents", ["{not-json", "{}", '["not-a-message"]'])
def test_corrupt_or_invalid_outbox_is_never_treated_as_empty(tmp_path, contents):
    outbox = tmp_path / "outbox.json"
    outbox.write_text(contents)

    with pytest.raises(RelayerStateCorruptionError, match="not treated as empty"):
        _relayer_with_outbox(outbox)._load_outbox()


def test_m38_b_delivered_board_revoke_triggers_destination_reconciliation():
    """The real relayer path couples a delivered revoke to reconciliation, not merely mirroring."""
    relayer = ChainRelayer.__new__(ChainRelayer)
    relayer.source_domain_id = "0x00000000000000000000000000000000000000a1"
    relayer.dest_domain_id = "0x00000000000000000000000000000000000000b2"
    relayer._already_resolved_onchain = lambda _message: False
    relayer._sign_and_submit = lambda _message: None
    reconciled = []
    relayer._reconcile_affected_requests = lambda **kwargs: reconciled.append(kwargs)

    assert relayer._forward(
        msg_type=MSG_TYPE_BOARD_CONSENT_REVOKED,
        board="0x00000000000000000000000000000000000000c3",
        stack_id="m38-b-stack",
        device_id="",
        device_id_prefixes=[],
        is_provider=False,
        is_consumer=False,
        sequence=7,
    )

    assert reconciled == [{
        "remote_domain_id": relayer.source_domain_id,
        "board": "0x00000000000000000000000000000000000000c3",
    }]
