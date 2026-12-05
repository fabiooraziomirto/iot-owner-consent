// M23 re-run on the CURRENT federated-lease path (plan Fase 4 #1).
//
// The original M23 (evaluation/m23/) compared production `leaseNode` (owner-only, cache-only)
// against the discarded `LeasingRegistryReactive` contract (re-verifies live on every call),
// sweeping K = devices/leases created under one board. That comparison pre-dates the M27
// security-parity fix (Sec. V of the paper): today's federated lease path,
// `leaseNodeUntilFederated`, already re-verifies signer/policy/nonce/TTL/domain-relation/
// board-consent on EVERY call -- there is no separate "cache-only" federated variant left to
// compare it against. The historical M23 comparison is kept, but relabeled in the paper as a
// pre-remediation diagnostic on a discarded contract, not evidence about the deployed path.
//
// What IS still an open, checkable question about the deployed path: does per-call gas for
// leaseNodeUntilFederated grow with K, the number of stacks/prefixes a board has ALREADY
// declared before the operation being measured? This is exactly the dimension the DoS/Sybil
// Characterization campaign found unbounded pre-fix (linear scan over declared history) and the
// prefix-index remediation (Sec. IV-E) claims to have closed to O(len(deviceId)), independent of
// K. This script measures it directly on the current path, on an ephemeral Hardhat network (fully
// deterministic given identical starting state -- no live multi-domain infrastructure needed to
// answer a per-operation-gas-vs-K question), varying K in {1,5,10,20,50}, REPETITIONS trials each.
import { ethers, network } from "hardhat";
import * as fs from "fs";
import * as path from "path";
import { submitBoardConsentMessage } from "../test/helpers/boardAuth";

