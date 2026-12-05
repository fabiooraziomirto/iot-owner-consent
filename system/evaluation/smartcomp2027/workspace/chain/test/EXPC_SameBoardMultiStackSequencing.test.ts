// Experiment C (paper/REVIEW_8PAGES_2026-09-12.md point 4 / user task item C) -- POST-FIX.
//
// Originally this file demonstrated a counterexample: the per-(sourceDomainId, board) sequence
// scoping (P0#4 remediation) isolated different BOARDS from each other, but not different STACKS
// of the SAME board -- an independent declare for stack Y could permanently block a
// still-in-flight revoke for a different stack X of the same board, with no recovery.
//
// FederationConsent.sol's `_objectKey` now scopes BoardConsent* messages by (board, stackId),
// not board alone (see its NatSpec and lastAppliedSequenceByObject's). This file now verifies
// the fix: the exact same scenario that used to fail now converges correctly.
//
// Deterministic test, single run, ephemeral Hardhat network (no persistent infrastructure
// touched).
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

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

describe("Experiment C: same-board, multi-stack sequencing/revocation convergence", function () {
  async function deployFixture() {
    const [domainAAdmin, domainBAdmin, board] = await ethers.getSigners();
    const Contract = await ethers.getContractFactory("FederationConsent");
    const domainA = await Contract.deploy(domainAAdmin.address);
    const domainB = await Contract.deploy(domainBAdmin.address);
    await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);
    await domainB.connect(domainBAdmin).declareDomainRelation(domainAAdmin.address, true, false);
    return { domainA, domainB, domainAAdmin, domainBAdmin, board };
  }

  function buildMsg(
    signer: HardhatEthersSigner,
    overrides: Partial<{
      destinationDomainId: string;
      board: string;
      stackId: string;
      deviceIdPrefixes: string[];
      sequence: number;
      msgType: MsgType;
    }>
  ) {
    return {
      msgType: MsgType.BoardConsentDeclared,
      sourceDomainId: signer.address,
      destinationDomainId: "",
      board: "",
      stackId: "stack-x",
      deviceId: "",
      deviceIdPrefixes: ["device-"],
      isProvider: false,
      isConsumer: false,
      sequence: 1,
      ...overrides,
    };
  }

  async function submit(
    domainB: any,
    domainAAdmin: HardhatEthersSigner,
    boardSigner: HardhatEthersSigner,
    msg: ReturnType<typeof buildMsg>
  ) {
    // Post-remediation (Experiment B, full closure): BoardConsentDeclared now requires the
    // board's own signature too, via submitCrossDomainMessageWithBoardAuth. BoardConsentRevoked
    // (and every other msgType) stays on the base path, unaffected.
    if (msg.msgType === MsgType.BoardConsentDeclared) {
      return submitBoardConsentMessage(domainB, domainAAdmin, boardSigner, msg);
    }
    const { v, r, s } = await signMessage(domainAAdmin, await domainB.getAddress(), msg);
    return domainB.submitCrossDomainMessage(msg, v, r, s);
  }

  it("Step 1-2: board B declares stack X (seq k), then revokes it (seq k+1) -- baseline, in-order", async function () {
    const { domainA, domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const declareX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      deviceIdPrefixes: ["device-x-"],
      sequence: 1,
    });
    await submit(domainB, domainAAdmin, board, declareX);
    const revokeX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      msgType: MsgType.BoardConsentRevoked,
      deviceIdPrefixes: ["device-x-"],
      sequence: 2,
    });
    await submit(domainB, domainAAdmin, board, revokeX);
    const [matched] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-x-1");
    expect(matched).to.equal(false);
  });

  it("FIXED (per-stack sequence scoping): independent stack Y (seq k+2) delivered BEFORE the still-in-flight revoke of X (seq k+1) for the SAME board no longer blocks X -- both objects converge correctly", async function () {
    // Originally (before the per-(board,stackId) object-key fix in FederationConsent.sol) this
    // test demonstrated the review's counterexample: X permanently stuck "active" because Y (an
    // unrelated stack of the SAME board) consumed a higher sequence first, and the board-only
    // object key made revokeX collide with declareY's slot. After the fix, X and Y are
    // independent objects (keccak256(board, stackId) each), so out-of-order delivery no longer
    // causes any cross-stack interference.
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();

    // Step 1: active declaration for board B, stack X, sequence k=1.
    const declareX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      deviceIdPrefixes: ["device-x-"],
      sequence: 1,
    });
    await submit(domainB, domainAAdmin, board, declareX);

    // Step 2: sign (but do not yet deliver) a revoke for X at sequence k+1=2.
    const revokeX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      msgType: MsgType.BoardConsentRevoked,
      deviceIdPrefixes: ["device-x-"],
      sequence: 2,
    });

    // Step 3: sign an INDEPENDENT declaration for stack Y (same board B) at sequence k+2=3.
    const declareY = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-y",
      deviceIdPrefixes: ["device-y-"],
      sequence: 3,
    });

    // Step 4: forward Y first, then the still-in-flight revoke of X (out-of-order delivery).
    await submit(domainB, domainAAdmin, board, declareY);
    await expect(submit(domainB, domainAAdmin, board, revokeX)).to.not.be.reverted;

    // Step 5: verify final state -- both objects converge to their correct, independent state.
    const [matchedX] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-x-1");
    const [matchedY] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-y-1");

    expect(matchedX, "X correctly converges to revoked, unaffected by Y's independent activity").to.equal(false);
    expect(matchedY, "Y is correctly active").to.equal(true);
  });

  it("Step 4 inverted: delivering the revoke of X BEFORE Y (in-order) converges correctly -- confirms the failure above is an ORDERING problem, not a general revoke bug", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const declareX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      deviceIdPrefixes: ["device-x-"],
      sequence: 1,
    });
    await submit(domainB, domainAAdmin, board, declareX);

    const revokeX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      msgType: MsgType.BoardConsentRevoked,
      deviceIdPrefixes: ["device-x-"],
      sequence: 2,
    });
    const declareY = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-y",
      deviceIdPrefixes: ["device-y-"],
      sequence: 3,
    });

    await submit(domainB, domainAAdmin, board, revokeX);
    await submit(domainB, domainAAdmin, board, declareY);

    const [matchedX] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-x-1");
    const [matchedY] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-y-1");
    expect(matchedX).to.equal(false);
    expect(matchedY).to.equal(true);
  });

  it("Step 7: a SECOND board on the same source domain is fully isolated (per-board scoping still holds for cross-board isolation, only intra-board multi-stack ordering is at risk)", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const [, , , boardTwo] = await ethers.getSigners();

    // Board 1 declares stack X at seq 1, its revoke will be seq 2.
    const declareX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      deviceIdPrefixes: ["device-x-"],
      sequence: 1,
    });
    await submit(domainB, domainAAdmin, board, declareX);

    // Board 2 (different board, same source domain) declares its own stack at seq 2 -- SAME
    // sequence value as board 1's about-to-be-sent revoke, but a DIFFERENT object key.
    const declareBoard2 = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: boardTwo.address,
      stackId: "stack-z",
      deviceIdPrefixes: ["device-z-"],
      sequence: 2,
    });
    await submit(domainB, domainAAdmin, boardTwo, declareBoard2);

    // Board 1's revoke, also at sequence... must actually be > board1's own last (1), so use 3.
    const revokeX = buildMsg(domainAAdmin, {
      destinationDomainId: domainBAdmin.address,
      board: board.address,
      stackId: "stack-x",
      msgType: MsgType.BoardConsentRevoked,
      deviceIdPrefixes: ["device-x-"],
      sequence: 3,
    });
    await submit(domainB, domainAAdmin, board, revokeX);

    const [matchedX] = await domainB.matchCrossDomainConsent(domainAAdmin.address, board.address, "device-x-1");
    const [matchedBoard2] = await domainB.matchCrossDomainConsent(domainAAdmin.address, boardTwo.address, "device-z-1");
    expect(matchedX, "board 1's revoke succeeds, unaffected by board 2's interleaved activity").to.equal(false);
    expect(matchedBoard2, "board 2's state is untouched by board 1's revoke").to.equal(true);
  });
});
