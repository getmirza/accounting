"""Transaction services module."""

from datetime import datetime
from decimal import Decimal
from io import BytesIO

from fastapi_mongo_base.errors import BadRequestError
from fastapi_mongo_base.utils import timezone
from sqlalchemy.orm import strategies

from apps.transaction.models import Transaction
from apps.transaction.schemas import TransactionExportRow
from core.enums import Currency, TransactionDirection
from server.config import Settings
from utils.excel import build_excel_from_models

from . import repository


def _to_naive_utc(value: datetime) -> datetime:
    """
    Convert timezone-aware datetimes to naive UTC.

    The Postgres schema for `created_at` is `TIMESTAMP WITHOUT TIME ZONE`, so
    passing a tz-aware datetime may fail in asyncpg/SQLAlchemy adaptation.
    """
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _amount_filter_kwargs(
    *,
    direction: TransactionDirection | None,
    amount_from: Decimal | None,
    amount_to: Decimal | None,
) -> dict[str, object]:
    """Map user-facing amount bounds to SQL ``amount_from`` / ``amount_to`` kwargs."""
    if direction is None and amount_from is None and amount_to is None:
        return {}

    kwargs: dict[str, object] = {}
    if direction is not None:
        kwargs["direction"] = direction

    if amount_from is None and amount_to is None:
        return kwargs

    if direction == TransactionDirection.WITHDRAW:
        # User bounds are absolute values; withdrawals are stored as negatives.
        if amount_to is not None:
            kwargs["amount_from"] = -amount_to
        if amount_from is not None:
            kwargs["amount_to"] = -amount_from
        return kwargs

    if amount_from is not None:
        kwargs["amount_from"] = amount_from
    if amount_to is not None:
        kwargs["amount_to"] = amount_to
    return kwargs


def build_transaction_filter_kwargs(
    *,
    currency: Currency | None = None,
    created_at_from: datetime | None = None,
    created_at_to: datetime | None = None,
    direction: TransactionDirection | None = None,
    amount_from: Decimal | None = None,
    amount_to: Decimal | None = None,
    wallet_id: str | None = None,
) -> dict[str, object]:
    """Build model filter kwargs shared by list and export endpoints."""
    if amount_from is not None and amount_from < 0:
        raise BadRequestError(
            error_code="invalid_amount_from",
            detail="amount_from must be greater than or equal to 0",
            message={
                "en": "Amount from is invalid.",
                "fa": "مبلغ از صفر کمتر است.",
            },
        )
    if amount_to is not None and amount_to < 0:
        raise BadRequestError(
            error_code="invalid_amount_to",
            detail="amount_to must be greater than or equal to 0",
            message={
                "en": "Amount to is invalid.",
                "fa": "مبلغ به صفر کمتر است.",
            },
        )
    if amount_from is not None and amount_to is not None and amount_from > amount_to:
        raise BadRequestError(
            error_code="invalid_amount_range",
            detail="amount_from must be less than or equal to amount_to",
            message={
                "en": "Amount range is invalid.",
                "fa": "بازه مبلغ نامعتبر است.",
            },
        )

    filters: dict[str, object] = {}
    if currency is not None:
        filters["currency"] = currency.value
    if created_at_from is not None:
        filters["created_at_from"] = _to_naive_utc(created_at_from)
    if created_at_to is not None:
        filters["created_at_to"] = _to_naive_utc(created_at_to)
    filters.update(
        _amount_filter_kwargs(
            direction=direction,
            amount_from=amount_from,
            amount_to=amount_to,
        ),
    )
    if wallet_id is not None:
        filters["wallet_id"] = wallet_id
    return filters


async def list_transactions_for_export(
    *,
    tenant_id: str,
    filters: dict[str, object],
) -> list[Transaction]:
    """List transactions for export with a hard row cap."""
    return await Transaction.list_items(
        tenant_id=tenant_id,
        offset=0,
        limit=Settings.transaction_export_max_rows,
        **filters,
    )


def build_transactions_excel(
    items: list[Transaction],
    notes: dict[str, str | None],
) -> tuple[BytesIO, str]:
    """Build an Excel workbook for the given transactions."""
    rows = [
        TransactionExportRow.from_transaction(item, note=notes.get(item.uid))
        for item in items
    ]
    return build_excel_from_models(
        model=TransactionExportRow,
        items=rows,
        sheet_title="transactions",
        filename_prefix="transactions",
    )


async def export_transactions(
    *,
    tenant_id: str,
    filters: dict[str, object],
) -> tuple[BytesIO, str]:
    """Export filtered transactions to an Excel workbook."""
    items = await list_transactions_for_export(tenant_id=tenant_id, filters=filters)
    notes = {item.uid: await item.get_note() for item in items}
    return build_transactions_excel(items, notes)


async def get_currencies(wallet_id: str) -> list[Currency]:
    """Get all currencies used in wallet transactions."""
    return await repository.get_currencies(wallet_id)


async def get_balance(
    wallet_id: str,
    currency: str | None = None,
) -> dict[str, Decimal]:
    """Get wallet balance for specific currency or all currencies."""
    if currency is not None:
        return await _get_single_currency_balance(wallet_id, currency)

    currencies = await get_currencies(wallet_id)
    if not currencies:
        return {}

    return await _get_multiple_currency_balances(wallet_id)


async def _get_single_currency_balance(
    wallet_id: strategies,
    currency: str,
) -> dict[str, Decimal]:
    """Get balance for a single currency."""
    balance = await repository.get_latest_balance(wallet_id, currency)
    return {currency: balance}


async def _get_multiple_currency_balances(wallet_id: str) -> dict[str, Decimal]:
    """Get balances for multiple currencies in a single optimized query."""
    return await repository.get_latest_balances(wallet_id)


async def get_multiple_wallets_balances(
    wallet_ids: list[str],
) -> dict[str, dict[str, Decimal]]:
    """
    Get balances for multiple currencies across a list of wallets.

    Get balances in a single optimized query.

    Args:
        wallet_ids: A list of wallet IDs.

    Returns:
        A dictionary where keys are wallet UIDs and values are dictionaries of
        currency balances for that wallet
        (e.g., {wallet_uid_1: {currency_a: balance_a, ...}, ...}).
    """
    if not wallet_ids:
        return {}

    return await repository.get_latest_balances_for_wallets(wallet_ids)
