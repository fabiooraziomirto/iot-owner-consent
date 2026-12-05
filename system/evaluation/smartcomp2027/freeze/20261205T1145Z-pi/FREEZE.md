# Freeze: Protocol PI (physical Raspberry Pi 4), 2026-12-05

Scope: P1 (`results/pi/emul`), P2 (`results/pi/parallel`, `parallel-run2`, `parallel-v2`), P3 (`results/pi/isolation`), diagnosis (`results/pi/diag`). Protocol: `protocol/PROTOCOL_pi.md` with Amendment A1.
Checksums: `code.sha256` (scripts, protocol, coincurve patch, setup script), `data.sha256` (all result files except `owner-key.json`), `logs.sha256` (logs). Test material: `results/pi/isolation/owner-key.json` is the throw-away owner key of the isolation test; it is excluded from checksums and must not be shipped in an artifact.

## Environment
- Board: Raspberry Pi 4 Model B Rev 1.5, 4 cores, 3.9 GB, Raspbian 9 (stretch), kernel 5.10.17-v7l+, armv7l, systemd 232, gcc 6.3.0, cmake 3.16.8, Lightning-Rod 0.4.17, Tailscale 1.98.2 (`board/ENV-board.txt`).
- Python 3.12.16 (uv standalone, uv 0.13.13) in the user's home; packages: `results/pi/ENV-pip-freeze-board.txt` (benchmark venv), `board/pip-freeze-agent-venv.txt` (system agent venv under /opt/s4t-board-agent).
- ECDSA backend `CoinCurveECCBackend` recorded in every P1 result; coincurve 21.0.0 built on the board with the patch in `board/coincurve-patches.diff` (front-end build requirements only: minimum cmake version 3.26 -> 3.16, a license lookup in the build hook, no native source changed; `board/build-coincurve.sh`).
- Chain host (VM, 16 cores, load average ~25-30 while the chains run): Hardhat automine chains bound to its Tailscale address only.

## Declared differences and conditions
1. Libraries: 23 of the 50 packages of the board's benchmark environment have the exact version of the VM environment, including web3 7.16.0, eth-account 0.14.0, eth-keys 0.8.0, coincurve 21.0.0, cffi 2.0.0. The other 27 differ (transitive and build packages, e.g. urllib3 2.8.0 on the board against 2.6.3 on the VM; list in `board/versions-vs-vm.txt`).
2. The owner agent's unit is the systemd-232 variant: StateDirectory, IPAddressDeny, LockPersonality and RestrictSUIDSGID are absent; PrivateNetwork, ProtectSystem=strict, ProtectHome, an empty capability set and NoNewPrivileges are kept (`board/units-and-agent-sha.txt`).
3. The workspace `agent.py` (sha256 c80b6335...) is uncommitted; it differs from the revision used in the container runs (f71dc408...) by the `sponsored` placement only. The `tx` and `grant` paths measured here are unchanged. `board_parallel.py` (dc4243aa...) and `lr_plugin_consent_via_agent.py` (e8320534...) are byte-identical to the container runs.
4. Board conditions: governor `ondemand` (0.6-1.5 GHz), node-red stopped, loadavg 1.0-1.6 with Lightning-Rod and the owner agent running, temperature 26-46 C, `throttled=0x0` at every sample. P1 was run again under Lightning-Rod as a non-root user (descriptive).
5. Network: Pi to chain host over Tailscale, ICMP 41-42 ms, RPC `eth_blockNumber` median 49 ms. Network time is part of every P2 number.
6. Lightning-Rod's own directories shipped without a search bit; the unprivileged configuration needs `chmod -R u+rwX,go-rwx` on `/etc/iotronic`, `/var/lib/iotronic`, `/var/log/iotronic`. As a non-root user Lightning-Rod cannot reload nginx at start-up (service exposure through nginx not exercised).
7. P2 harness: v1 (two runs) and v2 (one run, Amendment A1). `parallel-smoke/` is a wrapper smoke test, not data. `emul/superseded-p1-aborted-20261205/` and `isolation/superseded-*` are superseded or aborted runs kept as found; `diag/superseded-node-diag-wrongdir.log` is a failed start of a diagnostic node.
8. Limits (unchanged from the protocol): one board model, one OS image, one IoTronic domain, a Tailscale path to development chains, no reliability over time; root or physical access on the board still breaks board consent.
