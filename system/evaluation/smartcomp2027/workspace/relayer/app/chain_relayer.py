import json
import os
import asyncio
import logging
from pathlib import Path

from eth_account import Account
from web3 import Web3

from relayer.app.config import settings
from relayer.app.eip712 import (
    CrossDomainMessage,
    MSG_TYPE_BOARD_CONSENT_DECLARED,
    MSG_TYPE_BOARD_CONSENT_REVOKED,
    MSG_TYPE_DOMAIN_RELATION_DECLARED,
    MSG_TYPE_DOMAIN_RELATION_REVOKED,
    MSG_TYPE_DEVICE_IDENTITY_DECLARED,
    MSG_TYPE_DEVICE_IDENTITY_REVOKED,
)
from relayer.attestor.client import get_signer_address, sign_cross_domain_message_remote

logger = logging.getLogger(__name__)


class RelayerStateCorruptionError(RuntimeError):
    """Persistent relayer state cannot be decoded safely.

    An outbox is the durable record for at-least-once delivery. Treating a malformed
    outbox as an empty queue would silently discard messages, so callers must surface
    this condition and stop the affected polling cycle instead.
    """

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


def _is_terminal_relay_error(error: Exception) -> bool:
    """True when `error` (raised by submitCrossDomainMessage[WithBoardAuth]) means this exact
    message can never apply, regardless of retries -- either it was already applied (crash-after-
    success, or a historical replay after a checkpoint rewind), or its sequence has been
    superseded by something else already applied. Shared by the fresh-discovery path
    (_relay_pending_events/_forward) and the outbox flush (_flush_outbox): in both places, a
    terminal error is safe to skip and move on from, never a reason to stop attempting later
    (higher-sequence) messages.

    Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 1, gate 2b -- found empirically by
    M38, not by inspection): for BoardConsentDeclared, submitCrossDomainMessageWithBoardAuth
    checks _verifyBoardAuth (which burns the board-auth nonce) BEFORE
    _verifyAdminAttestationAndReserveSequence (the digest/sequence checks below) -- so a RETRY of
    a message that already succeeded once reverts with "Board authorization nonce already used"
    instead of either of the two strings below, and previously was NOT recognized as terminal.
    Once _relay_pending_events/_flush_outbox stopped `break`-ing on the first failure (same gate
    2b fix), an already-applied declare's retry on a later poll cycle hit exactly this path,
    re-queuing a message that had, in fact, already succeeded. Solidity's atomic revert semantics
    guarantee this string can only ever be observed for a nonce that was consumed by a
    transaction that fully committed -- i.e. this exact message (same board, same nonce) already
    applied successfully -- so it is exactly as terminal as the other two.

    Second gap found live (not by M38, but by a real M27 campaign run on 2026-09-12, `eval-freeze-r1`
    era code): the attestor's `_check_content_matches_source` (relayer/attestor/service.py) rejects
    a queued message whose claimed content -- board consent, domain relation, or device identity --
    no longer matches the source chain's CURRENT state, raising "Refusing to sign: ... does not
    match ...". This is exactly the gate-2b scenario the M38 design anticipated in the abstract
    (an attestor content-mismatch rejection) but the concrete string it actually produces was never
    added here: previously non-terminal, so a single one of these permanently-stuck entries sat at
    the FRONT of the outbox forever, retried first on every single relayer invocation -- with a
    growing backlog behind it (each new failed relay attempt appends another entry), the fixed
    per-invocation time budget used by every caller of this relayer (e.g. `run_relayer_a_to_b N` in
    evaluation/m27/e2e/scenarios/common.sh) was consumed re-attempting the same doomed head-of-line
    message and re-discarding already-applied ones, before ever reaching the poll of new blocks
    where the CURRENT rep's actual target message lives -- observed directly as 12+ consecutive
    failures of scenario 03 once the backlog grew large enough. A content mismatch against current
    source state can never be cured by retrying the same claimed content (only a fresh event with
    updated content would produce a different, valid message) -- terminal by the same logic as the
    other three. The ONE "Refusing to sign" case that must stay non-terminal is
    `_check_sequence_finalized` ("has not happened on-chain yet"): that message may become valid on
    a later poll once the source chain actually mines the claimed sequence, so it is excluded
    explicitly below rather than matching on the whole "Refusing to sign" prefix blindly.

    Gas-optimization update: FederationConsent.sol's require(condition, "string") reverts were
    converted to custom errors (Solidity >=0.8.4, cheaper on both the deploy and the revert path)
    -- "Message already processed"/"Sequence not increasing"/"Board authorization nonce already
    used" no longer appear verbatim anywhere on-chain. Verified empirically (not assumed) against
    a live Hardhat node with web3.py 7.16.0: a reverting custom error still surfaces its name in
    cleartext inside str(error) -- e.g. str(error) contains
    "reverted with custom error 'MessageAlreadyProcessed()'" -- because Hardhat Network itself
    decodes the selector using the contract's ABI before returning the JSON-RPC error, regardless
    of whether the call was a `.call()`, an `eth_sendTransaction`, or (as this relayer does)
    `eth_sendRawTransaction` -- confirmed for all three paths. This holds specifically because
    every domain in this project runs on Hardhat Network (never a different execution client, see
    CLAUDE.md sez. 4/7), so relying on Hardhat's own decoded error text is safe here. The
    corresponding custom error names (FederationConsent.sol) are MessageAlreadyProcessed,
    SequenceNotIncreasing, and BoardAuthNonceAlreadyUsed."""
    text = str(error)
    return (
        "MessageAlreadyProcessed" in text
        or "SequenceNotIncreasing" in text
        or "BoardAuthNonceAlreadyUsed" in text
        or ("Refusing to sign" in text and "has not happened on-chain yet" not in text)
    )

# Mirrors OnboardingTrust.Status (chain/contracts/OnboardingTrust.sol) -- only the one value this
# module needs to check before attempting a reconciliation call.
STATUS_APPROVED = 1


