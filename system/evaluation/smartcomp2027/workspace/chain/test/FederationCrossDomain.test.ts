import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

// Post-remediation (Experiment B, full closure): BoardConsentDeclared now requires the board's
// own signature too. This helper submits a `buildBoardConsentMessage` result via the mandatory
// submitCrossDomainMessageWithBoardAuth when the msgType is BoardConsentDeclared (using a fresh,
// unique board-auth nonce every call -- independent from the message's own `sequence`/hash-dedup
// state, so it never interferes with what each test is actually asserting), and falls back to the
// unchanged base submitCrossDomainMessage for every other msgType (DomainRelationDeclared/Revoked,
// BoardConsentRevoked, DeviceIdentityDeclared/Revoked).
let _boardAuthNonceCounter = 1;
async function submitBuilt(
  domainB: any,
  adminSigner: HardhatEthersSigner,
  boardSigner: HardhatEthersSigner,
  built: { message: any; v: number; r: string; s: string }
) {
  if (built.message.msgType === MsgType.BoardConsentDeclared) {
    return submitBoardConsentMessage(domainB, adminSigner, boardSigner, built.message, {
      nonce: _boardAuthNonceCounter++,
    });
  }
  return domainB.submitCrossDomainMessage(built.message, built.v, built.r, built.s);
}

// Mirrors the Solidity-side CrossDomainMsgType enum in FederationConsent.sol.
enum MsgType {
  DomainRelationDeclared = 0,
  DomainRelationRevoked = 1,
  BoardConsentDeclared = 2,
  BoardConsentRevoked = 3,
  DeviceIdentityDeclared = 4,
  DeviceIdentityRevoked = 5,
}

const EIP712_TYPES = {
  CrossDomainMessage: [
    { name: "msgType", type: "uint8" },
    { name: "sourceDomainId", type: "address" },
    { name: "destinationDomainId", type: "address" },
    { name: "board", type: "address" },
    { name: "stackId", type: "string" },
    { name: "deviceId", type: "string" },
    { name: "deviceIdPrefixesHash", type: "bytes32" },
    { name: "isProvider", type: "bool" },
    { name: "isConsumer", type: "bool" },
    { name: "sequence", type: "uint256" },
  ],
};

function hashPrefixes(prefixes: string[]): string {
  const leafHashes = prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)));
  return ethers.keccak256(ethers.concat(leafHashes));
}

async function signMessage(
  signer: HardhatEthersSigner,
  verifyingContract: string,
  msg: {
    msgType: MsgType;
    sourceDomainId: string;
    destinationDomainId: string;
    board: string;
    stackId: string;
    deviceId: string;
    deviceIdPrefixes: string[];
    isProvider: boolean;
    isConsumer: boolean;
    sequence: number | bigint;
  }
) {
  const network = await ethers.provider.getNetwork();
  const domain = {
    name: "FederationConsent",
    version: "1",
    chainId: network.chainId,
    verifyingContract,
  };
  const value = {
    msgType: msg.msgType,
    sourceDomainId: msg.sourceDomainId,
    destinationDomainId: msg.destinationDomainId,
    board: msg.board,
    stackId: msg.stackId,
    deviceId: msg.deviceId,
    deviceIdPrefixesHash: hashPrefixes(msg.deviceIdPrefixes),
    isProvider: msg.isProvider,
    isConsumer: msg.isConsumer,
    sequence: msg.sequence,
  };
  const signature = await signer.signTypedData(domain, EIP712_TYPES, value);
  const sig = ethers.Signature.from(signature);
  return { v: sig.v, r: sig.r, s: sig.s };
}

