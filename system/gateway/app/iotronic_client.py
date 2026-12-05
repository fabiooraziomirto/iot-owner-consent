"""Read-only discovery client for boards registered by Lightning-rod."""

import asyncio
from typing import Any

import httpx


class IotronicClient:
    def __init__(
        self,
        auth_url: str,
        username: str,
        password: str,
        project_name: str,
        user_domain_name: str,
        project_domain_name: str,
        iotronic_url: str,
        timeout: float = 10.0,
    ):
        self.auth_url = auth_url.rstrip("/")
        self.username = username
        self.password = password
        self.project_name = project_name
        self.user_domain_name = user_domain_name
        self.project_domain_name = project_domain_name
        self.iotronic_url = iotronic_url.rstrip("/")
        self.timeout = timeout
        self._token: str | None = None
        self._lock = asyncio.Lock()

    async def _get_token(self, force_refresh: bool = False) -> str:
        async with self._lock:
            if self._token and not force_refresh:
                return self._token
            payload = {
                "auth": {
                    "identity": {
                        "methods": ["password"],
                        "password": {"user": {
                            "name": self.username,
                            "domain": {"name": self.user_domain_name},
                            "password": self.password,
                        }},
                    },
                    "scope": {"project": {
                        "name": self.project_name,
                        "domain": {"name": self.project_domain_name},
                    }},
                }
            }
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(f"{self.auth_url}/auth/tokens", json=payload)
            if response.status_code != 201 or not response.headers.get("X-Subject-Token"):
                raise RuntimeError("Autenticazione Keystone fallita durante la discovery delle board")
            self._token = response.headers["X-Subject-Token"]
            return self._token

    async def list_boards(self) -> list[dict[str, Any]]:
        async def fetch(token: str) -> httpx.Response:
            headers = {
                "X-Auth-Token": token,
                "X-OpenStack-Iotronic-API-Version": "1.0",
                "Accept": "application/json",
            }
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                return await client.get(f"{self.iotronic_url}/v1/boards", headers=headers)

        try:
            response = await fetch(await self._get_token())
            if response.status_code == 401:
                response = await fetch(await self._get_token(force_refresh=True))
        except httpx.RequestError as exc:
            raise RuntimeError(f"IoTronic conductor non raggiungibile: {exc}") from exc
        if response.status_code != 200:
            raise RuntimeError(f"Discovery IoTronic fallita (HTTP {response.status_code})")

        boards = response.json().get("boards", [])
        # Keep only the fields exposed by the documented v1 API and never expose credentials.
        return [
            {
                "deviceId": board["name"],
                "uuid": board.get("uuid"),
                "status": board.get("status", "unknown"),
                "type": board.get("type"),
                "agent": board.get("agent"),
                "lrVersion": board.get("lr_version"),
            }
            for board in boards
            if board.get("name")
        ]

    async def create_board(self, device_id: str, registration_code: str) -> None:
        token = await self._get_token()
        headers = {"X-Auth-Token": token, "X-OpenStack-Iotronic-API-Version": "1.0"}
        payload = {"name": device_id, "code": registration_code, "mobile": False,
                   "type": "device", "location": [{"latitude": "0.0", "longitude": "0.0", "altitude": "0.0"}]}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(f"{self.iotronic_url}/v1/boards", headers=headers, json=payload)
        if response.status_code not in (200, 201, 202):
            raise RuntimeError(f"Creazione board IoTronic fallita (HTTP {response.status_code})")