class ChainRelayer:
    """One direction of the M15 cross-domain relayer: observes FederationConsent events on a
    source chain, and for every one concerning the configured destination domain, has the source
    domain's admin key sign an EIP-712 CrossDomainMessage attesting to it, then submits that
    signed message to the destination chain's FederationConsent contract.

    There is exactly one signer for this direction, shared by both event channels this relayer
    forwards: DomainRelationDeclared/Revoked (the domain-level policy) and
    BoardConsentDeclared/Revoked (a board's manifest). Both are always attested and EIP-712-signed
    by this source domain's admin key -- never by the board itself. A board's own key only ever
    signs the plain, single-domain declareBoardConsent/revokeBoardConsent transactions on its home
    chain (M13), which carry no sequence field and are not part of this cross-domain relay at all.
    This is intentional (not an oversight): FederationConsent.sol's trustedRemoteSigner is indexed
    by domain, not by board (lastAppliedSequenceByObject is now scoped per (domain, board) for
    replay/reorder purposes -- see its NatSpec -- but that scoping is an anti-replay concern, not
    a notion of the board itself holding cross-domain signing authority), so there is no on-chain
    notion of "the board's own cross-domain signature" to relay in the first place.

    Signer/transport process separation (post-review remediation): this class (the transport
    process) never holds the source domain admin's private key. _sign_and_submit calls out to a
    separate attestor process (relayer/attestor/service.py) over a local Unix socket
    (relayer/attestor/client.py) and receives back only the (v, r, s) signature -- it never sees
    the key itself. This process still independently holds and uses dest_gas_payer_private_key
    (submitCrossDomainMessage does not check msg.sender, so who pays gas carries no authority of
    its own). The practical effect: compromising this process alone (e.g. a bug in event
    polling/parsing, or in the destination-chain submission path) yields the ability to submit
    transactions, but not the ability to forge a new attestation -- that still requires
    compromising the separate attestor process. The attestor additionally refuses to sign a
    sequence number the source chain has not actually reached yet (a real on-chain read, not
    trusted from this process' request) -- see AttestorService._check_sequence_finalized.

    M17 correctional fix: the CrossDomainMessage.sequence value is read directly from the source
    event's own `sequence` field (FederationConsent.sol's `outboundSequence` counter, incremented
    on-chain in the same transaction as the original state change) -- this class no longer chooses
    or persists a sequence number of its own. Previously (M13-M16) the relayer assigned
    `self.last_sequence + 1` at forward time; a checkpoint rewind (e.g. the chain-reset handling
    below) could then replay a historical event and hand it a FRESH, higher sequence than it
    originally had, which the destination's strictly-increasing check cannot distinguish from
    genuinely new content -- a stale declare could resurface after a later revoke had already been
    applied. Reading the sequence from the immutable event log instead means this class can only
    ever transport a value chosen by the source chain, never assign one: exactly the same posture
    it already has toward authorization (see below).

    Deliberately carries no authorization logic of its own -- see submitCrossDomainMessage in
    FederationConsent.sol, which verifies the signature against a trusted-signer registry and
    replay/ordering state entirely on-chain. This class can crash, restart, replay its own
    already-submitted messages, or be killed outright (see deploy/test-federation-e2e.sh, the
    "relayer offline" scenario) without ever being able to make the destination domain believe
    something false -- only late or missing, never wrong.

    The polling loop and checkpoint persistence below intentionally mirror
    notification/app/chain_listener.py, the only existing on-chain event listener in this
    project; the event handling itself (multi-event, signs and writes to a second, independent
    chain) has no equivalent there and is new. Chain-reset handling still rewinds the checkpoint to
    0 unconditionally (full historical rescan) -- with sequence now sourced from the event log,
    this is safe by construction (see the "M17: sequence derived from the source chain" tests in
    chain/test/FederationCrossDomain.test.ts): every replayed historical message carries its
    original sequence, so anything already applied is rejected by the destination's own
    strictly-increasing check, with no need for the rewind point itself to be any more precise.

    M20: this class also calls OnboardingTrust.reconcileFederatedRequest on the destination for
    every federated request a consent decay could have invalidated -- otherwise a request approved
    via OnboardingTrust.approveViaFederation stays Approved forever once the FederationConsent
    state it relied on changes, since OnboardingTrust has no other live link back to it. There are
    two, structurally different triggers for this, not one:

    - Board-level (BoardConsentRevoked): triggered from _forward(), immediately after this class's
      own mirror of that event onto the destination's FederationConsent lands successfully. This
      is the right place because matchCrossDomainConsent's boardLevelOk reads
      remoteBoardConsents, which that same mirror is what populates/updates in the first place --
      calling reconcileFederatedRequest before the mirror is confirmed would always fail
      ("Federation consent still matches"), not just race it.
    - Domain-level (DomainRelationRevoked): deliberately NOT triggered by relaying/mirroring that
      event type at all, unlike the board-level case above -- an earlier version of this class did
      trigger reconciliation there, which was a no-op dead branch: matchCrossDomainConsent's
      domainLevelOk reads this contract's own local `domainRelations`, populated only by this same
      contract's own declareDomainRelation/revokeDomainRelation calls (see FederationConsent.sol's
      own NatSpec on `remoteDomainRelations`, the mirror a relayed DomainRelationRevoked message
      actually updates: "NOT used by matchCrossDomainConsent"). The revoke that can actually change
      a destination's own matchCrossDomainConsent outcome is therefore always a LOCAL event on the
      destination's own FederationConsent (its own domainAdmin revoking its own relation toward
      some remote domain) -- no cross-chain relay involved at all for that to take effect. This
      class watches for exactly that: _poll_dest_domain_relation_revocations_once polls
      DomainRelationRevoked directly on self.dest_contract (not self.source_contract), filtered to
      externalDomainId == self.source_domain_id (the one remote domain this instance's
      OnboardingTrust-side reconciliation cares about), using its own separate checkpoint --
      independent of, and unrelated to, the source-chain polling/checkpoint used for relaying.

    Candidate requestIds for both triggers are found the same way: querying OnboardingTrust's own
    OnboardingApprovedViaFederation event log on the destination chain, filtered by its indexed
    (remoteDomainId, board) topics -- no on-chain index was added to OnboardingTrust for this (see
    the M20 plan): the event was already indexed exactly as needed, and a dedicated reverse-index
    mapping would only move an unavoidably domain-proportional cost from a free off-chain log scan
    onto gas paid by every future approveViaFederation call.

    Either way, a reconciliation that fails or never runs (relayer offline at the wrong moment)
    leaves the affected request stale (still Approved) rather than wrong -- the same
    liveness-not-safety posture already accepted for the mirror step itself in M15/M17, now
    extended one step further down the chain. Retrying a reconciliation is always safe with no
    ordering to preserve, unlike the mirror: reconcileFederatedRequest only ever checks the
    request's current on-chain status, so calling it twice, or long after the fact, is a harmless
    no-op once applied.
    """

    def __init__(self):
        self.source_w3 = Web3(Web3.HTTPProvider(settings.source_rpc_url))
        self.dest_w3 = Web3(Web3.HTTPProvider(settings.dest_rpc_url))

        self.source_deployment = self._load_deployment(settings.source_deployment_path)
        self.dest_deployment = self._load_deployment(settings.dest_deployment_path)
        self.source_domain_id = self.source_deployment["domainAdmin"]
        self.dest_domain_id = self.dest_deployment["domainAdmin"]

        abi = self._load_abi()
        self.source_contract = self.source_w3.eth.contract(address=self.source_deployment["address"], abi=abi)
        self.dest_contract = self.dest_w3.eth.contract(address=self.dest_deployment["address"], abi=abi)

        # M20: separate contract handle for OnboardingTrust on the destination chain, used only
        # for reconcileFederatedRequest -- a different contract than FederationConsent above,
        # loaded from its own deployment record (already written by chain/scripts/deploy.ts
        # alongside federation-consent-localhost.json, no deploy.ts change needed for this).
        onboarding_abi = self._load_onboarding_abi()
        self.dest_onboarding_deployment = self._load_deployment(settings.dest_onboarding_deployment_path)
        self.dest_onboarding_contract = self.dest_w3.eth.contract(
            address=self.dest_onboarding_deployment["address"], abi=onboarding_abi
        )
        self.dest_onboarding_deploy_block = self.dest_onboarding_deployment.get("blockNumber", 0)

        # This process never holds the source domain admin's private key -- see
        # relayer/attestor/. It only checks, once at startup, that whichever process is listening
        # on attestor_socket_path signs as the domain this deployment record claims (the same
        # validation self.signer used to do directly, before the key moved to that process).
        attestor_signer_address = get_signer_address(settings.attestor_socket_path)
        if attestor_signer_address != self.source_domain_id:
            raise ValueError(
                f"Attestor at {settings.attestor_socket_path} signs as {attestor_signer_address}, "
                f"but the source deployment's domainAdmin is {self.source_domain_id}. "
                "This relayer instance must relay messages attested by the source domain's own admin."
            )
        self.gas_payer = Account.from_key(settings.dest_gas_payer_private_key)

        self.last_processed_block = self._load_checkpoint(settings.checkpoint_file)
        # M20: separate checkpoint for the destination-chain-local DomainRelationRevoked scan
        # (see class docstring) -- an independent block range on a different chain than
        # last_processed_block above, never to be confused with or merged into it.
        self.dest_last_processed_block = self._load_checkpoint(settings.dest_checkpoint_file)
        self.outbox_file = Path(settings.outbox_file)
        self.is_running = False

        logger.info(
            f"ChainRelayer configured: source domain {self.source_domain_id} "
            f"-> destination domain {self.dest_domain_id}"
        )

    def _load_abi(self):
        with open(settings.federation_abi_path, "r") as f:
            return json.load(f)["abi"]

    def _load_onboarding_abi(self):
        with open(settings.onboarding_abi_path, "r") as f:
            return json.load(f)["abi"]

    def _load_deployment(self, path: str) -> dict:
        with open(path, "r") as f:
            return json.load(f)

    def _load_checkpoint(self, checkpoint_file: str) -> int:
        try:
            with open(checkpoint_file, "r") as f:
                block = int(f.read().strip())
                logger.info(f"Loaded checkpoint ({checkpoint_file}): block {block}")
                return block
        except (FileNotFoundError, ValueError):
            logger.info(f"No valid checkpoint found at {checkpoint_file}. Starting from block 0.")
            return 0

    def _save_checkpoint(self, checkpoint_file: str, block: int, previous_block: int) -> int:
        """Returns the block to keep using as the in-memory checkpoint value: `block` on success,
        or `previous_block` unchanged on failure (so a failed write is retried from the same range
        next poll, same as before this method was generalized to serve both the source- and
        destination-side checkpoints as two independent attributes -- see __init__)."""
        try:
            path = Path(checkpoint_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w") as f:
                f.write(str(block))
            return block
        except Exception as e:
            logger.error(f"Failed to save checkpoint ({checkpoint_file}): {e}")
            return previous_block

    async def poll_events(self):
        self.is_running = True
        while self.is_running:
            try:
                self._flush_outbox()
                self._poll_source_once()
            except RelayerStateCorruptionError:
                # M38: persisted state that cannot be safely interpreted (a corrupt outbox, an
                # invalid schema) must never be silently treated as "nothing pending" and must
                # never be silently retried forever -- both would hide real loss/duplication
                # risk from an operator. Unlike every other exception here, this one stops the
                # loop and propagates: the caller sees an explicit crash (non-zero exit from
                # whatever awaits poll_events()), not a log line repeated on every poll
                # interval. The corrupt file itself is left untouched -- nothing above this
                # point ever calls _save_outbox() on the unparsed contents.
                self.is_running = False
                logger.error("Persisted relayer state is corrupt -- stopping, not retrying")
                raise
            except Exception as e:
                logger.error(f"Error during source polling: {e}")

            try:
                # M20: independent of the source-side poll above -- two different chains,
                # potentially progressing at different rates, and this scan must run every cycle
                # regardless of whether the source chain had anything new (see class docstring for
                # why this is a same-chain, destination-local signal unrelated to relaying).
                self._poll_dest_domain_relation_revocations_once()
            except Exception as e:
                logger.error(f"Error during destination-local polling: {e}")

            await asyncio.sleep(settings.poll_interval)

    def _poll_source_once(self):
        current_block = self.source_w3.eth.block_number

        if self.last_processed_block > current_block:
            logger.warning(
                f"Chain reset detected on source! Current block ({current_block}) is lower "
                f"than checkpoint ({self.last_processed_block}). Resetting checkpoint to 0."
            )
            self.last_processed_block = 0

        if self.last_processed_block >= current_block:
            return

        from_block = self.last_processed_block + 1
        to_block = current_block
        logger.info(f"Polling source blocks {from_block} to {to_block}")

        self._relay_pending_events(from_block, to_block)

        # Always advance past a scanned range, even when the outbox is non-empty at this point.
        #
        # Previously this method retained the checkpoint whenever _load_outbox() was non-empty
        # after this scan, on the theory that it made "source re-reads safe" as a defense-in-depth
        # on top of the outbox's own durable retry. In practice this created an unbounded spiral,
        # found live during a real M27 campaign run on 2026-09-12 (`eval-freeze-r1` era code, same
        # day as the terminal-error classification fix documented on _is_terminal_relay_error):
        # every caller of this relayer in the M27/M38 harnesses (run_relayer_a_to_b N in
        # evaluation/m27/e2e/scenarios/common.sh) invokes it as a brand-new process under a fixed
        # `timeout N` of only 6-8 seconds. A single _relay_pending_events() call over a range with
        # hundreds of already-resolved historical entries (each classified terminal, but several
        # of those -- "Message already processed"/"Sequence not increasing"/"Board authorization
        # nonce already used" -- only resolve to that classification AFTER a real on-chain
        # transaction is submitted and reverts, costing a genuine RPC+block round-trip each) can
        # legitimately take longer than that budget. When `timeout` kills the process mid-batch,
        # _load_outbox() is never even reached, so the checkpoint stays exactly where it was --
        # and the NEXT invocation (a fresh process, same stale checkpoint) re-discovers and
        # re-submits the exact same hundreds of already-resolved entries again, for the exact same
        # reason, forever. Observed directly as 15+ consecutive failures of scenario 03 before this
        # fix: the relayer never got past re-litigating history to reach the current rep's actual
        # new message.
        #
        # The outbox is the sole correctness-bearing mechanism for retry: a message that fails
        # non-terminally is queued by _forward()/_queue_message() and retried by _flush_outbox() on
        # every subsequent invocation, regardless of where the source checkpoint sits -- checkpoint
        # position only controls which NEW block range _collect_*_events() scans next, it plays no
        # role in whether a queued message is ever retried. Retaining it bought no additional
        # safety, only this spiral.
        self.last_processed_block = self._save_checkpoint(settings.checkpoint_file, to_block, self.last_processed_block)

    def _load_outbox(self) -> list[dict]:
        try:
            contents = self.outbox_file.read_text()
        except FileNotFoundError:
            return []
        try:
            messages = json.loads(contents)
        except json.JSONDecodeError as error:
            raise RelayerStateCorruptionError(
                f"Outbox is corrupt and was not treated as empty: {self.outbox_file}"
            ) from error
        if not isinstance(messages, list) or not all(isinstance(message, dict) for message in messages):
            raise RelayerStateCorruptionError(
                f"Outbox has an invalid schema and was not treated as empty: {self.outbox_file}"
            )
        return messages

    def _save_outbox(self, messages: list[dict]) -> None:
        self.outbox_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.outbox_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(messages, sort_keys=True))
        temporary.replace(self.outbox_file)

    def _queue_message(self, message: CrossDomainMessage) -> None:
        queued = self._load_outbox()
        key = (message["sourceDomainId"], message["sequence"])
        if not any((item["sourceDomainId"], item["sequence"]) == key for item in queued):
            queued.append(dict(message))
            self._save_outbox(queued)

    def _flush_outbox(self) -> None:
        """At-least-once delivery: destination verification makes retries safe.

        Sorted by `sequence` before attempting delivery. Every entry is attempted independently;
        a non-terminal failure re-queues only that entry and moves on to the next, rather than
        stopping the whole flush.

        Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 1, gate 2b): this used to stop
        at the first non-terminal failure, leaving it and every later-sequence entry queued
        (regardless of object), on the theory that a later entry might belong to the same object
        and must not be delivered out of order. That is no longer necessary now that acceptance is
        scoped per (sourceDomainId, object) -- a permanently-stuck entry for one object (e.g. the
        attestor refusing to re-sign a declare superseded by the source's current state) no longer
        needs to block an unrelated object's entry in the same outbox. See
        _relay_pending_events' matching fix for the fresh-discovery side of the same issue.
        """
        queued = sorted(self._load_outbox(), key=lambda message: message["sequence"])
        remaining: list[dict] = []
        for message in queued:
            try:
                self._sign_and_submit(message)
                logger.info("Delivered persisted outbox sequence=%s", message["sequence"])
            except Exception as error:
                # A prior successful submit followed by a process crash is indistinguishable from
                # a duplicate; both terminal reverts are safe to remove -- the destination's state
                # already reflects at least this sequence.
                if _is_terminal_relay_error(error):
                    logger.info("Discarding already-applied outbox sequence=%s", message["sequence"])
                    continue
                logger.warning("Outbox retry failed sequence=%s: %s", message["sequence"], error)
                remaining.append(message)
        self._save_outbox(remaining)

    def _poll_dest_domain_relation_revocations_once(self):
        """M20: scans the DESTINATION chain's own FederationConsent for DomainRelationRevoked
        events fired by ITS OWN domainAdmin toward self.source_domain_id -- the only kind of
        domain-level revoke that can actually change this destination's own matchCrossDomainConsent
        outcome (see class docstring). Uses its own checkpoint, independent of the source-side one:
        same liveness-not-safety, best-effort-per-cycle caveat as _poll_source_once above."""
        current_block = self.dest_w3.eth.block_number

        if self.dest_last_processed_block > current_block:
            logger.warning(
                f"Chain reset detected on destination! Current block ({current_block}) is lower "
                f"than checkpoint ({self.dest_last_processed_block}). Resetting checkpoint to 0."
            )
            self.dest_last_processed_block = 0

        if self.dest_last_processed_block >= current_block:
            return

        from_block = self.dest_last_processed_block + 1
        to_block = current_block

        revoked = self.dest_contract.events.DomainRelationRevoked.get_logs(
            argument_filters={"externalDomainId": self.source_domain_id},
            from_block=from_block,
            to_block=to_block,
        )
        for _ev in revoked:
            logger.info(
                f"Destination revoked its own domain relation toward {self.source_domain_id} "
                "-- reconciling affected federated requests"
            )
            try:
                self._reconcile_affected_requests(remote_domain_id=self.source_domain_id, board=ZERO_ADDRESS)
            except Exception as e:
                logger.error(
                    f"Failed to reconcile requests affected by destination-local "
                    f"DomainRelationRevoked (remoteDomainId={self.source_domain_id}): {e}"
                )

        self.dest_last_processed_block = self._save_checkpoint(
            settings.dest_checkpoint_file, to_block, self.dest_last_processed_block
        )

    def _relay_pending_events(self, from_block: int, to_block: int) -> None:
        """Collects every pending event of all three types in [from_block, to_block], merges them
        into a single list, and forwards them in strictly increasing `sequence` order.

        Bug fixed here (found by inspection, then confirmed live during an M27-M31 campaign run):
        the previous version called _relay_domain_relation_events/_relay_board_consent_events/
        _relay_device_identity_events in a fixed order, each of which called _forward() inline as
        soon as it found a matching log -- so submission order was "all domain-relation events,
        then all board-consent events, then all device-identity events" (and, within
        board-consent, "all Declared, then all Revoked"), regardless of each event's actual
        `sequence`. Since all of these events share a single per-domain `outboundSequence` counter
        on-chain (FederationConsent.sol, see class docstring), the destination's strictly-
        increasing `lastAppliedSequence` check can permanently reject a lower-sequence event of
        one type/subtype that happens to be discovered after a higher-sequence event of another
        type/subtype in the same poll window -- and since sequence never decreases on the
        destination, that rejection is not retryable, ever. Collecting first and sorting once,
        across all types and subtypes together, removes the grouping entirely: submission order
        is now always the true chronological order, independent of which get_logs() call happened
        to surface which event.

        Post-review update: FederationConsent.sol's acceptance check is now scoped per
        (sourceDomainId, object) rather than per sourceDomainId alone (lastAppliedSequenceByObject
        -- see its NatSpec), so a cross-OBJECT collision (e.g. an unrelated board's event vs. this
        one) can no longer permanently reject either side regardless of delivery order. Sorting
        here still matters for cross-SUBTYPE ordering within the SAME object (e.g. this board's
        own Declared vs. Revoked arriving out of order), where a stale message is still correctly
        and permanently rejected by design (Proposition 2) -- this method's sort avoids paying an
        avoidable revert for that case, it does not change what is ultimately accepted.

        Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 1, gate 2b): this method used
        to `break` entirely on the first failed forward, on the theory that every later-sequence
        message might belong to the same object and must not be attempted out of order. That
        reasoning stopped being necessary once acceptance became per-object (see above): a failure
        for one object (e.g. the attestor permanently refusing to re-sign a declare whose content
        the source has since moved on from -- relayer/attestor/service.py's
        _check_content_matches_source) no longer needs to block delivery of an UNRELATED object's
        pending message in the same batch. Each message is now attempted independently; a failure
        only queues that one message (via _forward's own queuing) and moves on, instead of
        stalling every object behind it. See EXPC_DeviceIdentitySequencing.test.ts-style
        reasoning and evaluation/m38-real-relayer-backlog/ for the scenario this closes.
        """
        pending = (
            self._collect_domain_relation_events(from_block, to_block)
            + self._collect_board_consent_events(from_block, to_block)
            + self._collect_device_identity_events(from_block, to_block)
        )
        pending.sort(key=lambda message: message["sequence"])

        for message in pending:
            self._forward(**message)

    def _collect_domain_relation_events(self, from_block: int, to_block: int) -> list[dict]:
        pending: list[dict] = []
        declared = self.source_contract.events.DomainRelationDeclared.get_logs(from_block=from_block, to_block=to_block)
        for ev in declared:
            args = ev["args"]
            if args["externalDomainId"] != self.dest_domain_id:
                continue
            pending.append(dict(
                msg_type=MSG_TYPE_DOMAIN_RELATION_DECLARED,
                board=ZERO_ADDRESS,
                stack_id="",
                device_id="",
                device_id_prefixes=[],
                is_provider=args["isProvider"],
                is_consumer=args["isConsumer"],
                sequence=args["sequence"],
            ))

        revoked = self.source_contract.events.DomainRelationRevoked.get_logs(from_block=from_block, to_block=to_block)
        for ev in revoked:
            args = ev["args"]
            if args["externalDomainId"] != self.dest_domain_id:
                continue
            pending.append(dict(
                msg_type=MSG_TYPE_DOMAIN_RELATION_REVOKED,
                board=ZERO_ADDRESS,
                stack_id="",
                device_id="",
                device_id_prefixes=[],
                is_provider=False,
                is_consumer=False,
                sequence=args["sequence"],
            ))
        return pending

    def _collect_board_consent_events(self, from_block: int, to_block: int) -> list[dict]:
        pending: list[dict] = []
        declared = self.source_contract.events.BoardConsentDeclared.get_logs(from_block=from_block, to_block=to_block)
        for ev in declared:
            args = ev["args"]
            if args["externalDomainId"] != self.dest_domain_id:
                continue
            # The event itself doesn't carry the prefix list -- read the current state back from
            # the source contract, since that's the authoritative content being attested to.
            device_id_prefixes = self._read_prefixes(args["board"], args["externalDomainId"], args["stackId"])
            pending.append(dict(
                msg_type=MSG_TYPE_BOARD_CONSENT_DECLARED,
                board=args["board"],
                stack_id=args["stackId"],
                device_id="",
                device_id_prefixes=device_id_prefixes,
                is_provider=False,
                is_consumer=False,
                sequence=args["sequence"],
            ))

        revoked = self.source_contract.events.BoardConsentRevoked.get_logs(from_block=from_block, to_block=to_block)
        for ev in revoked:
            args = ev["args"]
            if args["externalDomainId"] != self.dest_domain_id:
                continue
            pending.append(dict(
                msg_type=MSG_TYPE_BOARD_CONSENT_REVOKED,
                board=args["board"],
                stack_id=args["stackId"],
                device_id="",
                device_id_prefixes=[],
                is_provider=False,
                is_consumer=False,
                sequence=args["sequence"],
            ))
        return pending

    def _collect_device_identity_events(self, from_block: int, to_block: int) -> list[dict]:
        """Identity bindings are board-signed on their home chain and admin-attested in transit."""
        pending: list[dict] = []
        declared = self.source_contract.events.DeviceIdentityDeclared.get_logs(from_block=from_block, to_block=to_block)
        for ev in declared:
            args = ev["args"]
            pending.append(dict(
                msg_type=MSG_TYPE_DEVICE_IDENTITY_DECLARED, board=args["boardAddress"],
                stack_id="", device_id=args["deviceId"], device_id_prefixes=[],
                is_provider=False, is_consumer=False, sequence=args["sequence"],
            ))
        revoked = self.source_contract.events.DeviceIdentityRevoked.get_logs(from_block=from_block, to_block=to_block)
        for ev in revoked:
            args = ev["args"]
            pending.append(dict(
                msg_type=MSG_TYPE_DEVICE_IDENTITY_REVOKED, board=args["boardAddress"],
                stack_id="", device_id=args["deviceId"], device_id_prefixes=[],
                is_provider=False, is_consumer=False, sequence=args["sequence"],
            ))
        return pending

    def _read_prefixes(self, board: str, external_domain_id: str, stack_id: str) -> list[str]:
        # boardConsents' auto-generated getter omits the deviceIdPrefixes array (Solidity drops
        # array members from struct-mapping getters), hence the dedicated view function.
        return list(self.source_contract.functions.getBoardConsentPrefixes(board, external_domain_id, stack_id).call())

    @staticmethod
    def _object_key(msg_type: int, board: str, stack_id: str, device_id: str) -> bytes:
        """Mirrors FederationConsent.sol's private _objectKey exactly (see its NatSpec) -- the
        per-object replay/reorder scope that lastAppliedSequenceByObject is keyed on. Needed here
        (not just on-chain) so _already_resolved_onchain can read that same mapping directly."""
        if msg_type in (MSG_TYPE_BOARD_CONSENT_DECLARED, MSG_TYPE_BOARD_CONSENT_REVOKED):
            return Web3.solidity_keccak(["address", "string"], [board, stack_id])
        if msg_type in (MSG_TYPE_DEVICE_IDENTITY_DECLARED, MSG_TYPE_DEVICE_IDENTITY_REVOKED):
            return Web3.solidity_keccak(["string"], [device_id])
        return b"\x00" * 32

    def _already_resolved_onchain(self, message: CrossDomainMessage) -> bool:
        """Cheap eth_call pre-check, read-only (no transaction, no attestor round-trip): true
        when the destination's own lastAppliedSequenceByObject for this message's (sourceDomainId,
        object) already sits at or above this message's sequence -- i.e. submitting it would only
        ever revert with "Message already processed" or "Sequence not increasing" (see
        _verifyAdminAttestationAndReserveSequence in FederationConsent.sol; both checks are
        subsumed by this single comparison, since processedMessages can only be true for a digest
        whose sequence was already recorded here).

        Found necessary live (2026-09-12, same M27 campaign run that surfaced the checkpoint-
        retention bug fixed above): once a real campaign runs several scenarios back-to-back
        without ever invoking this relayer (e.g. scenarios 01/02, whose churn is entirely local
        declare/revoke cycles with no cross-domain check), hundreds to thousands of now-historical
        events pile up in a single [from_block, to_block] scan. Before this method existed, EVERY
        one of them was tried via a REAL on-chain submitCrossDomainMessage[WithBoardAuth] call that
        reverts -- a genuine transaction round-trip (signing + RPC + block mining), not a free
        eth_call -- costing tens of milliseconds each even for entries that are already resolved
        with 100% certainty from a single cheap read. At the volumes this campaign produces, that
        made a single _relay_pending_events() batch take far longer than the fixed 6-8s timeout
        every caller in evaluation/m27/e2e/scenarios/common.sh uses, so the process was killed
        before finishing even one pass -- observed directly as repeated scenario-03 failures
        immediately after the checkpoint-retention fix above, on a freshly restarted campaign.
        This check turns that from an O(already-resolved backlog) transaction cost into an
        O(already-resolved backlog) *read* cost, letting a single invocation actually reach its
        current, still-pending events well inside the harness's time budget."""
        object_key = self._object_key(
            message["msgType"], message["board"], message["stackId"], message["deviceId"]
        )
        current = self.dest_contract.functions.lastAppliedSequenceByObject(
            message["sourceDomainId"], object_key
        ).call()
        if message["sequence"] <= current:
            return True

        # Second, distinct doomed-retry shape, found live right after the first one above stopped
        # being sufficient on its own (same 2026-09-12 campaign, immediately after adding the
        # sequence-based check): for BoardConsentDeclared specifically,
        # submitCrossDomainMessageWithBoardAuth's _verifyBoardAuth burns the board's CURRENT
        # stored board-authorization nonce BEFORE the sequence check even runs (see
        # _is_terminal_relay_error's docstring on ordering) -- and _read_board_authorization
        # always re-reads whatever authorization is CURRENTLY stored on the source chain at
        # submission time, not the one that was live when this particular historical message was
        # first observed. Once a fresher board authorization has been published and consumed by a
        # LATER declare for the same (board, stack) -- exactly what every scenario-03 repetition
        # does via declare_and_authorize_board_consent -- an older, still-queued declare's retry
        # reads that same now-already-consumed nonce and reverts with "Board authorization nonce
        # already used", regardless of how its own sequence compares to lastAppliedSequenceByObject
        # (that check alone cannot see this, since a stored authorization's nonce is consumed by
        # whichever declare happens to use it first, not necessarily the one with the object's
        # current highest sequence). This dominated the observed backlog: attempting it is exactly
        # as reliably certain to fail as the sequence-based case, so worth the extra cheap read
        # rather than paying for another real transaction to discover the same terminal outcome.
        if message["msgType"] == MSG_TYPE_BOARD_CONSENT_DECLARED:
            exists, _v, _r, _s, content = self.source_contract.functions.getBoardAuthorization(
                message["board"], message["destinationDomainId"], message["stackId"]
            ).call()
            if exists and self.dest_contract.functions.usedBoardAuthNonce(
                message["board"], content[0]
            ).call():
                return True
        return False

    def _forward(
        self,
        *,
        msg_type: int,
        board: str,
        stack_id: str,
        device_id: str,
        device_id_prefixes: list[str],
        is_provider: bool,
        is_consumer: bool,
        sequence: int,
    ) -> bool:
        # M17 fix: `sequence` is the source event's own `sequence` field (FederationConsent.sol's
        # outboundSequence, incremented on-chain at the moment of the original tx) -- this method
        # only transports it, it is never computed here.
        message: CrossDomainMessage = {
            "msgType": msg_type,
            "sourceDomainId": self.source_domain_id,
            "destinationDomainId": self.dest_domain_id,
            "board": board,
            "stackId": stack_id,
            "deviceId": device_id,
            "deviceIdPrefixes": device_id_prefixes,
            "isProvider": is_provider,
            "isConsumer": is_consumer,
            "sequence": sequence,
        }
        if self._already_resolved_onchain(message):
            # See _already_resolved_onchain's docstring: a single cheap read replaces what would
            # otherwise be a real, reverting on-chain transaction for an entry we already know
            # cannot apply.
            logger.info(
                f"Skipping already-applied/superseded (cheap check) msgType={msg_type} board={board} "
                f"stackId={stack_id} sequence={sequence}"
            )
            return True
        try:
            self._sign_and_submit(message)
            logger.info(f"Relayed msgType={msg_type} board={board} stackId={stack_id} sequence={sequence}")
        except Exception as e:
            if _is_terminal_relay_error(e):
                # Already applied (or superseded) -- most commonly a historical event
                # rediscovered after a checkpoint rewind (chain-reset handling in
                # _poll_source_once triggers a full rescan from block 0). Nothing to retry, and
                # nothing to stop for: the batch's ordering invariant is about messages that are
                # still pending, not ones already resolved on the destination.
                logger.info(
                    f"Skipping already-applied/superseded msgType={msg_type} board={board} "
                    f"stackId={stack_id} sequence={sequence}: {e}"
                )
                return True
            logger.error(f"Failed to relay msgType={msg_type} board={board} stackId={stack_id}: {e}")
            self._queue_message(message)
            return False

        # M20: only for BoardConsentRevoked, only attempted once the mirror above has actually
        # landed on the destination -- see the class docstring for why this ordering is a
        # correctness requirement, not a preference, and for why DomainRelationRevoked is
        # deliberately NOT handled here (mirroring it would never change this destination's own
        # matchCrossDomainConsent outcome; see _poll_dest_domain_relation_revocations_once for the
        # event that actually can). A failure here is logged but never re-raised to the caller: it
        # must not be confused with (or mask) a mirror failure, and must never stop the polling loop.
        if msg_type in (MSG_TYPE_BOARD_CONSENT_REVOKED, MSG_TYPE_DEVICE_IDENTITY_REVOKED):
            try:
                self._reconcile_affected_requests(remote_domain_id=self.source_domain_id, board=board)
            except Exception as e:
                logger.error(
                    f"Failed to reconcile requests affected by msgType={msg_type} "
                    f"remoteDomainId={self.source_domain_id} board={board}: {e}"
                )
        return True

    def _reconcile_affected_requests(self, remote_domain_id: str, board: str):
        """Finds every OnboardingTrust requestId on the destination chain that was approved via
        federation for (remote_domain_id, board) -- or for remote_domain_id alone, when board is
        ZERO_ADDRESS (a DomainRelationRevoked affects every board under that domain, not one) --
        and calls reconcileFederatedRequest on each one still Approved. Candidates come from
        OnboardingApprovedViaFederation's own indexed topics (see the class docstring for why no
        on-chain reverse-index was added for this instead)."""
        argument_filters = {"remoteDomainId": remote_domain_id}
        if board != ZERO_ADDRESS:
            argument_filters["board"] = board

        logs = self.dest_onboarding_contract.events.OnboardingApprovedViaFederation.get_logs(
            argument_filters=argument_filters,
            from_block=self.dest_onboarding_deploy_block,
            to_block="latest",
        )

        seen_request_ids = set()
        for ev in logs:
            request_id = ev["args"]["requestId"]
            if request_id in seen_request_ids:
                continue
            seen_request_ids.add(request_id)

            try:
                # Request{deviceId, requester, owner, status, authPath, remoteDomainId} -- status
                # is the 4th field, see chain/contracts/OnboardingTrust.sol.
                request = self.dest_onboarding_contract.functions.requests(request_id).call()
                if request[3] != STATUS_APPROVED:
                    continue  # already reconciled, revoked, or otherwise no longer Approved

                fn = self.dest_onboarding_contract.functions.reconcileFederatedRequest(request_id)
                self._send_dest_transaction(fn)
                logger.info(
                    f"Reconciled requestId={request_id} (remoteDomainId={remote_domain_id}, board={board})"
                )
            except Exception as e:
                logger.error(f"Failed to reconcile requestId={request_id}: {e}")

    def _read_board_authorization(self, message: CrossDomainMessage) -> dict:
        """Post-remediation (Experiment B, full closure): BoardConsentDeclared now requires a
        board-published authorization (FederationConsent.setBoardAuthorization, called by the
        board itself on the SOURCE chain -- see s4t-plugin/federation_consent_manifest/plugin.py).
        This relayer never holds a board key and never asks the board for a signature live: it
        only reads back what the board has already self-published, exactly like it already reads
        back deviceIdPrefixes via getBoardConsentPrefixes. Raises a plain RuntimeError (NOT one of
        the two strings _is_terminal_relay_error matches) when the board has not published one
        yet -- this is a liveness gap (retried on the next poll, same as any other pending
        message), never treated as a permanent failure."""
        # Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 2): getBoardAuthorization now
        # returns the StoredBoardAuth struct as a whole (exists, v, r, s, content), content itself
        # a nested tuple of the four instance-binding fields -- see FederationConsent.sol's
        # getBoardAuthorization NatSpec for why (avoids "stack too deep" at this field count).
        # This relayer only ever transports these fields verbatim into
        # submitCrossDomainMessageWithBoardAuth; it never recomputes or re-signs them.
        exists, v, r, s, content = self.source_contract.functions.getBoardAuthorization(
            message["board"], message["destinationDomainId"], message["stackId"]
        ).call()
        if not exists:
            raise RuntimeError(
                f"No board authorization published yet for board={message['board']} "
                f"stackId={message['stackId']} destination={message['destinationDomainId']} -- "
                "the board's plugin must call setBoardAuthorization before this message can be "
                "relayed (mandatory since the Experiment B remediation)."
            )
        (
            nonce, valid_until, source_chain_id, source_verifying_contract,
            destination_chain_id, destination_verifying_contract,
        ) = content
        return {
            "v": v, "r": r, "s": s,
            "content": (
                nonce, valid_until, source_chain_id, source_verifying_contract,
                destination_chain_id, destination_verifying_contract,
            ),
        }

    def _sign_and_submit(self, message: CrossDomainMessage):
        dest_chain_id = self.dest_w3.eth.chain_id
        # Signing happens out-of-process, in the attestor (relayer/attestor/service.py): this
        # process never holds source_domain_admin_private_key, only the signature it returns.
        v, r, s = sign_cross_domain_message_remote(
            settings.attestor_socket_path,
            message,
            chain_id=dest_chain_id,
            verifying_contract=self.dest_deployment["address"],
        )

        # M38 test hook: deterministic crash injection for the "crash before submission /
        # after remote commit" recovery scenario. Inert unless RELAYER_TEST_CRASH_POINT is set
        # (never set in production config) -- a hard os._exit, not a raised exception, so it
        # reproduces an actual process crash (no cleanup, no outbox write) rather than a
        # handled error path.
        if os.environ.get("RELAYER_TEST_CRASH_POINT") == "after_sign":
            os._exit(1)

        message_tuple = (
            message["msgType"],
            message["sourceDomainId"],
            message["destinationDomainId"],
            message["board"],
            message["stackId"],
            message["deviceId"],
            message["deviceIdPrefixes"],
            message["isProvider"],
            message["isConsumer"],
            message["sequence"],
        )

        if message["msgType"] == MSG_TYPE_BOARD_CONSENT_DECLARED:
            board_auth = self._read_board_authorization(message)
            fn = self.dest_contract.functions.submitCrossDomainMessageWithBoardAuth(
                message_tuple, v, r, s,
                (board_auth["v"], board_auth["r"], board_auth["s"], board_auth["content"]),
            )
            error_label = "submitCrossDomainMessageWithBoardAuth"
        else:
            fn = self.dest_contract.functions.submitCrossDomainMessage(message_tuple, v, r, s)
            error_label = "submitCrossDomainMessage"

        try:
            self._send_dest_transaction(fn)
        except RuntimeError as e:
            raise RuntimeError(f"{error_label} reverted: {e}") from e

    def _send_dest_transaction(self, fn):
        """Builds, signs (with self.gas_payer) and submits a transaction calling `fn` on the
        destination chain, waiting for its receipt. Shared by _sign_and_submit
        (submitCrossDomainMessage) and _reconcile_affected_requests (reconcileFederatedRequest):
        both are permissionless on destination, paid for by the same funded account, with no
        authorization of their own tied to who sends the transaction."""
        # A fixed 500k limit was enough before board authorizations were added, but is not a
        # protocol bound: the destination's real state determines the cost of a mirror.  In
        # particular an authorization-bearing BoardConsentDeclared can legitimately exceed it,
        # turning a relayable message into a perpetual outbox retry.  Estimate against the exact
        # call and retain a modest buffer for the submitted transaction.
        estimated_gas = fn.estimate_gas({"from": self.gas_payer.address})
        gas_limit = (estimated_gas * 120) // 100 + 10_000
        tx = fn.build_transaction(
            {
                "from": self.gas_payer.address,
                "nonce": self.dest_w3.eth.get_transaction_count(self.gas_payer.address),
                "gas": gas_limit,
                "gasPrice": self.dest_w3.eth.gas_price,
            }
        )
        signed_tx = self.gas_payer.sign_transaction(tx)
        tx_hash = self.dest_w3.eth.send_raw_transaction(signed_tx.raw_transaction)

        # M38 test hook: same as the after_sign hook above, but after the destination tx has
        # already been broadcast (and, since this is a single-account Hardhat node with
        # automining, effectively already mined) -- exercises "crash after remote commit"
        # recovery instead of "crash before submission".
        if os.environ.get("RELAYER_TEST_CRASH_POINT") == "after_submit":
            os._exit(1)

        receipt = self.dest_w3.eth.wait_for_transaction_receipt(tx_hash)
        if receipt.status != 1:
            raise RuntimeError(f"transaction reverted (tx {tx_hash.hex()})")

    def stop(self):
        self.is_running = False