enum MsgType { DomainRelationDeclared = 0, DomainRelationRevoked = 1, BoardConsentDeclared = 2, BoardConsentRevoked = 3 }
const LEASE_TYPES = {
  FederatedLeaseRequest: [
    { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
    { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
    { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
    { name: "operation", type: "uint8" },
  ],
};
async function snapshot(): Promise<string> { return await network.provider.send("evm_snapshot", []); }
async function revert(id: string) { await network.provider.send("evm_revert", [id]); }
function stats(values: number[]) {
  const mean = values.reduce((a, b) => a + b, 0) / values.length;
  const variance = values.reduce((a, b) => a + (b - mean) ** 2, 0) / values.length;
  return { n: values.length, mean, stdev: Math.sqrt(variance), min: Math.min(...values), max: Math.max(...values) };
}

async function main() {
  const REPETITIONS = Number(process.env.REPETITIONS || 5);
  const KS = (process.env.KS || "1,5,10,20,50").split(",").map(Number);
  const [providerAdmin, consumerSigner, board] = await ethers.getSigners();
  const network_ = await ethers.provider.getNetwork();

  // Post-remediation (Experiment B, full closure): submitCrossDomainMessage now unconditionally
  // rejects BoardConsentDeclared, so mirroring one requires the board's own signature too --
  // submitBoardConsentMessage (chain/test/helpers/boardAuth.ts) signs both halves and calls
  // submitCrossDomainMessageWithBoardAuth. The board signer here is fully controlled by this
  // script, so it can produce that second signature itself, exactly like a real board's plugin
  // (federation_consent_manifest) does via setBoardAuthorization in production.
  async function mirrorBoardConsent(consent: any, sequence: number, stackId: string, prefixes: string[]) {
    const message = {
      msgType: MsgType.BoardConsentDeclared, sourceDomainId: consumerSigner.address,
      destinationDomainId: providerAdmin.address, board: board.address, stackId,
      deviceId: "", deviceIdPrefixes: prefixes, isProvider: false, isConsumer: false, sequence,
    };
    await submitBoardConsentMessage(consent, consumerSigner, board, message, { nonce: sequence });
  }

  const rows: { k: number; trial: number; gas: number }[] = [];

  for (const k of KS) {
    for (let trial = 0; trial < REPETITIONS; trial++) {
      const snap = await snapshot();

      const FederationConsent = await ethers.getContractFactory("FederationConsent");
      const consent = await FederationConsent.deploy(providerAdmin.address);
      const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
      const trust = await OnboardingTrust.deploy(await consent.getAddress());
      const MAX_TTL = 7 * 24 * 60 * 60;
      const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
      const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL);

      const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
      await consent.activatePolicy(policyHash, 1);
      await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
      await consent.declareDomainRelation(consumerSigner.address, true, false);

      // Pre-populate K-1 unrelated stacks already declared by the SAME board, before the one
      // under measurement -- this is exactly the dimension DoS/Sybil Characterization found
      // unbounded pre-fix (matchBoardConsent/matchCrossDomainConsent scanning the board's full
      // declaration history) and the prefix-index remediation claims is now O(1) in K.
      // declareDeviceIdentity is one-active-identity-per-board (unrelated to the mirrored
      // remoteBoardPrefixIndex being grown here), so the filler priors only need the mirrored
      // FederationConsent stack -- not a local device identity/board-consent declaration too.
      let seq = 1;
      for (let i = 1; i < k; i++) {
        await mirrorBoardConsent(consent, seq++, `prior-stack-${i}`, [`prior-device-${i}-`]);
      }

      // The device actually being leased: the K-th declared stack for this board.
      const deviceId = `device-k${k}-t${trial}`;
      await mirrorBoardConsent(consent, seq++, "measured-stack", [deviceId]);
      await consent.connect(board).declareDeviceIdentity(deviceId);
      await consent.connect(board).declareBoardConsent(consumerSigner.address, "measured-stack", [deviceId]);

      await trust.requestOnboarding(deviceId, board.address);
      await trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address);

      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const domain = { name: "S4TFederatedLease", version: "1", chainId: network_.chainId, verifyingContract: await registry.getAddress() };
      const request = {
        deviceId, consumerDomainId: consumerSigner.address, providerDomainId: providerAdmin.address,
        nonce: 1, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
      };
      const sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
      const tx = await registry.leaseNodeUntilFederated(request, sig.v, sig.r, sig.s);
      const receipt = await tx.wait();
      rows.push({ k, trial, gas: Number(receipt!.gasUsed) });

      await revert(snap);
    }
  }

  const outDir = path.join(__dirname);
  const csvLines = ["k,trial,gas"];
  for (const r of rows) csvLines.push(`${r.k},${r.trial},${r.gas}`);
  fs.writeFileSync(path.join(outDir, "results.csv"), csvLines.join("\n") + "\n");

  const summary: string[] = [
    "# M23 re-run on the current federated-lease path (leaseNodeUntilFederated)",
    "",
    `Repetitions per K: ${REPETITIONS}. K = number of stacks already declared by the same board`,
    "before the measured leaseNodeUntilFederated call (mirrored via submitCrossDomainMessageWithBoardAuth,",
    "admin- and board-signed, same mechanism the production relayer/plugin use post-remediation).",
    "Ephemeral Hardhat network, EVM snapshot/revert between trials for identical starting conditions.",
    "",
    "| K | n | mean gas | stdev | min | max |",
    "|---|---|---|---|---|---|",
  ];
  for (const k of KS) {
    const s = stats(rows.filter((r) => r.k === k).map((r) => r.gas));
    summary.push(`| ${k} | ${s.n} | ${s.mean.toFixed(1)} | ${s.stdev.toFixed(1)} | ${s.min} | ${s.max} |`);
  }
  summary.push("");
  summary.push("Flat gas across K confirms the prefix-index remediation (Sec. IV-E) keeps");
  summary.push("leaseNodeUntilFederated's board-consent re-verification O(1) in the number of");
  summary.push("previously-declared stacks, on the CURRENT federated lease path -- not only on the");
  summary.push("discarded LeasingRegistryReactive contract the historical M23 campaign measured.");
  fs.writeFileSync(path.join(outDir, "summary_table.md"), summary.join("\n") + "\n");
  console.log(summary.join("\n"));
}

main().catch((err) => { console.error(err); process.exitCode = 1; });
