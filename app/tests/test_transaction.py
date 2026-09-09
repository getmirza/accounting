"""Integration tests for transaction list filters and export."""

from collections.abc import AsyncGenerator
from decimal import Decimal
from io import BytesIO

import httpx
import pytest
import pytest_asyncio
from openpyxl import load_workbook

from .functions import CURRENCY, adeposit_wallet, aempty_delete_wallet


@pytest_asyncio.fixture(scope="module")
async def wallet_with_transactions(
    authenticated_client: httpx.AsyncClient,
) -> AsyncGenerator[str]:
    """Seed a wallet with one deposit and one withdrawal."""
    response = await authenticated_client.post(
        "/wallets",
        json={"workspace_id": "transaction_filter_owner"},
    )
    response.raise_for_status()
    wallet_id: str = response.json()["uid"]

    await adeposit_wallet(
        authenticated_client,
        wallet_id,
        amount=Decimal("1000"),
        currency=CURRENCY,
    )
    await adeposit_wallet(
        authenticated_client,
        wallet_id,
        amount=Decimal("250"),
        withdraw=True,
        currency=CURRENCY,
    )

    yield wallet_id

    await aempty_delete_wallet(authenticated_client, wallet_id)


def _amounts(items: list[dict]) -> list[Decimal]:
    return [Decimal(str(item["amount"])) for item in items]


@pytest.mark.asyncio
async def test_wallet_transactions_list_all(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """List all wallet transactions."""
    response = await authenticated_client.get(
        f"/wallets/{wallet_with_transactions}/transactions",
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 2


@pytest.mark.asyncio
async def test_wallet_transactions_filter_deposit(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """Filter wallet transactions to deposits only."""
    response = await authenticated_client.get(
        f"/wallets/{wallet_with_transactions}/transactions",
        params={"direction": "deposit"},
    )
    assert response.status_code == 200
    amounts = _amounts(response.json()["items"])
    assert amounts == [Decimal("1000")]
    assert all(amount > 0 for amount in amounts)


@pytest.mark.asyncio
async def test_wallet_transactions_filter_withdraw(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """Filter wallet transactions to withdrawals only."""
    response = await authenticated_client.get(
        f"/wallets/{wallet_with_transactions}/transactions",
        params={"direction": "withdraw"},
    )
    assert response.status_code == 200
    amounts = _amounts(response.json()["items"])
    assert amounts == [Decimal("-250")]
    assert all(amount < 0 for amount in amounts)


@pytest.mark.asyncio
async def test_wallet_transactions_filter_deposit_amount_range(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """Filter deposits by amount range."""
    response = await authenticated_client.get(
        f"/wallets/{wallet_with_transactions}/transactions",
        params={
            "direction": "deposit",
            "amount_from": "500",
            "amount_to": "1500",
        },
    )
    assert response.status_code == 200
    assert _amounts(response.json()["items"]) == [Decimal("1000")]


@pytest.mark.asyncio
async def test_wallet_transactions_filter_withdraw_amount_range(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """Filter withdrawals by absolute amount range."""
    response = await authenticated_client.get(
        f"/wallets/{wallet_with_transactions}/transactions",
        params={
            "direction": "withdraw",
            "amount_from": "100",
            "amount_to": "300",
        },
    )
    assert response.status_code == 200
    assert _amounts(response.json()["items"]) == [Decimal("-250")]


@pytest.mark.asyncio
async def test_wallet_transactions_filter_absolute_amount_range(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """Filter transactions by absolute amount when direction is omitted."""
    response = await authenticated_client.get(
        f"/wallets/{wallet_with_transactions}/transactions",
        params={
            "amount_from": "200",
            "amount_to": "300",
        },
    )
    assert response.status_code == 200
    assert _amounts(response.json()["items"]) == [Decimal("-250")]


@pytest.mark.asyncio
async def test_wallet_transactions_rejects_invalid_amount_range(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """Reject requests where amount_from is greater than amount_to."""
    response = await authenticated_client.get(
        f"/wallets/{wallet_with_transactions}/transactions",
        params={
            "amount_from": "500",
            "amount_to": "100",
        },
    )
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_transactions_export_returns_excel(
    authenticated_client: httpx.AsyncClient,
    wallet_with_transactions: str,
) -> None:
    """Export filtered transactions as a downloadable Excel file."""
    response = await authenticated_client.post(
        f"/wallets/{wallet_with_transactions}/transactions/exports",
        params={"direction": "deposit"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    assert "attachment" in response.headers.get("content-disposition", "")

    workbook = load_workbook(BytesIO(response.content))
    rows = list(workbook.active.iter_rows(values_only=True))
    assert rows[0][0] == "uid"
    assert rows[1][2] == "deposit"
    assert len(rows) == 2
