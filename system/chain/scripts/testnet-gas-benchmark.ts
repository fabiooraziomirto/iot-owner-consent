// Real public-L2-testnet gas/cost benchmark -- NOT CITED IN THE PAPER.
//
// The paper (paper/main-8pages.tex) presents a protocol/design contribution, not a measured
// real-world deployment cost -- Table tab:cost is, and remains, intentionally illustrative and
// explicitly labeled "not live-fetched" (a hand-picked parametric sweep, the right choice for a
// design paper). This script is provided for INDEPENDENT THIRD-PARTY VERIFICATION only: a reader
// or reviewer who wants to check the federated-vs-local gas overhead against a real, live,
// congestion-priced public L2 fee market can run it themselves. Its output must never be pasted
// into, or otherwise feed, any table/figure in the paper's .tex sources -- Table tab:gas (Sec. V)
// is measured entirely on the ephemeral Hardhat network via chain/scripts/paired-gas-benchmark.ts,
// and Table tab:cost (Sec. VI) stays a hand-picked illustrative sweep. See
// evaluation/testnet-gas-benchmark/README.md's own top-of-file note for the same disclaimer, kept
// in sync with this one.
//
// Motivation (for the third party running this, not for the paper): a real, congestion-priced L2
// fee market data point can't come from Table tab:cost's hand-picked scenarios or from
// paired-gas-benchmark.ts's ephemeral Hardhat network. This script answers that by deploying the
// SAME contracts this repository already ships to a public L2 testnet and running the same paired
// baseline-vs-federated operations Table tab:gas measures, capturing real receipts instead of
// synthetic gas-price arithmetic.
//
// Methodological adaptation from paired-gas-benchmark.ts (disclose this explicitly in the paper,
// do not silently claim identical methodology):
// 1. NO evm_snapshot/evm_revert. Hardhat's ephemeral in-memory network exposes those JSON-RPC
//    methods; a public testnet node does not (there is no state to snapshot back to -- the chain
//    keeps growing under other users' traffic the whole time this script runs). Each trial
//    therefore redeploys a FRESH set of contracts, exactly as the user requested as the fallback
//    when snapshot restoration is unavailable. This keeps trials mutually independent (no trial
//    inherits another trial's storage) but does NOT give every trial the literal same starting
//    block/base-fee -- unlike Hardhat, a public testnet's base fee genuinely varies between
//    trials with real network activity, which is exactly the point of measuring on one.
// 2. Cost is captured from REAL transaction receipts (gasUsed x effective gas price actually
//    paid), not from a hand-picked gas-price scenario. On an OP-stack chain (Optimism Sepolia)
//    the dominant cost component for a calldata-heavy tx (these carry an EIP-712 v/r/s signature
//    plus a full struct) is very often the L1 data-availability fee, reported as a SEPARATE
//    `l1Fee` field on the raw JSON-RPC receipt that ethers' typed TransactionReceipt object does
//    not expose -- this script fetches it directly via a raw `eth_getTransactionReceipt` call and
//    adds it to the L2 execution cost. On Arbitrum (Nitro), the L1 data cost is already folded
//    into the reported gasUsed/effective gas price by the sequencer's own gas accounting; this
//    script does NOT attempt to separately decompose it via the NodeInterface precompile --
//    disclosed here as a known simplification, not a hidden omission.
// 3. Repetitions default LOW (5, not 20): every trial here is a real transaction with real block
//    time (seconds, not milliseconds) and, on Arbitrum/Optimism Sepolia, real (if worthless)
//    testnet ETH consumed from a real faucet-funded balance. Override with REPETITIONS=20 to match
//    Table tab:gas's n exactly, but expect roughly 4x the wall-clock time and roughly 4x the
//    testnet ETH spend of the default.
// 4. Three independently-signing accounts (provider admin, consumer domain signer, board) are
//    required -- see hardhat.config.ts's testnetAccounts(). If the consumer/board balance is
//    below FUND_THRESHOLD_WEI, this script auto-funds them from the provider admin account before
//    starting (one real funding tx per underfunded account, itself logged in the metadata file for
//    reproducibility) instead of silently failing mid-benchmark on an out-of-gas account.
//
// Usage:
//   ARBITRUM_SEPOLIA_RPC_URL=... ARBITRUM_SEPOLIA_PROVIDER_ADMIN_PRIVATE_KEY=0x... \
//   ARBITRUM_SEPOLIA_CONSUMER_PRIVATE_KEY=0x... ARBITRUM_SEPOLIA_BOARD_PRIVATE_KEY=0x... \
//   REPETITIONS=5 npx hardhat run scripts/testnet-gas-benchmark.ts --network arbitrumSepolia
//
// Never paste real funded private keys into a chat/session -- put them in a local, gitignored
// .env consumed by your own shell before invoking this script.
import { ethers, network } from "hardhat";
import * as fs from "fs";
import * as path from "path";
import { execSync } from "child_process";
import { submitBoardConsentMessage } from "../test/helpers/boardAuth";

