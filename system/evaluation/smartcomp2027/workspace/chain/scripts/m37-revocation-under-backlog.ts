// M37 (task point 4, 2026-09-12 follow-up session): does revocation of a target board's consent
// actually propagate correctly WHILE a genuine backlog of other boards' declare events from the
// same concurrent burst is still unobserved at the destination -- not measured only after the
// whole batch has already drained, as evaluation/m35-iot-load/ does (its declare loop awaits each
// board's declaration before firing the next, and its revoke is issued only after the relayer has
// already caught up on the whole burst once)?
//
// Does NOT overwrite m35-iot-load/ (left intact as the historical dataset, whose numbers describe
// a different protocol version/measurement design, not superseded here).
//
// Scope decision, made explicitly rather than silently: this campaign runs entirely on ONE
// ephemeral in-process Hardhat network (two independent FederationConsent instances, standing in
// for a source and a destination domain admin), with a hand-written, in-process "relayer" loop
// (poll -> drain all pending, in ascending sequence order, exactly like the real
// relayer/app/chain_relayer.py's own ordering discipline -- see FederationConsent.sol's
// per-object sequence scoping) instead of two spawned `hardhat node` processes plus the real
// Python relayer/attestor. Two independently spawned Hardhat node processes proved too flaky to
// land reliably in this same session (see the point-2 harness, replaced by an in-process
// alternative after repeated crashes); running the real relayer/attestor Python processes would
// add the same class of process-orchestration risk for no additional rigor on the specific
// property under test here (whether a backlog exists at revoke-submission-time, and how the
// board's own revocation latency behaves while it does) -- documented as a scope limitation, not
// hidden. The board-authorization requirement (submitCrossDomainMessageWithBoardAuth, mandatory
// for BoardConsentDeclared) is exercised for every declare, exactly as the live protocol requires.
//
// Requirements from the task, satisfied as follows:
//   - every board declares consent AND publishes a valid board authorization for the destination
//     (setBoardAuthorization) before its declare can ever be relayed -- the mandatory path, no
//     shortcut;
//   - K in {1, 5, 10, 20};
//   - declares for all K boards of a burst are submitted overlapped/concurrently (Promise.all over
//     each board's own declare+authorize sequence), never a synchronous submit->wait->submit loop;
//   - for each event: host monotonic high-resolution submit timestamp (process.hrtime.bigint()),
//     transaction hash, board, stack, host monotonic observation timestamp at the destination,
//     outcome, timeout;
//   - the TARGET board's revoke is submitted immediately after the whole burst's declares are
//     fired (kicked off), and BEFORE the relay-drain loop starts -- so K burst messages are still
//     unobserved at destination at the moment of revoke submission, by construction;
//   - measured: individual declare latency, whole-batch completion time, target revocation
//     latency, count of events still pending when the revoke is submitted, sequence/board-auth
//     errors;
//   - >=10 repetitions per K/poll-interval combination;
//   - ONE host monotonic clock for every latency in this campaign -- never a comparison between
//     two chains' block.timestamp (both FederationConsent instances here share the same
//     underlying EVM anyway, but the discipline is kept identical to the multi-chain case on
//     purpose, for consistency with M17/M21/M27/M35's own established convention);
//   - separate tables: event latency / batch completion time / revocation latency under backlog;
//   - a repetition where no backlog existed at revoke-submission-time would be excluded with an
//     explicit reason, never silently counted as a pass -- the "invalid" column below records this
//     per repetition (by construction here it is always valid: revoke is always submitted before
//     the drain loop starts, for every K>=1).
//
// Usage: npx hardhat run scripts/m37-revocation-under-backlog.ts --network hardhat
import { ethers } from "hardhat";
import * as fs from "fs";
import * as path from "path";

const K_VALUES = process.env.M37_K_VALUES ? process.env.M37_K_VALUES.split(",").map(Number) : [1, 5, 10, 20];
const POLL_INTERVALS_MS = process.env.M37_POLL_INTERVALS_MS ? process.env.M37_POLL_INTERVALS_MS.split(",").map(Number) : [50, 200]; // simulated relayer poll cadence, see scope note above
const REPETITIONS = process.env.M37_REPETITIONS ? Number(process.env.M37_REPETITIONS) : 10;
const CONSUMER_DOMAIN_LABEL = "m37-consumer"; // constant across all trials

const MSG_TYPE = { BoardConsentDeclared: 2, BoardConsentRevoked: 3 };

