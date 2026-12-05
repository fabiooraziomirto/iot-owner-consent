# Dashboard UI

This module implements the web interface for the administration and monitoring of the `s4t-trust-hpc` ecosystem, developed in Python with **FastAPI** and **Jinja2**.

The UI decouples the user from direct interaction with the blockchain or the REST APIs, offering dedicated views for monitoring onboarding requests and managing trusted stacks for auto-approval.

---

## Main Features

- **Server-Side Rendering**: HTML views generated dynamically via Jinja2 templates (`templates/` folder).
- **Real-time Updates (Polling)**: Vanilla JavaScript script (`static/app.js`) that performs asynchronous background polling towards the Gateway, updating in real time the state of trust requests (`Pending`, `Approved`, `Rejected`, `Revoked`) without reloading the page.
- **HTTP Basic Authentication**: Access to the dashboard and all its routes is protected by HTTP Basic authentication (FastAPI `HTTPBasic`). Credentials are loaded from environment variables (`UI_ADMIN_USERNAME`, `UI_ADMIN_PASSWORD`), with no insecure default values in the code.
- **Exclusive Gateway Integration**: The UI never talks directly to the blockchain, the databases or the worker containers. All reads and mutations go through the `gateway/` REST proxy via `app/gateway_client.py`.

---

## Available Views

### 1. Onboarding Dashboard (`/`)
- Automatically discovers the boards registered and online via Lightning-rod/IoTronic and correlates them with the on-chain onboarding state. Only a board that is `online` + `Approved` is flagged as **ready to connect**.
- Allows starting onboarding directly from the row of a discovered board; the owner is the controlled one configured with `ONBOARDING_OWNER_ADDRESS`, so an arbitrary device id is not accepted.
- Shows in real time the history of onboarding requests on the blockchain.
- Includes a form to submit new onboarding requests by specifying `device_id` and `owner_address`.
- Provides quick links to Mailpit (`http://localhost:8025`) to verify the reception of notification emails.

### 2. Trusted Stack Management (`/trust`)
- Allows viewing the active configuration of the trust allowlist (`chain/config/trusted-devices.json`).
- Offers a protected interface to add new trusted stacks by specifying `stack_id`, description and the list of allowed `deviceId` prefixes (e.g. `edge-`).
- Allows removing existing trusted stacks.
- All operations on this view invoke the protected `/trust/stacks` endpoints of the Gateway with the configured Basic Auth credentials.

---

## Startup and Usage

The UI is an integral part of the **Base Stack** in `deploy/docker-compose.yml`:

```bash
cd ../deploy
docker compose up -d
```

Once started, the dashboard is reachable at:
- **URL**: [http://localhost:8080](http://localhost:8080)
- **Default credentials (in `.env.example`)**: `admin` / `adminpassword`

---

## Local Development

To start the UI locally during development (with the Gateway running at `http://localhost:8000`):

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Configure the test credentials
export UI_ADMIN_USERNAME=admin
export UI_ADMIN_PASSWORD=adminpassword
export GATEWAY_URL=http://localhost:8000

uvicorn app.main:app --reload --port 8080
```