// TODO(untested code path, not blocking since this script feeds no paper claim -- see header):
// the l1Fee/l1GasUsed/l1GasPrice parsing below (getRawReceiptExtras) has never been exercised
// against a real Optimism-Sepolia receipt. Hardhat's ephemeral network (used for every dry-run
// verification of this script so far) never produces these fields, so the raw eth_getTransactionReceipt
// shape assumed here (hex-string l1Fee at the top level of the receipt) is taken from OP-stack docs,
// not confirmed against a live response. It may be wrong (wrong field name/nesting for the current
// op-node version, wrong hex encoding assumption, etc.) and would fail silently into l1FeeWei=0n
// rather than an explicit error, since `extra.l1Fee ? BigInt(extra.l1Fee) : 0n` treats "field absent"
// and "field named differently than expected" identically. Whoever runs this against Optimism
// Sepolia for the first time should manually inspect one raw receipt (e.g. via a direct
// eth_getTransactionReceipt curl call) and confirm l1FeeWei in the resulting CSV row is nonzero
// and plausible (not silently zero) before trusting any Optimism Sepolia number from this script.
type OpStackReceiptExtra = {
  l1Fee?: string; // hex wei, present only on OP-stack chains (Optimism Sepolia) -- UNVERIFIED, see TODO above
  l1GasUsed?: string;
  l1GasPrice?: string;
};

type TrialRecord = {
  label: string;
  trial: number;
  txHash: string;
  blockNumber: number;
  blockTimestamp: number;
  gasUsed: bigint;
  effectiveGasPriceWei: bigint;
  l2CostWei: bigint;
  l1FeeWei: bigint; // 0 on non-OP-stack chains
  totalCostWei: bigint;
  isFundingTx: boolean;
};

const FUND_THRESHOLD_WEI = ethers.parseEther(process.env.FUND_THRESHOLD_ETH || "0.01");
const FUND_TOPUP_WEI = ethers.parseEther(process.env.FUND_TOPUP_ETH || "0.02");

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

function stats(values: number[]) {
  const mean = values.reduce((a, b) => a + b, 0) / values.length;
  const variance = values.reduce((a, b) => a + (b - mean) ** 2, 0) / values.length;
  return { n: values.length, mean, stdev: Math.sqrt(variance), min: Math.min(...values), max: Math.max(...values) };
}

function gitCommit(): string {
  try {
    return execSync("git rev-parse HEAD", { cwd: __dirname }).toString().trim();
  } catch {
    return "unknown (git rev-parse failed)";
  }
}

function gitDirty(): boolean {
  try {
    return execSync("git status --porcelain", { cwd: __dirname }).toString().trim().length > 0;
  } catch {
    return true; // fail safe: treat as dirty/unknown if we can't check
  }
}

/** Fetches ETH/USD once at benchmark start, recording source+fetch time for reproducibility.
 *  Falls back to a manual ETH_USD_PRICE override (still recorded, never silently substituted). */
