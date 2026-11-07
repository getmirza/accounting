"""
Held amounts live in the ledger (docs/finance/HELD_LEDGER_2026-11.md).

Each test is one acceptance check of that design and fails on the code
that summed Mongo holds on every read.
"""

import asyncio
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from apps.hold.models import WalletHold
from apps.hold.schemas import HoldStatus
from apps.transaction.models import Transaction
from server.db import async_session

from . import functions

CURRENCY = functions.CURRENCY


@pytest_asyncio.fixture()
async def wallet(authenticated_client: httpx.AsyncClient) -> AsyncGenerator[str]:
    """Create a wallet holding 1000."""
    tag = uuid.uuid4().hex[:8]
    uid = (
        await authenticated_client.post("/wallets", json={"workspace_id": f"hl{tag}"})
    ).json()["uid"]
    await functions.adeposit_wallet(authenticated_client, uid, Decimal("1000"))
    return uid


@pytest_asyncio.fixture()
async def other_wallet(authenticated_client: httpx.AsyncClient) -> str:
    """Create an empty wallet."""
    tag = uuid.uuid4().hex[:8]
    return (
        await authenticated_client.post("/wallets", json={"workspace_id": f"ho{tag}"})
    ).json()["uid"]


async def _balance(
    client: httpx.AsyncClient, wallet_id: str
) -> tuple[Decimal, Decimal]:
    """Return (held, available) for the test currency."""
    balance = (await functions.aget_wallet(client, wallet_id)).balance.get(CURRENCY)
    return balance.held, balance.available


async def _hold(
    client: httpx.AsyncClient, wallet_id: str, amount: str
) -> httpx.Response:
    return await client.post(
        functions.hold_url(wallet_id),
        json={"currency": CURRENCY, "amount": amount, "status": "active"},
    )


async def _rows(wallet_id: str) -> list[Transaction]:
    async with async_session() as session:
        result = await session.execute(
            select(Transaction).where(Transaction.wallet_id == wallet_id)
        )
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_hold_raises_held_and_lowers_available(
    authenticated_client: httpx.AsyncClient, wallet: str
) -> None:
    """Check 1."""
    response = await _hold(authenticated_client, wallet, "300")
    assert response.status_code == 201, response.text
    assert await _balance(authenticated_client, wallet) == (Decimal(300), Decimal(700))
    hold_rows = [r for r in await _rows(wallet) if r.kind == "hold"]
    assert len(hold_rows) == 1
    assert hold_rows[0].held == Decimal(300)
    assert hold_rows[0].amount == 0


