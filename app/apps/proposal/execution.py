"""
Steps shared by plain and compound transfers so money moves exactly once.

Order of a transfer:
1. Claim it: one atomic Mongo update moves it from draft/init to processing.
   A second start of the same transfer finds nothing to claim and stops,
   so the ledger is never written twice (audit R2).
2. Check everything that can refuse it, including hold captures, before the
   ledger write. A refusal here leaves no trace in the ledger.
3. Write the ledger rows in one SQL transaction. Nothing else happens inside
   it, so a failed write cannot leave a hold released (audit R5).
4. After the commit the money has moved. Releasing holds, notes and the
   final status may still fail, but they never turn the transfer into an
   error (audit R3); each failure is logged with the transfer and hold ids.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol

from core.exceptions import HoldReleaseError
from utils.lock import lock_keys

from .validators import ParticipantWallet

logger = logging.getLogger(__name__)

CLAIMABLE_STATUSES = ("draft", "init")
COMPLETED_SAVE_ATTEMPTS = 3
# What the edit routes may change on a draft (see the *UpdateSchema classes).
EDITABLE_FIELDS = ("description", "note", "meta_data")


class Transfer(Protocol):
    """What these helpers need from a Proposal or CompoundProposal."""

    id: object
    uid: str
    status: str

    async def save(self) -> object:
        """Store the whole document."""
        ...

    async def save_report(self, report: str, *, emit: bool = ...) -> object:
        """Append a line to the task report."""
        ...


def transfer_lock_key(uid: str) -> str:
    """
    Lock shared by claiming a transfer and editing it.

    An edit reads the transfer and saves the whole document; holding this
    lock across both means it can never write an old draft/init status back
    over a transfer another request has just claimed (which would let it run
    a second time).
    """
    return f"accounting:transfer:{uid}"


async def _move_if_claimable(transfer: Transfer, status: str) -> bool:
    """Set a status only if the stored transfer is still draft/init."""
    collection = type(transfer).get_pymongo_collection()
    result = await collection.update_one(
        {"_id": transfer.id, "status": {"$in": list(CLAIMABLE_STATUSES)}},
        {"$set": {"status": status, "updated_at": datetime.now(UTC)}},
    )
    return result.modified_count == 1


async def claim_for_processing(transfer: Transfer) -> bool:
    """
    Atomically move a transfer from draft/init to processing.

    Returns False when another start already claimed it (or it finished), in
    which case the caller must not touch the ledger.
    """
    async with lock_keys([transfer_lock_key(transfer.uid)]):
        claimed = await _move_if_claimable(transfer, "processing")
        if claimed:
            transfer.status = "processing"
            await _take_stored_edits(transfer)
    return claimed


async def _take_stored_edits(transfer: Transfer) -> None:
    """
    Use the fields an edit may have saved after this copy was read.

    A start can read a draft, wait for the account locks, and meanwhile an
    edit is accepted. Edits change only these fields (never amounts or
    wallets), so taking them from the store keeps the edit instead of
    overwriting it when the run saves the transfer.
    """
    try:
        stored = await type(transfer).get(transfer.id)
    except Exception:
        logger.exception("could not reload edits transfer=%s", transfer.uid)
        return
    if stored is None:
        return
    for field in EDITABLE_FIELDS:
        setattr(transfer, field, getattr(stored, field, None))


async def may_mark_failed(transfer: Transfer, *, claimed: bool, report: str) -> bool:
    """
    Settle a run that failed before its ledger write.

    Returns True when the caller should mark the transfer failed itself (it
    claimed it, so no one else writes it). A run that failed before claiming
    (lock timeout, a Mongo blip) never saves its stale copy: it sets error
    and the report in one conditional update, and only if the transfer is
    still unclaimed; otherwise another run owns it and its status is kept.
    """
    if claimed:
        return True
    try:
        collection = type(transfer).get_pymongo_collection()
        result = await collection.update_one(
            {"_id": transfer.id, "status": {"$in": list(CLAIMABLE_STATUSES)}},
            {
                "$set": {
                    "status": "error",
                    "task_report": report,
                    "updated_at": datetime.now(UTC),
                }
            },
        )
        if result.modified_count == 1:
            transfer.status = "error"
            logger.warning("transfer failed before start uid=%s", transfer.uid)
        else:
            await reload_status(transfer)
    except Exception:
        logger.exception("could not settle a failed start transfer=%s", transfer.uid)
    return False


async def reload_status(transfer: Transfer) -> None:
    """Show the stored status when another start already took the transfer."""
    stored = await type(transfer).get(transfer.id)
    if stored is not None:
        transfer.status = stored.status
    logger.info(
        "transfer already claimed uid=%s status=%s", transfer.uid, transfer.status
    )


def check_hold_captures(participants: Iterable[ParticipantWallet]) -> None:
    """
    Refuse a bad capture before anything is written.

    A capture must be a debit no larger than what the hold still reserves in
    the ledger. A credit "into" a hold would grow it without a balance check.
    A hold may be named only once per transfer (across all legs): two
    captures of one hold would each pass alone and together overdraw it.
    """
    captured: set[str] = set()
    for participant in participants:
        if participant.hold is None:
            continue
        if participant.hold.uid in captured:
            raise HoldReleaseError(str(participant.hold_remaining), "captured twice")
        captured.add(participant.hold.uid)
        if participant.amount >= 0 or -participant.amount > participant.hold_remaining:
            raise HoldReleaseError(
                str(participant.hold_remaining), str(-participant.amount)
            )


def held_change(participant: ParticipantWallet) -> Decimal:
    """How a participant's row moves `held`: a capture lowers it by the debit."""
    return participant.amount if participant.hold is not None else Decimal(0)


async def release_holds_after_commit(
    transfer_uid: str, participants: Iterable[ParticipantWallet]
) -> None:
    """Release captured holds once the ledger rows are committed."""
    for participant in participants:
        hold = participant.hold
        if hold is None:
            continue
        amount: Decimal = -participant.amount
        try:
            await hold.release(amount)
        except Exception:
            # The money moved; the hold just stays reserved too long. The
            # nightly check (A-4) lists it; nothing is lost by waiting.
            logger.exception(
                "hold release after commit failed transfer=%s hold=%s amount=%s",
                transfer_uid,
                hold.uid,
                amount,
            )


async def mark_completed(transfer: Transfer, report: str) -> None:
    """
    Store the completed status, retrying a short Mongo outage.

    Never raises: the ledger already holds the rows. If every attempt fails
    the transfer stays "processing" with rows, which an idempotent replay
    and the nightly check both resolve to completed.
    """
    transfer.status = "completed"
    try:
        await transfer.save_report(report, emit=False)
    except Exception:
        logger.exception("completion report not saved transfer=%s", transfer.uid)
    for attempt in range(1, COMPLETED_SAVE_ATTEMPTS + 1):
        try:
            await transfer.save()
        except Exception:
            logger.exception(
                "completed status not saved transfer=%s attempt=%s",
                transfer.uid,
                attempt,
            )
            if attempt < COMPLETED_SAVE_ATTEMPTS:
                await asyncio.sleep(0.2 * attempt)
        else:
            return
    logger.error(
        "transfer committed but status left processing transfer=%s", transfer.uid
    )


async def run_after_commit(
    step: str, transfer_uid: str, action: Callable[[], Awaitable[object]]
) -> None:
    """Run an optional post-commit step; log a failure instead of raising."""
    try:
        await action()
    except Exception:
        logger.exception("%s failed after commit transfer=%s", step, transfer_uid)
