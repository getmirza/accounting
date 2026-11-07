"""test_wallet_service module."""

from collections.abc import AsyncGenerator
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from fastapi_mongo_base.utils import timezone

from apps.hold.ledger import close_hold, place_hold
from apps.hold.models import WalletHold
from apps.hold.schemas import HoldStatus
from apps.transaction.models import Transaction
from apps.wallet import services
from apps.wallet.models import Wallet
from apps.wallet.schemas import BalanceSchema, WalletDetailSchema


@pytest_asyncio.fixture(scope="module")
async def wallet() -> AsyncGenerator[Wallet]:
    """Create a test wallet fixture."""
    wallet: Wallet = await Wallet(
        uid="w1", workspace_id="test_user1", tenant_id="test_tenant"
    ).save()
    yield wallet
    await wallet.delete()


@pytest_asyncio.fixture(scope="module")
async def deposit(wallet: Wallet) -> AsyncGenerator[Transaction]:
    """Create a test deposit transaction."""
    yield await Transaction.create_item({
        "tenant_id": "test_tenant",
        "workspace_id": "test_user1",
        "proposal_id": "pd1",
        "wallet_id": wallet.uid,
        "amount": 100,
        "currency": "USD",
        "balance": 100,
        "description": "deposit",
        "tx_sig": "tx1_1",
        "chain_sig": "chain1_1",
    })
    await Transaction.create_item({
        "tenant_id": "test_tenant",
        "workspace_id": "test_user1",
        "proposal_id": "pw1",
        "wallet_id": wallet.uid,
        "amount": -100,
        "currency": "USD",
        "balance": 0,
        "description": "withdraw",
        "tx_sig": "tx1_2",
        "chain_sig": "chain1_2",
    })


@pytest_asyncio.fixture(scope="module")
async def hold(wallet: Wallet) -> AsyncGenerator[WalletHold]:
    """Create a test wallet hold."""
    hold = await place_hold(WalletHold(**{
        "uid": "h1",
        "tenant_id": "test_tenant",
        "workspace_id": "test_user1",
        "wallet_id": wallet.uid,
        "amount": 50,
        "currency": "USD",
        "description": "hold",
        "expires_at": datetime.now(timezone.tz) + timedelta(days=1),
    }))
    assert not hold.is_expired()
    yield hold
    await close_hold(hold, HoldStatus.RELEASED)
    await WalletHold.delete_item(hold)


@pytest_asyncio.fixture(scope="module")
async def wallet2() -> AsyncGenerator[Wallet]:
    """Create a second test wallet fixture."""
    wallet = await Wallet(
        uid="w2", workspace_id="test_user2", tenant_id="test_tenant"
    ).save()
    yield wallet
    await wallet.delete()


@pytest_asyncio.fixture(scope="module")
async def deposit2(wallet2: Wallet) -> AsyncGenerator[Transaction]:
    """Create a test deposit transaction for wallet2."""
    yield await Transaction.create_item({
        "tenant_id": "test_tenant",
        "workspace_id": "test_user2",
        "proposal_id": "pd2",
        "wallet_id": wallet2.uid,
        "amount": 100,
        "currency": "USD",
        "balance": 100,
        "description": "deposit",
        "tx_sig": "tx2_1",
        "chain_sig": "chain2_1",
    })
    await Transaction.create_item({
        "tenant_id": "test_tenant",
        "workspace_id": "test_user2",
        "proposal_id": "pw2",
        "wallet_id": wallet2.uid,
        "amount": -100,
        "currency": "USD",
        "balance": 0,
        "description": "withdraw",
        "tx_sig": "tx2_2",
        "chain_sig": "chain2_2",
    })


@pytest_asyncio.fixture(scope="module")
async def hold2(wallet2: Wallet) -> AsyncGenerator[WalletHold]:
    """Create a test wallet hold for wallet2."""
    hold = await place_hold(WalletHold(**{
        "uid": "h2",
        "tenant_id": "test_tenant",
        "workspace_id": "test_user2",
        "wallet_id": wallet2.uid,
        "amount": 50,
        "currency": "USD",
        "description": "hold",
    }))
    yield hold
    await close_hold(hold, HoldStatus.RELEASED)
    await WalletHold.delete_item(hold)


@pytest.mark.asyncio
async def test_get_wallet_detail(
    wallet: Wallet, deposit: Transaction, hold: WalletHold
) -> None:
    """Test function."""
    """Test function."""
    result: WalletDetailSchema = await services.get_wallet_detail(
        wallet.uid, tenant_id="test_tenant"
    )
    assert result.uid == wallet.uid
    assert list(result.balance.keys()) == ["USD"]
    usd: BalanceSchema = result.balance["USD"]
    assert usd.total == 100
    assert usd.held == 50
    assert usd.available == 50


@pytest.mark.asyncio
async def test_get_multiple_wallets_detail(
    wallet: Wallet,
    deposit: Transaction,
    hold: WalletHold,
    wallet2: Wallet,
    deposit2: Transaction,
    hold2: WalletHold,
) -> None:
    """Test function."""
    """Test function."""
    result, _ = await services.get_multiple_wallets_detail(
        uid_in=[wallet.uid, wallet2.uid], tenant_id="test_tenant"
    )
    assert len(result) == 2
    assert result[0].uid == wallet.uid
    assert result[1].uid == wallet2.uid
    assert list(result[0].balance.keys()) == ["USD"]
    assert list(result[1].balance.keys()) == ["USD"]
    usd1: BalanceSchema = result[0].balance["USD"]
    assert usd1.total == 100
    assert usd1.held == 50
    assert usd1.available == 50
    usd2: BalanceSchema = result[1].balance["USD"]
    assert usd2.total == 100
    assert usd2.held == 50
    assert usd2.available == 50


@pytest.mark.asyncio
async def test_get_multiple_wallets_detail_with_exclude_hold_ids(
    wallet: Wallet,
    deposit: Transaction,
    hold: WalletHold,
    wallet2: Wallet,
    deposit2: Transaction,
    hold2: WalletHold,
) -> None:
    """Test function."""
    """Test function."""
    result, _total = await services.get_multiple_wallets_detail(
        uid_in=[wallet.uid, wallet2.uid],
        tenant_id="test_tenant",
        exclude_hold_ids={wallet.uid: hold.uid, wallet2.uid: hold2.uid},
    )
    assert len(result) == 2
    assert result[0].uid == wallet.uid
    assert result[1].uid == wallet2.uid
    assert list(result[0].balance.keys()) == ["USD"]
    assert list(result[1].balance.keys()) == ["USD"]
    usd1: BalanceSchema = result[0].balance["USD"]
    assert usd1.total == 100
    assert usd1.held == 0
    assert usd1.available == 100
    usd2: BalanceSchema = result[1].balance["USD"]
    assert usd2.total == 100
    assert usd2.held == 0
    assert usd2.available == 100


@pytest.mark.asyncio
async def test_get_multiple_wallets_held_amounts(
    wallet: Wallet,
    deposit: Transaction,
    hold: WalletHold,
    wallet2: Wallet,
    deposit2: Transaction,
    hold2: WalletHold,
) -> None:
    """Test function."""
    """Test function."""
    from apps.hold.services import get_multiple_wallets_held_amounts

    result = await get_multiple_wallets_held_amounts(
        wallet_ids=[wallet.uid, wallet2.uid]
    )
    assert result[wallet.uid]["USD"] == 50
    assert result[wallet2.uid]["USD"] == 50