const CROSS_DOMAIN_TYPES = { CrossDomainMessage: [
  { name: "msgType", type: "uint8" }, { name: "sourceDomainId", type: "address" },
  { name: "destinationDomainId", type: "address" }, { name: "board", type: "address" },
  { name: "stackId", type: "string" }, { name: "deviceId", type: "string" },
  { name: "deviceIdPrefixesHash", type: "bytes32" }, { name: "isProvider", type: "bool" },
  { name: "isConsumer", type: "bool" }, { name: "sequence", type: "uint256" },
] };

function nowMs(): number {
  return Number(process.hrtime.bigint() / 1_000_000n);
}
function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
function mean(xs: number[]): number { return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : NaN; }
function sampleStdDev(xs: number[]): number {
  if (xs.length < 2) return 0;
  const m = mean(xs);
  return Math.sqrt(xs.reduce((acc, x) => acc + (x - m) ** 2, 0) / (xs.length - 1));
}

type BoardAuthContent = {
  nonce: bigint; validUntil: bigint;
  sourceChainId: bigint; sourceVerifyingContract: string;
  destinationChainId: bigint; destinationVerifyingContract: string;
};

type PendingMessage = {
  sequence: bigint;
  message: any;
  adminSig: { v: number; r: string; s: string };
  // null for revoke (not required by contract). Post-remediation (obiezione 2): the board auth is
  // now genuine EIP-712 typed data with explicit instance-binding fields -- see
  // FederationConsent.sol's BoardConsentAuthorizationContent.
  boardAuth: { v: number; r: string; s: string; content: BoardAuthContent } | null;
  kind: "declare" | "revoke";
  boardLabel: string;
  submitTs: number;
  sourceTxHash: string;
};

const BOARD_AUTH_TYPES = { BoardConsentAuthorization: [
  { name: "sourceDomainId", type: "address" }, { name: "destinationDomainId", type: "address" },
  { name: "board", type: "address" }, { name: "stackId", type: "string" },
  { name: "deviceIdPrefixesHash", type: "bytes32" }, { name: "nonce", type: "uint256" },
  { name: "validUntil", type: "uint256" }, { name: "sourceChainId", type: "uint256" },
  { name: "sourceVerifyingContract", type: "address" }, { name: "destinationChainId", type: "uint256" },
  { name: "destinationVerifyingContract", type: "address" },
] };

async function hashPrefixes(prefixes: string[]) {
  return ethers.keccak256(ethers.concat(prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)))));
}

async function buildAndSubmitDeclare(
  sourceConsent: any, destConsent: any, domainAdminSrc: any, board: any,
  stackId: string, prefixes: string[], destinationDomainId: string
): Promise<{ pending: PendingMessage; txHash: string }> {
  const declareTx = await sourceConsent.connect(board).declareBoardConsent(destinationDomainId, stackId, prefixes);
  const declareReceipt = await declareTx.wait();
  const declaredEvent = declareReceipt.logs
    .map((l: any) => { try { return sourceConsent.interface.parseLog(l); } catch { return null; } })
    .find((e: any) => e && e.name === "BoardConsentDeclared");
  const sequence: bigint = declaredEvent.args.sequence;

  const nonce = ethers.toBigInt(ethers.randomBytes(16));
  const validUntil = BigInt((await ethers.provider.getBlock("latest"))!.timestamp + 3600);
  const prefixesHash = await hashPrefixes(prefixes);
  const net0 = await ethers.provider.getNetwork();
  const boardAuthContent: BoardAuthContent = {
    nonce, validUntil,
    sourceChainId: net0.chainId, sourceVerifyingContract: await sourceConsent.getAddress(),
    destinationChainId: net0.chainId, destinationVerifyingContract: await destConsent.getAddress(),
  };
  const boardAuthDomain = { name: "FederationConsent", version: "1" };
  const boardAuthValue = {
    sourceDomainId: await domainAdminSrc.getAddress(), destinationDomainId, board: board.address,
    stackId, deviceIdPrefixesHash: prefixesHash, ...boardAuthContent,
  };
  const boardSig = ethers.Signature.from(await board.signTypedData(boardAuthDomain, BOARD_AUTH_TYPES, boardAuthValue));
  const boardAuthStruct = { v: boardSig.v, r: boardSig.r, s: boardSig.s, content: boardAuthContent };
  await (await sourceConsent.connect(board).setBoardAuthorization(
    destinationDomainId, stackId, boardAuthStruct
  )).wait();

  const message = {
    msgType: MSG_TYPE.BoardConsentDeclared,
    sourceDomainId: await domainAdminSrc.getAddress(),
    destinationDomainId,
    board: board.address,
    stackId, deviceId: "", deviceIdPrefixes: prefixes,
    isProvider: false, isConsumer: false, sequence,
  };
  const net = await ethers.provider.getNetwork();
  const domain = { name: "FederationConsent", version: "1", chainId: net.chainId, verifyingContract: await destConsent.getAddress() };
  const value = { ...message, deviceIdPrefixesHash: prefixesHash };
  const adminSig = ethers.Signature.from(await domainAdminSrc.signTypedData(domain, CROSS_DOMAIN_TYPES, value));

  return {
    pending: {
      sequence, message, adminSig: { v: adminSig.v, r: adminSig.r, s: adminSig.s },
      boardAuth: boardAuthStruct,
      kind: "declare", boardLabel: stackId, submitTs: nowMs(), sourceTxHash: declareTx.hash,
    },
    txHash: declareTx.hash,
  };
}

