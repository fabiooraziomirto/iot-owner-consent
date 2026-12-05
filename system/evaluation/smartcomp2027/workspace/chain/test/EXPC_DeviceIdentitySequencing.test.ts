// Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 3) -- POST-FIX.
//
// _objectKey used to scope DeviceIdentityDeclared/Revoked's sequence/replay protection by BOARD
// alone, while the mirrored state they actually mutate (remoteDeviceIdentities) is indexed by
// deviceId hash. Deduced counterexample: source does revoke(X)[seq n] then declare(Y)[seq n+1]
// for the same board (both legitimately ordered on the source chain, since declareDeviceIdentity
// enforces one active identity per board there too) -- if relayed OUT OF ORDER so declare(Y)
// arrives before revoke(X), the per-board sequence counter advances to n+1, and the later-arriving
// revoke(X)[seq n] is rejected forever ("Sequence not increasing"), while X stays mirrored
// "active" indefinitely.
//
// Fix, in two parts (see FederationConsent.sol's _objectKey and _applyCrossDomainMessage
// NatSpec): (A) DeviceIdentity* messages are now keyed by deviceId hash, matching
// remoteDeviceIdentities' real storage key, so revoke(X) and declare(Y) never contend for the
// same sequence slot regardless of order; (B) _applyCrossDomainMessage's DeviceIdentityDeclared
// branch proactively deactivates the board's previous mirrored identity (remoteActiveIdentityOfBoard),
// mirroring the source's own "one active identity per board" invariant, so convergence does not
// depend on a corresponding revoke ever arriving at all. DeviceIdentityRevoked is idempotent on an
// already-inactive (but still board-owned) identity rather than reverting.
//
// DeviceIdentityDeclared/Revoked are NOT board-auth-gated (only BoardConsentDeclared is) -- these
// messages go through the base submitCrossDomainMessage path, admin-signed only.
//
// Deterministic test, single run, ephemeral Hardhat network (no persistent infrastructure
// touched).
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

type Message = {
  msgType: MsgType; sourceDomainId: string; destinationDomainId: string; board: string;
  stackId: string; deviceId: string; deviceIdPrefixes: string[];
  isProvider: boolean; isConsumer: boolean; sequence: number | bigint;
};

function hashPrefixes(prefixes: string[]): string {
  const leafHashes = prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)));
  return ethers.keccak256(ethers.concat(leafHashes));
}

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

