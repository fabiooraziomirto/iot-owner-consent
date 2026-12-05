import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { signAdminMessage, signBoardAuth, type BoardAuthBinding } from "./helpers/boardAuth";

// Pre-submission review, P0 #2 (paper/REVIEW_PRE_SUBMISSION.md): submitCrossDomainMessage alone
// lets a dishonest-but-registered remote admin fabricate a BoardConsentDeclared message for a
// board that never actually called declareBoardConsent on the source chain -- Core Adversarial
// sc.2 (evaluation/m17/scenarios/02_domain_admin_attestor_trust.sh) demonstrates exactly this,
// and it remains a disclosed, accepted limit ("Domain Admin as trusted attestor",
// Table tab:limits) for the BASE protocol. This suite covers the ADDITIVE, stronger path
// (submitCrossDomainMessageWithBoardAuth, FederationConsent.sol) that closes this specific gap
// for callers who use it: an extra signature from the board itself, over content the admin alone
// cannot produce, independent of and unforgeable by a dishonest admin.
//
// Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 2): this fixture already deploys TWO
// real FederationConsent instances (domainA = source, domainB = destination), so it now signs
// real instance-binding fields (sourceChainId/sourceVerifyingContract/destinationChainId/
// destinationVerifyingContract) instead of the old bare (sourceDomainId, destinationDomainId)
// address pair. Signing/digest logic is imported from ./helpers/boardAuth so this suite can never
// silently drift from FederationConsent.sol's _boardAuthDigest.
enum MsgType {
  DomainRelationDeclared = 0,
  DomainRelationRevoked = 1,
  BoardConsentDeclared = 2,
  BoardConsentRevoked = 3,
  DeviceIdentityDeclared = 4,
  DeviceIdentityRevoked = 5,
}

type Message = {
  msgType: MsgType; sourceDomainId: string; destinationDomainId: string; board: string;
  stackId: string; deviceId: string; deviceIdPrefixes: string[];
  isProvider: boolean; isConsumer: boolean; sequence: number | bigint;
};