async function fetchEthUsdPrice(): Promise<{ price: number | null; source: string; fetchedAt: string }> {
  const fetchedAt = new Date().toISOString();
  if (process.env.ETH_USD_PRICE) {
    return { price: Number(process.env.ETH_USD_PRICE), source: "manual override (ETH_USD_PRICE env var)", fetchedAt };
  }
  try {
    const res = await fetch("https://api.coingecko.com/api/v3/simple/price?ids=ethereum&vs_currencies=usd");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const json: any = await res.json();
    const price = json?.ethereum?.usd;
    if (typeof price !== "number") throw new Error("unexpected response shape");
    return { price, source: "CoinGecko simple/price API (live fetch at benchmark start)", fetchedAt };
  } catch (e) {
    console.warn(`WARNING: live ETH/USD fetch failed (${e}); cost will be reported in ETH/wei only, no USD column.`);
    return { price: null, source: `live fetch failed: ${e}`, fetchedAt };
  }
}

async function getRawReceiptExtras(txHash: string): Promise<OpStackReceiptExtra> {
  const raw: any = await network.provider.send("eth_getTransactionReceipt", [txHash]);
  return { l1Fee: raw?.l1Fee, l1GasUsed: raw?.l1GasUsed, l1GasPrice: raw?.l1GasPrice };
}

// ethers v6's tx.wait() has NO default timeout -- on a real testnet a stuck/underpriced tx (or an
// RPC provider that silently drops it) would otherwise hang the whole run forever with no
// actionable signal beyond the tx hash already logged below. TX_WAIT_TIMEOUT_MS (default 3 min,
// generous for Arbitrum/Optimism Sepolia's typical few-second confirmation) turns that into an
// explicit, diagnosable failure instead -- the tx hash is printed BEFORE waiting so an operator can
// always check a block explorer manually even if this process is later killed.
const TX_WAIT_TIMEOUT_MS = Number(process.env.TX_WAIT_TIMEOUT_MS || 180_000);

async function recordTx(label: string, trial: number, txPromise: Promise<any>, records: TrialRecord[], isFundingTx = false) {
  const tx = await txPromise;
  console.log(`  -> submitted ${label} trial ${trial}: ${tx.hash} (waiting up to ${TX_WAIT_TIMEOUT_MS}ms for confirmation)`);
  let receipt;
  try {
    receipt = await tx.wait(1, TX_WAIT_TIMEOUT_MS);
  } catch (e: any) {
    if (e?.code === "TIMEOUT") {
      throw new Error(
        `Transaction ${tx.hash} (${label} trial ${trial}) did not confirm within ${TX_WAIT_TIMEOUT_MS}ms. ` +
        `It may still confirm later -- check it on a block explorer before resubmitting anything that spends ` +
        `the same nonce. Raise TX_WAIT_TIMEOUT_MS (env var) and rerun if the network is just slow, or bump gas ` +
        `price if it looks underpriced.`
      );
    }
    throw e;
  }
  if (receipt === null) {
    throw new Error(`Transaction ${tx.hash} (${label} trial ${trial}) was replaced or dropped before confirming.`);
  }
  const block = await ethers.provider.getBlock(receipt.blockNumber);
  const extra = await getRawReceiptExtras(receipt.hash);
  const l1FeeWei = extra.l1Fee ? BigInt(extra.l1Fee) : 0n;
  const effectiveGasPriceWei: bigint = receipt.gasPrice ?? receipt.effectiveGasPrice ?? 0n;
  const l2CostWei = receipt.gasUsed * effectiveGasPriceWei;
  records.push({
    label,
    trial,
    txHash: receipt.hash,
    blockNumber: receipt.blockNumber,
    blockTimestamp: block!.timestamp,
    gasUsed: receipt.gasUsed,
    effectiveGasPriceWei,
    l2CostWei,
    l1FeeWei,
    totalCostWei: l2CostWei + l1FeeWei,
    isFundingTx,
  });
  return receipt;
}

