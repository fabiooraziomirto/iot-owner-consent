import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

// M23: LeasingRegistryReactive (chain/contracts/eval/LeasingRegistryReactive.sol) is the real,
// on-chain implementation of the "reactive verification" alternative to M20's explicit
// reconciliation, discussed and rejected in CLAUDE.md's M20 log entry but never coded until now.
// These tests prove the behavioral difference from the production LeasingRegistry on-chain, not
// just in prose: same setup as OnboardingTrustFederation.test.ts (real EIP-712 signing, no mock,
// per CLAUDE.md sez. 7), deployed alongside the production registry for a direct comparison.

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

describe("LeasingRegistryReactive (M23 evaluation-only)", function () {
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
    const onboardingAddress = await onboardingTrust.getAddress();

    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const leasingRegistry = await LeasingRegistry.deploy(onboardingAddress, federationAddress, 30 * 24 * 60 * 60);

    const LeasingRegistryReactive = await ethers.getContractFactory("LeasingRegistryReactive");
    const reactiveRegistry = await LeasingRegistryReactive.deploy(onboardingAddress, federationAddress);

    return {
      federationConsent,
      federationAddress,
      onboardingTrust,
      leasingRegistry,
      reactiveRegistry,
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

  describe("LocalAllowlist device", function () {
    it("Should behave identically to the production LeasingRegistry", async function () {
      const { onboardingTrust, leasingRegistry, reactiveRegistry, admin, otherAccount: owner, board: leaser } =
        await loadFixture(deployFixture);

      await onboardingTrust.connect(admin).requestOnboarding("legacy-device-01", owner.address);
      await onboardingTrust.connect(owner).approve(0);

      // Production leasingRegistry.leaseNode now requires the caller to be the device's
      // registered owner (FIX 1) -- only the reactive registry's own leaseNode is exercised with
      // an arbitrary leaser below, since it has no such check.
      await expect(leasingRegistry.connect(owner).leaseNode("legacy-device-01"))
        .to.emit(leasingRegistry, "NodeLeased")
        .withArgs("legacy-device-01", owner.address);
      await expect(reactiveRegistry.connect(leaser).leaseNode("legacy-device-01"))
        .to.emit(reactiveRegistry, "NodeLeased")
        .withArgs("legacy-device-01", leaser.address);
    });

    it("Should revert if not approved, same message as the production LeasingRegistry", async function () {
      const { onboardingTrust, reactiveRegistry, admin, otherAccount: owner, board: leaser } =
        await loadFixture(deployFixture);

      await onboardingTrust.connect(admin).requestOnboarding("legacy-device-01", owner.address);

      await expect(reactiveRegistry.connect(leaser).leaseNode("legacy-device-01")).to.be.revertedWith(
        "Node not approved"
      );
    });
  });

  describe("Federation device with currently-matching consent", function () {
    it("Should lease successfully via live matchCrossDomainConsent re-verification", async function () {
      const {
        federationConsent,
        federationAddress,
        onboardingTrust,
        reactiveRegistry,
        admin,
        hostAdmin,
        remoteDomainAdmin,
        board,
        otherAccount,
      } = await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address);

      await expect(reactiveRegistry.connect(otherAccount).leaseNode(DEVICE_ID))
        .to.emit(reactiveRegistry, "NodeLeased")
        .withArgs(DEVICE_ID, otherAccount.address);
    });
  });

  describe("Federation device with consent revoked but not yet reconciled (the staleness window)", function () {
    async function approvedThenRevokedFixture() {
      const fixture = await deployFixture();
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board } = fixture;

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address);

      // Board revokes its consent, mirrored to the destination -- but reconcileFederatedRequest
      // (M20) is deliberately NEVER called here: this is exactly the staleness window M21
      // measured on real infrastructure, reproduced here as a controlled Hardhat scenario.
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

      return fixture;
    }

    it("Production LeasingRegistry still succeeds (trusts the stale cached Approved status)", async function () {
      const { leasingRegistry, board } = await loadFixture(approvedThenRevokedFixture);

      // The device's registered owner for a federated request is the board's own address
      // (see OnboardingTrust.Request.owner NatSpec) -- FIX 1 now requires the caller to match it.
      await expect(leasingRegistry.connect(board).leaseNode(DEVICE_ID))
        .to.emit(leasingRegistry, "NodeLeased")
        .withArgs(DEVICE_ID, board.address);
    });

    it("LeasingRegistryReactive correctly reverts (re-verifies live, sees the revoked consent)", async function () {
      const { reactiveRegistry, otherAccount } = await loadFixture(approvedThenRevokedFixture);

      await expect(reactiveRegistry.connect(otherAccount).leaseNode(DEVICE_ID)).to.be.revertedWith(
        "Federated consent no longer matches"
      );
    });
  });

  describe("gas comparison scaffold", function () {
    it("Reactive leaseNode for a federated device costs more gas than the production leaseNode (exact numbers measured in evaluation/m23)", async function () {
      const {
        federationConsent,
        federationAddress,
        onboardingTrust,
        leasingRegistry,
        reactiveRegistry,
        admin,
        hostAdmin,
        remoteDomainAdmin,
        board,
        otherAccount,
      } = await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      await mirrorBoardConsent(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, STACK_ID, DEVICE_PREFIXES);

      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address);
      // Owner of a federated device is the board's own address (FIX 1 requires the caller to match it).
      const prodTx = await leasingRegistry.connect(board).leaseNode(DEVICE_ID);
      const prodReceipt = await prodTx.wait();

      // Post-remediation fix (Experiment D): a new request for the same deviceId can no longer
      // supersede one that is still Approved -- revoke it first (same requester, authorized).
      await onboardingTrust.connect(admin).revoke(0);
      await onboardingTrust.connect(admin).requestOnboarding(DEVICE_ID, board.address);
      await onboardingTrust.approveViaFederation(1, remoteDomainAdmin.address);
      const reactiveTx = await reactiveRegistry.connect(otherAccount).leaseNode(DEVICE_ID);
      const reactiveReceipt = await reactiveTx.wait();

      expect(reactiveReceipt!.gasUsed).to.be.greaterThan(prodReceipt!.gasUsed);
    });
  });
});