describe("FederationConsent - board-signed cross-domain authorization (paper P0 #2)", function () {
  async function deployTwoDomainsFixture() {
    const [domainAAdmin, domainBAdmin, board, attackerBoard] = await ethers.getSigners();
    const Contract = await ethers.getContractFactory("FederationConsent");
    const domainA = await Contract.deploy(domainAAdmin.address);
    const domainB = await Contract.deploy(domainBAdmin.address);
    await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);
    const network = await ethers.provider.getNetwork();
    const binding: BoardAuthBinding = {
      sourceChainId: network.chainId,
      sourceVerifyingContract: await domainA.getAddress(),
      destinationChainId: network.chainId,
      destinationVerifyingContract: await domainB.getAddress(),
    };
    return { domainA, domainB, domainAAdmin, domainBAdmin, board, attackerBoard, binding };
  }

  function baseMessage(overrides: Partial<Message>, domainAAdmin: HardhatEthersSigner, domainBAdmin: HardhatEthersSigner, board: HardhatEthersSigner): Message {
    return {
      msgType: MsgType.BoardConsentDeclared,
      sourceDomainId: domainAAdmin.address,
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "fleet-a",
      deviceId: "",
      deviceIdPrefixes: ["device-a-"],
      isProvider: false,
      isConsumer: false,
      sequence: 1,
      ...overrides,
    };
  }

  it("accepts a BoardConsentDeclared message when BOTH the admin's attestation and the real board's own signature are present", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg = baseMessage({}, domainAAdmin, domainBAdmin, board);
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
    const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
    const boardAuth = await signBoardAuth(board, msg, 1, validUntil, binding);

    await expect(
      domainB.submitCrossDomainMessageWithBoardAuth(msg, adminSig.v, adminSig.r, adminSig.s, boardAuth)
    ).to.emit(domainB, "BoardConsentAuthorizedByBoard").withArgs(board.address, domainBAdmin.address, 1);

    const consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-a");
    expect(consent.active).to.equal(true);
  });

  it("closes Core Adversarial sc.2: a genuine admin signature ALONE (no real board cooperation) is rejected -- the exact fabrication scenario 02_domain_admin_attestor_trust.sh demonstrates against the base protocol", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board, attackerBoard, binding } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    // The admin genuinely signs (this is the REAL admin key, not a stolen one -- exactly Core
    // Adversarial sc.2's premise: "the legitimate domainAdmin lies about their own domain's
    // state") a BoardConsentDeclared message for `board`, who never called declareBoardConsent.
    const msg = baseMessage({}, domainAAdmin, domainBAdmin, board);
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
    const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
    // The admin cannot produce `board`'s signature -- only impersonate it with a DIFFERENT key
    // (attackerBoard), which will not recover to msg.board.
    const forgedBoardAuth = await signBoardAuth(attackerBoard, msg, 1, validUntil, binding);

    await expect(
      domainB.submitCrossDomainMessageWithBoardAuth(msg, adminSig.v, adminSig.r, adminSig.s, forgedBoardAuth)
    ).to.be.revertedWith("Board authorization invalid");

    const consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-a");
    expect(consent.active).to.equal(false);
  });

  it("FIXED (Experiment B, full closure): the BASE protocol (submitCrossDomainMessage) now REJECTS BoardConsentDeclared unconditionally -- the stronger path is mandatory, not opt-in, for this msgType", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg = baseMessage({}, domainAAdmin, domainBAdmin, board);
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);

    // Before this fix, a genuine admin signature ALONE was sufficient here (same fabrication as
    // Core Adversarial sc.2, closed above only for callers who opted into the stronger path).
    // Now the base path rejects this msgType outright, closing the gap at the system level.
    await expect(
      domainB.submitCrossDomainMessage(msg, adminSig.v, adminSig.r, adminSig.s)
    ).to.be.revertedWith("BoardConsentDeclared requires submitCrossDomainMessageWithBoardAuth");
    const consent = await domainB.remoteBoardConsents(domainAAdmin.address, board.address, "fleet-a");
    expect(consent.active).to.equal(false);
  });

  it("other message types (e.g. DomainRelationDeclared) remain on the base path, unaffected by the BoardConsentDeclared restriction", async function () {
    const { domainB, domainAAdmin, domainBAdmin } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg = baseMessage(
      { msgType: MsgType.DomainRelationDeclared, board: ethers.ZeroAddress, stackId: "", deviceIdPrefixes: [], isProvider: true },
      domainAAdmin, domainBAdmin, domainAAdmin
    );
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
    await expect(domainB.submitCrossDomainMessage(msg, adminSig.v, adminSig.r, adminSig.s)).to.not.be.reverted;
  });

  it("rejects a replayed board-authorization nonce", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg1 = baseMessage({ sequence: 1 }, domainAAdmin, domainBAdmin, board);
    const adminSig1 = await signAdminMessage(domainAAdmin, domainBAddress, msg1);
    const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
    const boardAuth = await signBoardAuth(board, msg1, 7, validUntil, binding);
    await domainB.submitCrossDomainMessageWithBoardAuth(msg1, adminSig1.v, adminSig1.r, adminSig1.s, boardAuth);

    // A second, different message (revoke then re-declare, sequence 2) reusing the SAME
    // board-auth nonce=7 must be rejected, even though it is otherwise validly signed by the
    // board for this content (nonce reuse is what anti-replay guards against, regardless of
    // whether the replayed signature happens to cover matching content).
    const msg2 = baseMessage({ sequence: 2, stackId: "fleet-a-v2" }, domainAAdmin, domainBAdmin, board);
    const adminSig2 = await signAdminMessage(domainAAdmin, domainBAddress, msg2);
    const reusedBoardAuth = await signBoardAuth(board, msg2, 7, validUntil, binding);
    await expect(
      domainB.submitCrossDomainMessageWithBoardAuth(msg2, adminSig2.v, adminSig2.r, adminSig2.s, reusedBoardAuth)
    ).to.be.revertedWith("Board authorization nonce already used");
  });

  it("rejects an expired board authorization", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg = baseMessage({}, domainAAdmin, domainBAdmin, board);
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const expiredBoardAuth = await signBoardAuth(board, msg, 1, now - 1, binding); // already in the past

    await expect(
      domainB.submitCrossDomainMessageWithBoardAuth(msg, adminSig.v, adminSig.r, adminSig.s, expiredBoardAuth)
    ).to.be.revertedWith("Board authorization expired");
  });

  it("rejects a board authorization attached to a message type other than BoardConsentDeclared", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg = baseMessage(
      { msgType: MsgType.DomainRelationDeclared, board: ethers.ZeroAddress, isProvider: true, deviceIdPrefixes: [] },
      domainAAdmin, domainBAdmin, board
    );
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
    const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
    const boardAuth = await signBoardAuth(board, msg, 1, validUntil, binding);

    await expect(
      domainB.submitCrossDomainMessageWithBoardAuth(msg, adminSig.v, adminSig.r, adminSig.s, boardAuth)
    ).to.be.revertedWith("Board auth only applies to BoardConsentDeclared");
  });

  it("rejects a board authorization whose destinationVerifyingContract points at a different instance (obiezione 2 regression)", async function () {
    const { domainA, domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg = baseMessage({}, domainAAdmin, domainBAdmin, board);
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
    const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
    // Signed for domainA's address as the destination instead of domainB's -- the real target of
    // this call -- simulating a board authorization that was actually intended for a different
    // deployed instance (e.g. a redeploy reusing the same domainAdmin address).
    const wrongBinding: BoardAuthBinding = { ...binding, destinationVerifyingContract: await domainA.getAddress() };
    const boardAuth = await signBoardAuth(board, msg, 1, validUntil, wrongBinding);

    await expect(
      domainB.submitCrossDomainMessageWithBoardAuth(msg, adminSig.v, adminSig.r, adminSig.s, boardAuth)
    ).to.be.revertedWith("Board authorization not for this contract");
  });

  it("rejects a board authorization whose destinationChainId does not match the destination's own chain (obiezione 2 regression)", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
    const domainBAddress = await domainB.getAddress();
    const msg = baseMessage({}, domainAAdmin, domainBAdmin, board);
    const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
    const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
    const wrongBinding: BoardAuthBinding = { ...binding, destinationChainId: binding.destinationChainId + 1n };
    const boardAuth = await signBoardAuth(board, msg, 1, validUntil, wrongBinding);

    await expect(
      domainB.submitCrossDomainMessageWithBoardAuth(msg, adminSig.v, adminSig.r, adminSig.s, boardAuth)
    ).to.be.revertedWith("Board authorization not for this chain");
  });

  describe("setBoardAuthorization / getBoardAuthorization (source-chain self-publication, Experiment B full closure)", function () {
    it("the board publishes a valid authorization on its OWN (source) chain, readable back via getBoardAuthorization", async function () {
      const { domainA, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
      await domainA.connect(board).declareBoardConsent(domainBAdmin.address, "fleet-a", ["device-a-"]);

      const virtualMsg = baseMessage(
        { sourceDomainId: domainAAdmin.address, destinationDomainId: domainBAdmin.address, stackId: "fleet-a", deviceIdPrefixes: ["device-a-"] },
        domainAAdmin, domainBAdmin, board
      );
      const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
      const boardAuth = await signBoardAuth(board, virtualMsg, 42, validUntil, binding);

      await expect(
        domainA.connect(board).setBoardAuthorization(domainBAdmin.address, "fleet-a", boardAuth)
      ).to.emit(domainA, "BoardAuthorizationSet").withArgs(board.address, domainBAdmin.address, "fleet-a", 42, validUntil);

      const stored = await domainA.getBoardAuthorization(board.address, domainBAdmin.address, "fleet-a");
      expect(stored.exists).to.equal(true);
      expect(stored.content.nonce).to.equal(42);
      expect(stored.content.validUntil).to.equal(validUntil);
    });

    it("rejects setBoardAuthorization for a stack with no active local consent", async function () {
      const { domainA, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
      const virtualMsg = baseMessage(
        { sourceDomainId: domainAAdmin.address, destinationDomainId: domainBAdmin.address, stackId: "never-declared", deviceIdPrefixes: ["device-a-"] },
        domainAAdmin, domainBAdmin, board
      );
      const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
      const boardAuth = await signBoardAuth(board, virtualMsg, 1, validUntil, binding);
      await expect(
        domainA.connect(board).setBoardAuthorization(domainBAdmin.address, "never-declared", boardAuth)
      ).to.be.revertedWith("No active board consent for this destination/stack");
    });

    it("rejects setBoardAuthorization signed by a different key than the caller (self-check)", async function () {
      const { domainA, domainAAdmin, domainBAdmin, board, attackerBoard, binding } = await loadFixture(deployTwoDomainsFixture);
      await domainA.connect(board).declareBoardConsent(domainBAdmin.address, "fleet-a", ["device-a-"]);
      const virtualMsg = baseMessage(
        { sourceDomainId: domainAAdmin.address, destinationDomainId: domainBAdmin.address, stackId: "fleet-a", deviceIdPrefixes: ["device-a-"] },
        domainAAdmin, domainBAdmin, board
      );
      const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
      const wrongBoardAuth = await signBoardAuth(attackerBoard, virtualMsg, 1, validUntil, binding);
      await expect(
        domainA.connect(board).setBoardAuthorization(domainBAdmin.address, "fleet-a", wrongBoardAuth)
      ).to.be.revertedWith("Board authorization signature invalid");
    });

    it("rejects setBoardAuthorization whose sourceVerifyingContract does not match the instance it is published on (obiezione 2 regression)", async function () {
      const { domainA, domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
      await domainA.connect(board).declareBoardConsent(domainBAdmin.address, "fleet-a", ["device-a-"]);
      const virtualMsg = baseMessage(
        { sourceDomainId: domainAAdmin.address, destinationDomainId: domainBAdmin.address, stackId: "fleet-a", deviceIdPrefixes: ["device-a-"] },
        domainAAdmin, domainBAdmin, board
      );
      const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
      // Signed as if for a different source instance (domainB's address) than the one this call
      // actually executes on (domainA) -- the self-check must catch this before it ever reaches
      // ecrecover-level scrutiny at a destination.
      const wrongBinding: BoardAuthBinding = { ...binding, sourceVerifyingContract: await domainB.getAddress() };
      const boardAuth = await signBoardAuth(board, virtualMsg, 1, validUntil, wrongBinding);
      await expect(
        domainA.connect(board).setBoardAuthorization(domainBAdmin.address, "fleet-a", boardAuth)
      ).to.be.revertedWith("Board authorization not for this contract");
    });

    it("a self-published authorization is later accepted end-to-end by submitCrossDomainMessageWithBoardAuth on the destination", async function () {
      const { domainA, domainB, domainAAdmin, domainBAdmin, board, binding } = await loadFixture(deployTwoDomainsFixture);
      await domainA.connect(board).declareBoardConsent(domainBAdmin.address, "fleet-a", ["device-a-"]);

      const msg = baseMessage({ stackId: "fleet-a" }, domainAAdmin, domainBAdmin, board);
      const validUntil = (await ethers.provider.getBlock("latest"))!.timestamp + 3600;
      const boardAuth = await signBoardAuth(board, msg, 99, validUntil, binding);
      await domainA.connect(board).setBoardAuthorization(domainBAdmin.address, "fleet-a", boardAuth);

      // The relayer reads it back from domainA instead of asking the board live. `stored.content`
      // is an ethers `Result` (read-only array-like proxy) -- rebuild a plain object before
      // passing it back into another contract call, which otherwise tries to assign into it.
      const stored = await domainA.getBoardAuthorization(board.address, domainBAdmin.address, "fleet-a");
      const storedContent = {
        nonce: stored.content.nonce,
        validUntil: stored.content.validUntil,
        sourceChainId: stored.content.sourceChainId,
        sourceVerifyingContract: stored.content.sourceVerifyingContract,
        destinationChainId: stored.content.destinationChainId,
        destinationVerifyingContract: stored.content.destinationVerifyingContract,
      };
      const domainBAddress = await domainB.getAddress();
      const adminSig = await signAdminMessage(domainAAdmin, domainBAddress, msg);
      await expect(
        domainB.submitCrossDomainMessageWithBoardAuth(
          msg, adminSig.v, adminSig.r, adminSig.s,
          { v: stored.v, r: stored.r, s: stored.s, content: storedContent }
        )
      ).to.not.be.reverted;
    });
  });
});
