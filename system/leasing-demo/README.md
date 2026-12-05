# Leasing Demo - Dynamic Device Discovery & On-Chain Leasing Orchestrator

This module is a demonstration orchestrator (Python / FastAPI) of the **decentralized device leasing** mechanism. It performs no computation: it merely (1) dynamically discovers the available devices through the IoTronic Conductor REST API and (2) allocates/releases them through the on-chain leasing exposed by the `gateway`.

Historically this module was called `satellite/` and was the orchestrator of the Pipeline Stack (HPC): besides leasing, it dispatched compute tasks to C++ workers via gRPC/IoTronic. That part (`pipeline_client.py`, the `/run` and `/run-parallel` endpoints, the gRPC dependency) has been removed: this module now demonstrates **only** the trust/allocation mechanism, reusable for any device domain, not just for HPC workers.

## Features

- **Dynamic Node Pool**: on every lease request (`POST /pipeline/lease`), it dynamically queries IoTronic (`GET /v1/boards`) to obtain the list of boards currently `online`.
- **Selection with On-Chain Fallback**: iterates over the online candidates attempting the on-chain lease through the `gateway` (`POST /leasing/lease`). If a candidate turns out not to be approved on-chain (or already occupied), it automatically moves on to the next candidate without failing the request. The request fails (HTTP 400 with rollback) only if the valid nodes available are fewer than the requested count.
- **On-Chain Release**: `POST /pipeline/{pipeline_id}/release` releases all the nodes allocated to the pipeline through the gateway (`POST /leasing/release`).
- **Discovery Client (`board_discovery_client.py`)**: interacts with Keystone (token authentication `POST /v3/auth/tokens`) and IoTronic Conductor (`GET /v1/boards`) solely for the discovery of online devices, with automatic handling of token expiry (401 -> refresh + retry).

## Prerequisites

- The base stack (`deploy/docker-compose.yml`) must be active with Hardhat and Gateway.
- A discovery source compatible with the IoTronic REST API (`GET /v1/boards`, Keystone authentication) must be reachable. In the absence of a real IoTronic stack, this module can be tested by mocking `list_online_boards()` (see `tests/test_integration.py`).

## Available Endpoints

- `POST /pipeline/lease`: Requests the lease of $N$ devices (`{"count": 2}`). Queries the Gateway for the on-chain lease. Returns the pipeline ID (UUID).
- `POST /pipeline/{pipeline_id}/release`: Releases the nodes associated with the pipeline on-chain (via Gateway).

## Local Development and Tests

```bash
cd leasing-demo
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
pytest tests/ -v
```

## Historical note

The sections concerning compute dispatch (sequential/parallel execution on C++ workers, throughput benchmarks, IoTronic/WAMP overhead) have been removed as out of scope with respect to the federated trust protocol. For the historical detail of that phase (M6-M12), see `PROGRESS_ARCHIVE.md` in the repository root.
