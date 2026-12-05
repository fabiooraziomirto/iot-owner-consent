import pytest
import os
import sys
from httpx import AsyncClient, ASGITransport

# Set dev defaults for environment before importing config if running locally
if "GATEWAY_URL" not in os.environ:
    os.environ["GATEWAY_URL"] = "http://localhost:8000"
if "OS_AUTH_URL" not in os.environ:
    os.environ["OS_AUTH_URL"] = "http://localhost:5000/v3"
if "IOTRONIC_URL" not in os.environ:
    os.environ["IOTRONIC_URL"] = "http://localhost:8812"
if "OS_PASSWORD" not in os.environ:
    os.environ["OS_PASSWORD"] = "s4t"

# Add leasing-demo/app to pythonpath for tests
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../app')))

from config import settings

# If running on host outside Docker network, override defaults to localhost
if os.environ.get("GATEWAY_URL"):
    settings.gateway_url = os.environ["GATEWAY_URL"]
if os.environ.get("OS_AUTH_URL"):
    settings.os_auth_url = os.environ["OS_AUTH_URL"]
if os.environ.get("IOTRONIC_URL"):
    settings.iotronic_url = os.environ["IOTRONIC_URL"]

from main import app
from node_registry import registry

# Re-point clients to updated settings
registry.leasing_client.gateway_url = settings.gateway_url
registry.iotronic_client.auth_url = settings.os_auth_url.rstrip("/")
registry.iotronic_client.iotronic_url = settings.iotronic_url.rstrip("/")
registry.iotronic_client.password = settings.os_password

import pytest_asyncio

@pytest_asyncio.fixture
async def async_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", timeout=60.0) as client:
        yield client

@pytest.mark.asyncio
async def test_concurrent_leasing_two_pipelines(async_client, monkeypatch):
    """
    Test 1: Scenario with all 3 known boards leased concurrently across 2 pipelines.
    - Pipeline A leases 2 nodes (device-a-01, device-a-02).
    - Pipeline B leases 1 node (device-a-03).
    - Attempting to lease a 4th node fails with 400.
    - Both pipelines are released.
    """
    async def mock_boards():
        return ["device-a-01", "device-a-02", "device-a-03"]
    monkeypatch.setattr(registry.iotronic_client, "list_online_boards", mock_boards)

    # Lease Pipeline A (2 nodes)
    resp_a = await async_client.post("/pipeline/lease", json={"count": 2})
    assert resp_a.status_code == 200, f"Lease A failed: {resp_a.text}"
    pipeline_a = resp_a.json()["pipeline_id"]

    try:
        # Lease Pipeline B (1 node)
        resp_b = await async_client.post("/pipeline/lease", json={"count": 1})
        assert resp_b.status_code == 200, f"Lease B failed: {resp_b.text}"
        pipeline_b = resp_b.json()["pipeline_id"]

        try:
            # Capacity exceeded: try to lease another node (should fail with 400)
            resp_c = await async_client.post("/pipeline/lease", json={"count": 1})
            assert resp_c.status_code == 400

            nodes_a = await registry.get_pipeline_nodes(pipeline_a)
            nodes_b = await registry.get_pipeline_nodes(pipeline_b)
            assert len(nodes_a) == 2
            assert len(nodes_b) == 1
        finally:
            rel_b = await async_client.post(f"/pipeline/{pipeline_b}/release")
            assert rel_b.status_code == 200
    finally:
        rel_a = await async_client.post(f"/pipeline/{pipeline_a}/release")
        assert rel_a.status_code == 200

@pytest.mark.asyncio
async def test_error_handling_and_validation(async_client):
    """
    Test 2: Error handling for invalid inputs and non-existent pipelines.
    """
    # Count 0 or negative
    resp = await async_client.post("/pipeline/lease", json={"count": 0})
    assert resp.status_code == 422

    # Non-existent pipeline release
    resp = await async_client.post("/pipeline/non-existent-id/release")
    assert resp.status_code == 404

@pytest.mark.asyncio
async def test_fallback_unapproved_candidate(async_client, monkeypatch):
    """
    Test 3: Verify fallback selection when an online candidate is NOT approved on-chain.
    Candidate list includes an unapproved device first; the registry should skip it,
    lease the next valid candidates, and fulfill the requested count without error.
    """
    async def mock_list_online_boards():
        return ["unapproved_random_device_xyz", "device-a-01", "device-a-02"]

    monkeypatch.setattr(registry.iotronic_client, "list_online_boards", mock_list_online_boards)

    lease_resp = await async_client.post("/pipeline/lease", json={"count": 2})
    assert lease_resp.status_code == 200, f"Fallback lease failed: {lease_resp.text}"
    pipeline_id = lease_resp.json()["pipeline_id"]

    try:
        nodes = await registry.get_pipeline_nodes(pipeline_id)
        assert nodes == ["device-a-01", "device-a-02"]
    finally:
        rel_resp = await async_client.post(f"/pipeline/{pipeline_id}/release")
        assert rel_resp.status_code == 200
