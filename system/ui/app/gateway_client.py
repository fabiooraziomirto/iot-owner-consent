import httpx
import logging
from typing import Dict, Any, List
from app.config import settings

logger = logging.getLogger(__name__)

class GatewayUnavailableError(Exception):
    pass

class GatewayClient:
    def __init__(self):
        self.base_url = settings.gateway_url
        self.timeout = 5.0
        self.auth = (settings.ui_admin_username, settings.ui_admin_password)
        
    async def get_recent_events(self) -> List[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{self.base_url}/events/recent")
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error fetching recent events from gateway: {e}")
            raise GatewayUnavailableError("Gateway unavailable")
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP error {e.response.status_code} fetching events: {e}")
            raise GatewayUnavailableError(f"Gateway error: {e.response.status_code}")

    async def get_status(self, request_id: int) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{self.base_url}/status/{request_id}")
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error fetching status from gateway: {e}")
            raise GatewayUnavailableError("Gateway unavailable")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return {"error": "Not found"}
            raise GatewayUnavailableError(f"Gateway error: {e.response.status_code}")

    async def get_discovered_boards(self) -> List[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{self.base_url}/boards/discovered", auth=self.auth)
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error fetching discovered boards: {e}")
            raise GatewayUnavailableError("Board discovery unavailable")
        except httpx.HTTPStatusError as e:
            detail = e.response.json().get("detail", str(e))
            raise GatewayUnavailableError(f"Board discovery error: {detail}")

    async def onboard_discovered_board(self, device_id: str) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_url}/boards/{device_id}/onboard", auth=self.auth
                )
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error onboarding discovered board: {e}")
            raise GatewayUnavailableError("Gateway unavailable")
        except httpx.HTTPStatusError as e:
            try:
                detail = e.response.json().get("detail", str(e))
            except Exception:
                detail = str(e)
            if e.response.status_code in (400, 404, 409, 422):
                raise ValueError(detail)
            raise GatewayUnavailableError(f"Gateway error: {detail}")

    async def request_onboarding(self, device_id: str, owner_address: str) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_url}/onboarding-request",
                    json={"device_id": device_id, "owner_address": owner_address}
                )
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error requesting onboarding: {e}")
            raise GatewayUnavailableError("Gateway unavailable")
        except httpx.HTTPStatusError as e:
            try:
                detail = e.response.json().get("detail", str(e))
            except Exception:
                detail = str(e)
            if e.response.status_code in (400, 422):
                raise ValueError(detail)
            raise GatewayUnavailableError(f"Gateway error: {detail}")

    async def get_trusted_stacks(self) -> List[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{self.base_url}/trust/stacks", auth=self.auth)
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error fetching trusted stacks from gateway: {e}")
            raise GatewayUnavailableError("Gateway unavailable")
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP error {e.response.status_code} fetching trusted stacks: {e}")
            raise GatewayUnavailableError(f"Gateway error: {e.response.status_code}")

    async def add_trusted_stack(self, stack_id: str, description: str, device_id_prefixes: List[str]) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_url}/trust/stacks",
                    json={
                        "stackId": stack_id,
                        "description": description,
                        "deviceIdPrefixes": device_id_prefixes,
                    },
                    auth=self.auth,
                )
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error adding trusted stack: {e}")
            raise GatewayUnavailableError("Gateway unavailable")
        except httpx.HTTPStatusError as e:
            try:
                detail = e.response.json().get("detail", str(e))
            except Exception:
                detail = str(e)
            if e.response.status_code in (400, 422):
                raise ValueError(detail)
            raise GatewayUnavailableError(f"Gateway error: {detail}")

    async def delete_trusted_stack(self, stack_id: str) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.delete(f"{self.base_url}/trust/stacks/{stack_id}", auth=self.auth)
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error deleting trusted stack: {e}")
            raise GatewayUnavailableError("Gateway unavailable")
        except httpx.HTTPStatusError as e:
            try:
                detail = e.response.json().get("detail", str(e))
            except Exception:
                detail = str(e)
            if e.response.status_code in (400, 404):
                raise ValueError(detail)
            raise GatewayUnavailableError(f"Gateway error: {detail}")

    async def get_federation_status(self, base_url: str) -> Dict[str, Any]:
        """Read-only federation view (post-M17). Unlike every other method here, the base URL is
        explicit rather than self.base_url, since this is the one view that must reach a gateway
        that may not be this UI instance's own domain (see config.gateway_a_url/gateway_b_url).
        """
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{base_url}/federation/status")
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error fetching federation status from {base_url}: {e}")
            raise GatewayUnavailableError(f"Gateway unavailable ({base_url})")
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP error {e.response.status_code} fetching federation status: {e}")
            raise GatewayUnavailableError(f"Gateway error: {e.response.status_code}")

    async def get_relayer_health(self, base_url: str) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{base_url}/health")
                response.raise_for_status()
                return response.json()
        except httpx.RequestError as e:
            logger.error(f"Error fetching relayer health from {base_url}: {e}")
            raise GatewayUnavailableError(f"Relayer unreachable ({base_url})")
        except httpx.HTTPStatusError as e:
            raise GatewayUnavailableError(f"Relayer error: {e.response.status_code}")

gateway_client = GatewayClient()
