"""
Held amounts live in the ledger (docs/finance/HELD_LEDGER_2026-11.md).

Every change to a hold writes one ledger row of kind "hold": the balance is
carried unchanged and `held` moves by `held_change`. The newest row of a
wallet therefore answers both "how much is there" and "how much is held" in
one read. A hold's remaining amount is the sum of its rows' `held_change`,
so releasing it again finds nothing left and changes nothing.

All changes run under the same per-account lock as transfers, so two holds,
or a hold and a transfer, can never together spend more than the balance.
The Mongo `WalletHold` document keeps the details (status, expiry, notes);
the ledger is the truth for amounts.
"""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from decimal import Decimal

from fastapi_mongo_base.errors import BadRequestError, PaymentRequiredError

from apps.proposal.account_lock import account_lock_keys
from apps.transaction import repository as ledger
from apps.transaction.models import HOLD_KIND, Transaction
from apps.transaction.schemas import TransactionData, TransactionSchema
from server.db import async_session
from utils.lock import lock_keys

from .models import WalletHold
from .schemas import HoldStatus

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60
CLOSED_STATUSES = frozenset({
    HoldStatus.RELEASED,
    HoldStatus.CANCELLED,
    HoldStatus.EXPIRED,
    HoldStatus.FAILED,
})


async def _state(wallet_id: str, currency: str) -> tuple[Decimal, Decimal]:
    """(balance, held) of one account from its newest ledger row."""
    states = await ledger.get_latest_states_for_wallets([wallet_id])
    return states.get(wallet_id, {}).get(str(currency), (Decimal(0), Decimal(0)))


async def _write_hold_row(hold: WalletHold, change: Decimal, reason: str) -> None:
    """Write one hold row; the caller holds the account lock."""
    balance, held = await _state(hold.wallet_id, hold.currency)
    async with async_session() as session, session.begin():
        latest = await Transaction.get_latest_transaction(hold.tenant_id)
        previous_chain = latest.chain_sig if latest else ""
        data = TransactionData(
            tenant_id=hold.tenant_id,
            workspace_id=hold.workspace_id,
            proposal_id=hold.uid,
            wallet_id=hold.wallet_id,
            amount=Decimal(0),
            currency=str(hold.currency),
            balance=balance,
            label=f"hold:{reason}",
            description=hold.description,
            kind=HOLD_KIND,
            hold_id=hold.uid,
            held_change=change,
            held=(held + change).normalize(),
        )
        row = TransactionSchema(
            **data.model_dump(),
            tx_sig=data.get_tx_sig(),
            chain_sig=data.get_chain_sig(previous_chain),
        )
        session.add(
            Transaction(**row.model_dump(exclude={"note", "created_at", "updated_at"}))
        )
    logger.info(
        "hold row hold=%s wallet=%s change=%s reason=%s",
        hold.uid,
        hold.wallet_id,
        change,
        reason,
    )


def _lock(hold: WalletHold) -> object:
    return lock_keys(account_lock_keys([(hold.wallet_id, str(hold.currency))]))


async def place_hold(hold: WalletHold) -> WalletHold:
    """Reserve `hold.amount` if the account has it available, then store the hold."""
    if hold.amount <= 0:
        raise BadRequestError(
            error_code="invalid_hold_amount",
            detail="Hold amount must be positive",
            message={
                "en": "Hold amount must be positive.",
                "fa": "مبلغ بلوکه باید مثبت باشد.",
            },
        )
    if hold.status != HoldStatus.ACTIVE:
        raise BadRequestError(
            error_code="invalid_hold_status",
            detail="A new hold must be active",
            message={
                "en": "A new hold must be active.",
                "fa": "بلوکه‌ی تازه باید فعال باشد.",
            },
        )
    async with _lock(hold):
        balance, held = await _state(hold.wallet_id, hold.currency)
        available = balance - held
        if available < hold.amount:
            raise PaymentRequiredError(
                error_code="insufficient_balance",
                detail=(
                    f"Wallet {hold.wallet_id} has insufficient balance. Needed "
                    f"{hold.amount} {hold.currency}. Available {available}."
                ),
                message={
                    "en": "The wallet does not have enough available balance.",
                    "fa": "موجودی کیف پول کافی نیست.",
                },
            )
        await _write_hold_row(hold, hold.amount, "placed")
        try:
            await hold.save()
        except Exception:
            # Undo the reservation so no amount stays held without a hold.
            logger.exception("hold document not saved; undoing hold=%s", hold.uid)
            await _write_hold_row(hold, -hold.amount, "undo")
            raise
    return hold


async def close_hold(hold: WalletHold, status: HoldStatus) -> WalletHold:
    """
    Release whatever the hold still reserves and mark it closed.

    Safe to repeat: a second call finds nothing remaining and writes no row.
    """
    async with _lock(hold):
        remaining = (await ledger.get_hold_remaining([hold.uid])).get(
            hold.uid, Decimal(0)
        )
        if remaining > 0:
            await _write_hold_row(hold, -remaining, str(status))
        hold.status = status
        await hold.save()
    return hold


async def expire_due_holds(now: datetime | None = None) -> int:
    """Close every active hold whose expiry has passed. Returns how many."""
    now = now or datetime.now(UTC)
    due = await WalletHold.find({
        "status": HoldStatus.ACTIVE,
        "expires_at": {"$ne": None, "$lte": now},
    }).to_list()
    for hold in due:
        try:
            await close_hold(hold, HoldStatus.EXPIRED)
        except Exception:
            logger.exception("hold expiry failed hold=%s", hold.uid)
    if due:
        logger.info("expired holds count=%s", len(due))
    return len(due)


async def backfill_hold_rows() -> int:
    """
    Give every active hold made before this change its ledger row, once.

    Holds that already have rows are skipped, so running it again is safe.
    An "active" hold whose expiry has passed is closed instead.
    """
    now = datetime.now(UTC)
    active = await WalletHold.find({"status": HoldStatus.ACTIVE}).to_list()
    recorded = await ledger.get_hold_remaining([h.uid for h in active])
    written = 0
    for hold in active:
        if hold.uid in recorded:
            continue
        if hold.is_expired():
            hold.status = HoldStatus.EXPIRED
            await hold.save()
            continue
        async with _lock(hold):
            if hold.uid in await ledger.get_hold_remaining([hold.uid]):
                continue
            await _write_hold_row(hold, hold.amount, "backfill")
            written += 1
    if written:
        logger.info("backfilled hold rows count=%s at=%s", written, now.isoformat())
    return written


async def run_hold_sweeper(stop: asyncio.Event) -> None:
    """Close expired holds every minute until `stop` is set."""
    while not stop.is_set():
        try:
            await expire_due_holds()
        except Exception:
            logger.exception("hold sweep failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=SWEEP_INTERVAL_SECONDS)