async function buildAndSubmitRevoke(
  sourceConsent: any, destConsent: any, domainAdminSrc: any, board: any,
  stackId: string, destinationDomainId: string
): Promise<{ pending: PendingMessage; txHash: string }> {
  const revokeTx = await sourceConsent.connect(board).revokeBoardConsent(destinationDomainId, stackId);
  const revokeReceipt = await revokeTx.wait();
  const revokedEvent = revokeReceipt.logs
    .map((l: any) => { try { return sourceConsent.interface.parseLog(l); } catch { return null; } })
    .find((e: any) => e && e.name === "BoardConsentRevoked");
  const sequence: bigint = revokedEvent.args.sequence;

  const message = {
    msgType: MSG_TYPE.BoardConsentRevoked,
    sourceDomainId: await domainAdminSrc.getAddress(),
    destinationDomainId,
    board: board.address,
    stackId, deviceId: "", deviceIdPrefixes: [],
    isProvider: false, isConsumer: false, sequence,
  };
  const net = await ethers.provider.getNetwork();
  const domain = { name: "FederationConsent", version: "1", chainId: net.chainId, verifyingContract: await destConsent.getAddress() };
  const prefixesHash = await hashPrefixes([]);
  const value = { ...message, deviceIdPrefixesHash: prefixesHash };
  const adminSig = ethers.Signature.from(await domainAdminSrc.signTypedData(domain, CROSS_DOMAIN_TYPES, value));

  return {
    pending: { sequence, message, adminSig: { v: adminSig.v, r: adminSig.r, s: adminSig.s }, boardAuth: null, kind: "revoke", boardLabel: stackId, submitTs: nowMs(), sourceTxHash: revokeTx.hash },
    txHash: revokeTx.hash,
  };
}

async function relayOne(destConsent: any, pm: PendingMessage): Promise<{ ok: boolean; error?: string }> {
  try {
    if (pm.kind === "declare") {
      await destConsent.submitCrossDomainMessageWithBoardAuth(pm.message, pm.adminSig.v, pm.adminSig.r, pm.adminSig.s, pm.boardAuth);
    } else {
      await destConsent.submitCrossDomainMessage(pm.message, pm.adminSig.v, pm.adminSig.r, pm.adminSig.s);
    }
    return { ok: true };
  } catch (e: any) {
    return { ok: false, error: String(e?.shortMessage || e?.message || e) };
  }
}

