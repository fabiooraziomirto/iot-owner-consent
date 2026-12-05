// Ablation gas benchmark for the paper's obiezione 4 (paper/REVIEW_CURRENT_8PAGES.md): the
// existing paired-gas-benchmark.ts reports the cost of federated leasing as a WHOLE (all checks:
// TTL, nonce, signature, board-consent match) against a bare local baseline with none of those
// mechanisms at all -- a real but different question from "what does EACH individual predicate
// cost, holding everything else constant?"
//
// This script isolates exactly that: chain/contracts/eval/LeasingRegistryAblation.sol exposes,
// for both lease creation and release, a "full" entry point (identical logic to production
// LeasingRegistry, redeployed on this same eval contract so gas is same-bytecode-comparable) and
// two single-predicate ablations (_noSignature, _noBoardConsent). Every trial of every variant
// uses IDENTICAL setup/state/request content (same policy, same domain relation, same device
// identity, same declared+mirrored board consent, same correctly-signed request) -- only the
// contract FUNCTION called differs, so the only thing that can vary is whether that one check
// actually executes. See chain/test/eval/LeasingRegistryAblationGuards.test.ts for the proof that
// each variant skips exactly the one predicate it claims to and nothing else.
//
// Metric: real transaction gas (tx.wait().gasUsed), never estimateGas -- same convention already
// used by paired-gas-benchmark.ts for the 169-405% figures already cited in the paper, so these
// new numbers are directly comparable, not a second, heterogeneous kind of measurement.
//
// Scope, stated explicitly (not hidden): only LeasingRegistry admits this clean per-predicate
// separation. OnboardingTrust.approveViaFederation performs domain-relation and board-consent
// checks inside one indivisible matchCrossDomainConsent call -- there is no ablation for it here.
import { ethers, network } from "hardhat";
import * as fs from "fs";
import * as path from "path";
import { submitBoardConsentMessage } from "../test/helpers/boardAuth";

type Sample = { label: string; gas: bigint };

function stats(values: bigint[]) {
  const nums = values.map((v) => Number(v));
  const mean = nums.reduce((a, b) => a + b, 0) / nums.length;
  const variance = nums.reduce((a, b) => a + (b - mean) ** 2, 0) / nums.length;
  return { n: nums.length, mean, stdev: Math.sqrt(variance), min: Math.min(...nums), max: Math.max(...nums) };
}

async function snapshot(): Promise<string> {
  return await network.provider.send("evm_snapshot", []);
}
async function revert(id: string) {
  await network.provider.send("evm_revert", [id]);
}

