# Deploy

This folder contains the Docker Compose file to orchestrate and run the `s4t-trust` Base Stack locally.

---

## 1. Base Stack (`docker-compose.yml`)

This stack contains the fundamental trust, onboarding and monitoring infrastructure.

The exposed containers are:
- `hardhat-node`: Local Ethereum/Hardhat blockchain node [port 8545].
- `contract-deployer`: Initial contract deployment script (`OnboardingTrust.sol` and `LeasingRegistry.sol`).
- `owner-auto-approver`: Reactive daemon (replaces the old manual simulation scripts) that intercepts the `OnboardingRequested` events and auto-approves on-chain the devices that match the allowlist defined in `chain/config/trusted-devices.json`.
- `gateway`: REST proxy (FastAPI) [port 8000].
- `mailpit`: Local SMTP catcher with a web interface to inspect email notifications [port 8025 / SMTP 1025].
- `notification`: Independent Python daemon for sending emails to the device owners with state tracking on file.
- `ui`: Web dashboard (FastAPI + Jinja2) [port 8080].
- `auto-onboard`: Bootstrapping script that registers and approves on-chain a small set of demonstration devices (`device-a-01`, `device-a-02`, `device-a-03`).

**To start the base stack:**
```bash
cp .env.example .env
docker compose up -d --build
```

---

## 2. Configuration and Authentication (`.env`)

The `.env` file (created from `.env.example`) defines the essential settings for security and integration:
- **HTTP Basic Authentication**: `UI_ADMIN_USERNAME` and `UI_ADMIN_PASSWORD` protect access to the `ui/` dashboard and to the administrative endpoints of the `gateway/` (`/trust/stacks`).
- **Key Custody**: `ADMIN_PRIVATE_KEY` for signing blockchain transactions from the gateway.

---

## 3. `leasing-demo/` demonstration module (optional)

The `leasing-demo/` module (not included in this compose file) is a small standalone orchestrator that demonstrates dynamic device discovery and on-chain leasing against the `gateway` of this stack. It must be started and run separately (see `leasing-demo/README.md`); it requires a discovery source compatible with the IoTronic REST API (`GET /v1/boards`) or a mock in the tests.
