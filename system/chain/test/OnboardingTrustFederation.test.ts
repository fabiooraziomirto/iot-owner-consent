import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

// M19: OnboardingTrust now references a FederationConsent instance and can approve a request
// based on matchCrossDomainConsent, as a second authorization path alongside the pre-existing
// local-allowlist approve(). These tests exercise the real EIP-712 signature/verification flow
// already validated in FederationCrossDomain.test.ts (M15) -- no mock, per CLAUDE.md sez. 7.

enum MsgType {
  DomainRelationDeclared = 0,
  DomainRelationRevoked = 1,
  BoardConsentDeclared = 2,
  BoardConsentRevoked = 3,
}

enum AuthPath {
  LocalAllowlist = 0,
  Federation = 1,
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

describe("OnboardingTrust - federation authorization path (M19)", function () {
  const STACK_ID = "fleet-x";
  const DEVICE_PREFIXES = ["device-x-"];
  const DEVICE_ID = "device-x-01";

  async function deployFixture() {
    const [admin, hostAdmin, remoteDomainAdmin, board, otherAccount] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);
    const federationAddress = await federationConsent.getAddress();

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(federationAddress);

    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const leasingRegistry = await LeasingRegistry.deploy(
      await onboardingTrust.getAddress(),
      federationAddress,
      30 * 24 * 60 * 60
    );

    return {
      federationConsent,
      federationAddress,
      onboardingTrust,
      leasingRegistry,
      admin,
      hostAdmin,
      remoteDomainAdmin,
      board,
      otherAccount,
    };
  }

  /** Registers remoteDomainAdmin as its own trusted signer and mirrors a BoardConsentDeclared for `board`. */
  async function mirrorBoardConsent(
    federationConsent: any,
    federationAddress: string,
    hostAdmin: HardhatEthersSigner,
    remoteDomainAdmin: HardhatEthersSigner,
    board: HardhatEthersSigner,
    stackId: string,
    deviceIdPrefixes: string[]
  ) {
    await federationConsent
      .connect(hostAdmin)
      .registerTrustedRemoteSigner(remoteDomainAdmin.address, remoteDomainAdmin.address);

    const identity = {
      msgType: 4 as MsgType, sourceDomainId: remoteDomainAdmin.address,
      destinationDomainId: hostAdmin.address, board: board.address, stackId: "",
      deviceId: DEVICE_ID, deviceIdPrefixes: [], isProvider: false, isConsumer: false, sequence: 1,
    };
    const identitySig = await signMessage(remoteDomainAdmin, federationAddress, identity);
    await federationConsent.submitCrossDomainMessage(identity, identitySig.v, identitySig.r, identitySig.s);

    const message = {
      msgType: MsgType.BoardConsentDeclared,
      sourceDomainId: remoteDomainAdmin.address,
      destinationDomainId: hostAdmin.address,
      board: board.address,
      stackId,
      deviceId: "",
      deviceIdPrefixes,
      isProvider: false,
      isConsumer: false,
      sequence: 2,
    };
    // Post-remediation (Experiment B, full closure): BoardConsentDeclared now requires the
    // board's own signature too -- submitted via submitCrossDomainMessageWithBoardAuth.
    await submitBoardConsentMessage(federationConsent, remoteDomainAdmin, board, message);
  }

  describe("approveViaFederation - happy path", function () {
    it("Should approve a request whose device matches the dual consent, and leave LeasingRegistry able to lease it", async function () {
      const { federationConsent, federationAddress, onboardingTrust, leasingRegistry, admin, hostAdmin, remoteDomainAdmin, board, otherAccount } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);

      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);

      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address))
        .to.emit(onboardingTrust, "OnboardingApprovedViaFederation")
        .withArgs(0, DEVICE_ID, remoteDomainAdmin.address, board.address, STACK_ID);

      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(1); // Status.Approved
      expect(req.authPath).to.equal(AuthPath.Federation);
      expect(req.remoteDomainId).to.equal(remoteDomainAdmin.address);

      const authInfo = await onboardingTrust.getDeviceAuthInfo(DEVICE_ID);
      expect(authInfo.status).to.equal(1);
      expect(authInfo.authPath).to.equal(AuthPath.Federation);
      expect(authInfo.remoteDomainId).to.equal(remoteDomainAdmin.address);
      expect(authInfo.owner).to.equal(board.address);

      // Decoupling check (M19 decision 4): LeasingRegistry only cares about Approved status.
      // FIX 1: leaseNode's caller must also match the device's registered owner -- for a
      // federated request that owner is the board's own address, not an arbitrary account.
      await expect(leasingRegistry.connect(board).leaseNode(DEVICE_ID))
        .to.emit(leasingRegistry, "NodeLeased")
        .withArgs(DEVICE_ID, board.address);
    });

    it("Should be callable by anyone (permissionless), not just the requester or a designated owner", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board, otherAccount } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);

      await expect(onboardingTrust.connect(otherAccount).approveViaFederation(0, remoteDomainAdmin.address)).to.not.be.reverted;
    });
  });

  describe("approveViaFederation - match failed", function () {
    it("Should revert if the deviceId does not match any declared board prefix", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);

      await onboardingTrust.connect(admin).requestOnboarding("unrelated-device-01", board.address);

      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address)).to.be.revertedWith(
        "Federation consent not matched"
      );
      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(0); // Status.Pending
    });

    it("Should revert if the domain relation was never declared, even with a matching board consent", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } =
        await loadFixture(deployFixture);

      // No declareDomainRelation call at all -- only the board-level manifest is mirrored.
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);

      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address)).to.be.revertedWith(
        "Federation consent not matched"
      );
    });

    it("Should revert if the board consent was valid at declare time but revoked before approveViaFederation is mined", async function () {
      // Regresses the race window explicitly: matchCrossDomainConsent is a `view` re-read fresh
      // in the same tx as approveViaFederation, so a revocation mined before the approval tx
      // must be visible to it -- this proves that, rather than leaving it implicit.
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);

      // Board revokes its consent on the home domain; the relayer mirrors it here as a
      // BoardConsentRevoked message follows identity then BoardConsentDeclared.
      const revokeMessage = {
        msgType: MsgType.BoardConsentRevoked,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: board.address,
        stackId: STACK_ID,
        deviceId: "",
        deviceIdPrefixes: [] as string[],
        isProvider: false,
        isConsumer: false,
        sequence: 3,
      };
      const { v, r, s } = await signMessage(remoteDomainAdmin, federationAddress, revokeMessage);
      await federationConsent.submitCrossDomainMessage(revokeMessage, v, r, s);

      // Only now does the (already pending) approval request get mined.
      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address)).to.be.revertedWith(
        "Federation consent not matched"
      );
      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(0); // Status.Pending
    });
  });

  describe("approveViaFederation - no relation/manifest declared at all", function () {
    it("Should revert on a freshly deployed domain with no relation and no trusted signer registered", async function () {
      const { onboardingTrust, admin, remoteDomainAdmin, board } = await loadFixture(deployFixture);

      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);

      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address)).to.be.revertedWith(
        "Federation consent not matched"
      );
    });
  });

  describe("local allowlist path - no regression", function () {
    it("Should still approve via the classic owner-signed path, unaffected by the federation path", async function () {
      const { onboardingTrust, admin, otherAccount: owner } = await loadFixture(deployFixture);

      await onboardingTrust.connect(admin).requestOnboarding("legacy-device-01", owner.address);
      await expect(onboardingTrust.connect(owner).approve(0))
        .to.emit(onboardingTrust, "OnboardingApproved")
        .withArgs(0, "legacy-device-01", owner.address);

      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(1); // Status.Approved
      expect(req.authPath).to.equal(AuthPath.LocalAllowlist);
      expect(req.remoteDomainId).to.equal(ethers.ZeroAddress);
    });
  });

  describe("cross-path collision", function () {
    it("Should reject approveViaFederation on a request already approved via the local allowlist", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);

      // board doubles as the request's `owner`, so it can also approve via the classic path.
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await onboardingTrust.connect(board).approve(0);

      await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address)).to.be.revertedWith(
        "Request not pending"
      );
    });

    it("Should reject the classic approve() on a request already approved via federation", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);

      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address);

      await expect(onboardingTrust.connect(board).approve(0)).to.be.revertedWith("Request not pending");
    });
  });

  describe("reconcileFederatedRequest (M20)", function () {
    async function approveViaFederationFixture() {
      const fixture = await deployFixture();
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } = fixture;

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address);

      return fixture;
    }

    it("Should transition to FederationInvalidated once the board revokes its consent", async function () {
      const { federationConsent, federationAddress, onboardingTrust, leasingRegistry, hostAdmin, remoteDomainAdmin, board, otherAccount } =
        await loadFixture(approveViaFederationFixture);

      const revokeMessage = {
        msgType: MsgType.BoardConsentRevoked,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: board.address,
        stackId: STACK_ID,
        deviceId: "",
        deviceIdPrefixes: [] as string[],
        isProvider: false,
        isConsumer: false,
        sequence: 3,
      };
      const { v, r, s } = await signMessage(remoteDomainAdmin, federationAddress, revokeMessage);
      await federationConsent.submitCrossDomainMessage(revokeMessage, v, r, s);

      await expect(onboardingTrust.reconcileFederatedRequest(0))
        .to.emit(onboardingTrust, "OnboardingFederationInvalidated")
        .withArgs(0, DEVICE_ID, remoteDomainAdmin.address, board.address);

      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(4); // Status.FederationInvalidated

      // Decoupling check: LeasingRegistry sees the new status through the exact same
      // getDeviceStatus() interface, unchanged, and simply treats it as "not Approved".
      await expect(leasingRegistry.connect(otherAccount).leaseNode(DEVICE_ID)).to.be.revertedWith(
        "Node not approved"
      );
    });

    it("M38-B predicate: after a mirrored revoke, invalidates the prior approval and rejects a new federated approval", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } =
        await loadFixture(approveViaFederationFixture);

      const revokeMessage = {
        msgType: MsgType.BoardConsentRevoked,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: board.address,
        stackId: STACK_ID,
        deviceId: "",
        deviceIdPrefixes: [] as string[],
        isProvider: false,
        isConsumer: false,
        sequence: 3,
      };
      const { v, r, s } = await signMessage(remoteDomainAdmin, federationAddress, revokeMessage);
      await federationConsent.submitCrossDomainMessage(revokeMessage, v, r, s);
      await onboardingTrust.reconcileFederatedRequest(0);

      expect((await onboardingTrust.requests(0)).status).to.equal(4); // FederationInvalidated

      // A distinct device avoids the identity-binding guard: the rejection is caused by the
      // revoked remote consent, not by a duplicate onboarding request.
      await onboardingTrust.connect(admin).requestOnboarding("device-x-02", board.address);
      await expect(onboardingTrust.approveViaFederation(1, remoteDomainAdmin.address)).to.be.revertedWith(
        "Federation consent not matched"
      );
      expect((await onboardingTrust.requests(1)).status).to.equal(0); // Pending
    });

    it("Should transition to FederationInvalidated once the hosting domain revokes the domain relation", async function () {
      const { onboardingTrust, federationConsent, hostAdmin, remoteDomainAdmin, board } = await loadFixture(
        approveViaFederationFixture
      );

      await federationConsent.connect(hostAdmin).revokeDomainRelation(remoteDomainAdmin.address);

      await expect(onboardingTrust.reconcileFederatedRequest(0))
        .to.emit(onboardingTrust, "OnboardingFederationInvalidated")
        .withArgs(0, DEVICE_ID, remoteDomainAdmin.address, board.address);

      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(4); // Status.FederationInvalidated
    });

    it("Should be callable by anyone (permissionless), same as approveViaFederation", async function () {
      const { onboardingTrust, federationConsent, hostAdmin, remoteDomainAdmin, otherAccount } = await loadFixture(
        approveViaFederationFixture
      );
      await federationConsent.connect(hostAdmin).revokeDomainRelation(remoteDomainAdmin.address);

      await expect(onboardingTrust.connect(otherAccount).reconcileFederatedRequest(0)).to.not.be.reverted;
    });

    it("Should revert if the federation consent still matches (nothing decayed)", async function () {
      const { onboardingTrust } = await loadFixture(approveViaFederationFixture);

      await expect(onboardingTrust.reconcileFederatedRequest(0)).to.be.revertedWith(
        "Federation consent still matches"
      );
    });

    it("Should revert if the request is not Approved", async function () {
      const { onboardingTrust, admin, board } = await loadFixture(deployFixture);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);

      await expect(onboardingTrust.reconcileFederatedRequest(0)).to.be.revertedWith("Request not approved");
    });

    it("Should revert if the request was approved via the local allowlist, not federation", async function () {
      const { onboardingTrust, admin, otherAccount: owner } = await loadFixture(deployFixture);
      await onboardingTrust.connect(admin).requestOnboarding("legacy-device-01", owner.address);
      await onboardingTrust.connect(owner).approve(0);

      await expect(onboardingTrust.reconcileFederatedRequest(0)).to.be.revertedWith("Not a federated request");
    });
  });
});
