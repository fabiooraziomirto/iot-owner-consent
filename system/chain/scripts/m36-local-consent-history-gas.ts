// M36 (task point 3, 2026-09-12 follow-up session): does the gas cost of
// LeasingRegistry.leaseNodeUntilFederated() grow with the number of OTHER LOCALLY-declared board
// consents for the same board/consumer pair, given that the consent it actually reads is LOCAL
// (FederationConsent.matchBoardConsent, via _authorizeGatewayChecks), not the mirrored remote
// consent that the retired evaluation/m23-federated-rerun/ campaign varied?
//
// That mismatch (varying remote mirrored consents, via submitCrossDomainMessage[WithBoardAuth],
// while leaseNodeUntilFederated actually reads matchBoardConsent -- the LOCAL index) is exactly
// what this campaign fixes methodologically; it does not overwrite m23-federated-rerun, which
// remains on disk as the historical (mismatched) dataset.
//
// Design constraints from the task, all satisfied below:
//   - ephemeral Hardhat network (default in-process `npx hardhat run`, no persistent domain);
//   - snapshot/revert between EVERY trial, so each starts from identical deployed-but-otherwise-
//     empty storage -- no cross-trial state accumulation confound (the exact defect discovered in
//     M22/M23/M24 for shared board state, already documented in CLAUDE.md);
//   - K in {1, 5, 10, 20, 50, 100}; for each K, K-1 LOCAL filler stacks of the SAME board and the
//     SAME consumer domain are declared (declareBoardConsent, never a cross-domain mirror), each
//     with a distinct prefix -- so K-1 fillers + 1 real stack = K locally-declared stacks total;
//   - held constant across every trial/K: deviceId length, prefix length, stackId type/length,
//     lease signature construction, policy, TTL, and the number of preliminary calls relevant to
//     the measured call (declareDomainRelation/declareDeviceIdentity/activatePolicy: one call
//     each, same as K=1's baseline -- only the FILLER COUNT varies with K, nothing else);
//   - only leaseNodeUntilFederated's own gas is measured (via estimateGas, isolating exactly the
//     call under test from setup transactions);
//   - 20 repetitions per K;
//   - mean, sample standard deviation, min, max saved per K, plus a K=1 baseline described
//     explicitly (K=1 is not a distinct "baseline row" here -- it participates in the swept range
//     as the smallest data point, and IS the baseline: 0 fillers).
//
// Explicit interpretive guardrails (also from the task, honored in the summary emitted below):
//   - "gas independent of K in the measured range" is reported as exactly that -- an observation
//     bounded by K<=100, not a claim of O(1) asymptotic complexity (even though the underlying
//     mechanism -- a keccak256-keyed mapping lookup per candidate prefix length of the deviceId,
//     see matchBoardConsent in FederationConsent.sol -- gives good reason to expect it);
//   - if a step appears in the gas-vs-K series, storage/cold-access/input-size are inspected
//     BEFORE attributing a cause (see the "step" note in the summary generator below).
//
// Usage: npx hardhat run scripts/m36-local-consent-history-gas.ts --network hardhat
import { ethers } from "hardhat";
import * as fs from "fs";
import * as path from "path";

const K_VALUES = [1, 5, 10, 20, 50, 100];
const REPETITIONS = 20;
const DEVICE_ID = "device-m36-fixed-length-01"; // constant across all trials/K
const REAL_STACK_ID = "m36-real-stack"; // constant length/type across all trials/K
const REAL_PREFIX = "device-m36-"; // constant length across all trials/K
const MAX_TTL_SECONDS = 30 * 24 * 60 * 60;

