import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers, network } from "hardhat";

// Task point 2 (2026-09-12 follow-up session): board-authorization expiry must be anchored to
// the DESTINATION chain's own block.timestamp, never the host/plugin process's wall clock.
//
// Bug (fixed in this same session): s4t-plugin/federation_consent_manifest/plugin.py computed
// `validUntil` from `time.time()` (the board's own host clock), but
// FederationConsent._verifyBoardAuth checks `block.timestamp <= boardAuth.content.validUntil`
// against the DESTINATION chain's OWN clock -- never the source's, never the host's. CLAUDE.md
// documents real, measured drift between independent Hardhat chains in this project (hours, not
// seconds -- M27-M31: ~6.5h between domain-a and domain-b at one point). A validUntil computed
// from a clock other than the verifying chain's own can therefore be wrong in either direction.
//
// This test simulates that divergence WITHOUT needing two separate `hardhat node` processes: it
// advances THIS chain's block.timestamp far ahead of a fixed reference "host clock" value via
// `evm_setNextBlockTimestamp`, exactly reproducing the failure mode (host clock says "valid",
// chain's own clock says "already expired") on a single, fast, reliable in-memory network. A
// fully independent two-Hardhat-node reproduction of the SAME bug is a strictly more expensive
// version of the identical assertion (both check block.timestamp on one chain against a validUntil
// computed elsewhere) -- what matters for correctness is that _verifyBoardAuth's clock source is
// the verifying chain's own, which this test exercises directly and deterministically.
//
// Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 2): this fixture already deploys TWO
// genuinely separate FederationConsent instances (source, destination) -- the only fixture in the
// suite that does, which is exactly what's needed to test the new instance-binding fields
// (sourceChainId/sourceVerifyingContract/destinationChainId/destinationVerifyingContract). New
// cases below (instance/chain mismatch) reuse this fixture rather than duplicating it elsewhere.
describe("FederationConsent board authorization: validUntil must be anchored to the verifying (destination) chain's own clock", function () {
  const STACK_ID = "point2-drift-stack";
  const PREFIXES = ["device-point2-"];

  const BOARD_AUTH_TYPES = {
    BoardConsentAuthorization: [
      { name: "sourceDomainId", type: "address" },
      { name: "destinationDomainId", type: "address" },
      { name: "board", type: "address" },
      { name: "stackId", type: "string" },
      { name: "deviceIdPrefixesHash", type: "bytes32" },
      { name: "nonce", type: "uint256" },
      { name: "validUntil", type: "uint256" },
      { name: "sourceChainId", type: "uint256" },
      { name: "sourceVerifyingContract", type: "address" },
      { name: "destinationChainId", type: "uint256" },
      { name: "destinationVerifyingContract", type: "address" },
    ],
  };

  type Binding = {
    sourceChainId: bigint;
    sourceVerifyingContract: string;
    destinationChainId: bigint;
    destinationVerifyingContract: string;
  };

  async function deployFixture() {
    const [domainAdmin, remoteDomainAdmin, board] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    // "source" is where the board declares consent and publishes its own authorization.
    const source = await FederationConsent.deploy(domainAdmin.address);
    // "destination" is a SEPARATE contract instance -- distinct storage, distinct trust
    // decisions -- standing in for a genuinely different chain's FederationConsent, even though
    // both happen to share this test's single underlying EVM/clock (see file header).
    const destination = await FederationConsent.deploy(remoteDomainAdmin.address);

    await source.connect(board).declareBoardConsent(remoteDomainAdmin.address, STACK_ID, PREFIXES);
    await destination.connect(remoteDomainAdmin).registerTrustedRemoteSigner(domainAdmin.address, domainAdmin.address);

    const net = await ethers.provider.getNetwork();
    const binding: Binding = {
      sourceChainId: net.chainId,
      sourceVerifyingContract: await source.getAddress(),
      destinationChainId: net.chainId,
      destinationVerifyingContract: await destination.getAddress(),
    };

    return { source, destination, domainAdmin, remoteDomainAdmin, board, binding };
  }

  function hashPrefixes(prefixes: string[]): string {
    return ethers.keccak256(ethers.concat(prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)))));
  }

  /** Mirrors FederationConsent.sol's _boardAuthDigest exactly (genuine EIP-712, instance-agnostic domain). */
  async function signBoardAuth(
    board: any, sourceDomainId: string, destinationDomainId: string,
    nonce: bigint, validUntil: bigint, binding: Binding
  ) {
    const domain = { name: "FederationConsent", version: "1" }; // no chainId/verifyingContract, see contract NatSpec
    const value = {
      sourceDomainId, destinationDomainId, board: board.address, stackId: STACK_ID,
      deviceIdPrefixesHash: hashPrefixes(PREFIXES), nonce, validUntil, ...binding,
    };
    const sig = ethers.Signature.from(await board.signTypedData(domain, BOARD_AUTH_TYPES, value));
    return { v: sig.v, r: sig.r, s: sig.s, content: { nonce, validUntil, ...binding } };
  }

  async function relayToDestination(destination: any, domainAdmin: any, sourceDomainId: string, board: any, boardAuth: any, stackId: string = STACK_ID) {
    const message = {
      msgType: 2, // BoardConsentDeclared
      sourceDomainId,
      destinationDomainId: await destination.domainAdmin(),
      board: board.address,
      stackId,
      deviceId: "",
      deviceIdPrefixes: PREFIXES,
      isProvider: false,
      isConsumer: false,
      sequence: 1n,
    };
    const net = await ethers.provider.getNetwork();
    const domain = { name: "FederationConsent", version: "1", chainId: net.chainId, verifyingContract: await destination.getAddress() };
    const types = { CrossDomainMessage: [
      { name: "msgType", type: "uint8" }, { name: "sourceDomainId", type: "address" },
      { name: "destinationDomainId", type: "address" }, { name: "board", type: "address" },
      { name: "stackId", type: "string" }, { name: "deviceId", type: "string" },
      { name: "deviceIdPrefixesHash", type: "bytes32" }, { name: "isProvider", type: "bool" },
      { name: "isConsumer", type: "bool" }, { name: "sequence", type: "uint256" },
    ] };
    const value = { ...message, deviceIdPrefixesHash: hashPrefixes(PREFIXES) };
    const adminSig = ethers.Signature.from(await domainAdmin.signTypedData(domain, types, value));
    return destination.submitCrossDomainMessageWithBoardAuth(message, adminSig.v, adminSig.r, adminSig.s, boardAuth);
  }

  it("REGRESSION-style demo of the fixed bug: a host-clock-computed validUntil that is already behind the destination's own block.timestamp is rejected as expired", async function () {
    const { source, destination, domainAdmin, remoteDomainAdmin, board, binding } = await loadFixture(deployFixture);
    const sourceDomainId = domainAdmin.address;

    // Advance the (single, shared) chain's clock far ahead -- standing in for "the destination
    // chain has drifted hours ahead of the board/plugin's own wall clock", the exact scenario
    // CLAUDE.md documents as real and measured in this project.
    const currentBlock = await ethers.provider.getBlock("latest");
    const chainAheadBy = 2 * 60 * 60; // 2 hours
    await network.provider.send("evm_setNextBlockTimestamp", [currentBlock!.timestamp + chainAheadBy]);
    await network.provider.send("evm_mine", []);

    // OLD (buggy) behavior: validUntil computed from a "host clock" that never advanced.
    const hostClockValidUntil = BigInt(currentBlock!.timestamp + 3600); // "valid for 1h" per the stale host clock
    const nonce = ethers.toBigInt(ethers.randomBytes(16));
    const boardAuth = await signBoardAuth(board, sourceDomainId, remoteDomainAdmin.address, nonce, hostClockValidUntil, binding);
    await source.connect(board).setBoardAuthorization(remoteDomainAdmin.address, STACK_ID, boardAuth);

    await expect(
      relayToDestination(destination, domainAdmin, sourceDomainId, board, boardAuth)
    ).to.be.revertedWith("Board authorization expired");
  });

  it("FIXED behavior: validUntil anchored to the DESTINATION's own block.timestamp (as plugin.py now does) is accepted", async function () {
    const { source, destination, domainAdmin, remoteDomainAdmin, board, binding } = await loadFixture(deployFixture);
    const sourceDomainId = domainAdmin.address;

    const currentBlock = await ethers.provider.getBlock("latest");
    await network.provider.send("evm_setNextBlockTimestamp", [currentBlock!.timestamp + 2 * 60 * 60]);
    await network.provider.send("evm_mine", []);

    // NEW (fixed) behavior: read the verifying chain's OWN clock, exactly what
    // _publish_board_authorization now does via destination_rpc_url.
    const destinationNow = (await ethers.provider.getBlock("latest"))!.timestamp;
    const BOARD_AUTH_VALIDITY_SECONDS = 30 * 24 * 60 * 60;
    const validUntil = BigInt(destinationNow + BOARD_AUTH_VALIDITY_SECONDS);
    const nonce = ethers.toBigInt(ethers.randomBytes(16));
    const boardAuth = await signBoardAuth(board, sourceDomainId, remoteDomainAdmin.address, nonce, validUntil, binding);
    await source.connect(board).setBoardAuthorization(remoteDomainAdmin.address, STACK_ID, boardAuth);

    await expect(
      relayToDestination(destination, domainAdmin, sourceDomainId, board, boardAuth)
    ).to.not.be.reverted;
  });

  it("Tampered content: a board authorization signed for one stackId is rejected against a message for a different stackId", async function () {
    const { source, destination, domainAdmin, remoteDomainAdmin, board, binding } = await loadFixture(deployFixture);
    const sourceDomainId = domainAdmin.address;
    const validUntil = BigInt((await ethers.provider.getBlock("latest"))!.timestamp + 3600);
    const nonce = ethers.toBigInt(ethers.randomBytes(16));
    const boardAuth = await signBoardAuth(board, sourceDomainId, remoteDomainAdmin.address, nonce, validUntil, binding);
    await source.connect(board).setBoardAuthorization(remoteDomainAdmin.address, STACK_ID, boardAuth);

    // Also declare the OTHER stack so the admin-side digest/message can be legitimately signed --
    // the point being tested is the board-auth signature mismatch, not domain-relation checks.
    await source.connect(board).declareBoardConsent(remoteDomainAdmin.address, "tampered-stack", ["device-tampered-"]);

    await expect(
      relayToDestination(destination, domainAdmin, sourceDomainId, board, boardAuth, "tampered-stack")
    ).to.be.revertedWith("Board authorization invalid");
  });

  it("Nonce reuse: the exact same board authorization cannot be replayed for a second relay", async function () {
    const { source, destination, domainAdmin, remoteDomainAdmin, board, binding } = await loadFixture(deployFixture);
    const sourceDomainId = domainAdmin.address;
    const validUntil = BigInt((await ethers.provider.getBlock("latest"))!.timestamp + 3600);
    const nonce = ethers.toBigInt(ethers.randomBytes(16));
    const boardAuth = await signBoardAuth(board, sourceDomainId, remoteDomainAdmin.address, nonce, validUntil, binding);
    await source.connect(board).setBoardAuthorization(remoteDomainAdmin.address, STACK_ID, boardAuth);

    await relayToDestination(destination, domainAdmin, sourceDomainId, board, boardAuth); // first use: succeeds

    // Same nonce, second attempt (a different sequence would be needed for a legitimate second
    // relay -- relayToDestination always signs sequence=1n, so this also collides on sequence;
    // the assertion below only requires SOME revert, and the nonce-reuse case is exercised
    // end-to-end via the shared helper in FederationConsentBoardAuth.test.ts with distinct
    // sequences). Here we confirm the same (boardAuth, message) pair cannot be replayed at all.
    await expect(
      relayToDestination(destination, domainAdmin, sourceDomainId, board, boardAuth)
    ).to.be.reverted;
  });

  it("obiezione 2 regression: a board authorization signed for THIS destination instance is rejected by a differently-deployed instance sharing the same domainAdmin (redeploy scenario)", async function () {
    const { source, domainAdmin, remoteDomainAdmin, board, binding } = await loadFixture(deployFixture);
    const sourceDomainId = domainAdmin.address;

    // A second "destination" instance, redeployed with the SAME domainAdmin address as the
    // original -- simulating exactly the scenario the review names: "redeploy reusing the same
    // domain address scheme". Different contract, different storage, same admin identity.
    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const redeployedDestination = await FederationConsent.deploy(remoteDomainAdmin.address);
    await redeployedDestination.connect(remoteDomainAdmin).registerTrustedRemoteSigner(domainAdmin.address, domainAdmin.address);

    const validUntil = BigInt((await ethers.provider.getBlock("latest"))!.timestamp + 3600);
    const nonce = ethers.toBigInt(ethers.randomBytes(16));
    // Signed for the ORIGINAL destination's address (binding.destinationVerifyingContract), not
    // the redeployed one.
    const boardAuth = await signBoardAuth(board, sourceDomainId, remoteDomainAdmin.address, nonce, validUntil, binding);
    await source.connect(board).setBoardAuthorization(remoteDomainAdmin.address, STACK_ID, boardAuth);

    await expect(
      relayToDestination(redeployedDestination, domainAdmin, sourceDomainId, board, boardAuth)
    ).to.be.revertedWith("Board authorization not for this contract");
  });

  it("obiezione 2 regression: setBoardAuthorization rejects a self-check whose sourceChainId does not match the chain it is published on", async function () {
    const { source, domainAdmin, remoteDomainAdmin, board, binding } = await loadFixture(deployFixture);
    const sourceDomainId = domainAdmin.address;
    const validUntil = BigInt((await ethers.provider.getBlock("latest"))!.timestamp + 3600);
    const nonce = ethers.toBigInt(ethers.randomBytes(16));
    const wrongBinding = { ...binding, sourceChainId: binding.sourceChainId + 1n };
    const boardAuth = await signBoardAuth(board, sourceDomainId, remoteDomainAdmin.address, nonce, validUntil, wrongBinding);

    await expect(
      source.connect(board).setBoardAuthorization(remoteDomainAdmin.address, STACK_ID, boardAuth)
    ).to.be.revertedWith("Board authorization not for this chain");
  });

  it("hashBoardConsentAuthorization returns the identical digest on two different deployed instances (instance-agnostic domain separator by design)", async function () {
    const { source, destination, domainAdmin, remoteDomainAdmin, board } = await loadFixture(deployFixture);
    const content = {
      nonce: 1n, validUntil: 9999999999n,
      sourceChainId: 1n, sourceVerifyingContract: ethers.ZeroAddress,
      destinationChainId: 1n, destinationVerifyingContract: ethers.ZeroAddress,
    };
    const args = [domainAdmin.address, remoteDomainAdmin.address, board.address, STACK_ID, PREFIXES, content] as const;
    const fromSource = await source.hashBoardConsentAuthorization(...args);
    const fromDestination = await destination.hashBoardConsentAuthorization(...args);
    expect(fromSource).to.equal(fromDestination);
  });
});
