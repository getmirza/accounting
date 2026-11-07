"""Database access for transactions."""

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from core.enums import Currency
from server.db import async_session

from .models import Transaction


async def get_currencies(wallet_id: str) -> list[Currency]:
    """Return currencies used by a wallet."""
    async with async_session() as session:
        query = (
            select(Transaction.currency)
            .where(Transaction.wallet_id == wallet_id)
            .distinct()
        )
        result = await session.execute(query)
        return sorted(set(result.scalars().all()))


async def get_latest_balance(wallet_id: str, currency: str) -> Decimal:
    """Return the latest balance for one wallet currency."""
    async with async_session() as session:
        query = (
            select(Transaction.balance)
            .where(
                Transaction.wallet_id == wallet_id,
                Transaction.currency == currency,
            )
            .order_by(Transaction.created_at.desc())
            .limit(1)
        )
        result = await session.execute(query)
        return result.scalars().one_or_none() or Decimal(0)


async def get_latest_balances(wallet_id: str) -> dict[str, Decimal]:
    """Return the latest balance for every currency in a wallet."""
    async with async_session() as session:
        latest_dates = (
            select(
                Transaction.currency,
                func.max(Transaction.created_at).label("latest_date"),
            )
            .where(
                Transaction.wallet_id == wallet_id,
                Transaction.currency.in_(list(Currency)),
            )
            .group_by(Transaction.currency)
            .subquery()
        )
        transaction_alias = aliased(Transaction)
        query = select(transaction_alias.currency, transaction_alias.balance).join(
            latest_dates,
            (transaction_alias.currency == latest_dates.c.currency)
            & (transaction_alias.created_at == latest_dates.c.latest_date),
        )
        result = await session.execute(query)
        return {
            currency: Decimal(balance) or Decimal(0) for currency, balance in result
        }


async def get_latest_balances_for_wallets(
    wallet_ids: list[str],
) -> dict[str, dict[str, Decimal]]:
    """Return the latest balances grouped by wallet and currency."""
    async with async_session() as session:
        latest_dates = (
            select(
                Transaction.wallet_id,
                Transaction.currency,
                func.max(Transaction.created_at).label("latest_date"),
            )
            .where(Transaction.wallet_id.in_(wallet_ids))
            .group_by(Transaction.wallet_id, Transaction.currency)
            .subquery()
        )
        transaction_alias = aliased(Transaction)
        query = select(
            transaction_alias.wallet_id,
            transaction_alias.currency,
            transaction_alias.balance,
        ).join(
            latest_dates,
            (transaction_alias.wallet_id == latest_dates.c.wallet_id)
            & (transaction_alias.currency == latest_dates.c.currency)
            & (transaction_alias.created_at == latest_dates.c.latest_date),
        )
        result = await session.execute(query)

        balances_by_wallet: dict[str, dict[str, Decimal]] = {
            uid: {} for uid in wallet_ids
        }
        for wallet_id, currency, balance in result:
            balances_by_wallet[wallet_id][currency] = Decimal(balance) or Decimal(0)
        return balances_by_wallet


def add(session: AsyncSession, transaction: Transaction) -> None:
    """Add a transaction to the current SQL unit of work."""
    session.add(transaction)


async def get_latest_states_for_wallets(
    wallet_ids: list[str],
) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
    """
    Return (balance, held) from the newest ledger row per wallet and currency.

    One query answers both numbers, so they always describe the same moment.
    Rows written before held amounts moved to the ledger have `held` NULL,
    which means nothing was held then.
    """
    if not wallet_ids:
        return {}
    async with async_session() as session:
        latest_dates = (
            select(
                Transaction.wallet_id,
                Transaction.currency,
                func.max(Transaction.created_at).label("latest_date"),
            )
            .where(Transaction.wallet_id.in_(wallet_ids))
            .group_by(Transaction.wallet_id, Transaction.currency)
            .subquery()
        )
        row = aliased(Transaction)
        query = select(row.wallet_id, row.currency, row.balance, row.held).join(
            latest_dates,
            (row.wallet_id == latest_dates.c.wallet_id)
            & (row.currency == latest_dates.c.currency)
            & (row.created_at == latest_dates.c.latest_date),
        )
        result = await session.execute(query)
        states: dict[str, dict[str, tuple[Decimal, Decimal]]] = {
            uid: {} for uid in wallet_ids
        }
        for wallet_id, currency, balance, held in result:
            states[wallet_id][currency] = (
                Decimal(balance or 0),
                Decimal(held or 0),
            )
        return states


async def get_hold_remaining(hold_ids: list[str]) -> dict[str, Decimal]:
    """Amount still held per hold: the sum of its ledger changes."""
    if not hold_ids:
        return {}
    async with async_session() as session:
        query = (
            select(Transaction.hold_id, func.sum(Transaction.held_change))
            .where(Transaction.hold_id.in_(hold_ids))
            .group_by(Transaction.hold_id)
        )
        result = await session.execute(query)
        return {hold_id: Decimal(total or 0) for hold_id, total in result}


async def get_open_hold_amounts() -> dict[str, Decimal]:
    """Every hold that still reserves money in the ledger, with its amount."""
    async with async_session() as session:
        query = (
            select(Transaction.hold_id, func.sum(Transaction.held_change))
            .where(Transaction.hold_id.is_not(None))
            .group_by(Transaction.hold_id)
            .having(func.sum(Transaction.held_change) != 0)
        )
        result = await session.execute(query)
        return {hold_id: Decimal(total) for hold_id, total in result}


async def get_hold_accounts() -> list[tuple[str, str | None, str, str]]:
    """(tenant, workspace, wallet, currency) of every account with hold rows."""
    async with async_session() as session:
        query = (
            select(
                Transaction.tenant_id,
                Transaction.workspace_id,
                Transaction.wallet_id,
                Transaction.currency,
            )
            .where(Transaction.kind == "hold")
            .distinct()
        )
        result = await session.execute(query)
        return [tuple(row) for row in result]
