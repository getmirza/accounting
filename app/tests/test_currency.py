"""test_currency module."""

import httpx
import pytest


@pytest.mark.asyncio
async def test_currencies(client: httpx.AsyncClient) -> None:
    """Test the /currencies endpoint."""
    response = await client.get("/currencies")
    assert response.status_code == 200
    assert len(response.json().get("items")) >= 3
