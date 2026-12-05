# Operational plan: persistent 5-6 domain testbed (Workstream B)

Status: **prepared, not executed**. No container has been started, no state of
`deploy/domain-a/b/c` has been touched. Requires explicit user confirmation before
any step that starts/redeploys/modifies persistent infrastructure (constraint of
`CLAUDE.md` section 7).

## Motivation

The external IEEE IoT-J review observes that the current persistent topology covers only 2-3
domains (`main-8pages.tex:486`: "Persistent topologies contain two or three domains. A
one-off fourth-domain hot-add demonstration is not evidence of sustained operation at that
scale."). The agreed plan increases this to 5-6 persistent, repeatable domains, not to a
synthetic/unmanageable scale (the existing synthetic-peer sweep 1-100 in
`chain/scripts/scalability-benchmark.ts` remains only as a complement for the on-chain cost, and
is not re-proposed as a real-scale measurement).

## Chosen topology: star, not mesh

- **Hub**: `domain-a` (already provider+consumer towards B and C).
- **Spokes**: `domain-d`, `domain-e`, `domain-f` (new), each with a single
  bidirectional edge (provider+consumer) towards hub A.
- **Pre-existing edges unchanged**: A↔B, A↔C, B↔C (M18 triangle) — not touched, not
  re-declared.
- **Total declared relations at steady state**: 3 (triangle A-B-C, unchanged) + 3 new (A-D,
  A-E, A-F) = 6 bidirectional relations, 6 domains — not 15 (a full mesh with N=6 would be
  C(6,2)=15 pairs). Consistent with the explicit instruction of the remediation plan: "a full
  N² mesh is not needed, the relations actually exercised by the scenarios are enough".
- If a scenario requires in the future a direct edge between two spokes (e.g. D↔E for a
  non-transitivity test analogous to the one already done on A-B-C in M18), it is to be added as a
  one-off edge — not generalized to a mesh.

## What was prepared in this session (new files, no execution)

| File | Purpose | Touches real infrastructure? |
|---|---|---|
| `deploy/lib/render_domain.sh` | `render_domain()` function extracted from `render-domain.sh` (refactor, A/B/C behavior verified identical) | No — files only |
| `deploy/render-extra-domains.sh` | Generates config for D (+E, +F) — port offsets +3000/+4000/+5000, official public BIP-39 mnemonics (D: "abandon...about", E: "zoo...wrong", F: "letter advice...above"), keys derived and verified with `ethers.js` | Writes only `.env`/`docker-compose.yml`/JSON config files; creates **new, isolated** Docker bridge networks (idempotent, does not touch A/B/C) |
| `deploy/preflight-5-6-domains.sh` | Read-only checks: free ports, RAM/CPU/disk, existing networks/containers | No modification — **already executed**, outcome: OK (see below) |
| `deploy/bootstrap-star-topology.sh` | Plan/script to declare the 3 hub↔spoke relations via `federation-cli.ts` | **Explicit guard, not executed** — requires removing the safety `exit 0` after confirmation |

Preflight outcome (executed on 2026-09-13): ports 11000-13999 free, 202G disk available,
49GiB RAM free out of 64GiB, **load average 27-32 on 16 CPUs** (already high — presumably other
campaigns/sessions in progress; to be re-checked right before starting the new domains, given
the OOM incident of 2026-09-13 on domain-b under a similar load). The network
`s4t-bridge-domain-d` already exists (leftover from the M18 one-off hot-add, never removed) —
harmless, it will be reused idempotently.

## Remaining steps (in order, NONE executed — they require explicit confirmation)

1. Re-check `deploy/preflight-5-6-domains.sh` immediately before proceeding (the load
   average changes over time).
2. `TOTAL_DOMAINS=6 deploy/render-extra-domains.sh` (or `TOTAL_DOMAINS=5` to stop at D+E).
3. Start the new containers (commands printed by the script itself), **never** touch
   `hardhat-node` of A/B/C (constraint of section 7 of CLAUDE.md).
4. `deploy/verify-runtime-alignment.sh` + `deploy/verify-onchain-bytecode.sh` on the new domains.
5. Remove the guard (`exit 0`) in `deploy/bootstrap-star-topology.sh` and run it — 3
   bidirectional edges A-D, A-E, A-F.
6. Onboard demo boards for D/E/F (reuse of `chain/scripts/auto-onboard-demo-devices.ts`,
   `DEMO_DEVICE_PREFIX` already distinct per domain: `device-d-`, `device-e-`, `device-f-`).
7. Re-run the existing service campaigns (onboarding/lease/revocation) on the new
   topology — see the scenarios section below.
8. Update `paper/REPRODUCIBILITY.md` and `main-8pages.tex:486` ("two or three domains" →
   new number) only after collecting the CSVs.

## Scenarios to re-run on the 5-6 domain topology

Reuse of the existing drivers (`evaluation/m17/`, `m18/`, `m27/e2e/`), parameterized on the new
set of domains instead of rewritten from scratch:

- **Federated onboarding** (equivalent to M17 happy-path + M18 scenario 1 non-transitivity):
  onboarding of a demo board on each spoke (D/E/F), approval via
  `approveViaFederation` towards hub A. Non-transitivity check: no match
  obtainable D↔E by exploiting A-D + A-E (same M18 scenario 1 scheme, now on spokes instead of
  a third side of the triangle).
- **Federated lease create/renew/release** (equivalent to M27-M31): one consumer on each
  spoke leasing a device of hub A, repeated for D, E, F — to verify that
  per-pair isolation (already demonstrated for A-B-C) holds even with multiple concurrent spokes
  on the same hub (new: simultaneous concurrent contention D+E+F on the same device of A,
  a natural extension of M27 scenario 7, already at 2 consumers).
  concurrent on the same hub, rather than only for a single pair.
- **Revocation and propagation** (equivalent to M17 scenario 4/M21): unilateral board-level
  or domain-level revocation on a spoke, verifying that per-object isolation (fix P0#4, sequence
  scoping) prevents an independent event on another spoke from blocking/interfering with
  the revocation — the star topology with multiple spokes is the first real context in which multiple
  domains write events towards the same hub A in parallel, hence the first real test (not
  only synthetic Hardhat like M24) of the scalability of the per-object counter under multiple sources.
- **Cost and scalability**: gas of `declareDomainRelation`/`declareBoardConsent` on hub A
  measured as the number of active relations grows (3→6), compared with the value already
  measured as constant in M18 point 6 — verifying that adding spokes does not introduce
  non-linear growth on the hub.

## What is NOT in scope

- No full mesh (15 edges for 6 domains) — only star + possible one-off edges.
- No scale to 100 real domains — the existing Hardhat synthetic-peer sweep remains, never
  presented as a real-scale measurement on live infrastructure.
- No modification to `deploy/domain-a/b/c` — only the addition of new domains (D/E/F) and new
  relations (A-D/A-E/A-F), never a redeploy or a modification of the existing state.
