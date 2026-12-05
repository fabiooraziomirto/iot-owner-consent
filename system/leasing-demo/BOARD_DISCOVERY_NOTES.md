# Technical Notes: Device Discovery via the IoTronic API

This document collects the technical details of the discovery REST API used by `board_discovery_client.py`, extracted from the original investigative notes (`s4t-plugin/IOTRONIC_NOTES.md`, removed together with the Pipeline Stack). The part on plugin/gRPC dispatch has been omitted because it is no longer applicable: this module uses the IoTronic API only for the **discovery** of online devices, not to invoke their computation.

## Authentication (Keystone)

- `POST {os_auth_url}/auth/tokens` with a password-based payload scoped to the project, returns a token in the `X-Subject-Token` response header.
- The token must be passed as the `X-Auth-Token` header in subsequent requests.
- In case of a `401` response (expired token), authentication must be performed again once (single retry).

## Device List Endpoint (`GET /v1/boards`)

Experimental evidence collected with `iotronic --debug board-list`:

- **HTTP verb**: `GET`
- **URL**: `{iotronic_url}/v1/boards` (e.g. `http://iotronic-conductor:8812/v1/boards`)
- **Headers**:
  - `X-Auth-Token`: scoped Keystone token.
  - `X-OpenStack-Iotronic-API-Version`: `1.0` (version `1.9` produces `HTTP 406 Not Acceptable`; the conductor supports only `1.0`).
  - `Accept`: `application/json`
- **JSON response structure**: object with the key `"boards"`, an array of dictionaries, one per device:
  ```json
  {
    "boards": [
      {
        "uuid": "24635118-44d8-4f57-a43e-32d2f9bac94e",
        "name": "device-a-01",
        "status": "online",
        "type": "gateway",
        "agent": "wagent-1",
        "lr_version": "0.4.17"
      }
    ]
  }
  ```
- **Online status field**: `status == "online"`.
- **Identifier field**: `name` — corresponds exactly to the `device_id` used by the on-chain trust/leasing contract.

## Environment notes

This client assumes the presence of a service compatible with the IoTronic Conductor REST API (Keystone + `/v1/boards` endpoint). In the absence of a real IoTronic stack, `list_online_boards()` must be mocked in tests (see `tests/test_integration.py`).
