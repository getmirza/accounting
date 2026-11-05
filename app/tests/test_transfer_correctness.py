"""
Step A-2: money moves exactly once and the ledger stays right.

Each test reproduces one bug found in the October 2026 audit
(`docs/finance/accounting.md`, R2, R3, R5, R6) and fails on the old code.
"""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import NoReturn

import httpx
import pytest
import pytest_asyncio

from apps.compound_proposal.models import CompoundProposal
from apps.compound_proposal.services import process_compound_proposal
from apps.hold.models import WalletHold
from apps.hold.schemas import HoldStatus
from apps.proposal.models import Proposal
from apps.proposal.services import process_proposal
from apps.transaction.models import TransactionNote

from . import functions

CURRENCY = functions.CURRENCY


@pytest_asyncio.fixture()
async def wallets(
    authenticated_client: httpx.AsyncClient,
) -> AsyncGenerator[tuple[str, str]]:
    """Create a funded source wallet (1000) and an empty destination wallet."""
    tag = uuid.uuid4().hex[:8]
    src = (
        await authenticated_client.post("/wallets", json={"workspace_id": f"a2s{tag}"})
    ).json()["uid"]
    dst = (
        await authenticated_client.post("/wallets", json={"workspace_id": f"a2d{tag}"})
    ).json()["uid"]
    await functions.adeposit_wallet(authenticated_client, src, Decimal("1000"))
    yield src, dst
    for wid in (src, dst):
        with contextlib.suppress(Exception):  # cleanup only
            await functions.aempty_delete_wallet(authenticated_client, wid)


async def _total(client: httpx.AsyncClient, wallet_id: str) -> Decimal:
    wallet = await functions.aget_wallet(client, wallet_id)
    balance = wallet.balance.get(CURRENCY)
    return balance.total if balance else Decimal(0)


