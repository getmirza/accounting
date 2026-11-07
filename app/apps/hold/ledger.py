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
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class Account:
    """One (wallet, currency) of one tenant: the unit holds are counted in."""

    tenant_id: str
    workspace_id: str | None
    wallet_id: str
    currency: str

    @classmethod
    def of(cls, hold: WalletHold) -> "Account":
        """Return the account a hold reserves money in."""
        return cls(
            hold.tenant_id, hold.workspace_id, hold.wallet_id, str(hold.currency)
        )


async def _state(wallet_id: str, currency: str) -> tuple[Decimal, Decimal]:
    """(balance, held) of one account from its newest ledger row."""
    states = await ledger.get_latest_states_for_wallets([wallet_id])
    return states.get(wallet_id, {}).get(str(currency), (Decimal(0), Decimal(0)))


async def _write_row(
    account: "Account",
    *,
    hold_id: str | None,
    change: Decimal,
    reason: str,
    description: str | None = None,
) -> None:
    """Write one hold-kind row; the caller holds the account lock."""
    balance, held = await _state(account.wallet_id, account.currency)
    async with async_session() as session, session.begin():
        latest = await Transaction.get_latest_transaction(account.tenant_id)
        previous_chain = latest.chain_sig if latest else ""
        data = TransactionData(
            tenant_id=account.tenant_id,
            workspace_id=account.workspace_id,
            proposal_id=hold_id or f"hold-{reason}",
            wallet_id=account.wallet_id,
            amount=Decimal(0),
            currency=account.currency,
            balance=balance,
            label=f"hold:{reason}",
            description=description,
            kind=HOLD_KIND,
            hold_id=hold_id,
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
        "hold row hold=%s wallet=%s currency=%s change=%s reason=%s",
        hold_id,
        account.wallet_id,
        account.currency,
        change,
        reason,
    )


async def _write_hold_row(hold: WalletHold, change: Decimal, reason: str) -> None:
    """Write one row for a hold; the caller holds the account lock."""
    await _write_row(
        Account.of(hold),
        hold_id=hold.uid,
        change=change,
        reason=reason,
        description=hold.description,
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
        # Re-read under the lock: a capture may have changed the document
        # since the caller loaded it, and saving the old copy would undo that.
        hold = await WalletHold.find_one({"uid": hold.uid}) or hold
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
    Make the ledger's held amounts match the active holds. Safe to repeat.

    Run at startup, before serving. Three steps:
    1. A hold closed outside this code (e.g. by an older version after a
       rollback) that still reserves money in the ledger gets its release row.
    2. An active hold with no ledger row yet (made before this change) gets
       its row; an "active" hold already past its expiry is closed instead.
    3. Each account's newest `held` is compared with the sum of what its
       active holds still reserve; any gap (e.g. transfer rows an older
       version wrote without `held`) gets one correction row.
    Returns the number of rows written. A failure on one hold is logged and
    the rest continue; a failure of the whole pass raises, so the service
    does not start with held amounts it could not check.
    """
    active = await WalletHold.find({"status": HoldStatus.ACTIVE}).to_list()
    written = await _close_stray_holds({h.uid for h in active})
    written += await _backfill_missing_rows(active)
    accounts = {Account.of(h) for h in active} | {
        Account(*row) for row in await ledger.get_hold_accounts()
    }
    for account in accounts:
        try:
            written += await _reconcile_account(account)
        except Exception:
            logger.exception("reconcile: account failed wallet=%s", account.wallet_id)
    if written:
        logger.warning("hold reconcile wrote rows count=%s", written)
    return written


async def _close_stray_holds(active_uids: set[str]) -> int:
    """Step 1: a closed hold that still reserves money gets its release row."""
    open_amounts = await ledger.get_open_hold_amounts()
    stray = [uid for uid in open_amounts if uid not in active_uids]
    written = 0
    for hold in await WalletHold.find({"uid": {"$in": stray}}).to_list():
        try:
            await close_hold(hold, hold.status)
            written += 1
        except Exception:
            logger.exception("reconcile: closing stray hold failed hold=%s", hold.uid)
    return written


async def _backfill_missing_rows(active: list[WalletHold]) -> int:
    """Step 2: an active hold with no ledger row yet gets one."""
    recorded = await ledger.get_hold_remaining([h.uid for h in active])
    written = 0
    for hold in active:
        if hold.uid in recorded:
            continue
        try:
            written += await _backfill_one(hold)
        except Exception:
            logger.exception("reconcile: backfill failed hold=%s", hold.uid)
    return written


async def _backfill_one(hold: WalletHold) -> int:
    if hold.is_expired():
        hold.status = HoldStatus.EXPIRED
        await hold.save()
        return 0
    async with _lock(hold):
        if hold.uid in await ledger.get_hold_remaining([hold.uid]):
            return 0
        await _write_hold_row(hold, hold.amount, "backfill")
        return 1


async def _reconcile_account(account: Account) -> int:
    """Correct one account's newest `held` to what its active holds reserve."""
    async with lock_keys(account_lock_keys([(account.wallet_id, account.currency)])):
        holds = await WalletHold.find({
            "status": HoldStatus.ACTIVE,
            "wallet_id": account.wallet_id,
            "currency": account.currency,
        }).to_list()
        remaining = await ledger.get_hold_remaining([h.uid for h in holds])
        written = 0
        for hold in holds:
            # An older version may have captured part of a hold (lowering the
            # document) without a ledger row; never reserve more than it says.
            extra = remaining.get(hold.uid, Decimal(0)) - Decimal(hold.amount)
            if extra > 0:
                await _write_hold_row(hold, -extra, "reconcile")
                remaining[hold.uid] -= extra
                written += 1
        should_be = sum(remaining.values(), Decimal(0))
        _balance, held = await _state(account.wallet_id, account.currency)
        if held == should_be:
            return written
        logger.error(
            "held mismatch wallet=%s currency=%s ledger=%s holds=%s; correcting",
            account.wallet_id,
            account.currency,
            held,
            should_be,
        )
        await _write_row(
            account, hold_id=None, change=should_be - held, reason="reconcile"
        )
        return written + 1


async def run_hold_sweeper(stop: asyncio.Event) -> None:
    """Close expired holds every minute until `stop` is set."""
    while not stop.is_set():
        try:
            await expire_due_holds()
        except Exception:
            logger.exception("hold sweep failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=SWEEP_INTERVAL_SECONDS)
