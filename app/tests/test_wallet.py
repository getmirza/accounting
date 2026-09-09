"""test_wallet module."""

import logging
from decimal import Decimal

import httpx
import pytest
from fastapi_mongo_base.errors import BaseHTTPException

from apps.wallet import services
from core.exceptions import WalletNotFoundError
from server.config import Settings


@pytest.mark.asyncio
async def test_wallet_list_empty(authenticated_client: httpx.AsyncClient) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.get("/wallets")
    resp_json: dict[str, object] = response.json()
    assert response.status_code == 200
    assert "items" in resp_json


@pytest.mark.asyncio
async def test_wallet_create(authenticated_client: httpx.AsyncClient) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.post("/wallets", json={"workspace_id": "123"})
    resp_json: dict = response.json()
    logging.info("%s", resp_json)
    assert response.status_code == 201
    assert resp_json.get("workspace_id") == "123"


@pytest.mark.asyncio
async def test_wallet_retrieve(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.get(f"/wallets/{wallet_id}")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_wallet_update(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    """Test function."""
    data = {"meta_data": {"key": "value"}}
    response = await authenticated_client.patch(f"/wallets/{wallet_id}", json=data)
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_wallet_deposit(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    """Test function."""
    data = {"amount": 100, "currency": "USD"}
    response = await authenticated_client.post(
        f"/wallets/{wallet_id}/deposit",
        json=data,
    )
    assert response.status_code == 200
    usd_balance = response.json()["balance"]["USD"]
    assert Decimal(usd_balance["available"]) == Decimal(100)
    assert Decimal(usd_balance["held"]) == Decimal(0)
    assert Decimal(usd_balance["total"]) == Decimal(100)


@pytest.mark.asyncio
async def test_wallet_withdraw(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    """Test function."""
    data = {"amount": 100, "currency": "USD"}
    response = await authenticated_client.post(
        f"/wallets/{wallet_id}/withdraw",
        json=data,
    )
    assert response.status_code == 200
    usd_balance = response.json()["balance"]["USD"]
    assert Decimal(usd_balance["available"]) == Decimal(0)
    assert Decimal(usd_balance["held"]) == Decimal(0)
    assert Decimal(usd_balance["total"]) == Decimal(0)


@pytest.mark.asyncio
async def test_transaction_list(wallet_id: str) -> None:
    """Test function."""
    """Test function."""
    from apps.wallet.models import Wallet

    wallet = await Wallet.find_one({"uid": wallet_id})
    if wallet is None:
        raise WalletNotFoundError(wallet_id)

    transactions = await wallet.get_transactions()
    assert len(transactions) == 2


@pytest.mark.asyncio
async def test_wallet_delete(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.delete(f"/wallets/{wallet_id}")
    logging.info("%s", response.json())
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_treasury_wallet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Treasury wallet uses platform workspace id."""
    monkeypatch.setenv("PLATFORM_WORKSPACE_ID", "123")
    monkeypatch.setattr(Settings, "platform_workspace_id", "123")
    treasury_wallet = await services.get_treasury_wallet(
        tenant_id="123",
    )
    assert treasury_wallet.uid
    assert treasury_wallet.workspace_id == "123"
    assert treasury_wallet.tenant_id == "123"


@pytest.mark.asyncio
async def test_treasury_wallet_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing treasury wallet id raises."""
    monkeypatch.setenv("PLATFORM_WORKSPACE_ID", "123")
    monkeypatch.setattr(Settings, "platform_workspace_id", "123")
    with pytest.raises(BaseHTTPException):
        await services.get_treasury_wallet(
            tenant_id="123",
            treasury_wallet_id="123",
        )
