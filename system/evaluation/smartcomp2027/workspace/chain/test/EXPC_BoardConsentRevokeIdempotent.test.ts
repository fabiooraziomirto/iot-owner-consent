// Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 1, gate 2b) -- POST-FIX.
//
// _applyCrossDomainMessage's BoardConsentRevoked branch used to hard-revert
// ("Consent never mirrored") when the target consent was never mirrored (or already inactive).
// Under a real relayer/attestor, the corresponding declare can be permanently superseded before
// ever being relayed (relayer/attestor/service.py's _check_content_matches_source refuses to
// sign a declare whose content no longer matches the source's CURRENT state) -- there is then
// nothing to revoke at the destination, which is a benign outcome, not an error. Reverting it
// left a message the relayer could never successfully apply, feeding the head-of-line blocking
// this fix (together with chain_relayer.py's per-object outbox draining) closes.
//
// This is now an idempotent no-op, tracked via BoardConsentRevokeSuperseded instead of reverting.
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";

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
  return ethers.keccak256(ethers.concat(prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)))));
}

type Message = {
  msgType: MsgType; sourceDomainId: string; destinationDomainId: string; board: string;
  stackId: string; deviceId: string; deviceIdPrefixes: string[];
  isProvider: boolean; isConsumer: boolean; sequence: number | bigint;
};

async function signAndSubmit(domainB: any, signer: HardhatEthersSigner, msg: Message) {
  const network = await ethers.provider.getNetwork();
  const domain = { name: "FederationConsent", version: "1", chainId: network.chainId, verifyingContract: await domainB.getAddress() };
  const value = {
    msgType: msg.msgType, sourceDomainId: msg.sourceDomainId, destinationDomainId: msg.destinationDomainId,
    board: msg.board, stackId: msg.stackId, deviceId: msg.deviceId,
    deviceIdPrefixesHash: hashPrefixes(msg.deviceIdPrefixes),
    isProvider: msg.isProvider, isConsumer: msg.isConsumer, sequence: msg.sequence,
  };
  const signature = await signer.signTypedData(domain, EIP712_TYPES, value);
  const sig = ethers.Signature.from(signature);
  return domainB.submitCrossDomainMessage(msg, sig.v, sig.r, sig.s);
}

describe("Obiezione 1 / gate 2b: BoardConsentRevoked is idempotent when there is nothing to revoke", function () {
  async function deployFixture() {
    const [domainAAdmin, domainBAdmin, board] = await ethers.getSigners();
    const Contract = await ethers.getContractFactory("FederationConsent");
    const domainB = await Contract.deploy(domainBAdmin.address);
    await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);
    return { domainB, domainAAdmin, domainBAdmin, board };
  }

  function buildMsg(
    signer: HardhatEthersSigner,
    overrides: Partial<{ destinationDomainId: string; board: string; stackId: string; sequence: number; msgType: MsgType }>
  ): Message {
    return {
      msgType: MsgType.BoardConsentRevoked,
      sourceDomainId: signer.address,
      destinationDomainId: "",
      board: "",
      stackId: "stack-x",
      deviceId: "",
      deviceIdPrefixes: [],
      isProvider: false,
      isConsumer: false,
      sequence: 1,
      ...overrides,
    };
  }

  it("revoke of a NEVER-mirrored consent does not revert, and emits BoardConsentRevokeSuperseded", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const revoke = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, sequence: 1 });

    await expect(signAndSubmit(domainB, domainAAdmin, revoke))
      .to.emit(domainB, "BoardConsentRevokeSuperseded")
      .withArgs(board.address, domainAAdmin.address, "stack-x");

    const [matched] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-x-1");
    expect(matched).to.equal(false);
  });

  it("revoke of an ALREADY-INACTIVE (previously revoked) consent does not revert, and emits BoardConsentRevokeSuperseded", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    // First, a real declare+revoke, exactly as before this fix -- must remain unaffected.
    const declare: Message = {
      msgType: MsgType.BoardConsentDeclared, sourceDomainId: domainAAdmin.address,
      destinationDomainId: domainBAdmin.address, board: board.address, stackId: "stack-x",
      deviceId: "", deviceIdPrefixes: ["device-x-"], isProvider: false, isConsumer: false, sequence: 1,
    };
    const { submitBoardConsentMessage } = await import("./helpers/boardAuth");
    await submitBoardConsentMessage(domainB, domainAAdmin, board, declare);
    const firstRevoke = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, sequence: 2 });
    await expect(signAndSubmit(domainB, domainAAdmin, firstRevoke)).to.not.emit(domainB, "BoardConsentRevokeSuperseded");

    // A second, stale/duplicate revoke for the same (now inactive) object.
    const secondRevoke = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, sequence: 3 });
    await expect(signAndSubmit(domainB, domainAAdmin, secondRevoke))
      .to.emit(domainB, "BoardConsentRevokeSuperseded")
      .withArgs(board.address, domainAAdmin.address, "stack-x");
  });

  it("revoke of an ACTUALLY-ACTIVE consent still works as before: no BoardConsentRevokeSuperseded, state becomes inactive", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const declare: Message = {
      msgType: MsgType.BoardConsentDeclared, sourceDomainId: domainAAdmin.address,
      destinationDomainId: domainBAdmin.address, board: board.address, stackId: "stack-x",
      deviceId: "", deviceIdPrefixes: ["device-x-"], isProvider: false, isConsumer: false, sequence: 1,
    };
    const { submitBoardConsentMessage } = await import("./helpers/boardAuth");
    await submitBoardConsentMessage(domainB, domainAAdmin, board, declare);

    const revoke = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, sequence: 2 });
    await expect(signAndSubmit(domainB, domainAAdmin, revoke)).to.not.emit(domainB, "BoardConsentRevokeSuperseded");

    const [matched] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-x-1");
    expect(matched).to.equal(false);
  });
});