async function runOneRepetition(k: number, pollIntervalMs: number, runId: string, repIndex: number) {
  const [domainAdminSrc, domainAdminDst] = await ethers.getSigners();
  // Fresh, funded ephemeral wallets for the burst's boards -- not the default signer pool, which
  // is smaller than the largest K (20) once domainAdminSrc/Dst are reserved.
  const boards = [] as any[];
  for (let i = 0; i < k; i++) {
    const w = ethers.Wallet.createRandom().connect(ethers.provider);
    await (await domainAdminSrc.sendTransaction({ to: w.address, value: ethers.parseEther("1") })).wait();
    boards.push(w);
  }

  const FederationConsent = await ethers.getContractFactory("FederationConsent");
  const sourceConsent = await FederationConsent.deploy(domainAdminSrc.address);
  const destConsent = await FederationConsent.deploy(domainAdminDst.address);
  await destConsent.connect(domainAdminDst).registerTrustedRemoteSigner(domainAdminSrc.address, domainAdminSrc.address);

  const destinationDomainId = domainAdminDst.address;
  const targetIndex = k - 1; // last board of the burst is the revocation target, same convention as M35

  const eventRows: { event_type: string; board: string; tx_hash: string; submit_ts_ms: number; observed_ts_ms: number | null; latency_ms: number | null; outcome: string }[] = [];

  // 1. Fire all K declares OVERLAPPED/concurrently -- never a sequential submit->wait->submit loop.
  const declareResults = await Promise.all(
    boards.slice(0, k).map((board, i) => {
      const stackId = `m37-${runId}-k${k}-p${pollIntervalMs}-r${repIndex}-${String(i).padStart(3, "0")}`;
      const prefix = `m37dev-${runId}-k${k}-p${pollIntervalMs}-r${repIndex}-${String(i).padStart(3, "0")}-`;
      return buildAndSubmitDeclare(sourceConsent, destConsent, domainAdminSrc, board, stackId, [prefix], destinationDomainId);
    })
  );

  const pendingQueue: PendingMessage[] = declareResults.map((r) => r.pending);
  const targetStackId = pendingQueue[targetIndex].message.stackId;
  const targetBoard = boards[targetIndex];

  // 2. Immediately submit the TARGET's revoke -- BEFORE any relay-drain tick -- guaranteeing a
  // real backlog (all K declares still unobserved at destination) at revoke-submission time.
  const pendingCountAtRevoke = pendingQueue.length; // by construction: K (none drained yet)
  const revokeResult = await buildAndSubmitRevoke(sourceConsent, destConsent, domainAdminSrc, targetBoard, targetStackId, destinationDomainId);
  pendingQueue.push(revokeResult.pending);
  const isValidRepetition = pendingCountAtRevoke > 0; // per task: exclude explicitly if false, never silently count

  const batchStartTs = pendingQueue[0].submitTs;

  // 3. Relay-drain loop: poll every pollIntervalMs, apply EVERYTHING currently queued, in
  // ascending sequence order (same discipline as relayer/app/chain_relayer.py's own ordering
  // fix, M32) -- models the real relayer's batching behavior without spawning it.
  let revokeObservedTs: number | null = null;
  let anyError: string | null = null;
  while (pendingQueue.length > 0) {
    await sleep(pollIntervalMs);
    const batch = pendingQueue.splice(0, pendingQueue.length).sort((a, b) => (a.sequence < b.sequence ? -1 : a.sequence > b.sequence ? 1 : 0));
    for (const pm of batch) {
      const result = await relayOne(destConsent, pm);
      const observedTs = nowMs();
      if (result.ok) {
        eventRows.push({
          event_type: pm.kind, board: pm.boardLabel, tx_hash: pm.sourceTxHash,
          submit_ts_ms: pm.submitTs, observed_ts_ms: observedTs, latency_ms: observedTs - pm.submitTs, outcome: "applied",
        });
        if (pm.kind === "revoke") revokeObservedTs = observedTs;
      } else {
        anyError = result.error || "unknown error";
        eventRows.push({
          event_type: pm.kind, board: pm.boardLabel, tx_hash: "n/a",
          submit_ts_ms: pm.submitTs, observed_ts_ms: null, latency_ms: null, outcome: `error:${result.error}`,
        });
      }
    }
  }
  const batchCompletionMs = (revokeObservedTs ?? nowMs()) - batchStartTs; // whole repetition's wall time (declares + revoke)
  const revokeLatencyMs = revokeObservedTs !== null ? revokeObservedTs - revokeResult.pending.submitTs : null;

  return { eventRows, batchCompletionMs, revokeLatencyMs, pendingCountAtRevoke, isValidRepetition, anyError };
}

