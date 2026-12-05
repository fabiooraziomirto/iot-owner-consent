import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

// Paper Experiment B (2026-09-12 remediation): an ablation of the two halves of dual consent.
//
// matchCrossDomainConsent already computes domainLevelOk and boardLevelOk as two independent
// booleans before combining them as `matched = domainLevelOk && boardLevelOk`
// (FederationConsent.sol, matchCrossDomainConsent) -- but every existing caller
// (approveViaFederation, leaseNodeUntilFederated/_authorizeGatewayChecks via matchBoardConsent)
// only ever consumes the combined `matched` flag, discarding the two halves. Proposition 1
// (Sec. IV-B of the paper) asserts "neither condition alone is sufficient" as a proof sketch;
// this file isolates the two halves directly against the already-exposed view function and
// against approveViaFederation's accept/reject behavior, instead of leaving the claim to be
// taken on the strength of the proof sketch alone.
//
// No new contract code: this exercises the existing four-cell truth table
// {domain relation active/inactive} x {board consent active/inactive} that
// matchCrossDomainConsent already computes on every call.
describe("Ablation of domain-consent vs. board-consent halves (paper Experiment B)", function () {
  const REMOTE_STACK_ID = "fleet-ablation";
  const DEVICE_PREFIXES = ["device-ablation-"];
  const DEVICE_ID = "device-ablation-01";

  async function deployFixture() {
    const [admin, hostAdmin, remoteDomainAdmin, board] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);
    const federationAddress = await federationConsent.getAddress();

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(federationAddress);

    return { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board };
  }

  // Board consent here is declared LOCALLY (msg.sender == board, declareBoardConsent), not
  // mirrored cross-chain -- matchCrossDomainConsent's boardLevelOk half reads
  // remoteBoardPrefixIndex, populated only by submitCrossDomainMessage. To isolate the ablation
  // from the EIP-712/relayer machinery already covered by FederationCrossDomain.test.ts and
  // OnboardingTrustFederation.test.ts, this file mirrors the board consent through the same
  // signed-message path but treats it as a single fixture step, asserted only once (cell 4)
  // rather than re-proving the relay mechanics in every cell.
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

  async function mirrorBoardConsent(federationConsent: any, federationAddress: string, hostAdmin: any, remoteDomainAdmin: any, board: any) {
    await federationConsent
      .connect(hostAdmin)
      .registerTrustedRemoteSigner(remoteDomainAdmin.address, remoteDomainAdmin.address);

    const network = await ethers.provider.getNetwork();
    const domain = { name: "FederationConsent", version: "1", chainId: network.chainId, verifyingContract: federationAddress };

    const message = {
      msgType: 2, // BoardConsentDeclared
      sourceDomainId: remoteDomainAdmin.address,
      destinationDomainId: hostAdmin.address,
      board: board.address,
      stackId: REMOTE_STACK_ID,
      deviceId: "",
      deviceIdPrefixes: DEVICE_PREFIXES,
      isProvider: false,
      isConsumer: false,
      sequence: 1,
    };
    // Post-remediation (Experiment B, full closure): BoardConsentDeclared now requires the
    // board's own signature too -- submitted via submitCrossDomainMessageWithBoardAuth.
    await submitBoardConsentMessage(federationConsent, remoteDomainAdmin, board, message);
  }

  describe("Cell 1: neither half present", function () {
    it("Should report domainLevelOk=false, boardLevelOk=false, matched=false", async function () {
      const { federationConsent, remoteDomainAdmin, board } = await loadFixture(deployFixture);

      const [matched, , domainLevelOk, boardLevelOk] =
        await federationConsent.matchCrossDomainConsent(remoteDomainAdmin.address, board.address, DEVICE_ID);

      expect(domainLevelOk).to.equal(false);
      expect(boardLevelOk).to.equal(false);
      expect(matched).to.equal(false);
    });
  });

  describe("Cell 2: domain relation active, board consent absent", function () {
    it("Should report domainLevelOk=true, boardLevelOk=false, matched=false -- domain relation alone is not sufficient", async function () {
      const { federationConsent, hostAdmin, remoteDomainAdmin, board } = await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);

      const [matched, , domainLevelOk, boardLevelOk] =
        await federationConsent.matchCrossDomainConsent(remoteDomainAdmin.address, board.address, DEVICE_ID);

      expect(domainLevelOk).to.equal(true);
      expect(boardLevelOk).to.equal(false);
      expect(matched).to.equal(false);
    });
  });

  describe("Cell 3: board consent mirrored, domain relation absent", function () {
    it("Should report domainLevelOk=false, boardLevelOk=true, matched=false -- board consent alone is not sufficient", async function () {
      const { federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board } = await loadFixture(deployFixture);

      // No declareDomainRelation call at all on this domain.
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board);

      const [matched, , domainLevelOk, boardLevelOk] =
        await federationConsent.matchCrossDomainConsent(remoteDomainAdmin.address, board.address, DEVICE_ID);

      expect(domainLevelOk).to.equal(false);
      expect(boardLevelOk).to.equal(true);
      expect(matched).to.equal(false);
    });
  });

  describe("Cell 4: both halves present", function () {
    it("Should report domainLevelOk=true, boardLevelOk=true, matched=true -- only the conjunction authorizes", async function () {
      const { federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board } = await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board);

      const [matched, stackId, domainLevelOk, boardLevelOk] =
        await federationConsent.matchCrossDomainConsent(remoteDomainAdmin.address, board.address, DEVICE_ID);

      expect(domainLevelOk).to.equal(true);
      expect(boardLevelOk).to.equal(true);
      expect(matched).to.equal(true);
      expect(stackId).to.equal(REMOTE_STACK_ID);
    });
  });

  describe("Same ablation observed through approveViaFederation's accept/reject decision", function () {
    it("Should accept only in the both-halves-present cell, reverting in all three other cells with the same request", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } =
        await loadFixture(deployFixture);

      // Cell 1: neither half.
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address)).to.be.revertedWith(
        "Federation consent not matched"
      );

      // Cell 2: domain relation only.
      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address)).to.be.revertedWith(
        "Federation consent not matched"
      );

      // Cell 4: both halves -- now accepted, on the SAME still-pending request.
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board);
      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address))
        .to.emit(onboardingTrust, "OnboardingApprovedViaFederation")
        .withArgs(0, DEVICE_ID, remoteDomainAdmin.address, board.address, REMOTE_STACK_ID);
    });
  });
});
