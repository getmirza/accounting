"""test_holds_sync module."""

import logging
from collections.abc import AsyncGenerator
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio

from .functions import CURRENCY, adeposit_wallet, aget_wallet, hold_url


@pytest_asyncio.fixture()
async def hold_id(
    authenticated_client: httpx.AsyncClient, wallet_id: str
) -> AsyncGenerator[str]:
    """Get the first hold ID for a wallet."""
    response = await authenticated_client.get(hold_url(wallet_id))
    resp_json: dict = response.json()
    yield resp_json["items"][0]["uid"]


@pytest.mark.asyncio
async def test_hold_list(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    response = await authenticated_client.get(hold_url(wallet_id))
    resp_json: dict = response.json()
    assert response.status_code == 200
    assert "items" in resp_json
    assert len(resp_json["items"]) == 0


@pytest.mark.asyncio
async def test_hold_create_failed(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    response = await authenticated_client.post(
        hold_url(wallet_id),
        json={
            "currency": CURRENCY,
            "amount": "100",
            "expires_at": "2025-01-01T00:00:00Z",
        },
    )
    resp_json: dict = response.json()
    logging.info("%s", resp_json)
    assert response.status_code == 402
    assert resp_json.get("error_code") == "insufficient_balance"
    assert resp_json.get("message", {}).get("fa") == "موجودی کیف پول کافی نیست."


@pytest.mark.asyncio
async def test_hold_create_success(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    await adeposit_wallet(authenticated_client, wallet_id)
    response = await authenticated_client.post(
        hold_url(wallet_id),
        json={
            "currency": CURRENCY,
            "amount": "100",
            "expires_at": None,
            "status": "active",
        },
    )
    resp_json: dict = response.json()
    logging.info("%s", resp_json)
    assert response.status_code == 201


@pytest.mark.asyncio
async def test_held_amount(
    authenticated_client: httpx.AsyncClient, wallet_id: str
) -> None:
    """Test function."""
    wallet = await aget_wallet(authenticated_client, wallet_id)

    balance = wallet.balance.get(CURRENCY)
    assert balance is not None
    assert balance.held == Decimal(100)


@pytest.mark.asyncio
async def test_hold_retrieve(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    hold_id: str,
) -> None:
    """Test function."""
    response = await authenticated_client.get(f"{hold_url(wallet_id)}/{hold_id}")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_hold_update(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    hold_id: str,
) -> None:
    """Test function."""
    data = {"meta_data": {"key": "value"}}
    response = await authenticated_client.patch(
        f"{hold_url(wallet_id)}/{hold_id}",
        json=data,
    )
    logging.info("%s", response.json())
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_hold_delete(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    hold_id: str,
) -> None:
    """Test function."""
    response = await authenticated_client.delete(f"{hold_url(wallet_id)}/{hold_id}")
    assert response.status_code == 405
