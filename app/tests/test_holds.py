"""test_holds module."""

import logging
from collections.abc import AsyncGenerator
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio

from apps.hold.models import WalletHold
from apps.transaction.models import Transaction
from core.exceptions import WalletNotFoundError

CURRENCY = "USD"


# @pytest_asyncio.fixture()
async def deposit_wallet(
    wallet_id: str,
    amount: Decimal = Decimal("1000"),
) -> Transaction:
    """Deposit funds into a wallet for testing."""
    from apps.transaction.schemas import TransactionSchema
    from apps.wallet.models import Wallet

    wallet = await Wallet.find_one({"uid": wallet_id})
    if wallet is None:
        raise WalletNotFoundError(wallet_id)

    trs = TransactionSchema(
        proposal_id="",
        wallet_id=wallet_id,
        tenant_id=wallet.tenant_id,
        workspace_id=wallet.workspace_id,
        amount=amount,
        currency=CURRENCY,
        balance=amount,
        tx_sig="test",
        chain_sig="test",
    )
    tr = await Transaction.create_item(trs.model_dump(exclude={"note"}))
    return tr


@pytest_asyncio.fixture(autouse=True, scope="module")
async def wallet(authenticated_client: httpx.AsyncClient) -> AsyncGenerator[str]:
    """Create a test wallet fixture."""
    from apps.wallet.models import Wallet

    response = await authenticated_client.post(
        "/wallets",
        json={"workspace_id": "123", "is_default": True},
    )
    resp_json: dict = response.json()
    yield resp_json["uid"]

    w1 = await Wallet.find_one({"uid": resp_json["uid"]})
    if w1 is not None:
        w1.is_deleted = True
        await w1.save()
    else:
        logging.warning(
            "Wallet with uid %s not found for deletion cleanup.",
            resp_json["uid"],
        )


def hold_url(wallet_id: str) -> str:
    """Get the URL for wallet holds endpoint."""
    return f"/wallets/{wallet_id}/holds"


@pytest_asyncio.fixture(scope="module")
async def wallet_id(authenticated_client: httpx.AsyncClient) -> str:
    """Get the wallet ID from the first wallet."""
    response = await authenticated_client.get("/wallets")
    response.raise_for_status()
    resp_json: dict = response.json()
    return resp_json["items"][0]["uid"]


@pytest_asyncio.fixture()
async def hold_id(authenticated_client: httpx.AsyncClient, wallet_id: str) -> str:
    """Get the first hold ID for a wallet."""
    response = await authenticated_client.get(hold_url(wallet_id))
    resp_json: dict = response.json()
    return resp_json["items"][0]["uid"]


@pytest.mark.asyncio
async def test_hold_list(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
) -> None:
    """Test listing holds for a wallet."""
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
    """Test creating a hold with insufficient balance."""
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
    """Test successfully creating a hold on a wallet."""
    await deposit_wallet(wallet_id)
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
async def test_held_amount(wallet_id: str) -> None:
    """Test getting held amounts for a wallet."""
    from apps.wallet.models import Wallet

    wallet = await Wallet.find_one({"uid": wallet_id})
    if wallet is None:
        raise WalletNotFoundError(wallet_id)

    held_amount = await wallet.get_held_amount(currency=CURRENCY)
    assert held_amount == Decimal(100)
    held_amounts = await wallet.get_held_amounts()
    assert held_amounts[CURRENCY] == Decimal(100)

    holds: list[WalletHold] = await wallet.get_holds(currency=CURRENCY)
    assert len(holds) == 1
    assert holds[0].amount == Decimal(100)
    assert holds[0].currency == CURRENCY
    assert holds[0].status == "active"
    assert holds[0].expires_at is None


@pytest.mark.asyncio
async def test_hold_retrieve(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    hold_id: str,
) -> None:
    """Test retrieving a specific hold."""
    response = await authenticated_client.get(f"{hold_url(wallet_id)}/{hold_id}")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_hold_update(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    hold_id: str,
) -> None:
    """Test updating a hold."""
    data = {"meta_data": {"key": "value"}}
    response = await authenticated_client.patch(
        f"{hold_url(wallet_id)}/{hold_id}",
        json=data,
    )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_hold_delete(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    hold_id: str,
) -> None:
    """Test deleting a hold."""
    response = await authenticated_client.delete(f"{hold_url(wallet_id)}/{hold_id}")
    assert response.status_code == 405