const LEASE_TYPES = {
  FederatedLeaseRequest: [
    { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
    { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
    { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
    { name: "operation", type: "uint8" },
  ],
};

enum MsgType { DomainRelationDeclared = 0, DomainRelationRevoked = 1, BoardConsentDeclared = 2, BoardConsentRevoked = 3 }

async function main() {
  const REPETITIONS = Number(process.env.REPETITIONS || 20);
  const [providerAdmin, consumerSigner, board] = await ethers.getSigners();
  const outRows: Sample[] = [];

  async function deployAll() {
    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const consent = await FederationConsent.deploy(providerAdmin.address);
    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await consent.getAddress());
    const MAX_TTL = 7 * 24 * 60 * 60;
    const LeasingRegistryAblation = await ethers.getContractFactory("LeasingRegistryAblation");
    const registry = await LeasingRegistryAblation.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL);
    return { consent, trust, registry, MAX_TTL };
  }

  // Same mirroring convention as paired-gas-benchmark.ts's mirrorBoardConsent -- kept even though
  // this benchmark's own on-chain checks never read the mirror (matchBoardConsent reads the
  // LOCAL index), for parity with a real federated setup and in case a future variant needs it.
  async function mirrorBoardConsent(consent: any, stackId: string, prefixes: string[]) {
    await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
    const message = {
      msgType: MsgType.BoardConsentDeclared,
      sourceDomainId: consumerSigner.address,
      destinationDomainId: providerAdmin.address,
      board: board.address,
      stackId,
      deviceId: "",
      deviceIdPrefixes: prefixes,
      isProvider: false,
      isConsumer: false,
      sequence: 1,
    };
    await submitBoardConsentMessage(consent, consumerSigner, board, message, { nonce: 1 });
  }

  async function setupFederatedLease(deviceId: string) {
    const { consent, trust, registry } = await deployAll();
    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await consent.activatePolicy(policyHash, 1);
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(board).declareDeviceIdentity(deviceId);
    await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-ablation-"]);
    await mirrorBoardConsent(consent, "fed-stack", ["device-ablation-"]);
    await trust.requestOnboarding(deviceId, board.address);
    await trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address);
    const network_ = await ethers.provider.getNetwork();
    const domain = { name: "S4TFederatedLease", version: "1", chainId: network_.chainId, verifyingContract: await registry.getAddress() };
    return { consent, trust, registry, policyHash, domain };
  }

  async function signedRequest(domain: any, overrides: any) {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = {
      deviceId: "device-ablation-01", consumerDomainId: consumerSigner.address, providerDomainId: providerAdmin.address,
      nonce: 1, issuedAt: now, expiresAt: now + 3600, operation: 0, ...overrides,
    };
    const sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    return { request, sig };
  }

  // =========================================================================
  // Lease creation: full control + two single-predicate ablations
  // =========================================================================
  const createVariants: [string, string][] = [
    ["full", "leaseNodeUntilFederated"],
    ["noSignature", "leaseNodeUntilFederated_noSignature"],
    ["noBoardConsent", "leaseNodeUntilFederated_noBoardConsent"],
  ];
  for (const [label, fnName] of createVariants) {
    for (let i = 0; i < REPETITIONS; i++) {
      const snap = await snapshot();
      const { registry, policyHash, domain } = await setupFederatedLease("device-ablation-01");
      const { request, sig } = await signedRequest(domain, { policyHash, policyVersion: 1 });
      const tx = await (registry as any)[fnName](request, sig.v, sig.r, sig.s);
      const receipt = await tx.wait();
      outRows.push({ label: `lease_creation_${label}`, gas: receipt!.gasUsed });
      await revert(snap);
    }
  }

  // =========================================================================
  // Lease release: full control + two single-predicate ablations
  // =========================================================================
  const releaseVariants: [string, string][] = [
    ["full", "releaseNodeFederated"],
    ["noSignature", "releaseNodeFederated_noSignature"],
    ["noBoardConsent", "releaseNodeFederated_noBoardConsent"],
  ];
  for (const [label, fnName] of releaseVariants) {
    for (let i = 0; i < REPETITIONS; i++) {
      const snap = await snapshot();
      const { registry, policyHash, domain } = await setupFederatedLease("device-ablation-01");
      const { request: createRequest, sig: createSig } = await signedRequest(domain, { policyHash, policyVersion: 1, nonce: 1, operation: 0 });
      await registry.leaseNodeUntilFederated(createRequest, createSig.v, createSig.r, createSig.s);
      const { request, sig } = await signedRequest(domain, { policyHash, policyVersion: 1, nonce: 2, operation: 2 });
      const tx = await (registry as any)[fnName](request, sig.v, sig.r, sig.s);
      const receipt = await tx.wait();
      outRows.push({ label: `lease_release_${label}`, gas: receipt!.gasUsed });
      await revert(snap);
    }
  }

  // ---- Aggregate and write ----
  const labels = [...new Set(outRows.map((r) => r.label))];
  const csvLines = ["label,trial,gas"];
  for (const r of outRows) {
    const trialIdx = outRows.filter((x) => x.label === r.label).indexOf(r);
    csvLines.push(`${r.label},${trialIdx},${r.gas.toString()}`);
  }
  const outDir = path.join(__dirname);
  fs.writeFileSync(path.join(outDir, "ablation-results.csv"), csvLines.join("\n") + "\n");

  const summary: string[] = [
    "# Ablation gas benchmark -- results",
    "",
    `Repetitions per variant: ${REPETITIONS}. Metric: real transaction gas (tx.wait().gasUsed),`,
    "never estimateGas -- same convention as paired-gas-benchmark.ts. Every trial of every variant",
    "uses identical setup/state/request content (deployed fresh, EVM snapshot/revert per trial);",
    "only the contract FUNCTION called differs (full vs. one predicate skipped). v/r/s remain",
    "calldata parameters even in the noSignature variant, so calldata cost is held constant.",
    "See LeasingRegistryAblationGuards.test.ts for proof each variant skips exactly one predicate.",
    "",
    "| Operation | Variant | n | mean gas | stdev | min | max |",
    "|---|---|---|---|---|---|---|",
  ];
  const byLabel: Record<string, bigint[]> = {};
  for (const l of labels) byLabel[l] = outRows.filter((r) => r.label === l).map((r) => r.gas);

  for (const [opName, prefix] of [["Lease creation", "lease_creation"], ["Lease release", "lease_release"]] as [string, string][]) {
    const full = stats(byLabel[`${prefix}_full`]);
    const noSig = stats(byLabel[`${prefix}_noSignature`]);
    const noBoard = stats(byLabel[`${prefix}_noBoardConsent`]);
    summary.push(`| ${opName} | full (all checks) | ${full.n} | ${full.mean.toFixed(1)} | ${full.stdev.toFixed(1)} | ${full.min} | ${full.max} |`);
    summary.push(`| ${opName} | no signature check | ${noSig.n} | ${noSig.mean.toFixed(1)} | ${noSig.stdev.toFixed(1)} | ${noSig.min} | ${noSig.max} |`);
    summary.push(`| ${opName} | no board-consent check | ${noBoard.n} | ${noBoard.mean.toFixed(1)} | ${noBoard.stdev.toFixed(1)} | ${noBoard.min} | ${noBoard.max} |`);
    const sigCost = full.mean - noSig.mean;
    const boardCost = full.mean - noBoard.mean;
    summary.push(`| ${opName} | marginal cost: signature (ecrecover) | -- | +${sigCost.toFixed(1)} gas | -- | -- | -- |`);
    summary.push(`| ${opName} | marginal cost: board-consent match | -- | +${boardCost.toFixed(1)} gas | -- | -- | -- |`);
  }
  fs.writeFileSync(path.join(outDir, "ablation-summary_table.md"), summary.join("\n") + "\n");
  console.log(summary.join("\n"));
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
