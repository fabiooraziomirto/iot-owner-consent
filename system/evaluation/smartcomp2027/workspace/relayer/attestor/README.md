# Attestor (signing service)

Holds `SOURCE_DOMAIN_ADMIN_PRIVATE_KEY`, isolated from the transport process
(`relayer/app/chain_relayer.py`, which holds only `DEST_GAS_PAYER_PRIVATE_KEY`). See
`relayer/attestor/settings.py`'s docstring for the rationale (P0 #1 of
`paper/REVIEW_PRE_SUBMISSION.md`).

Run as its own process/container, from the same image as the relayer (`relayer/Dockerfile`):

```
python -m relayer.attestor.service
```

Configured via its own env file (`.env.attestor`, mirroring `relayer/app/config.py`'s
`.env` pattern) -- see `AttestorSettings` for the full list:
`SOURCE_DOMAIN_ADMIN_PRIVATE_KEY`, `SOURCE_RPC_URL`, `SOURCE_DEPLOYMENT_PATH`,
`FEDERATION_ABI_PATH`, `SOCKET_PATH`.

The relayer (`relayer/app/config.py`'s `attestor_socket_path`) and this service must share a
filesystem mount for the socket path (a Docker Compose volume, or the same host path if run
outside Compose) -- see `deploy/test-federation-e2e.sh`'s `start_attestor`/`run_relayer` for a
working example against ephemeral Hardhat nodes.

**Not yet wired into `deploy/domain-{a,b,c}/docker-compose.yml`.** The persistent, live
multi-domain deployments still run the pre-split relayer image (single process holding both
keys) as of this change -- redeploying them to the new two-process architecture is a live-infra
change requiring explicit confirmation (see `CLAUDE.md` sec. 7's rule on shared infrastructure),
not done as part of this remediation. `deploy/test-federation-e2e.sh` (ephemeral, throwaway
Hardhat nodes, not shared infra) already exercises the new architecture end-to-end.
