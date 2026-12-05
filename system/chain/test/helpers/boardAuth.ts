// Shared test helper for the mandatory board-auth path (paper/EXPERIMENTS_RESULTS_2026-09-12.md
// Experiment B, full closure): since FederationConsent.submitCrossDomainMessage now rejects
// BoardConsentDeclared outright, every test/script that used to mirror a board consent via a bare
// admin-signed submitCrossDomainMessage must instead go through
// submitCrossDomainMessageWithBoardAuth, which additionally requires the board's own signature.
// This file centralizes that signing/submission logic so call sites across the test suite don't
// each reimplement the digest -- mirrors FederationConsent.sol's _boardAuthDigest exactly.
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";

export type CrossDomainMessageLike = {
  msgType: number;
  sourceDomainId: string;
  destinationDomainId: string;
  board: string;
  stackId: string;
  deviceId: string;
  deviceIdPrefixes: string[];
  isProvider: boolean;
  isConsumer: boolean;
  sequence: number | bigint;
};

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

export function hashPrefixes(prefixes: string[]): string {
  const leafHashes = prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)));
  return ethers.keccak256(ethers.concat(leafHashes));
}

export async function signAdminMessage(
  signer: HardhatEthersSigner,
  verifyingContract: string,
  msg: CrossDomainMessageLike
) {
  const network = await ethers.provider.getNetwork();
  const domain = { name: "FederationConsent", version: "1", chainId: network.chainId, verifyingContract };
  const value = {
    msgType: msg.msgType, sourceDomainId: msg.sourceDomainId, destinationDomainId: msg.destinationDomainId,
    board: msg.board, stackId: msg.stackId, deviceId: msg.deviceId,
    deviceIdPrefixesHash: hashPrefixes(msg.deviceIdPrefixes),
    isProvider: msg.isProvider, isConsumer: msg.isConsumer, sequence: msg.sequence,
  };
  const signature = await signer.signTypedData(domain, EIP712_TYPES, value);
  const sig = ethers.Signature.from(signature);
  return { v: sig.v, r: sig.r, s: sig.s };
}

/**
 * Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 2): the board's authorization is now
 * genuine EIP-712 typed data over an INSTANCE-AGNOSTIC domain (name/version only -- see
 * FederationConsent.sol's constructor NatSpec for why chainId/verifyingContract cannot live in
 * the domain separator here), with the actual instance binding carried as four explicit message
 * fields instead. A caller must supply all four so the digest matches what the destination's
 * _verifyBoardAuth (and, self-check-side, the source's own setBoardAuthorization) will recompute.
 */
export type BoardAuthBinding = {
  sourceChainId: bigint;
  sourceVerifyingContract: string;
  destinationChainId: bigint;
  destinationVerifyingContract: string;
};

const BOARD_AUTH_EIP712_TYPES = {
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

/** Mirrors FederationConsent.sol's _boardAuthDigest exactly. */
export async function signBoardAuth(
  board: HardhatEthersSigner,
  msg: CrossDomainMessageLike,
  nonce: number | bigint,
  validUntil: number | bigint,
  binding: BoardAuthBinding
) {
  // Deliberately only { name, version }: matches BOARD_AUTH_DOMAIN_TYPEHASH exactly
  // ("EIP712Domain(string name,string version)") -- ethers infers the domain type string from
  // which fields are present, so adding chainId/verifyingContract here would silently sign a
  // DIFFERENT (and contract-mismatching) digest.
  const domain = { name: "FederationConsent", version: "1" };
  const value = {
    sourceDomainId: msg.sourceDomainId,
    destinationDomainId: msg.destinationDomainId,
    board: msg.board,
    stackId: msg.stackId,
    deviceIdPrefixesHash: hashPrefixes(msg.deviceIdPrefixes),
    nonce,
    validUntil,
    ...binding,
  };
  const signature = await board.signTypedData(domain, BOARD_AUTH_EIP712_TYPES, value);
  const sig = ethers.Signature.from(signature);
  return {
    v: sig.v,
    r: sig.r,
    s: sig.s,
    content: { nonce, validUntil, ...binding },
  };
}

/**
 * Test-only convenience: signs and submits a BoardConsentDeclared/Revoked message via the now-
 * mandatory submitCrossDomainMessageWithBoardAuth, using a fresh default nonce/validUntil unless
 * overridden. Replaces the old pattern of a bare `contract.submitCrossDomainMessage(msg, v, r, s)`
 * for this msgType across the test suite.
 *
 * Instance binding: most call sites in this suite model only ONE real deployed contract (the
 * destination under test) and a purely nominal "source" (msg.sourceDomainId is just an address,
 * no contract behind it) -- for those, sourceChainId/sourceVerifyingContract are inert (the
 * destination's _verifyBoardAuth never checks them; only setBoardAuthorization's self-check on a
 * REAL source instance does, and this helper never calls that), so they default to the
 * destination's own chainId/address as a convenient non-zero placeholder. A test that models two
 * real instances (e.g. FederationConsentBoardAuthDestinationClock.test.ts) should pass
 * opts.sourceChainId/opts.sourceVerifyingContract explicitly.
 */
export async function submitBoardConsentMessage(
  destinationContract: any,
  adminSigner: HardhatEthersSigner,
  board: HardhatEthersSigner,
  msg: CrossDomainMessageLike,
  opts: {
    nonce?: number | bigint;
    validUntil?: number | bigint;
    sourceChainId?: bigint;
    sourceVerifyingContract?: string;
  } = {}
) {
  const verifyingContract = await destinationContract.getAddress();
  const adminSig = await signAdminMessage(adminSigner, verifyingContract, msg);
  const nonce = opts.nonce ?? BigInt(msg.sequence) * 1000n + 1n; // cheap default, unique enough per-test
  // Task point 2 fix: _verifyBoardAuth on the destination checks validUntil against ITS OWN
  // block.timestamp, never the caller's wall clock -- default anchored to the destination
  // contract's own provider, not Date.now(), so this helper is safe to reuse against a real
  // second chain (independent Hardhat nodes drift, see CLAUDE.md sez. 6), not only same-process
  // single-network tests where the two happened to coincide.
  let validUntil = opts.validUntil;
  const provider = destinationContract.runner?.provider ?? destinationContract.provider;
  if (validUntil === undefined) {
    const block = provider ? await provider.getBlock("latest") : null;
    const destinationTimestamp = block ? block.timestamp : Math.floor(Date.now() / 1000);
    validUntil = destinationTimestamp + 3600;
  }
  const network = provider ? await provider.getNetwork() : await ethers.provider.getNetwork();
  const binding: BoardAuthBinding = {
    sourceChainId: opts.sourceChainId ?? network.chainId,
    sourceVerifyingContract: opts.sourceVerifyingContract ?? verifyingContract,
    destinationChainId: network.chainId,
    destinationVerifyingContract: verifyingContract,
  };
  const boardAuth = await signBoardAuth(board, msg, nonce, validUntil, binding);
  return destinationContract.submitCrossDomainMessageWithBoardAuth(
    msg, adminSig.v, adminSig.r, adminSig.s, boardAuth
  );
}