describe("FederationConsent - cross-domain (M15)", function () {
  async function deployTwoDomainsFixture() {
    const [domainAAdmin, domainBAdmin, board, unauthorized] = await ethers.getSigners();

    const Contract = await ethers.getContractFactory("FederationConsent");
    const domainA = await Contract.deploy(domainAAdmin.address);
    const domainB = await Contract.deploy(domainBAdmin.address);

    return { domainA, domainB, domainAAdmin, domainBAdmin, board, unauthorized };
  }

  async function buildBoardConsentMessage(
    signer: HardhatEthersSigner,
    verifyingContract: string,
    overrides: Partial<{
      sourceDomainId: string;
      destinationDomainId: string;
      board: string;
      stackId: string;
      deviceIdPrefixes: string[];
      sequence: number;
      msgType: MsgType;
    }> = {}
  ) {
    const base = {
      msgType: MsgType.BoardConsentDeclared,
      sourceDomainId: signer.address,
      destinationDomainId: "",
      board: "",
      stackId: "fleet-b",
      deviceId: "",
      deviceIdPrefixes: ["device-b-"],
      isProvider: false,
      isConsumer: false,
      sequence: 1,
      ...overrides,
    };
    const { v, r, s } = await signMessage(signer, verifyingContract, base);
    return { message: base, v, r, s };
  }

  describe("registerTrustedRemoteSigner", function () {
    it("Should register and emit event", async function () {
      const { domainB, domainBAdmin, domainAAdmin } = await loadFixture(deployTwoDomainsFixture);
      await expect(
        domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address)
      )
        .to.emit(domainB, "TrustedRemoteSignerRegistered")
        .withArgs(domainAAdmin.address, domainAAdmin.address);

      expect(await domainB.trustedRemoteSigner(domainAAdmin.address)).to.equal(domainAAdmin.address);
    });

    it("Should revert if called by non-admin", async function () {
      const { domainB, unauthorized, domainAAdmin } = await loadFixture(deployTwoDomainsFixture);
      await expect(
        domainB.connect(unauthorized).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address)
      ).to.be.revertedWith("Not the domain admin");
    });
  });

  describe("submitCrossDomainMessage - happy path", function () {
    it("Should mirror a BoardConsentDeclared message signed by the trusted remote domain admin", async function () {
      const { domainA, domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(
        deployTwoDomainsFixture
      );
      const domainBAddress = await domainB.getAddress();

      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      const identity = {
        msgType: MsgType.DeviceIdentityDeclared as MsgType, sourceDomainId: domainAAdmin.address,
        destinationDomainId: domainBAdmin.address, board: board.address, stackId: "",
        deviceId: "device-b-001", deviceIdPrefixes: [] as string[], isProvider: false, isConsumer: false, sequence: 1,
      };
      const identitySignature = await signMessage(domainAAdmin, domainBAddress, identity);
      await domainB.submitCrossDomainMessage(identity, identitySignature.v, identitySignature.r, identitySignature.s);

      const { message, v, r, s } = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b",
        deviceId: "",
        deviceIdPrefixes: ["device-b-"],
        sequence: 2,
      });

      await expect(submitBuilt(domainB, domainAAdmin, board, { message, v, r, s })).to.emit(
        domainB,
        "CrossDomainMessageApplied"
      );

      const consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-b");
      expect(consent.active).to.be.true;
      expect(consent.stackId).to.equal("fleet-b");

      void domainA; // domainA unused in this test beyond being a distinct deployed instance
    });

    it("Should authorize matchCrossDomainConsent only when both domain-level and board-level checks pass", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();

      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      // Board-level consent only: domain-level relation not declared yet -> must not authorize.
      const identity = {
        msgType: MsgType.DeviceIdentityDeclared as MsgType, sourceDomainId: domainAAdmin.address,
        destinationDomainId: domainBAdmin.address, board: board.address, stackId: "",
        deviceId: "device-b-001", deviceIdPrefixes: [] as string[], isProvider: false, isConsumer: false, sequence: 1,
      };
      const identitySignature = await signMessage(domainAAdmin, domainBAddress, identity);
      await domainB.submitCrossDomainMessage(identity, identitySignature.v, identitySignature.r, identitySignature.s);
      const { message, v, r, s } = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b",
        deviceId: "",
        deviceIdPrefixes: ["device-b-"],
        sequence: 2,
      });
      await submitBuilt(domainB, domainAAdmin, board, { message, v, r, s });

      let result = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-b-001");
      expect(result.matched).to.be.false;
      expect(result.boardLevelOk).to.be.true;
      expect(result.domainLevelOk).to.be.false;

      // Now domain B declares its own local policy toward domain A -> both checks pass.
      await domainB.connect(domainBAdmin).declareDomainRelation(domainAAdmin.address, true, false);

      result = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-b-001");
      expect(result.matched).to.be.true;
      expect(result.stackId).to.equal("fleet-b");
    });

    it("Mismatch: domain-level relation active but board never declared consent -> no match", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      await domainB.connect(domainBAdmin).declareDomainRelation(domainAAdmin.address, true, false);

      const result = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-b-001");
      expect(result.matched).to.be.false;
      expect(result.domainLevelOk).to.be.true;
      expect(result.boardLevelOk).to.be.false;
    });
  });

  describe("submitCrossDomainMessage - signature and trust checks", function () {
    it("Should revert if the source domain was never registered as trusted", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();

      const { message, v, r, s } = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
      });

      await expect(submitBuilt(domainB, domainAAdmin, board, { message, v, r, s })).to.be.revertedWith(
        "Source domain not trusted"
      );
    });

    it("Should revert if signed by someone other than the registered trusted signer", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board, unauthorized } = await loadFixture(
        deployTwoDomainsFixture
      );
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      // Message claims to be from domain A but is actually signed by an unrelated key.
      const { message, v, r, s } = await buildBoardConsentMessage(unauthorized, domainBAddress, {
        sourceDomainId: domainAAdmin.address,
        destinationDomainId: domainBAdmin.address,
        board: board.address,
      });

      await expect(
        submitBuilt(domainB, unauthorized, board, { message, v, r, s })
      ).to.be.revertedWith("Invalid signature");
    });

    it("Should revert if destinationDomainId does not match this contract's own domainAdmin", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board, unauthorized } = await loadFixture(
        deployTwoDomainsFixture
      );
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      const { message, v, r, s } = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: unauthorized.address,
        board: board.address,
      });

      await expect(submitBuilt(domainB, domainAAdmin, board, { message, v, r, s })).to.be.revertedWith(
        "Not addressed to this domain"
      );
    });

    it("Should reject a replayed message (identical hash resubmitted)", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      const { message, v, r, s } = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        sequence: 1,
      });

      await submitBuilt(domainB, domainAAdmin, board, { message, v, r, s });
      await expect(
        submitBuilt(domainB, domainAAdmin, board, { message, v, r, s })
      ).to.be.revertedWith("Message already processed");
    });

    it("Should reject a message whose sequence is not strictly greater than the last applied one", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      const first = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        sequence: 5,
      });
      await submitBuilt(domainB, domainAAdmin, board, first);

      // Different content (different prefixes -> different hash) but SAME stackId (same object
      // key as `first` -- see _objectKey's NatSpec: BoardConsent* messages are now scoped by
      // (board, stackId), so a different stackId would be a different, unrelated object and
      // would NOT be rejected by this check. Keeping stackId identical is what makes this a
      // genuine same-object replay/reorder case.), sequence 5 is not > 5.
      const stale = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        deviceIdPrefixes: ["device-b-", "device-c-"],
        deviceId: "",
        sequence: 5,
      });
      await expect(submitBuilt(domainB, domainAAdmin, board, stale)).to.be.revertedWith(
        "Sequence not increasing"
      );
    });

    it("A delayed declare (lower sequence) arriving after a revoke must not undo the revoke", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      // sequence=1: declare consent.
      const declareMsg = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b",
        deviceId: "",
        deviceIdPrefixes: ["device-b-"],
        sequence: 1,
      });
      await submitBuilt(domainB, domainAAdmin, board, declareMsg);

      // sequence=2: revoke, arrives (and is applied) before the late declare below.
      const revokeMsg = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        msgType: MsgType.BoardConsentRevoked,
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b",
        deviceId: "",
        deviceIdPrefixes: ["device-b-"],
        sequence: 2,
      });
      await domainB.submitCrossDomainMessage(revokeMsg.message, revokeMsg.v, revokeMsg.r, revokeMsg.s);

      let consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-b");
      expect(consent.active).to.be.false;

      // A stale re-declare signed earlier (sequence=1 again, e.g. relayer retry / reordering)
      // must be rejected by the sequence check, not silently reactivate the consent. Content is
      // deliberately different from the original sequence=1 message so this exercises the
      // sequence check specifically, not the hash-dedup path already covered above.
      const staleDeclare = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b",
        deviceId: "",
        deviceIdPrefixes: ["device-b-", "device-b-extra-"],
        sequence: 1,
      });
      await expect(submitBuilt(domainB, domainAAdmin, board, staleDeclare)).to.be.revertedWith(
        "Sequence not increasing"
      );

      consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-b");
      expect(consent.active).to.be.false;
    });
  });

  describe("relayer offline / liveness vs safety", function () {
    it("Without any relayed message, matchCrossDomainConsent never falsely authorizes even if the domain-level relation is active", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      await domainB.connect(domainBAdmin).declareDomainRelation(domainAAdmin.address, true, false);

      // No submitCrossDomainMessage call at all: simulates a relayer that is offline/censoring.
      const result = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-b-001");
      expect(result.matched).to.be.false;
      expect(result.boardLevelOk).to.be.false;
    });
  });

  // M17 correctional fix: outboundSequence (FederationConsent.sol) is now emitted by the SOURCE
  // domain at the moment of the original tx, not chosen by the relayer at forward time. These
  // tests exercise exactly the failure mode that motivated the fix (a checkpoint rewind replaying
  // historical events could previously have been assigned fresh, higher sequence numbers by the
  // relayer, defeating the strictly-increasing check below) and the specific correctness concern
  // it introduces: one counter shared by all four event types (domain-level and board-level)
  // means two DIFFERENT messages can never legitimately carry the same sequence value, but the
  // second test below verifies that even if they did (a buggy/malicious relayer, or a future
  // regression reintroducing a per-channel counter), the strictly-increasing check alone -- not
  // hash dedup -- is what rejects the collision, so there is no ambiguity in matching on B's side.
  describe("M17: sequence derived from the source chain (correctional fix)", function () {
    it("Replaying an entire historical backlog (declare then revoke) after a simulated deep reset must not let stale content overwrite the newer state", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      // The historical backlog on the source chain, in the order it was originally emitted:
      // sequence=1 declare, sequence=2 revoke. With the fix, these sequence numbers are the
      // SOURCE chain's own outboundSequence values (immutable, read from the event log), not
      // freshly assigned by the relayer -- this is what a relayer rescan from block 0 after a
      // reset would replay verbatim.
      const declareMsg = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b",
        deviceId: "",
        deviceIdPrefixes: ["device-b-"],
        sequence: 1,
      });
      const revokeMsg = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        msgType: MsgType.BoardConsentRevoked,
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b",
        deviceId: "",
        deviceIdPrefixes: ["device-b-"],
        sequence: 2,
      });

      // First pass: the backlog is applied for the first time (this is the "before the reset"
      // state of the world).
      await submitBuilt(domainB, domainAAdmin, board, declareMsg);
      await domainB.submitCrossDomainMessage(revokeMsg.message, revokeMsg.v, revokeMsg.r, revokeMsg.s);

      let consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-b");
      expect(consent.active).to.be.false;
      expect(await domainB.lastAppliedSequence(domainAAdmin.address)).to.equal(2);

      // Second pass: simulates the relayer rescanning the ENTIRE history again from block 0 after
      // a chain-reset checkpoint rewind, and re-forwarding both events with their ORIGINAL,
      // unchanged sequence numbers (the whole point of the fix -- it no longer has the option to
      // assign fresh ones). Both must be rejected, and the final state must remain revoked.
      await expect(submitBuilt(domainB, domainAAdmin, board, declareMsg)).to.be.reverted;
      await expect(
        domainB.submitCrossDomainMessage(revokeMsg.message, revokeMsg.v, revokeMsg.r, revokeMsg.s)
      ).to.be.reverted;

      consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-b");
      expect(consent.active).to.be.false;
      expect(await domainB.lastAppliedSequence(domainAAdmin.address)).to.equal(2);
    });

    it("Post-remediation (paper P0 #4): two different messages for DIFFERENT objects sharing the same sequence value are independent, not ambiguous -- both apply", async function () {
      // Before the sequence-scoping fix (see lastAppliedSequenceByObject's NatSpec in
      // FederationConsent.sol), every object sharing one sourceDomainId shared a single
      // strictly-increasing counter: a board-level message for an unrelated board, delivered
      // with the same sequence value as an already-applied domain-level message, was rejected
      // outright ("Sequence not increasing"), even though the two concern entirely unrelated
      // state. That was itself the review's counterexample (paper/REVIEW_PRE_SUBMISSION.md P0
      // #4): a legitimate, independent event could be permanently blocked by unrelated activity
      // on the same source domain. This test asserts the corrected behavior: scoping by
      // (sourceDomainId, object) -- object = message.board, address(0) for DomainRelation* --
      // means these two messages do not collide at all.
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      const domainRelMsg = {
        msgType: MsgType.DomainRelationDeclared,
        sourceDomainId: domainAAdmin.address,
        destinationDomainId: domainBAdmin.address,
        board: ethers.ZeroAddress,
        stackId: "",
        deviceId: "",
        deviceIdPrefixes: [] as string[],
        isProvider: true,
        isConsumer: false,
        sequence: 1,
      };
      const domainRelSig = await signMessage(domainAAdmin, domainBAddress, domainRelMsg);
      await domainB.submitCrossDomainMessage(domainRelMsg, domainRelSig.v, domainRelSig.r, domainRelSig.s);
      expect(await domainB.lastAppliedSequenceByObject(domainAAdmin.address, ethers.ZeroHash)).to.equal(1);

      // A board-level message for a DIFFERENT object (board.address, not address(0)), also at
      // sequence=1 -- its own object's first message, so it is accepted, not rejected.
      const boardMsg = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address,
        board: board.address,
        stackId: "fleet-b-different-channel",
        deviceId: "",
        deviceIdPrefixes: ["device-b-"],
        sequence: 1,
      });
      await expect(submitBuilt(domainB, domainAAdmin, board, boardMsg)).to.not.be.reverted;

      // Both objects' state now reflects their own message -- neither blocked the other.
      const rel = await domainB.remoteDomainRelations(domainAAdmin.address);
      expect(rel.active).to.be.true;
      const consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-b-different-channel");
      expect(consent.stackId).to.equal("fleet-b-different-channel");
      const boardObjectKey = ethers.solidityPackedKeccak256(
        ["address", "string"],
        [board.address, "fleet-b-different-channel"]
      );
      expect(await domainB.lastAppliedSequenceByObject(domainAAdmin.address, boardObjectKey)).to.equal(1);
      // The backward-compatible aggregate getter still reports the highest sequence seen for
      // this source domain across all objects (both are 1 here, so it stays 1).
      expect(await domainB.lastAppliedSequence(domainAAdmin.address)).to.equal(1);
    });

    it("Post-remediation (paper P0 #4): within the SAME object, a stale message is still rejected -- scoping does not weaken same-object replay/reorder protection", async function () {
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      // Board X's manifest declared at sequence=5, then revoked at sequence=8 (an unrelated
      // domain-level event could plausibly have consumed sequences 6-7 on the shared
      // outboundSequence counter -- irrelevant here, since only board X's own object history
      // matters for this check).
      const declareMsg = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address, board: board.address,
        stackId: "board-x-stack", deviceId: "", deviceIdPrefixes: ["device-x-"], sequence: 5,
      });
      await submitBuilt(domainB, domainAAdmin, board, declareMsg);

      const revokeMsg = {
        msgType: MsgType.BoardConsentRevoked,
        sourceDomainId: domainAAdmin.address, destinationDomainId: domainBAdmin.address,
        board: board.address, stackId: "board-x-stack", deviceId: "",
        deviceIdPrefixes: [] as string[], isProvider: false, isConsumer: false, sequence: 8,
      };
      const revokeSig = await signMessage(domainAAdmin, domainBAddress, revokeMsg);
      await domainB.submitCrossDomainMessage(revokeMsg, revokeSig.v, revokeSig.r, revokeSig.s);
      expect((await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "board-x-stack")).active).to.be.false;

      // A stale re-declare for the SAME board/stack at sequence=6 (older than the already-applied
      // revoke at sequence=8) must still be rejected -- this is the actual anti-replay guarantee
      // the review asked to confirm is preserved by the fix, not weakened by it.
      const staleRedeclare = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address, board: board.address,
        stackId: "board-x-stack", deviceId: "", deviceIdPrefixes: ["device-x-"], sequence: 6,
      });
      await expect(submitBuilt(domainB, domainAAdmin, board, staleRedeclare)).to.be.revertedWith(
        "Sequence not increasing"
      );
      expect((await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "board-x-stack")).active).to.be.false;
    });

    it("Post-remediation (paper P0 #4): the review's exact counterexample -- an independent event Y at a higher sequence no longer blocks a legitimate, still-in-flight revoke X for an unrelated board", async function () {
      // Setup: board X's manifest is declared (sequence=3). A revoke for X is signed at
      // sequence=4 but delayed in transit (e.g. relayer reordering/latency). Meanwhile an
      // unrelated event Y -- a domain-relation declaration, object=address(0) -- is signed at
      // sequence=5 and delivered FIRST. Before the fix, this would have permanently blocked X's
      // revoke (4 is not > lastAppliedSequence=5, evaluated against ONE shared counter). After
      // the fix, X and Y are different objects and do not share a sequence space.
      const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
      const domainBAddress = await domainB.getAddress();
      await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);

      const declareX = await buildBoardConsentMessage(domainAAdmin, domainBAddress, {
        destinationDomainId: domainBAdmin.address, board: board.address,
        stackId: "board-x-stack", deviceId: "", deviceIdPrefixes: ["device-x-"], sequence: 3,
      });
      await submitBuilt(domainB, domainAAdmin, board, declareX);

      const revokeX = {
        msgType: MsgType.BoardConsentRevoked,
        sourceDomainId: domainAAdmin.address, destinationDomainId: domainBAdmin.address,
        board: board.address, stackId: "board-x-stack", deviceId: "",
        deviceIdPrefixes: [] as string[], isProvider: false, isConsumer: false, sequence: 4,
      };
      const revokeXSig = await signMessage(domainAAdmin, domainBAddress, revokeX);

      const declareYIndependent = {
        msgType: MsgType.DomainRelationDeclared,
        sourceDomainId: domainAAdmin.address, destinationDomainId: domainBAdmin.address,
        board: ethers.ZeroAddress, stackId: "", deviceId: "",
        deviceIdPrefixes: [] as string[], isProvider: true, isConsumer: false, sequence: 5,
      };
      const declareYSig = await signMessage(domainAAdmin, domainBAddress, declareYIndependent);

      // Y (sequence=5, object=address(0)) is delivered first...
      await domainB.submitCrossDomainMessage(declareYIndependent, declareYSig.v, declareYSig.r, declareYSig.s);
      // ...then X's revoke (sequence=4, object=board.address) arrives -- still accepted, because
      // it is only compared against board.address's own history (still at 3), not Y's.
      await expect(
        domainB.submitCrossDomainMessage(revokeX, revokeXSig.v, revokeXSig.r, revokeXSig.s)
      ).to.not.be.reverted;
      expect((await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "board-x-stack")).active).to.be.false;
    });
  });
});
