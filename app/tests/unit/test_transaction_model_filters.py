"""Unit tests for transaction SQL filters using an in-memory database."""

from collections.abc import AsyncGenerator
from decimal import Decimal

import fastapi_mongo_base.sql as sql_models
import fastapi_mongo_base.sql.models as sql_base_models
import fastapi_mongo_base.sql.session as sql_session
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from apps.transaction.models import Transaction
from apps.transaction.services import build_transaction_filter_kwargs
from core.enums import TransactionDirection
from server.db import init_sql_db


@pytest_asyncio.fixture(scope="module")
async def transaction_db() -> AsyncGenerator[sessionmaker[AsyncSession]]:
    """Provide an isolated SQLite database for transaction filter tests."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_local = sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    sql_models.async_session = session_local
    sql_session.async_session = session_local
    sql_base_models.async_session = session_local
    await init_sql_db(engine)

    await Transaction.create_item({
        "tenant_id": "tenant-1",
        "workspace_id": "owner-1",
        "proposal_id": "p-deposit-large",
        "wallet_id": "wallet-1",
        "amount": Decimal("1000"),
        "currency": "USD",
        "balance": Decimal("1000"),
        "description": "large deposit",
        "tx_sig": "sig-deposit-large",
        "chain_sig": "chain-deposit-large",
    })
    await Transaction.create_item({
        "tenant_id": "tenant-1",
        "workspace_id": "owner-1",
        "proposal_id": "p-withdraw",
        "wallet_id": "wallet-1",
        "amount": Decimal("-250"),
        "currency": "USD",
        "balance": Decimal("750"),
        "description": "withdrawal",
        "tx_sig": "sig-withdraw",
        "chain_sig": "chain-withdraw",
    })
    await Transaction.create_item({
        "tenant_id": "tenant-1",
        "workspace_id": "owner-1",
        "proposal_id": "p-deposit-small",
        "wallet_id": "wallet-1",
        "amount": Decimal("100"),
        "currency": "USD",
        "balance": Decimal("850"),
        "description": "small deposit",
        "tx_sig": "sig-deposit-small",
        "chain_sig": "chain-deposit-small",
    })

    yield session_local

    await engine.dispose()


def _amounts(items: list[Transaction]) -> list[Decimal]:
    return [item.amount for item in items]


@pytest.mark.asyncio
async def test_list_items_filter_deposit(transaction_db: object) -> None:
    """Return only positive transactions when direction is deposit."""
    items = await Transaction.list_items(
        tenant_id="tenant-1",
        wallet_id="wallet-1",
        direction=TransactionDirection.DEPOSIT,
        limit=10,
    )
    assert _amounts(items) == [Decimal("100"), Decimal("1000")]


@pytest.mark.asyncio
async def test_list_items_filter_withdraw(transaction_db: object) -> None:
    """Return only negative transactions when direction is withdraw."""
    items = await Transaction.list_items(
        tenant_id="tenant-1",
        wallet_id="wallet-1",
        direction=TransactionDirection.WITHDRAW,
        limit=10,
    )
    assert _amounts(items) == [Decimal("-250")]


@pytest.mark.asyncio
async def test_list_items_filter_deposit_amount_range(
    transaction_db: object,
) -> None:
    """Filter deposits by signed amount range."""
    filters = build_transaction_filter_kwargs(
        direction=TransactionDirection.DEPOSIT,
        amount_from=Decimal("500"),
        amount_to=Decimal("1500"),
    )
    items = await Transaction.list_items(
        tenant_id="tenant-1",
        wallet_id="wallet-1",
        limit=10,
        **filters,
    )
    assert _amounts(items) == [Decimal("1000")]


@pytest.mark.asyncio
async def test_list_items_filter_withdraw_amount_range(
    transaction_db: object,
) -> None:
    """Filter withdrawals by absolute amount range."""
    filters = build_transaction_filter_kwargs(
        direction=TransactionDirection.WITHDRAW,
        amount_from=Decimal("100"),
        amount_to=Decimal("300"),
    )
    items = await Transaction.list_items(
        tenant_id="tenant-1",
        wallet_id="wallet-1",
        limit=10,
        **filters,
    )
    assert _amounts(items) == [Decimal("-250")]


@pytest.mark.asyncio
async def test_list_items_filter_absolute_amount_range(
    transaction_db: object,
) -> None:
    """Filter by absolute amount when direction is omitted."""
    filters = build_transaction_filter_kwargs(
        amount_from=Decimal("200"),
        amount_to=Decimal("300"),
    )
    items = await Transaction.list_items(
        tenant_id="tenant-1",
        wallet_id="wallet-1",
        limit=10,
        **filters,
    )
    assert _amounts(items) == [Decimal("-250")]