describe("Obiezione 3: DeviceIdentity sequencing/convergence under out-of-order and dropped relay", function () {
  async function deployFixture() {
    const [domainAAdmin, domainBAdmin, board] = await ethers.getSigners();
    const Contract = await ethers.getContractFactory("FederationConsent");
    const domainB = await Contract.deploy(domainBAdmin.address);
    await domainB.connect(domainBAdmin).registerTrustedRemoteSigner(domainAAdmin.address, domainAAdmin.address);
    return { domainB, domainAAdmin, domainBAdmin, board };
  }

  function buildMsg(
    signer: HardhatEthersSigner,
    overrides: Partial<{ board: string; deviceId: string; sequence: number; msgType: MsgType }>
  ): Message {
    return {
      msgType: MsgType.DeviceIdentityDeclared,
      sourceDomainId: signer.address,
      destinationDomainId: "",
      board: "",
      stackId: "",
      deviceId: "device-x",
      deviceIdPrefixes: [],
      isProvider: false,
      isConsumer: false,
      sequence: 1,
      ...overrides,
    };
  }

  it("baseline, in-order: declare(X) then revoke(X) converges to inactive", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const declareX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", sequence: 1 });
    await signAndSubmit(domainB, domainAAdmin, declareX);
    const revokeX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", msgType: MsgType.DeviceIdentityRevoked, sequence: 2 });
    await signAndSubmit(domainB, domainAAdmin, revokeX);

    const [, active] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-x");
    expect(active).to.equal(false);
  });

  it("FIXED: revoke(X) delivered AFTER declare(Y) (same board, out of order) no longer reverts, and both objects converge correctly", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();

    // Source-side history (legitimate: revoke X, then declare Y, same board): declare(X)[1],
    // revoke(X)[2] signed but withheld, declare(Y)[3].
    const declareX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", sequence: 1 });
    await signAndSubmit(domainB, domainAAdmin, declareX);

    const revokeX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", msgType: MsgType.DeviceIdentityRevoked, sequence: 2 });
    const declareY = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-y", sequence: 3 });

    // Deliver Y first (out of order), THEN the still-in-flight revoke of X.
    await signAndSubmit(domainB, domainAAdmin, declareY);
    await expect(signAndSubmit(domainB, domainAAdmin, revokeX)).to.not.be.reverted;

    const [, activeX] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-x");
    const [, activeY] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-y");
    expect(activeX, "X correctly converges to revoked").to.equal(false);
    expect(activeY, "Y correctly stays active").to.equal(true);
  });

  it("control: the same three messages delivered in original order converge identically", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const declareX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", sequence: 1 });
    const revokeX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", msgType: MsgType.DeviceIdentityRevoked, sequence: 2 });
    const declareY = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-y", sequence: 3 });

    await signAndSubmit(domainB, domainAAdmin, declareX);
    await signAndSubmit(domainB, domainAAdmin, revokeX);
    await signAndSubmit(domainB, domainAAdmin, declareY);

    const [, activeX] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-x");
    const [, activeY] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-y");
    expect(activeX).to.equal(false);
    expect(activeY).to.equal(true);
  });

  it("self-healing: revoke(X) is NEVER delivered at all (dropped/censored by the relayer) -- X still converges to inactive once declare(Y) is applied", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const declareX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", sequence: 1 });
    await signAndSubmit(domainB, domainAAdmin, declareX);

    // revoke(X)[2] is signed on the source but simply never relayed -- only declare(Y)[3] (the
    // next legitimate event for this board) ever reaches the destination.
    const declareY = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-y", sequence: 3 });
    await signAndSubmit(domainB, domainAAdmin, declareY);

    const [, activeX] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-x");
    const [, activeY] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-y");
    expect(activeX, "X is proactively deactivated by declare(Y), independent of its own revoke ever arriving").to.equal(false);
    expect(activeY).to.equal(true);
  });

  it("idempotent stale revoke: a superseded revoke(X) that eventually arrives late (after self-healing already deactivated X) is a no-op, not a revert", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const declareX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", sequence: 1 });
    await signAndSubmit(domainB, domainAAdmin, declareX);
    const revokeX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", msgType: MsgType.DeviceIdentityRevoked, sequence: 2 });
    const declareY = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-y", sequence: 3 });

    await signAndSubmit(domainB, domainAAdmin, declareY); // out of order: Y first
    // X is already inactive (proactively deactivated by declare(Y)) by the time the late revoke
    // arrives -- must not revert, and must not change final state.
    await expect(signAndSubmit(domainB, domainAAdmin, revokeX)).to.not.be.reverted;

    const [, activeX] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-x");
    const [, activeY] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-y");
    expect(activeX).to.equal(false);
    expect(activeY).to.equal(true);
  });

  it("cross-board isolation: two boards' device-identity histories with colliding sequence numbers never interfere", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const [, , , boardTwo] = await ethers.getSigners();

    const declareX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", sequence: 1 });
    await signAndSubmit(domainB, domainAAdmin, declareX);

    // boardTwo declares its own identity at the SAME sequence value board's revoke will use --
    // different object key (deviceId hash), must not collide.
    const declareOther = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: boardTwo.address, deviceId: "device-other", sequence: 2 });
    await signAndSubmit(domainB, domainAAdmin, declareOther);

    const revokeX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", msgType: MsgType.DeviceIdentityRevoked, sequence: 3 });
    await signAndSubmit(domainB, domainAAdmin, revokeX);

    const [, activeX] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-x");
    const [, activeOther] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-other");
    expect(activeX).to.equal(false);
    expect(activeOther, "board two's identity is untouched by board one's revoke").to.equal(true);
  });

  it("ownership-conflict regression: a stale revoke for a deviceId slot since reassigned to a DIFFERENT board reverts on ownership, not silently no-ops", async function () {
    const { domainB, domainAAdmin, domainBAdmin, board } = await deployFixture();
    const [, , , boardTwo] = await ethers.getSigners();

    const declareX = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", sequence: 1 });
    await signAndSubmit(domainB, domainAAdmin, declareX);
    const revokeXByOwner = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", msgType: MsgType.DeviceIdentityRevoked, sequence: 2 });
    await signAndSubmit(domainB, domainAAdmin, revokeXByOwner);

    // The literal deviceId string "device-x" is later legitimately reassigned to a DIFFERENT
    // board (allowed once inactive -- the conflict guard only blocks reassignment while active).
    const declareXByOther = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: boardTwo.address, deviceId: "device-x", sequence: 3 });
    await signAndSubmit(domainB, domainAAdmin, declareXByOther);

    // An extremely stale, duplicate revoke from the ORIGINAL board for the same object-key
    // (deviceId hash "device-x") must now revert on ownership -- it no longer owns this slot.
    const staleRevokeFromOriginal = buildMsg(domainAAdmin, { destinationDomainId: domainBAdmin.address, board: board.address, deviceId: "device-x", msgType: MsgType.DeviceIdentityRevoked, sequence: 4 });
    await expect(signAndSubmit(domainB, domainAAdmin, staleRevokeFromOriginal)).to.be.revertedWith("Remote identity not owned by board");

    const [ownerOfX, activeX] = await domainB.getRemoteDeviceIdentity(domainAAdmin.address, "device-x");
    expect(ownerOfX).to.equal(boardTwo.address);
    expect(activeX).to.equal(true);
  });
});