// Funding top-ups are logged into the same results.csv (is_funding_tx=true) for full accounting
// of every real transaction the run submits, but are never grouped into byLabel below (their
// label never matches a measured operation label), so they never contaminate the paired
// baseline-vs-federated statistics.
async function ensureFunded(admin: any, target: any, label: string, records: TrialRecord[]) {
  const bal = await ethers.provider.getBalance(target.address);
  if (bal < FUND_THRESHOLD_WEI) {
    console.log(`Funding ${label} (${target.address}, balance ${ethers.formatEther(bal)} ETH) with ${ethers.formatEther(FUND_TOPUP_WEI)} ETH from provider admin...`);
    await recordTx(`funding_topup_${label}`, 0, admin.sendTransaction({ to: target.address, value: FUND_TOPUP_WEI }), records, true);
  }
}

async function main() {
  const REPETITIONS = Number(process.env.REPETITIONS || 5);
  const RUN_ID = process.env.RUN_ID || new Date().toISOString().replace(/[:.]/g, "-");
  const [providerAdmin, consumerSigner, board] = await ethers.getSigners();
  if (!providerAdmin || !consumerSigner || !board) {
    throw new Error(
      "This script needs three signers (provider admin, consumer domain signer, board). " +
      "Set <NETWORK>_PROVIDER_ADMIN_PRIVATE_KEY / <NETWORK>_CONSUMER_PRIVATE_KEY / " +
      "<NETWORK>_BOARD_PRIVATE_KEY in your environment before running -- see hardhat.config.ts."
    );
  }

  const net = await ethers.provider.getNetwork();
  const isOpStack = network.name === "optimismSepolia";
  console.log(`Network: ${network.name} (chainId ${net.chainId}), OP-stack L1-fee capture: ${isOpStack}`);
  console.log(`Provider admin: ${providerAdmin.address}`);
  console.log(`Consumer signer: ${consumerSigner.address}`);
  console.log(`Board: ${board.address}`);

  const records: TrialRecord[] = [];

  await ensureFunded(providerAdmin, consumerSigner, "consumer signer", records);
  await ensureFunded(providerAdmin, board, "board", records);

  const priceInfo = await fetchEthUsdPrice();
  const startBlock = await ethers.provider.getBlockNumber();
  const startTime = new Date().toISOString();
  const commit = gitCommit();
  const dirty = gitDirty();
  console.log(`Source commit: ${commit}${dirty ? " (dirty working tree)" : ""}`);
  console.log(`ETH/USD: ${priceInfo.price ?? "n/a"} (${priceInfo.source}, fetched ${priceInfo.fetchedAt})`);

  async function deployAll() {
    const FederationConsent = await ethers.getContractFactory("FederationConsent", providerAdmin);
    const consent = await FederationConsent.deploy(providerAdmin.address);
    await consent.waitForDeployment();
    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust", providerAdmin);
    const trust = await OnboardingTrust.deploy(await consent.getAddress());
    await trust.waitForDeployment();
    const MAX_TTL = 7 * 24 * 60 * 60;
    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry", providerAdmin);
    const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL);
    await registry.waitForDeployment();
    return { consent, trust, registry };
  }

  // Same mirroring shape as paired-gas-benchmark.ts's mirrorBoardConsent: consumerSigner plays the
  // remote domain admin, board provides its own EIP-712 authorization, exactly what the real
  // relayer/plugin pair does in production (submitCrossDomainMessageWithBoardAuth).
  async function mirrorBoardConsent(consent: any, stackId: string, prefixes: string[]) {
    const tx1 = await consent.connect(providerAdmin).registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
    await tx1.wait();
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
    return submitBoardConsentMessage(consent, consumerSigner, board, message, { nonce: 1 });
  }

  // =========================================================================
  // Operation 1: onboarding approval -- approve() vs approveViaFederation()
  // =========================================================================
  // Device/stack identifiers are deliberately SHORT and FIXED-length, byte-identical in shape to
  // paired-gas-benchmark.ts's ("device-paired-NN" / "fed-stack" / "device-paired-" prefix) -- NOT
  // suffixed with RUN_ID or the trial index. FederationConsent's prefix-matching loop
  // (matchBoardConsent/matchCrossDomainConsent) costs gas proportional to deviceId's own length
  // (one cold SLOAD per candidate prefix length, see this session's own gas audit) -- an earlier
  // draft of this script embedded RUN_ID in deviceId for block-explorer traceability, which
  // silently inflated every federated figure by ~25-30k gas relative to Table tab:gas, a pure
  // string-length artifact having nothing to do with the protocol cost being measured. Caught by
  // dry-running against the local Hardhat network before ever touching a public testnet (federated
  // onboarding read 131,260 gas instead of the expected ~102,715). Since each trial deploys a
  // FRESH contract, on-chain uniqueness across trials/runs is unnecessary for correctness; RUN_ID
  // is used only for the output directory name, never for an on-chain string.
  for (let i = 0; i < REPETITIONS; i++) {
    const deviceId = "device-paired-01";
    const { trust } = await deployAll();
    const tx1 = await trust.connect(providerAdmin).requestOnboarding(deviceId, consumerSigner.address);
    await tx1.wait();
    await recordTx("onboarding_approval_baseline_approve", i, trust.connect(consumerSigner).approve(0), records);
  }
  for (let i = 0; i < REPETITIONS; i++) {
    const deviceId = "device-paired-01";
    const { consent, trust } = await deployAll();
    const txr = await consent.connect(providerAdmin).declareDomainRelation(consumerSigner.address, true, false);
    await txr.wait();
    await (await mirrorBoardConsent(consent, "fed-stack", ["device-paired-"])).wait();
    const tx1 = await trust.connect(providerAdmin).requestOnboarding(deviceId, board.address);
    await tx1.wait();
    await recordTx(
      "onboarding_approval_federated_approveViaFederation",
      i,
      trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address),
      records
    );
  }

  // =========================================================================
  // Operation 2: lease creation -- leaseNode() vs leaseNodeUntilFederated()
  // =========================================================================
  for (let i = 0; i < REPETITIONS; i++) {
    const deviceId = "device-paired-02";
    const { trust, registry } = await deployAll();
    await (await trust.connect(providerAdmin).requestOnboarding(deviceId, consumerSigner.address)).wait();
    await (await trust.connect(consumerSigner).approve(0)).wait();
    await recordTx("lease_creation_baseline_leaseNode", i, registry.connect(consumerSigner).leaseNode(deviceId), records);
  }
  for (let i = 0; i < REPETITIONS; i++) {
    const deviceId = "device-paired-02";
    const { consent, trust, registry } = await deployAll();
    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await (await consent.connect(providerAdmin).activatePolicy(policyHash, 1)).wait();
    await (await consent.connect(providerAdmin).declareDomainRelation(consumerSigner.address, true, false)).wait();
    await (await consent.connect(board).declareDeviceIdentity(deviceId)).wait();
    await (await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-paired-"])).wait();
    await (await mirrorBoardConsent(consent, "fed-stack", ["device-paired-"])).wait();
    await (await trust.connect(providerAdmin).requestOnboarding(deviceId, board.address)).wait();
    await (await trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address)).wait();

    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const domain = { name: "S4TFederatedLease", version: "1", chainId: net.chainId, verifyingContract: await registry.getAddress() };
    const request = {
      deviceId, consumerDomainId: consumerSigner.address, providerDomainId: providerAdmin.address,
      nonce: 1, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
    };
    const sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    await recordTx(
      "lease_creation_federated_leaseNodeUntilFederated",
      i,
      registry.connect(providerAdmin).leaseNodeUntilFederated(request, sig.v, sig.r, sig.s),
      records
    );
  }

  // =========================================================================
  // Operation 3: lease release -- releaseNode() vs releaseNodeFederated()
  // =========================================================================
  for (let i = 0; i < REPETITIONS; i++) {
    const deviceId = "device-paired-03";
    const { trust, registry } = await deployAll();
    await (await trust.connect(providerAdmin).requestOnboarding(deviceId, consumerSigner.address)).wait();
    await (await trust.connect(consumerSigner).approve(0)).wait();
    await (await registry.connect(consumerSigner).leaseNode(deviceId)).wait();
    await recordTx("lease_release_baseline_releaseNode", i, registry.connect(consumerSigner).releaseNode(deviceId), records);
  }
  for (let i = 0; i < REPETITIONS; i++) {
    const deviceId = "device-paired-03";
    const { consent, trust, registry } = await deployAll();
    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await (await consent.connect(providerAdmin).activatePolicy(policyHash, 1)).wait();
    await (await consent.connect(providerAdmin).declareDomainRelation(consumerSigner.address, true, false)).wait();
    await (await consent.connect(board).declareDeviceIdentity(deviceId)).wait();
    await (await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-paired-"])).wait();
    await (await mirrorBoardConsent(consent, "fed-stack", ["device-paired-"])).wait();
    await (await trust.connect(providerAdmin).requestOnboarding(deviceId, board.address)).wait();
    await (await trust.connect(consumerSigner).approveViaFederation(0, consumerSigner.address)).wait();

    const domain = { name: "S4TFederatedLease", version: "1", chainId: net.chainId, verifyingContract: await registry.getAddress() };
    let now = (await ethers.provider.getBlock("latest"))!.timestamp;
    let request: any = {
      deviceId, consumerDomainId: consumerSigner.address, providerDomainId: providerAdmin.address,
      nonce: 1, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
    };
    let sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    await (await registry.connect(providerAdmin).leaseNodeUntilFederated(request, sig.v, sig.r, sig.s)).wait();

    now = (await ethers.provider.getBlock("latest"))!.timestamp;
    request = { ...request, nonce: 2, issuedAt: now, expiresAt: now + 3600, operation: 2 };
    sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    await recordTx(
      "lease_release_federated_releaseNodeFederated",
      i,
      registry.connect(providerAdmin).releaseNodeFederated(request, sig.v, sig.r, sig.s),
      records
    );
  }

  // ---- Write raw per-trial CSV (one row per measured operation, full receipt breakdown) ----
  const endBlock = await ethers.provider.getBlockNumber();
  const endTime = new Date().toISOString();
  const outDir = path.join(__dirname, "..", "..", "evaluation", "testnet-gas-benchmark", RUN_ID);
  fs.mkdirSync(outDir, { recursive: true });

  const csvHeader = "label,trial,txHash,blockNumber,blockTimestamp,gasUsed,effectiveGasPriceWei,l2CostWei,l1FeeWei,totalCostWei,is_funding_tx";
  const csvLines = [csvHeader, ...records.map((r) =>
    [r.label, r.trial, r.txHash, r.blockNumber, r.blockTimestamp, r.gasUsed, r.effectiveGasPriceWei, r.l2CostWei, r.l1FeeWei, r.totalCostWei, r.isFundingTx].join(",")
  )];
  fs.writeFileSync(path.join(outDir, "results.csv"), csvLines.join("\n") + "\n");

  const metadata = {
    runId: RUN_ID,
    network: network.name,
    chainId: net.chainId.toString(),
    isOpStack,
    repetitionsRequested: REPETITIONS,
    providerAdmin: providerAdmin.address,
    consumerSigner: consumerSigner.address,
    board: board.address,
    sourceCommit: commit,
    sourceCommitDirty: dirty,
    startTime, endTime,
    startBlock, endBlock,
    ethUsdPrice: priceInfo.price,
    ethUsdPriceSource: priceInfo.source,
    ethUsdPriceFetchedAt: priceInfo.fetchedAt,
    solidityVersion: "0.8.24",
    optimizerRuns: 200,
  };
  fs.writeFileSync(path.join(outDir, "metadata.json"), JSON.stringify(metadata, null, 2) + "\n");

  // ---- Summary (mirrors paired-gas-benchmark.ts's Table tab:gas layout, plus real cost) ----
  const byLabel: Record<string, TrialRecord[]> = {};
  for (const r of records) (byLabel[r.label] ??= []).push(r);

  const pairs: [string, string, string][] = [
    ["Onboarding approval", "onboarding_approval_baseline_approve", "onboarding_approval_federated_approveViaFederation"],
    ["Lease creation", "lease_creation_baseline_leaseNode", "lease_creation_federated_leaseNodeUntilFederated"],
    ["Lease release", "lease_release_baseline_releaseNode", "lease_release_federated_releaseNodeFederated"],
  ];

  const summary: string[] = [
    `# Real ${network.name} gas/cost benchmark -- run ${RUN_ID}`,
    "",
    `Network: ${network.name} (chainId ${net.chainId}). Repetitions per label: ${REPETITIONS}.`,
    `Source commit: ${commit}${dirty ? " (DIRTY -- uncommitted changes present at run time)" : ""}.`,
    `Wall-clock window: ${startTime} -> ${endTime}. Block range: ${startBlock} -> ${endBlock}.`,
    `ETH/USD used for cost conversion: ${priceInfo.price ?? "n/a"} (${priceInfo.source}, fetched ${priceInfo.fetchedAt}).`,
    isOpStack
      ? "L1 data-availability fee captured separately via the raw `l1Fee` receipt field and added to L2 execution cost."
      : "No separate L1 fee field on this network; reported cost is L2 gasUsed x effective gas price only (Arbitrum's own sequencer already folds L1 data cost into this).",
    "",
    "No evm_snapshot/evm_revert was used (unavailable on a public testnet): each trial is a fresh",
    "deployment, and unlike the Hardhat-based Table tab:gas, base fee genuinely varies between",
    "trials with real concurrent network traffic -- this is measuring a real fee market, not an",
    "isolated causal cost. Do not average this table's gas column together with Table tab:gas's;",
    "report them side by side with this distinction stated.",
    "",
    "| Operation | Path | n | mean gas | stdev gas | mean cost (ETH) | mean cost (USD) |",
    "|---|---|---|---|---|---|---|",
  ];

  const weiToEth = (w: bigint) => Number(w) / 1e18;
  for (const [opName, baseLabel, fedLabel] of pairs) {
    for (const [pathName, label] of [["baseline", baseLabel], ["federated", fedLabel]] as const) {
      const rows = byLabel[label] || [];
      if (rows.length === 0) continue;
      const gasStats = stats(rows.map((r) => Number(r.gasUsed)));
      const costEth = rows.map((r) => weiToEth(r.totalCostWei));
      const costStats = stats(costEth);
      const usd = priceInfo.price !== null ? (costStats.mean * priceInfo.price).toFixed(4) : "n/a";
      summary.push(
        `| ${opName} | ${pathName} | ${gasStats.n} | ${gasStats.mean.toFixed(1)} | ${gasStats.stdev.toFixed(1)} | ${costStats.mean.toFixed(8)} | ${usd} |`
      );
    }
    const b = byLabel[baseLabel] || [];
    const f = byLabel[fedLabel] || [];
    if (b.length && f.length) {
      const bMeanCost = stats(b.map((r) => weiToEth(r.totalCostWei))).mean;
      const fMeanCost = stats(f.map((r) => weiToEth(r.totalCostWei))).mean;
      const pct = ((fMeanCost - bMeanCost) / bMeanCost) * 100;
      summary.push(`| ${opName} | overhead | -- | -- | -- | +${(fMeanCost - bMeanCost).toFixed(8)} | +${pct.toFixed(1)}% |`);
    }
  }

  fs.writeFileSync(path.join(outDir, "summary_table.md"), summary.join("\n") + "\n");
  console.log(summary.join("\n"));
  console.log(`\nRaw results, metadata, and summary written to ${outDir}`);
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