@pytest.mark.asyncio
async def test_concurrent_holds_cannot_exceed_balance(
    authenticated_client: httpx.AsyncClient,
    wallet: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check 2: two 600 holds on 1000 at once; only one may pass."""
    from apps.transaction import repository

    def slow(read: object) -> object:
        async def wrapper(*args: object, **kwargs: object) -> object:
            result = await read(*args, **kwargs)  # type: ignore[operator]
            await asyncio.sleep(0.05)  # both requests read before either writes
            return result

        return wrapper

    for name in ("get_latest_balance", "get_latest_states_for_wallets"):
        if hasattr(repository, name):  # the first is the old read path
            monkeypatch.setattr(repository, name, slow(getattr(repository, name)))

    first, second = await asyncio.gather(
        _hold(authenticated_client, wallet, "600"),
        _hold(authenticated_client, wallet, "600"),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 402]
    held, available = await _balance(authenticated_client, wallet)
    assert (held, available) == (Decimal(600), Decimal(400))


@pytest.mark.asyncio
async def test_capture_lowers_balance_and_held_in_one_row(
    authenticated_client: httpx.AsyncClient, wallet: str, other_wallet: str
) -> None:
    """Check 3."""
    hold = (await _hold(authenticated_client, wallet, "300")).json()
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "200",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet, "amount": "-200", "hold_id": hold["uid"]},
                {"wallet_id": other_wallet, "amount": "200"},
            ],
        },
    )
    assert response.json()["status"] == "completed", response.text
    transfer_row = next(
        r for r in await _rows(wallet) if r.proposal_id == response.json()["uid"]
    )
    assert transfer_row.held_change == Decimal(-200)
    assert transfer_row.held == Decimal(100)
    assert transfer_row.balance == Decimal(800)
    assert await _balance(authenticated_client, wallet) == (Decimal(100), Decimal(700))


@pytest.mark.asyncio
async def test_release_returns_the_amount_once(
    authenticated_client: httpx.AsyncClient, wallet: str
) -> None:
    """Check 4."""
    hold = (await _hold(authenticated_client, wallet, "300")).json()
    url = f"{functions.hold_url(wallet)}/{hold['uid']}"
    for _ in range(2):
        response = await authenticated_client.patch(url, json={"status": "released"})
        assert response.status_code in (200, 400), response.text
    assert await _balance(authenticated_client, wallet) == (Decimal(0), Decimal(1000))
    releases = [
        r for r in await _rows(wallet) if r.kind == "hold" and r.held_change < 0
    ]
    assert len(releases) == 1


@pytest.mark.asyncio
async def test_expired_hold_is_closed_by_the_sweep(
    authenticated_client: httpx.AsyncClient, wallet: str
) -> None:
    """Check 5."""
    from apps.hold.ledger import expire_due_holds

    hold = (await _hold(authenticated_client, wallet, "300")).json()
    await WalletHold.get_pymongo_collection().update_one(
        {"uid": hold["uid"]},
        {"$set": {"expires_at": datetime.now(UTC) - timedelta(minutes=1)}},
    )
    await expire_due_holds()

    assert await _balance(authenticated_client, wallet) == (Decimal(0), Decimal(1000))
    stored = await WalletHold.find_one({"uid": hold["uid"]})
    assert stored.status == HoldStatus.EXPIRED


@pytest.mark.asyncio
async def test_backfill_records_old_active_holds_once(
    authenticated_client: httpx.AsyncClient, wallet: str
) -> None:
    """Check 6: a hold made before this change gets its row exactly once."""
    from apps.hold.ledger import backfill_hold_rows

    old = await WalletHold.create_item({
        "tenant_id": "test_tenant",
        "workspace_id": (
            await functions.aget_wallet(authenticated_client, wallet)
        ).workspace_id,
        "wallet_id": wallet,
        "currency": CURRENCY,
        "amount": Decimal(250),
        "status": HoldStatus.ACTIVE,
    })
    await backfill_hold_rows()
    await backfill_hold_rows()

    assert await _balance(authenticated_client, wallet) == (Decimal(250), Decimal(750))
    rows = [r for r in await _rows(wallet) if r.hold_id == old.uid]
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_wallet_reads_come_from_the_ledger(
    authenticated_client: httpx.AsyncClient, wallet: str
) -> None:
    """Check 7: a hold document with no ledger row is not summed on read."""
    await WalletHold.create_item({
        "tenant_id": "test_tenant",
        "workspace_id": "x",
        "wallet_id": wallet,
        "currency": CURRENCY,
        "amount": Decimal(400),
        "status": HoldStatus.ACTIVE,
    })
    assert await _balance(authenticated_client, wallet) == (Decimal(0), Decimal(1000))


@pytest.mark.asyncio
async def test_transaction_list_hides_hold_rows(
    authenticated_client: httpx.AsyncClient, wallet: str
) -> None:
    """Check 8."""
    await _hold(authenticated_client, wallet, "300")
    listed = (await authenticated_client.get(f"/wallets/{wallet}/transactions")).json()[
        "items"
    ]
    assert listed and all(Decimal(str(i["amount"])) != 0 for i in listed)
    with_holds = (
        await authenticated_client.get(
            f"/wallets/{wallet}/transactions", params={"include_holds": "true"}
        )
    ).json()["items"]
    assert len(with_holds) == len(listed) + 1


@pytest.mark.asyncio
async def test_released_hold_cannot_be_reactivated(
    authenticated_client: httpx.AsyncClient, wallet: str
) -> None:
    """Check 9."""
    hold = (await _hold(authenticated_client, wallet, "300")).json()
    url = f"{functions.hold_url(wallet)}/{hold['uid']}"
    await authenticated_client.patch(url, json={"status": "released"})
    response = await authenticated_client.patch(url, json={"status": "active"})
    assert response.status_code == 400
    assert await _balance(authenticated_client, wallet) == (Decimal(0), Decimal(1000))


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", ["0", "-5"])
async def test_non_positive_hold_is_rejected(
    authenticated_client: httpx.AsyncClient, wallet: str, amount: str
) -> None:
    """Check 10."""
    response = await _hold(authenticated_client, wallet, amount)
    assert 400 <= response.status_code < 500
    assert await _balance(authenticated_client, wallet) == (Decimal(0), Decimal(1000))
