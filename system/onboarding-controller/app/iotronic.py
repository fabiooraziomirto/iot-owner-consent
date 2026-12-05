import asyncio
import httpx


class IotronicPluginClient:
    """Minimal v1 client, derived from python-iotronicclient's documented paths."""
    def __init__(self, auth_url, username, password, project_name, user_domain_name,
                 project_domain_name, iotronic_url):
        self.auth_url, self.username, self.password = auth_url.rstrip("/"), username, password
        self.project_name, self.user_domain_name = project_name, user_domain_name
        self.project_domain_name, self.iotronic_url = project_domain_name, iotronic_url.rstrip("/")
        self.token = None
        self.lock = asyncio.Lock()

    async def _token(self):
        async with self.lock:
            if self.token:
                return self.token
            payload = {"auth": {"identity": {"methods": ["password"], "password": {"user": {
                "name": self.username, "password": self.password, "domain": {"name": self.user_domain_name}}}},
                "scope": {"project": {"name": self.project_name, "domain": {"name": self.project_domain_name}}}}}
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(self.auth_url + "/auth/tokens", json=payload)
            response.raise_for_status()
            self.token = response.headers["X-Subject-Token"]
            return self.token

    async def _request(self, method, path, body=None):
        headers = {"X-Auth-Token": await self._token(), "X-OpenStack-Iotronic-API-Version": "1.0"}
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.request(method, self.iotronic_url + "/v1/" + path, json=body, headers=headers)
        if response.status_code == 401:
            self.token = None
            return await self._request(method, path, body)
        response.raise_for_status()
        return response.json() if response.content else {}

    async def online_board_names(self):
        data = await self._request("GET", "boards")
        return {b["name"] for b in data.get("boards", []) if b.get("name") and b.get("status") == "online"}

    async def inject_and_call(self, board_id, plugin_name, parameters):
        await self._request("PUT", f"boards/{board_id}/plugins", {"plugin": plugin_name, "onboot": False})
        return await self._request("POST", f"boards/{board_id}/plugins/{plugin_name}", {
            "action": "PluginCall", "parameters": parameters})