async def _draft(client: httpx.AsyncClient, participants: list[dict]) -> str:
    amount = sum(Decimal(p["amount"]) for p in participants if Decimal(p["amount"]) > 0)
    response = await client.post(
        "/proposals",
        json={
            "amount": str(amount),
            "currency": CURRENCY,
            "status": "draft",
            "participants": participants,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["uid"]


@pytest.mark.asyncio
async def test_two_concurrent_starts_move_money_once(
    authenticated_client: httpx.AsyncClient, wallets: tuple[str, str]
) -> None:
    """R2: two starts of one transfer at the same time write the ledger once."""
    src, dst = wallets
    uid = await _draft(
        authenticated_client,
        [{"wallet_id": src, "amount": "-100"}, {"wallet_id": dst, "amount": "100"}],
    )
    first = await Proposal.find_one({"uid": uid})
    second = await Proposal.find_one({"uid": uid})
    for copy in (first, second):
        copy.status = "init"  # what /start does in memory before processing

    await asyncio.gather(process_proposal(first), process_proposal(second))

    assert len(await first.get_transactions()) == 2
    assert await _total(authenticated_client, src) == Decimal("900")
    assert await _total(authenticated_client, dst) == Decimal("100")
    stored = await Proposal.find_one({"uid": uid})
    assert stored.status == "completed"


@pytest.mark.asyncio
async def test_two_concurrent_compound_starts_move_money_once(
    authenticated_client: httpx.AsyncClient, wallets: tuple[str, str]
) -> None:
    """R2 for compound transfers."""
    src, dst = wallets
    response = await authenticated_client.post(
        "/compound-proposals",
        json={
            "description": "a2 concurrent",
            "status": "draft",
            "legs": [
                {
                    "currency": CURRENCY,
                    "amount": "100",
                    "participants": [
                        {"wallet_id": src, "amount": "-100"},
                        {"wallet_id": dst, "amount": "100"},
                    ],
                }
            ],
        },
    )
    assert response.status_code in (200, 201), response.text
    uid = response.json()["uid"]
    first = await CompoundProposal.find_one({"uid": uid})
    second = await CompoundProposal.find_one({"uid": uid})
    for copy in (first, second):
        copy.status = "init"

    await asyncio.gather(
        process_compound_proposal(first), process_compound_proposal(second)
    )

    assert len(await first.get_transactions()) == 2
    assert await _total(authenticated_client, dst) == Decimal("100")


@pytest.mark.asyncio
async def test_failure_after_commit_keeps_transfer_completed(
    authenticated_client: httpx.AsyncClient,
    wallets: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3: a hiccup after the ledger write does not label the transfer an error."""
    src, dst = wallets

    def broken_save(self: object, *args: object, **kwargs: object) -> NoReturn:
        raise RuntimeError("mongo blip while saving a note")

    monkeypatch.setattr(TransactionNote, "save", broken_save)
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "100",
            "currency": CURRENCY,
            "note": "post-commit failure",
            "participants": [
                {"wallet_id": src, "amount": "-100"},
                {"wallet_id": dst, "amount": "100"},
            ],
        },
    )
    assert response.status_code == 201
    assert response.json()["status"] == "completed"
    stored = await Proposal.find_one({"uid": response.json()["uid"]})
    assert stored.status == "completed"
    assert await _total(authenticated_client, dst) == Decimal("100")


@pytest.mark.asyncio
async def test_compound_failure_after_commit_keeps_transfer_completed(
    authenticated_client: httpx.AsyncClient,
    wallets: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3 for compound transfers."""
    src, dst = wallets

    def broken_save(self: object, *args: object, **kwargs: object) -> NoReturn:
        raise RuntimeError("mongo blip while saving a note")

    monkeypatch.setattr(TransactionNote, "save", broken_save)
    response = await authenticated_client.post(
        "/compound-proposals",
        json={
            "description": "a2 post-commit",
            "note": "post-commit failure",
            "legs": [
                {
                    "currency": CURRENCY,
                    "amount": "100",
                    "participants": [
                        {"wallet_id": src, "amount": "-100"},
                        {"wallet_id": dst, "amount": "100"},
                    ],
                }
            ],
        },
    )
    assert response.status_code in (200, 201)
    assert response.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_hold_stays_when_ledger_write_fails(
    authenticated_client: httpx.AsyncClient,
    wallets: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R5: a reserved amount is released only after the ledger write commits."""
    src, dst = wallets
    hold = await functions.ahold_in_wallet(authenticated_client, src, Decimal("100"))

    from apps.transaction import repository

    real_add = repository.add
    calls = {"n": 0}

    def add_then_fail(session: object, transaction: object) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("database dropped the connection")
        real_add(session, transaction)

    monkeypatch.setattr(repository, "add", add_then_fail)
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "100",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": src, "amount": "-100", "hold_id": hold.uid},
                {"wallet_id": dst, "amount": "100"},
            ],
        },
    )
    assert response.json()["status"] == "error"
    stored_hold = await WalletHold.find_one({"uid": hold.uid})
    assert stored_hold.status == HoldStatus.ACTIVE
    assert stored_hold.amount == Decimal("100")
    assert await _total(authenticated_client, src) == Decimal("1000")


@pytest.mark.asyncio
async def test_balance_after_reaching_exactly_zero(
    authenticated_client: httpx.AsyncClient, wallets: tuple[str, str]
) -> None:
    """R6: a wallet that hits exactly 0 mid-transfer keeps a correct balance."""
    src, dst = wallets
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "1000",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": src, "amount": "-1000"},
                {"wallet_id": src, "amount": "300"},
                {"wallet_id": dst, "amount": "700"},
            ],
        },
    )
    assert response.json()["status"] == "completed", response.text
    rows = await Proposal(**response.json()).get_transactions()
    src_balances = sorted(Decimal(r.balance) for r in rows if r.wallet_id == src)
    assert src_balances == [Decimal(0), Decimal(300)]
    assert await _total(authenticated_client, src) == Decimal("300")


@pytest.mark.asyncio
async def test_same_wallet_twice_cannot_overdraw(
    authenticated_client: httpx.AsyncClient, wallets: tuple[str, str]
) -> None:
    """R6: listing one wallet twice must not spend its balance twice."""
    src, dst = wallets
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "1600",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": src, "amount": "-800"},
                {"wallet_id": src, "amount": "-800"},
                {"wallet_id": dst, "amount": "1600"},
            ],
        },
    )
    assert response.json()["status"] == "error"
    assert await _total(authenticated_client, src) == Decimal("1000")
    assert await _total(authenticated_client, dst) == Decimal("0")
