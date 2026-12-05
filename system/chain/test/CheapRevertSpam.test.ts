import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

// M24 vector 3: submitCrossDomainMessage, approveViaFederation and reconcileFederatedRequest are
// all permissionless by design (CLAUDE.md sez. 5) -- authorization comes entirely from what the
// call re-derives on-chain (a verified signature, a live consent match), never from msg.sender.
// This means anyone can attempt any of the three and pay only their OWN gas for a doomed-to-fail
// attempt -- no victim ever pays gas for someone else's failed call (Solidity requires reverted
// on-chain, but the caller who submitted the reverting tx is the one who pays for the gas
// consumed up to the revert point). These tests quantify exactly how cheap (or not) a wasted
// attempt is, relative to a successful call -- see
// evaluation/m24/scenarios/03_relayer_load_under_revert_spam.sh for the real-infra confirmation
// that the relayer's own RPC/read load (not gas) is the actual externality an attacker can
// impose. Measured, not assumed: submitCrossDomainMessage and approveViaFederation are indeed
// cheaper to fail than to succeed (their failing check sits before the expensive work), but
// reconcileFederatedRequest is the opposite -- failing it is MORE expensive, see its own test
// below for the measured reason.
//
// A reverting call is deliberately sent with an explicit gasLimit (bypassing ethers' automatic
// estimateGas, which would throw client-side before the tx is ever mined) so it actually lands
// on-chain and its receipt.gasUsed can be read.