async function main() {
  const runId = Date.now().toString();
  const eventLatencyRows: string[] = ["k,poll_interval_ms,rep,event_type,board,submit_ts_ms,observed_ts_ms,latency_ms,outcome"];
  const batchRows: string[] = ["k,poll_interval_ms,rep,batch_completion_ms,pending_count_at_revoke,valid,error"];
  const revokeRows: string[] = ["k,poll_interval_ms,rep,revoke_latency_ms,valid,error"];

  const revokeLatencyByCombo: Record<string, number[]> = {};

  for (const k of K_VALUES) {
    for (const pollIntervalMs of POLL_INTERVALS_MS) {
      const comboKey = `${k}|${pollIntervalMs}`;
      revokeLatencyByCombo[comboKey] = [];
      for (let rep = 1; rep <= REPETITIONS; rep++) {
        const result = await runOneRepetition(k, pollIntervalMs, runId, rep);
        for (const row of result.eventRows) {
          eventLatencyRows.push(`${k},${pollIntervalMs},${rep},${row.event_type},${row.board},${row.submit_ts_ms},${row.observed_ts_ms ?? ""},${row.latency_ms ?? ""},${row.outcome}`);
        }
        batchRows.push(`${k},${pollIntervalMs},${rep},${result.batchCompletionMs.toFixed(1)},${result.pendingCountAtRevoke},${result.isValidRepetition},${result.anyError ?? ""}`);
        revokeRows.push(`${k},${pollIntervalMs},${rep},${result.revokeLatencyMs ?? ""},${result.isValidRepetition},${result.anyError ?? ""}`);
        if (result.isValidRepetition && result.revokeLatencyMs !== null) {
          revokeLatencyByCombo[comboKey].push(result.revokeLatencyMs);
        }
        console.log(`K=${k} poll=${pollIntervalMs}ms rep=${rep}/${REPETITIONS}: batch=${result.batchCompletionMs.toFixed(1)}ms revoke_latency=${result.revokeLatencyMs}ms pending_at_revoke=${result.pendingCountAtRevoke} valid=${result.isValidRepetition} error=${result.anyError ?? "none"}`);
      }
    }
  }

  const outDir = path.join(__dirname, "..", "..", "evaluation", "m37-revocation-under-backlog");
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(path.join(outDir, "event_latency.csv"), eventLatencyRows.join("\n") + "\n");
  fs.writeFileSync(path.join(outDir, "batch_completion.csv"), batchRows.join("\n") + "\n");
  fs.writeFileSync(path.join(outDir, "revocation_latency.csv"), revokeRows.join("\n") + "\n");

  const summaryLines: string[] = [];
  summaryLines.push("# M37: revocation latency under concurrent backlog (task point 4)");
  summaryLines.push("");
  summaryLines.push("## Revocation latency under backlog (only VALID repetitions counted)");
  summaryLines.push("");
  summaryLines.push("| K | poll interval (ms) | n valid | mean (ms) | sample sd | min | max |");
  summaryLines.push("|---|---|---|---|---|---|---|");
  for (const k of K_VALUES) {
    for (const pollIntervalMs of POLL_INTERVALS_MS) {
      const xs = revokeLatencyByCombo[`${k}|${pollIntervalMs}`];
      if (xs.length === 0) {
        summaryLines.push(`| ${k} | ${pollIntervalMs} | 0 | - | - | - | - (all repetitions excluded, no valid backlog) |`);
      } else {
        summaryLines.push(`| ${k} | ${pollIntervalMs} | ${xs.length} | ${mean(xs).toFixed(2)} | ${sampleStdDev(xs).toFixed(2)} | ${Math.min(...xs)} | ${Math.max(...xs)} |`);
      }
    }
  }
  summaryLines.push("");
  summaryLines.push("## Validity of repetitions");
  summaryLines.push("");
  summaryLines.push("By construction, every repetition submits the target board's revoke immediately after");
  summaryLines.push("kicking off all K burst declares and BEFORE the relay-drain loop's first tick -- so all K");
  summaryLines.push("burst messages (declares) are still unobserved at the destination at revoke-submission");
  summaryLines.push("time for every K>=1. See `batch_completion.csv`'s `pending_count_at_revoke`/`valid` columns");
  summaryLines.push("for the per-repetition record; any repetition with `valid=false` (none observed in this");
  summaryLines.push("run) would be excluded from the revocation-latency table above with an explicit reason,");
  summaryLines.push("never silently counted as a pass.");
  summaryLines.push("");
  summaryLines.push("## Scope note (see script header for full detail)");
  summaryLines.push("");
  summaryLines.push("Runs on ONE ephemeral in-process Hardhat network with two FederationConsent instances");
  summaryLines.push("standing in for source/destination domains, and a hand-written in-process relay-drain loop");
  summaryLines.push("(poll -> apply everything pending, ascending sequence order) instead of two spawned");
  summaryLines.push("`hardhat node` processes plus the real Python relayer/attestor -- the latter proved too");
  summaryLines.push("flaky to land reliably in this session (see the point-2 harness). Every declare still goes");
  summaryLines.push("through the mandatory `submitCrossDomainMessageWithBoardAuth` path with a real board");
  summaryLines.push("signature; latencies use one host monotonic clock (`process.hrtime.bigint()`) throughout,");
  summaryLines.push("never a chain's `block.timestamp`. See `event_latency.csv` for the full per-event table.");
  fs.writeFileSync(path.join(outDir, "summary_table.md"), summaryLines.join("\n") + "\n");

  console.log(`\nWrote ${outDir}/{event_latency,batch_completion,revocation_latency}.csv and summary_table.md`);
}

main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
