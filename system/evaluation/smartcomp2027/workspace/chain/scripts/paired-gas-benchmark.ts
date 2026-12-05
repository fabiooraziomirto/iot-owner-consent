// Paired gas benchmark for the paper's Table tab:overhead (Sec. VI, RQ3).
//
// Motivation (review Fase 4 #2, plan file "partendo-da-questa-review-...md"): Table tab:overhead's
// numbers today come from Hardhat's gas reporter averaged over the FULL 141-test unit suite. That
// average mixes calls made at different points of accumulated contract storage (different number
// of prior requests/leases/declared relations across unrelated test files), so a reader could
// object that part of the reported 164-377% overhead reflects incidental state-size drift between
// the baseline and dual-consent test files, not only the two extra on-chain checks (domain-relation
// + board-consent verification) and EIP-712 recovery dual consent actually pays for.
//
// This script isolates the causal cost instead: for each of the three paired operations (onboarding
// approval, lease creation, lease release), it redeploys fresh contracts, uses an EVM snapshot/revert
// so every trial (baseline and federated alike) starts from IDENTICAL, freshly-deployed contract
// storage, and repeats REPETITIONS times to report mean/stdev rather than a single sample. The two
// paths are not given identical preconditions (that would be incoherent: the federated path
// necessarily requires a mirrored domain relation and board consent, which is exactly the mechanism
// whose cost this benchmark measures), but every trial of a given path starts from the same clean
// slate, so no trial is more or less "warmed up" than any other -- removing the state-size confound
// the review raised. The federated setup below mirrors board consent the same way the real relayer
// does in production post-remediation (Experiment B, full closure): an admin- AND board-signed
// CrossDomainMessage through submitCrossDomainMessageWithBoardAuth, populating remoteBoardPrefixIndex
// -- not the shortcut of calling declareBoardConsent directly -- that call only populates the LOCAL
// boardPrefixIndex used by matchBoardConsent/LeasingRegistry's own-domain checks, never the
// remoteBoardPrefixIndex that OnboardingTrust.approveViaFederation's matchCrossDomainConsent reads.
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

  // ---- Deployment fixture shared by every operation, redeployed fresh at each trial ----
  async function deployAll() {
    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const consent = await FederationConsent.deploy(providerAdmin.address);
    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await consent.getAddress());
    const MAX_TTL = 7 * 24 * 60 * 60;
    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL);
    return { consent, trust, registry, MAX_TTL };
  }

  // Mirrors a BoardConsentDeclared message the same way the real relayer would: consumerSigner
  // plays the role of the remote (consumer) domain's own domainAdmin -- domain identity and
  // domainAdmin address are the same thing in this protocol (Sec. III, role model) -- signing a
  // CrossDomainMessage that providerAdmin's FederationConsent instance verifies via ecrecover
  // against a registered trusted remote signer. Post-remediation (Experiment B, full closure),
  // submitCrossDomainMessage unconditionally rejects BoardConsentDeclared, so this also needs the
  // board's own signature -- submitBoardConsentMessage (chain/test/helpers/boardAuth.ts) produces
  // both and calls submitCrossDomainMessageWithBoardAuth, exactly as the production relayer/plugin
  // do now.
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

  // =========================================================================
  // Operation 1: onboarding approval -- approve() vs approveViaFederation()
  // =========================================================================
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const { trust } = await deployAll();
    await trust.requestOnboarding("device-paired-01", consumerSigner.address);
    const tx = await trust.connect(consumerSigner).approve(0);
    const receipt = await tx.wait();
    outRows.push({ label: "onboarding_approval_baseline_approve", gas: receipt!.gasUsed });
    await revert(snap);
  }

  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const { consent, trust } = await deployAll();
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await mirrorBoardConsent(consent, "fed-stack", ["device-paired-"]);
    await trust.requestOnboarding("device-paired-01", board.address);
    const tx = await trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address);
    const receipt = await tx.wait();
    outRows.push({ label: "onboarding_approval_federated_approveViaFederation", gas: receipt!.gasUsed });
    await revert(snap);
  }

  // =========================================================================
  // Operation 2: lease creation -- leaseNode() vs leaseNodeUntilFederated()
  // =========================================================================
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const { trust, registry } = await deployAll();
    await trust.requestOnboarding("device-paired-02", consumerSigner.address);
    await trust.connect(consumerSigner).approve(0);
    const tx = await registry.connect(consumerSigner).leaseNode("device-paired-02");
    const receipt = await tx.wait();
    outRows.push({ label: "lease_creation_baseline_leaseNode", gas: receipt!.gasUsed });
    await revert(snap);
  }

  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const { consent, trust, registry } = await deployAll();
    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await consent.activatePolicy(policyHash, 1);
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(board).declareDeviceIdentity("device-paired-02");
    // LeasingRegistry's own on-chain re-verification (_authorizeGatewayChecks) reads the LOCAL
    // boardConsents/matchBoardConsent, declared directly by the board on this same chain -- not
    // the remote-mirrored index onboarding's matchCrossDomainConsent reads. Both are needed here:
    // the local declaration for the lease-time re-check, the mirrored one for onboarding approval.
    await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-paired-"]);
    await mirrorBoardConsent(consent, "fed-stack", ["device-paired-"]);
    await trust.requestOnboarding("device-paired-02", board.address);
    await trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address);

    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const domain = { name: "S4TFederatedLease", version: "1", chainId: (await ethers.provider.getNetwork()).chainId, verifyingContract: await registry.getAddress() };
    const request = {
      deviceId: "device-paired-02", consumerDomainId: consumerSigner.address, providerDomainId: providerAdmin.address,
      nonce: 1, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
    };
    const sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    const tx = await registry.leaseNodeUntilFederated(request, sig.v, sig.r, sig.s);
    const receipt = await tx.wait();
    outRows.push({ label: "lease_creation_federated_leaseNodeUntilFederated", gas: receipt!.gasUsed });
    await revert(snap);
  }

  // =========================================================================
  // Operation 3: lease release -- releaseNode() vs releaseNodeFederated()
  // =========================================================================
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const { trust, registry } = await deployAll();
    await trust.requestOnboarding("device-paired-03", consumerSigner.address);
    await trust.connect(consumerSigner).approve(0);
    await registry.connect(consumerSigner).leaseNode("device-paired-03");
    const tx = await registry.connect(consumerSigner).releaseNode("device-paired-03");
    const receipt = await tx.wait();
    outRows.push({ label: "lease_release_baseline_releaseNode", gas: receipt!.gasUsed });
    await revert(snap);
  }

  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const { consent, trust, registry } = await deployAll();
    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await consent.activatePolicy(policyHash, 1);
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(board).declareDeviceIdentity("device-paired-03");
    await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-paired-"]);
    await mirrorBoardConsent(consent, "fed-stack", ["device-paired-"]);
    await trust.requestOnboarding("device-paired-03", board.address);
    await trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address);

    const domain = { name: "S4TFederatedLease", version: "1", chainId: (await ethers.provider.getNetwork()).chainId, verifyingContract: await registry.getAddress() };
    let now = (await ethers.provider.getBlock("latest"))!.timestamp;
    let request: any = {
      deviceId: "device-paired-03", consumerDomainId: consumerSigner.address, providerDomainId: providerAdmin.address,
      nonce: 1, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
    };
    let sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    await registry.leaseNodeUntilFederated(request, sig.v, sig.r, sig.s);

    now = (await ethers.provider.getBlock("latest"))!.timestamp;
    request = { ...request, nonce: 2, issuedAt: now, expiresAt: now + 3600, operation: 2 };
    sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    const tx = await registry.releaseNodeFederated(request, sig.v, sig.r, sig.s);
    const receipt = await tx.wait();
    outRows.push({ label: "lease_release_federated_releaseNodeFederated", gas: receipt!.gasUsed });
    await revert(snap);
  }

  // =========================================================================
  // External baseline comparison (review point: no quantitative comparison with FairAccess/
  // Zhang et al./ACE-OAuth, only conceptual citations in Sec. II). BaselineACL.sol and
  // BaselineTokenCapability.sol (contracts/eval/) are standalone contracts -- deployed and
  // measured alone, unlike "baseline_*" above which reuses the same three-contract federated
  // stack with only the federated call skipped. This isolates genuine external-baseline
  // deployment/operation cost instead of entangling it with the federated stack's own shared
  // storage/deployment overhead.
  // =========================================================================
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const BaselineACL = await ethers.getContractFactory("BaselineACL");
    const acl = await BaselineACL.deploy(providerAdmin.address);
    const tx = await acl.connect(providerAdmin).grantAccess("device-paired-ext", consumerSigner.address);
    const receipt = await tx.wait();
    outRows.push({ label: "external_baseline_acl_grant", gas: receipt!.gasUsed });
    await revert(snap);
  }
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const BaselineACL = await ethers.getContractFactory("BaselineACL");
    const acl = await BaselineACL.deploy(providerAdmin.address);
    await acl.connect(providerAdmin).grantAccess("device-paired-ext", consumerSigner.address);
    const tx = await acl.connect(consumerSigner).leaseNode("device-paired-ext");
    const receipt = await tx.wait();
    outRows.push({ label: "external_baseline_acl_lease_creation", gas: receipt!.gasUsed });
    await revert(snap);
  }
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const BaselineACL = await ethers.getContractFactory("BaselineACL");
    const acl = await BaselineACL.deploy(providerAdmin.address);
    await acl.connect(providerAdmin).grantAccess("device-paired-ext", consumerSigner.address);
    await acl.connect(consumerSigner).leaseNode("device-paired-ext");
    const tx = await acl.connect(consumerSigner).releaseNode("device-paired-ext");
    const receipt = await tx.wait();
    outRows.push({ label: "external_baseline_acl_lease_release", gas: receipt!.gasUsed });
    await revert(snap);
  }

  // ACE-OAuth-style token: issuance is an off-chain EIP-712 signature (zero on-chain gas), so
  // there is no "grant" row to measure on-chain for this baseline -- itself a data point worth
  // reporting (self-contained tokens shift admission cost off-chain entirely).
  const TOKEN_TYPES = {
    AccessToken: [
      { name: "deviceId", type: "string" }, { name: "consumer", type: "address" },
      { name: "jti", type: "uint256" }, { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    ],
  };
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const BaselineTokenCapability = await ethers.getContractFactory("BaselineTokenCapability");
    const tokenContract = await BaselineTokenCapability.deploy(providerAdmin.address);
    const tokenDomain = {
      name: "S4TBaselineToken", version: "1",
      chainId: (await ethers.provider.getNetwork()).chainId, verifyingContract: await tokenContract.getAddress(),
    };
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-paired-ext", consumer: consumerSigner.address, jti: 1, issuedAt: now, expiresAt: now + 3600 };
    const tsig = ethers.Signature.from(await providerAdmin.signTypedData(tokenDomain, TOKEN_TYPES, value));
    const tx = await tokenContract.connect(consumerSigner).leaseNode(value, tsig.v, tsig.r, tsig.s);
    const receipt = await tx.wait();
    outRows.push({ label: "external_baseline_token_lease_creation", gas: receipt!.gasUsed });
    await revert(snap);
  }
  for (let i = 0; i < REPETITIONS; i++) {
    const snap = await snapshot();
    const BaselineTokenCapability = await ethers.getContractFactory("BaselineTokenCapability");
    const tokenContract = await BaselineTokenCapability.deploy(providerAdmin.address);
    const tokenDomain = {
      name: "S4TBaselineToken", version: "1",
      chainId: (await ethers.provider.getNetwork()).chainId, verifyingContract: await tokenContract.getAddress(),
    };
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-paired-ext", consumer: consumerSigner.address, jti: 1, issuedAt: now, expiresAt: now + 3600 };
    const tsig = ethers.Signature.from(await providerAdmin.signTypedData(tokenDomain, TOKEN_TYPES, value));
    await tokenContract.connect(consumerSigner).leaseNode(value, tsig.v, tsig.r, tsig.s);
    const tx = await tokenContract.connect(consumerSigner).releaseNode("device-paired-ext");
    const receipt = await tx.wait();
    outRows.push({ label: "external_baseline_token_lease_release", gas: receipt!.gasUsed });
    await revert(snap);
  }

  // ---- Aggregate and write ----
  const labels = [...new Set(outRows.map((r) => r.label))];
  const csvLines = ["label,trial,gas"];
  for (const r of outRows) {
    const trialIdx = outRows.filter((x) => x.label === r.label).indexOf(r);
    csvLines.push(`${r.label},${trialIdx},${r.gas.toString()}`);
  }
  const outDir = path.join(__dirname);
  fs.writeFileSync(path.join(outDir, "results.csv"), csvLines.join("\n") + "\n");

  const summary: string[] = [
    "# Paired gas benchmark -- results",
    "",
    `Repetitions per label: ${REPETITIONS}. Each trial redeploys fresh contracts and reverts to an`,
    "EVM snapshot taken before it, so every trial (baseline and federated alike) starts from",
    "identical, freshly-deployed contract storage -- isolating the causal cost of the two extra",
    "on-chain checks (domain-relation + board-consent match) and EIP-712 recovery dual consent",
    "pays for, from any incidental state-size drift across the full unit-test suite.",
    "",
    "| Operation | Path | n | mean gas | stdev | min | max |",
    "|---|---|---|---|---|---|---|",
  ];
  const pairs: [string, string, string][] = [
    ["Onboarding approval", "onboarding_approval_baseline_approve", "onboarding_approval_federated_approveViaFederation"],
    ["Lease creation", "lease_creation_baseline_leaseNode", "lease_creation_federated_leaseNodeUntilFederated"],
    ["Lease release", "lease_release_baseline_releaseNode", "lease_release_federated_releaseNodeFederated"],
  ];
  const byLabel: Record<string, bigint[]> = {};
  for (const l of labels) byLabel[l] = outRows.filter((r) => r.label === l).map((r) => r.gas);

  for (const [opName, baseLabel, fedLabel] of pairs) {
    const b = stats(byLabel[baseLabel]);
    const f = stats(byLabel[fedLabel]);
    summary.push(`| ${opName} | baseline | ${b.n} | ${b.mean.toFixed(1)} | ${b.stdev.toFixed(1)} | ${b.min} | ${b.max} |`);
    summary.push(`| ${opName} | dual-consent | ${f.n} | ${f.mean.toFixed(1)} | ${f.stdev.toFixed(1)} | ${f.min} | ${f.max} |`);
    const overheadPct = ((f.mean - b.mean) / b.mean) * 100;
    summary.push(`| ${opName} | overhead | -- | +${(f.mean - b.mean).toFixed(1)} gas | -- | -- | +${overheadPct.toFixed(1)}% |`);
  }
  // External baseline comparison table (ACL standalone, ACE-OAuth-style token standalone,
  // internal "local" path within the federated stack, federated). Onboarding has no ACL/token
  // analogue (those baselines have no separate on-chain admission step distinct from the lease
  // itself), so that row only has internal local vs federated -- reported as such, not forced
  // into a false four-way match.
  summary.push("");
  summary.push("## External baseline comparison (Sec. VI, response to reviewer request)");
  summary.push("");
  summary.push(
    "ACL and Token are standalone contracts (contracts/eval/BaselineACL.sol, BaselineTokenCapability.sol),"
  );
  summary.push(
    "deployed and measured alone -- unlike Local, which reuses the same three-contract federated stack"
  );
  summary.push("with only the federated call skipped. Token issuance itself is off-chain (0 gas on-chain).");
  summary.push("");
  summary.push("| Operation | ACL (standalone) | Token (standalone) | Local (internal) | Federated |");
  summary.push("|---|---:|---:|---:|---:|");
  const extRow = (opName: string, aclLabel: string | null, tokenLabel: string | null, localLabel: string, fedLabel: string) => {
    const a = aclLabel ? stats(byLabel[aclLabel]).mean.toFixed(1) : "n/a";
    const t = tokenLabel ? stats(byLabel[tokenLabel]).mean.toFixed(1) : "n/a (off-chain)";
    const l = stats(byLabel[localLabel]).mean.toFixed(1);
    const f = stats(byLabel[fedLabel]).mean.toFixed(1);
    summary.push(`| ${opName} | ${a} | ${t} | ${l} | ${f} |`);
  };
  extRow(
    "Onboarding",
    "external_baseline_acl_grant",
    null,
    "onboarding_approval_baseline_approve",
    "onboarding_approval_federated_approveViaFederation"
  );
  extRow(
    "Lease creation",
    "external_baseline_acl_lease_creation",
    "external_baseline_token_lease_creation",
    "lease_creation_baseline_leaseNode",
    "lease_creation_federated_leaseNodeUntilFederated"
  );
  extRow(
    "Lease release",
    "external_baseline_acl_lease_release",
    "external_baseline_token_lease_release",
    "lease_release_baseline_releaseNode",
    "lease_release_federated_releaseNodeFederated"
  );

  fs.writeFileSync(path.join(outDir, "summary_table.md"), summary.join("\n") + "\n");
  console.log(summary.join("\n"));
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
