# Owner Consent for Shared IoT Devices: Provider-Local or Replicated Enforcement? (artifact)

Code, harnesses, raw records, and analysis behind every number of the paper
*Owner Consent for Shared IoT Devices: Provider-Local or Replicated Enforcement?* (IEEE SMARTCOMP 2027 submission).
This repository holds code and results only; the paper itself is not included.

> **Authors, affiliation, contact:** TODO-AUTHOR-NAMES, TODO-AFFILIATION, TODO-EMAIL.
> **License:** TODO-LICENSE (no license file is included yet; until one is added, default copyright applies).

## What is here

| Path | Content |
|---|---|
| `reference-outputs/` | The generated macro and table files that the paper prints (`gen4/`, `gen5/`). The paper never contains a hand-typed result produced by our scripts: it prints macros from these files. [DATA.md](DATA.md) lists the few values that are typed in the paper and where they come from. |
| `system/` | The federation built on Stack4Things/IoTronic: Solidity contracts (`chain/`), relayer and attestor (`relayer/`), HTTP Gateway (`gateway/`), onboarding controller, notification service, Lightning-Rod plugins and bootstrap agents (`s4t-plugin/`, `s4t-bootstrap-*`), Docker Compose deployments of three IoTronic domains (`Stack4Things_DockerCompose_deployment*`), the multi-domain testbed scripts (`deploy/`), UIs and demos. |
| `system/evaluation/smartcomp2027/workspace/` | The exact code the campaigns ran: contracts and Hardhat tests (`chain/`), owner agent and key-less Lightning-Rod plugin with systemd unit (`board_agent/`), use-time guard (`gateway/app/dataplane_guard.py`), relayer. |
| `system/evaluation/smartcomp2027/campaigns/` | Campaign drivers (one file per experiment, see [DATA.md](DATA.md)); `pi/` holds the Raspberry Pi 4 probes, `netem/` and `besu/` the emulated-latency and QBFT testbeds. |
| `system/evaluation/smartcomp2027/analysis/` | Scripts that turn raw records into the macros and tables of the paper. |
| `system/evaluation/smartcomp2027/results/` | Raw records (one `record.json` per repetition, `manifest-*.json` per campaign with configuration, code hashes, seeds, host). |
| `system/evaluation/smartcomp2027/protocol/` | Pre-registered protocols, acceptance rules, and amendments. |
| `system/evaluation/smartcomp2027/freeze/` | Frozen environments: SHA-256 manifests of code and data, library versions, the Raspberry Pi environment and the patch used to build `coincurve` on it. |
| `system/evaluation/{paired-gas-benchmark,scalability-benchmark}/` | Gas benchmarks (Table VII, Sec. V-F). |
| `system/evaluation/first-review/` | Live campaigns on the integrated IoTronic testbed (leasing 420/420, bootstrap 30/30, cross-domain retrieve 30/30, eight relayer fault families). |

## Reproduce the numbers of the paper (minutes, no blockchain needed)

Requirements: Python 3.10+ with `numpy` and `pandas`.

```bash
cd system/evaluation/smartcomp2027
./reproduce_paper.sh
```

The script recomputes every generated macro and table of the paper from the raw records and compares them byte for byte
with `reference-outputs/gen4/` and `reference-outputs/gen5/`. It prints `same` or `DIFFERS` per file and exits with 0 only
if all of them match. Two analysis scripts write to `paper/gen5` at the repository root: the script creates that folder
temporarily and removes it at the end.

## Re-run the experiments

Re-running produces new records; the statistics should agree within the reported confidence intervals, not bit for bit.

1. **Contracts and unit tests.** `cd system/evaluation/smartcomp2027/workspace/chain && npm ci && npx hardhat test`
   (Node 22, Hardhat 2.29; the paper reports the counts in `results/test-counts.json`). Owner agent and guard:
   `pytest` in `workspace/board_agent` and `workspace/gateway`. `run_tests.sh` runs these suites and the relayer tests and writes the counts.
2. **Campaigns on development chains** (one fresh Hardhat node per domain, started by the drivers). The pipelines record the
   exact commands and seeds: `pipeline_v6*.sh` (stale window, model calibration and held-out validation, Besu, netem latency),
   `pipeline_review2.sh` (netem windows, constrained board), `pipeline_v8.sh` / `pipeline_v8b.sh` (five withdrawal paths,
   sessions, subscription loss). They were run on one KVM virtual machine (32 vCPUs, 62 GB, Ubuntu 24.04, Node 22,
   Hardhat 2.29, Python 3.12). `pipeline_v8b.sh`, for example, runs `campaigns/exposure_v8.py --ttl {30,300,3600} --n 10 --seed 20261202`.
3. **Raspberry Pi 4.** `campaigns/pi/` and `protocol/PROTOCOL_pi.md`: the board runs the owner agent as a dedicated user and
   Lightning-Rod 0.4.17 (registered at one IoTronic domain); the installation steps and the systemd unit are in
   `workspace/board_agent/deploy/`. The board reaches the chains over a private network; set the endpoints in the drivers.
4. **Integrated IoTronic testbed.** `system/Stack4Things_DockerCompose_deployment*` and `system/deploy/` (see their READMEs).
   Environment files (`.env`) and runtime state are not included: render them with `deploy/render-domain.sh`.

The artifact was prepared from our working repository in two steps, both documented in [REDACTION.md](REDACTION.md) and
`redaction-ledger.tsv` (per file: original SHA-256, new SHA-256, kind of change):
- **Redaction.** The addresses of three testbed hosts are replaced by placeholders (`TESTBED-IOTRONIC-HOST`, `TESTBED-BOARD-HOST`,
  `TESTBED-VM-HOST`), the host name by `TESTBED-HOST`, and workspace paths by `/path/to/workspace`. Every SHA-256 that depends on a
  changed file (freeze manifests, run manifests) was recomputed. Set your own endpoints in the drivers.
- **Translation.** Italian comments, messages and documentation were translated to English without changing code structure
  (checked mechanically; the compiled bytecode of `FederationConsent.sol` is identical). Raw records under `results/` and
  `first-review/` and the frozen diff in `freeze/` are left as produced and may still contain Italian.
- Two internal planning outlines of the working repository are not included.

Every private key in this repository belongs to a local development chain (derived from Hardhat's public
test mnemonic or generated for the testbed) and holds no value; keys for public testnets are read from the environment.

## Scope notes (also stated in the paper)

- Chains are development chains (Hardhat), plus Besu QBFT in one scenario; network delay is emulated; one physical board.
- The session experiment (Fig. 4) runs on Hardhat in automine mode with one source and one provider chain
  (`campaigns/exposure_v8.py`), so its application delay is shorter than the 12 s-block cells of Fig. 3.
- The authenticated relay is measured for propagation only: `MIRROR_SCOPE_FINDING.md` explains why its replicated state
  cannot serve as a lease predicate, with a contract test showing the counterexample.
- Runs that were interrupted or superseded are not part of this artifact; failed attempts that were rerun are counted in the
  manifests and stated in the paper.

## Citation

See [CITATION.cff](CITATION.cff).
