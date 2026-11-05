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


@pytest.mark.asyncio
async def test_edit_racing_a_start_does_not_move_money_twice(
    authenticated_client: httpx.AsyncClient,
    wallets: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2 via edit: a start that runs while an edit is saving cannot re-run."""
    src, dst = wallets
    uid = await _draft(
        authenticated_client,
        [{"wallet_id": src, "amount": "-100"}, {"wallet_id": dst, "amount": "100"}],
    )
    racer = await Proposal.find_one({"uid": uid})
    racer.status = "init"
    started: list[asyncio.Task] = []
    real_update = Proposal.update_item

    async def update_while_a_start_runs(item: Proposal, data: dict) -> Proposal:
        task = asyncio.create_task(process_proposal(racer))
        started.append(task)
        await asyncio.wait({task}, timeout=1)  # let the start run if it can
        return await real_update(item, data)

    monkeypatch.setattr(Proposal, "update_item", update_while_a_start_runs)
    response = await authenticated_client.patch(
        f"/proposals/{uid}", json={"status": "init"}
    )
    assert response.status_code in (200, 400), response.text
    await asyncio.gather(*started)

    assert len(await racer.get_transactions()) == 2
    assert await _total(authenticated_client, dst) == Decimal("100")


@pytest.mark.asyncio
async def test_stale_start_failing_before_claim_keeps_completed(
    authenticated_client: httpx.AsyncClient,
    wallets: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3: a second start that fails to get the lock leaves a done transfer done."""
    src, dst = wallets
    uid = await _draft(
        authenticated_client,
        [{"wallet_id": src, "amount": "-100"}, {"wallet_id": dst, "amount": "100"}],
    )
    stale = await Proposal.find_one({"uid": uid})
    stale.status = "init"
    response = await authenticated_client.post(f"/proposals/{uid}/start")
    assert response.json()["status"] == "completed"

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lock_times_out(*_args: object, **_kwargs: object) -> AsyncGenerator:
        raise TimeoutError("could not get the account lock")
        yield

    monkeypatch.setattr("apps.proposal.services.lock_keys", lock_times_out)
    await process_proposal(stale)

    stored = await Proposal.find_one({"uid": uid})
    assert stored.status == "completed"
    assert len(await stored.get_transactions()) == 2


@pytest.mark.asyncio
async def test_unclaimed_transfer_that_cannot_start_is_marked_error(
    authenticated_client: httpx.AsyncClient,
    wallets: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transfer nobody ran, failing before its claim, still ends in error."""
    src, dst = wallets
    uid = await _draft(
        authenticated_client,
        [{"wallet_id": src, "amount": "-100"}, {"wallet_id": dst, "amount": "100"}],
    )
    proposal = await Proposal.find_one({"uid": uid})
    proposal.status = "init"

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lock_times_out(*_args: object, **_kwargs: object) -> AsyncGenerator:
        raise TimeoutError("could not get the account lock")
        yield

    monkeypatch.setattr("apps.proposal.services.lock_keys", lock_times_out)
    await process_proposal(proposal)

    stored = await Proposal.find_one({"uid": uid})
    assert stored.status == "error"
    assert "could not get the account lock" in (stored.task_report or "")
    assert len(await stored.get_transactions()) == 0


@pytest.mark.asyncio
async def test_start_keeps_an_edit_saved_while_it_waited(
    authenticated_client: httpx.AsyncClient, wallets: tuple[str, str]
) -> None:
    """An edit accepted before the claim is kept, not overwritten by the run."""
    src, dst = wallets
    uid = await _draft(
        authenticated_client,
        [{"wallet_id": src, "amount": "-100"}, {"wallet_id": dst, "amount": "100"}],
    )
    waiting_start = await Proposal.find_one({"uid": uid})
    waiting_start.status = "init"
    edit = await authenticated_client.patch(
        f"/proposals/{uid}", json={"note": "edited while waiting"}
    )
    assert edit.status_code == 200, edit.text

    await process_proposal(waiting_start)

    stored = await Proposal.find_one({"uid": uid})
    assert stored.status == "completed"
    assert stored.note == "edited while waiting"
    assert await _total(authenticated_client, dst) == Decimal("100")