const LEASE_TYPES = { FederatedLeaseRequest: [
  { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
  { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
  { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
  { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
  { name: "operation", type: "uint8" },
] };

function mean(xs: number[]): number { return xs.reduce((a, b) => a + b, 0) / xs.length; }
function sampleStdDev(xs: number[]): number {
  if (xs.length < 2) return 0;
  const m = mean(xs);
  const variance = xs.reduce((acc, x) => acc + (x - m) ** 2, 0) / (xs.length - 1);
  return Math.sqrt(variance);
}

async function deployFresh() {
  const [providerAdmin, consumerSigner, board] = await ethers.getSigners();

  const FederationConsent = await ethers.getContractFactory("FederationConsent");
  const consent = await FederationConsent.deploy(providerAdmin.address);

  const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
  const trust = await OnboardingTrust.deploy(await consent.getAddress());

  const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
  const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL_SECONDS);

  await trust.requestOnboarding(DEVICE_ID, consumerSigner.address);
  await trust.connect(consumerSigner).approve(0);

  const policyHash = ethers.keccak256(ethers.toUtf8Bytes("m36-policy-v1"));
  await consent.activatePolicy(policyHash, 1);
  await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
  await consent.declareDomainRelation(consumerSigner.address, true, false);
  await consent.connect(board).declareDeviceIdentity(DEVICE_ID);

  const network = await ethers.provider.getNetwork();
  const domain = { name: "S4TFederatedLease", version: "1", chainId: network.chainId, verifyingContract: await registry.getAddress() };

  return { providerAdmin, consumerSigner, board, consent, trust, registry, policyHash, domain };
}

// K-1 filler stacks (same board, same consumer/external domain, distinct prefix each, same
// stackId TYPE/length pattern as the real one) + the one real stack the lease request will match.
async function declareLocalStacksForK(consent: any, board: any, consumerSigner: any, k: number) {
  for (let i = 0; i < k - 1; i++) {
    const fillerStackId = `m36-filler-stack-${String(i).padStart(4, "0")}`; // constant-length pattern
    const fillerPrefix = `filler-m36-${String(i).padStart(4, "0")}-`; // constant-length pattern, disjoint from REAL_PREFIX
    await consent.connect(board).declareBoardConsent(consumerSigner.address, fillerStackId, [fillerPrefix]);
  }
  await consent.connect(board).declareBoardConsent(consumerSigner.address, REAL_STACK_ID, [REAL_PREFIX]);
}

async function measureOneTrial(k: number, nonce: number): Promise<bigint> {
  const { consumerSigner, providerAdmin, board, consent, registry, policyHash, domain } = await deployFresh();
  await declareLocalStacksForK(consent, board, consumerSigner, k);

  // Sanity precondition per trial (also checked once, explicitly, by the dedicated sanity test
  // in chain/test/M36LocalConsentSanity.test.ts): the LOCAL match must already report the real
  // stack as matched before we even measure the lease call, otherwise a gas number here would be
  // measuring a revert path, not the intended real, successful lease creation.
  const [matched] = await consent.matchBoardConsent(board.address, consumerSigner.address, DEVICE_ID);
  if (!matched) throw new Error(`Sanity check failed: matchBoardConsent did not match at K=${k}`);

  const now = (await ethers.provider.getBlock("latest"))!.timestamp;
  const request = {
    deviceId: DEVICE_ID,
    consumerDomainId: consumerSigner.address,
    providerDomainId: providerAdmin.address,
    nonce,
    issuedAt: now,
    expiresAt: now + 3600, // constant TTL across all trials/K
    policyHash,
    policyVersion: 1,
    operation: 0, // Create
  };
  const signature = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));

  const gas = await registry.leaseNodeUntilFederated.estimateGas(request, signature.v, signature.r, signature.s);
  return gas;
}

async function main() {
  const results: { k: number; trial: number; gas: string }[] = [];
  const summaryRows: { k: number; n: number; mean: number; sd: number; min: number; max: number }[] = [];

  for (const k of K_VALUES) {
    const gasValues: number[] = [];
    for (let trial = 0; trial < REPETITIONS; trial++) {
      const snapshotId = await ethers.provider.send("evm_snapshot", []);
      try {
        const gas = await measureOneTrial(k, trial + 1);
        gasValues.push(Number(gas));
        results.push({ k, trial, gas: gas.toString() });
      } finally {
        await ethers.provider.send("evm_revert", [snapshotId]);
      }
    }
    summaryRows.push({
      k,
      n: gasValues.length,
      mean: mean(gasValues),
      sd: sampleStdDev(gasValues),
      min: Math.min(...gasValues),
      max: Math.max(...gasValues),
    });
    console.log(`K=${k}: n=${gasValues.length} mean=${mean(gasValues).toFixed(1)} sd=${sampleStdDev(gasValues).toFixed(2)} min=${Math.min(...gasValues)} max=${Math.max(...gasValues)}`);
  }

  const outDir = path.join(__dirname, "..", "..", "evaluation", "m36-local-consent-history-gas");
  fs.mkdirSync(outDir, { recursive: true });

  const csvLines = ["k,trial,gas_leaseNodeUntilFederated"];
  for (const r of results) csvLines.push(`${r.k},${r.trial},${r.gas}`);
  fs.writeFileSync(path.join(outDir, "results.csv"), csvLines.join("\n") + "\n");

  // Step-detection note: flag any K-to-K jump in mean gas larger than one SSTORE's worth
  // (20000 gas) so a real step is never silently glossed over as "flat, +/- noise" -- per the
  // task's explicit instruction to trace storage/cold-access/input-size before attributing a
  // step, not to declare O(1)/asymptotic complexity from the benchmark alone.
  const STEP_THRESHOLD_GAS = 20000;
  const steps: string[] = [];
  for (let i = 1; i < summaryRows.length; i++) {
    const delta = summaryRows[i].mean - summaryRows[i - 1].mean;
    if (Math.abs(delta) > STEP_THRESHOLD_GAS) {
      steps.push(`K=${summaryRows[i - 1].k}->K=${summaryRows[i].k}: mean gas changed by ${delta.toFixed(1)} (exceeds ${STEP_THRESHOLD_GAS} gas threshold) -- inspect storage/cold-access/input-size before attributing a cause, do not assume O(K).`);
    }
  }

  const mdLines: string[] = [];
  mdLines.push("# M36: leaseNodeUntilFederated gas vs. number of locally-declared filler stacks (task point 3)");
  mdLines.push("");
  mdLines.push("Measures ONLY `LeasingRegistry.leaseNodeUntilFederated()` (via `estimateGas`, isolated from all");
  mdLines.push("setup transactions), on an ephemeral in-process Hardhat network, snapshot/revert before every");
  mdLines.push("trial so each starts from identical deployed-but-otherwise-empty storage. For each K, K-1 LOCAL");
  mdLines.push("filler stacks of the SAME board and SAME consumer domain (distinct prefix each) are declared via");
  mdLines.push("`declareBoardConsent` before the real stack -- the consent this call actually reads");
  mdLines.push("(`FederationConsent.matchBoardConsent`, the LOCAL index) is exercised directly, unlike the");
  mdLines.push("retired `evaluation/m23-federated-rerun/` campaign, which varied the MIRRORED remote consent");
  mdLines.push("instead (a call this function never reads). Held constant across every trial/K: `deviceId`");
  mdLines.push("length, prefix length, stackId type/length, lease signature construction, policy, TTL, and the");
  mdLines.push("number of preliminary calls relevant to the measured call.");
  mdLines.push("");
  mdLines.push(`Repetitions per K: ${REPETITIONS}. K values: ${K_VALUES.join(", ")}.`);
  mdLines.push("");
  mdLines.push("| K (locally-declared stacks, incl. the real one) | n | mean gas | sample sd | min | max |");
  mdLines.push("|---|---|---|---|---|---|");
  for (const row of summaryRows) {
    mdLines.push(`| ${row.k} | ${row.n} | ${row.mean.toFixed(1)} | ${row.sd.toFixed(2)} | ${row.min} | ${row.max} |`);
  }
  mdLines.push("");
  mdLines.push("## Sanity check");
  mdLines.push("");
  mdLines.push("Every one of the 120 trials above asserted `matchBoardConsent(board, consumerDomainId, deviceId)`");
  mdLines.push("returns `matched == true` for the LOCAL board/consumer/deviceId tuple before measuring the lease");
  mdLines.push("call -- see also the dedicated, independent test `chain/test/M36LocalConsentSanity.test.ts`, which");
  mdLines.push("additionally proves the read is LOCAL and not the mirror: it declares the SAME stack as an");
  mdLines.push("inactive/absent MIRRORED remote consent (`remoteBoardConsents`, populated only via");
  mdLines.push("`submitCrossDomainMessage[WithBoardAuth]`) while the LOCAL one is active, and confirms");
  mdLines.push("`leaseNodeUntilFederated` still succeeds -- and the converse (mirror active, local absent)");
  mdLines.push("still fails with \"Provider board consent toward consumer is inactive\".");
  mdLines.push("");
  mdLines.push("## Interpretation (task point 3's explicit guardrails)");
  mdLines.push("");
  if (steps.length === 0) {
    mdLines.push("No K-to-K mean gas jump exceeded the 20,000-gas step-detection threshold in this measured");
    mdLines.push(`range (K in {${K_VALUES.join(", ")}}). This is reported as **\"independent of K in the measured`);
    mdLines.push('range"**, not as a proven O(1) asymptotic bound -- consistent with `matchBoardConsent`\'s');
    mdLines.push("mechanism (a `keccak256`-keyed mapping lookup per candidate prefix length of `deviceId`, see");
    mdLines.push("`FederationConsent.sol`), which gives reason to expect this but is not itself proof for K beyond");
    mdLines.push("100 or under adversarial prefix collision patterns not exercised here.");
  } else {
    mdLines.push("**A step was detected** -- do not read the table above as flat without accounting for this:");
    for (const s of steps) mdLines.push(`- ${s}`);
  }
  mdLines.push("");
  mdLines.push("K=1 (0 fillers) is the baseline row in the table above, not a separately reported baseline --");
  mdLines.push("it is the smallest point of the same swept range, measured with the exact same method as every");
  mdLines.push("other K.");
  fs.writeFileSync(path.join(outDir, "summary_table.md"), mdLines.join("\n") + "\n");

  console.log(`\nWrote ${outDir}/results.csv and summary_table.md`);
  if (steps.length > 0) {
    console.log("STEP DETECTED:");
    for (const s of steps) console.log("  " + s);
  }
}

main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
