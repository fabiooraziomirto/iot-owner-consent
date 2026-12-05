# Gateway - Blockchain REST Proxy

This module acts as an abstraction layer (stateless REST proxy) between the application world and the blockchain. Implemented in Python with FastAPI and `web3.py`, it allows the system components to interact with the smart contracts and with the trust configuration without implementing native blockchain logic.

---

## Main Features

- **Smart Contract Proxy**: Forwards and signs transactions for the main operations on the `OnboardingTrust.sol` and `LeasingRegistry.sol` smart contracts (onboarding requests, approvals, leasing).
- **Exclusive Key Management (Security)**: The Gateway is the only component that owns and manages access to the private key (`ADMIN_PRIVATE_KEY`), ensuring that no other service (such as UI, Notification or Satellite) has direct transactional privileges. No endpoint receives private keys in its payloads.
- **Trust Allowlist Management (Basic Auth)**: Exposes protected endpoints to view and hot-modify the configuration of trusted stacks (`trusted-devices.json`), used by `owner-auto-approver` for the auto-approval of devices.
- **In-Memory Event Poller**: Includes a background polling task that queries the Hardhat node (RPC) for the latest events emitted on the chain, maintaining a *stateless*, fast-access in-memory cache, used to populate the UI. No persistent database is used.

---

## Available Endpoints

The interactive documentation (Swagger) with the full list of endpoints is accessible at `/docs` after startup.

### 1. Onboarding (`/onboarding-request` and `/status`)
- `POST /onboarding-request`: Creates a new trust request for a device by providing `device_id` and `owner_address`. Signs the transaction and invokes the contract.
- `GET /status/{request_id}`: Reads the trust state on demand directly from the blockchain.
- `GET /events/recent`: Returns the recent events fetched by the in-memory poller.

### 2. Leasing (`/leasing/lease` and `/leasing/release`)
- `POST /leasing/lease`: Starts the on-chain transaction to lease one or more worker nodes. Internally verifies that the nodes have the `Approved` state in the Onboarding contract.
- `POST /leasing/release`: Frees and releases the on-chain allocation of an existing lease.
- `GET /leasing/status/{device_id}`: Returns the current leasing state for a specific worker.

### 3. Trusted Stacks Management (`/trust/stacks` - Protected by Basic Auth)
The endpoints for managing the allowlist are protected by HTTP Basic Auth (they require `UI_ADMIN_USERNAME` and `UI_ADMIN_PASSWORD` configured in `.env`):
- `GET /trust/stacks`: Returns the list of all trusted stacks with their `deviceId` prefixes.
- `POST /trust/stacks`: Adds or updates a trusted stack block in the configuration file (`trusted-devices.json`).
  - *Payload:* `{"stackId": "edge-cluster", "description": "Edge devices of cluster A", "deviceIdPrefixes": ["edge-"]}`
- `DELETE /trust/stacks/{stack_id}`: Removes a trusted stack block from the configuration.

---

## Startup

The Gateway is a fundamental part of the **Base Stack** and starts together with the RPC node and the other components:

```bash
cd ../deploy
docker compose up -d
```

Once started, the APIs are available at [http://localhost:8000](http://localhost:8000) (Swagger: [http://localhost:8000/docs](http://localhost:8000/docs)).

---

## Local Development and Tests

The gateway integration tests require the Hardhat node to be running on RPC port `8545`.

1. Start the node in the background (in the `deploy/` root):
   ```bash
   docker compose up -d hardhat-node
   ```
2. (Inside `gateway/`) Install the dependencies:
   ```bash
   python -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
3. Run the test suite:
   ```bash
   pytest tests/
   ```