enum MsgType {
  DomainRelationDeclared = 0,
  DomainRelationRevoked = 1,
  BoardConsentDeclared = 2,
  BoardConsentRevoked = 3,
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

// Hardhat network throws client-side on any reverted transaction, explicit gasLimit or not
// (this is Hardhat-specific -- a real node would just mine it with status 0). The thrown error
// still carries the real transactionHash of the mined-but-reverted tx, so the actual gasUsed is
// recoverable from its receipt -- this is what lets a doomed call's real on-chain cost be
// measured here instead of only inferred.
async function sendAndGetGas(txPromise: Promise<any>): Promise<{ gasUsed: bigint; reverted: boolean }> {
  try {
    const tx = await txPromise;
    const receipt = await tx.wait();
    return { gasUsed: receipt!.gasUsed, reverted: receipt!.status === 0 };
  } catch (e: any) {
    if (!e.transactionHash) {
      throw e;
    }
    const receipt = await ethers.provider.getTransactionReceipt(e.transactionHash);
    return { gasUsed: receipt!.gasUsed, reverted: receipt!.status === 0 };
  }
}

describe("Cheap revert spam on permissionless functions (M24 vector 3)", function () {
  async function deployFixture() {
    const [admin, hostAdmin, remoteDomainAdmin, board, attacker] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);
    const federationAddress = await federationConsent.getAddress();

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(federationAddress);

    return { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board, attacker };
  }

  describe("submitCrossDomainMessage", function () {
    it("A doomed call (invalid signature) costs meaningfully less gas than a successful one", async function () {
      // Uses DomainRelationDeclared, not BoardConsentDeclared: since the Experiment B remediation
      // (full closure), submitCrossDomainMessage rejects BoardConsentDeclared unconditionally
      // (mandatory board-auth path), so it can no longer have a "successful" run on the base path
      // to compare against for that msgType specifically. DomainRelationDeclared remains on the
      // base path and exercises the exact same signature-check-then-apply structure this test is
      // about (permissionless, cheap-revert-on-bad-signature).
      const { federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, board, attacker } =
        await loadFixture(deployFixture);
      await federationConsent.connect(hostAdmin).registerTrustedRemoteSigner(remoteDomainAdmin.address, remoteDomainAdmin.address);

      const message = {
        msgType: MsgType.DomainRelationDeclared,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: ethers.ZeroAddress,
        stackId: "",
        deviceId: "",
        deviceIdPrefixes: [] as string[],
        isProvider: true,
        isConsumer: false,
        sequence: 1,
      };

      // Successful: signed by the correct (registered) remote domain admin.
      const validSig = await signMessage(remoteDomainAdmin, federationAddress, message);
      const success = await sendAndGetGas(
        federationConsent.connect(attacker).submitCrossDomainMessage(message, validSig.v, validSig.r, validSig.s)
      );
      expect(success.reverted).to.be.false;

      // Doomed: signed by the attacker itself, not the registered trusted signer.
      const badMessage = { ...message, sequence: 2 };
      const invalidSig = await signMessage(attacker, federationAddress, badMessage);
      const failure = await sendAndGetGas(
        federationConsent
          .connect(attacker)
          .submitCrossDomainMessage(badMessage, invalidSig.v, invalidSig.r, invalidSig.s, { gasLimit: 500_000 })
      );
      expect(failure.reverted).to.be.true;
      expect(failure.gasUsed).to.be.lessThan(success.gasUsed);
    });
  });

  describe("approveViaFederation", function () {
    it("A doomed call (no matching consent) costs meaningfully less gas than a successful one", async function () {
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board, attacker } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).registerTrustedRemoteSigner(remoteDomainAdmin.address, remoteDomainAdmin.address);
      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      const message = {
        msgType: MsgType.BoardConsentDeclared,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: board.address,
        stackId: "fleet-x",
        deviceId: "",
        deviceIdPrefixes: ["device-x-"],
        isProvider: false,
        isConsumer: false,
        sequence: 1,
      };
      await submitBoardConsentMessage(federationConsent, remoteDomainAdmin, board, message);

      await onboardingTrust.connect(admin).requestOnboarding("device-x-01", board.address);
      await onboardingTrust.connect(admin).requestOnboarding("unrelated-device", board.address);

      const success = await sendAndGetGas(
        onboardingTrust.connect(attacker).approveViaFederation(0, remoteDomainAdmin.address)
      );
      expect(success.reverted).to.be.false;

      const failure = await sendAndGetGas(
        onboardingTrust.connect(attacker).approveViaFederation(1, remoteDomainAdmin.address, { gasLimit: 500_000 })
      );
      expect(failure.reverted).to.be.true;
      expect(failure.gasUsed).to.be.lessThan(success.gasUsed);
    });
  });

  describe("reconcileFederatedRequest", function () {
    it("A doomed call (match still holds, nothing to reconcile) is now CHEAPER than a successful one -- FIX 4 reversed the pre-fix anomaly, same cheap-revert pattern as submitCrossDomainMessage/approveViaFederation", async function () {
      // Updated finding after FIX 4 (chain/contracts/FederationConsent.sol): this test used to
      // document the opposite direction, back when matchCrossDomainConsent scanned the board's
      // declared stacks/prefixes linearly -- an inactive consent was skipped cheaply
      // (`if (!consent.active) continue;`), but a still-active one required a real prefix
      // comparison, so the doomed call (matched == true, reverts here) paid more than the eventual
      // successful one (matched == false, cheap continue). FIX 4 replaced that scan with an O(1)
      // index keyed by each of deviceId's own candidate prefix lengths: a match now lets the loop
      // `break` early (fewer index lookups), while a genuine non-match (the successful
      // reconciliation case, post-revoke) must exhaust every candidate length up to the full
      // deviceId length. Net effect is now the same as the other two permissionless functions in
      // this file: failing here offers no attacker advantage -- if anything, it's cheaper.
      const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, board, attacker } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).registerTrustedRemoteSigner(remoteDomainAdmin.address, remoteDomainAdmin.address);
      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      const message = {
        msgType: MsgType.BoardConsentDeclared,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: board.address,
        stackId: "fleet-x",
        deviceId: "",
        deviceIdPrefixes: ["device-x-"],
        isProvider: false,
        isConsumer: false,
        sequence: 1,
      };
      await submitBoardConsentMessage(federationConsent, remoteDomainAdmin, board, message);

      await onboardingTrust.connect(admin).requestOnboarding("device-x-01", board.address);
      await onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address);

      // Doomed: consent still matches, nothing decayed yet.
      const failure = await sendAndGetGas(
        onboardingTrust.connect(attacker).reconcileFederatedRequest(0, { gasLimit: 500_000 })
      );
      expect(failure.reverted).to.be.true;

      // Now revoke so a genuine reconciliation succeeds.
      const revokeMessage = {
        msgType: MsgType.BoardConsentRevoked,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: board.address,
        stackId: "fleet-x",
        deviceId: "",
        deviceIdPrefixes: [] as string[],
        isProvider: false,
        isConsumer: false,
        sequence: 2,
      };
      const revokeSig = await signMessage(remoteDomainAdmin, federationAddress, revokeMessage);
      await federationConsent.submitCrossDomainMessage(revokeMessage, revokeSig.v, revokeSig.r, revokeSig.s);

      const success = await sendAndGetGas(onboardingTrust.connect(attacker).reconcileFederatedRequest(0));
      expect(success.reverted).to.be.false;

      expect(failure.gasUsed).to.be.lessThan(success.gasUsed);
    });
  });
});
