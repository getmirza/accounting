"""Review checks round 3 (review branch only, not for merge)."""

from decimal import Decimal

import httpx
import pytest

from apps.hold.models import WalletHold
from apps.hold.schemas import HoldStatus
from apps.transaction import repository as ledger

from . import functions
from .test_held_ledger import _hold, other_wallet, wallet  # noqa: F401

CURRENCY = functions.CURRENCY


async def _state(wallet_id: str) -> tuple[Decimal, Decimal]:
    states = await ledger.get_latest_states_for_wallets([wallet_id])
    return states[wallet_id][CURRENCY]


async def _true_held(wallet_id: str) -> Decimal:
    holds = await WalletHold.find({
        "wallet_id": wallet_id,
        "status": HoldStatus.ACTIVE,
    }).to_list()
    remaining = await ledger.get_hold_remaining([h.uid for h in holds])
    return sum(remaining.values(), Decimal(0))


async def _run(client: httpx.AsyncClient, wallet_id: str, other: str, plain: str):
    h1 = (await _hold(client, wallet_id, "300")).json()
    h2 = (await _hold(client, wallet_id, "300")).json()
    total = 600 + Decimal(plain)
    response = await client.post(
        "/proposals",
        json={
            "amount": str(total),
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id, "amount": "-300", "hold_id": h1["uid"]},
                {"wallet_id": wallet_id, "amount": "-300", "hold_id": h2["uid"]},
                {"wallet_id": wallet_id, "amount": f"-{plain}"},
                {"wallet_id": other, "amount": str(total)},
            ],
        },
    )
    return response.json().get("status")


@pytest.mark.asyncio
async def test_overspend_after_two_captures_is_refused(
    authenticated_client: httpx.AsyncClient,
    wallet: str,  # noqa: F811
    other_wallet: str,  # noqa: F811
) -> None:
    """1000 with holds 300+300: captures 600 plus a plain 401 must fail."""
    status = await _run(authenticated_client, wallet, other_wallet, "401")
    balance, held = await _state(wallet)
    print("overspend status", status, "balance", balance, "held", held)
    assert status == "error"
    assert held == await _true_held(wallet)
    assert balance >= 0


@pytest.mark.asyncio
async def test_exact_spend_after_two_captures(
    authenticated_client: httpx.AsyncClient,
    wallet: str,  # noqa: F811
    other_wallet: str,  # noqa: F811
) -> None:
    """Captures 600 plus a plain 400 is exactly the balance (may be refused)."""
    status = await _run(authenticated_client, wallet, other_wallet, "400")
    balance, held = await _state(wallet)
    print("exact status", status, "balance", balance, "held", held)
    assert held == await _true_held(wallet)
    assert balance >= 0
