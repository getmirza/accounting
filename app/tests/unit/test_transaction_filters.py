"""Unit tests for transaction filter helpers and Excel export."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO

import pytest
from fastapi_mongo_base.errors import BaseHTTPException
from openpyxl import load_workbook

from apps.transaction.services import (
    _amount_filter_kwargs,
    build_transaction_filter_kwargs,
    build_transactions_excel,
)
from core.enums import Currency, TransactionDirection


class _Tx:
    def __init__(
        self,
        *,
        uid: str = "tx-1",
        amount: Decimal = Decimal("100"),
        created_at: datetime | None = None,
    ) -> None:
        self.uid = uid
        self.created_at = created_at or datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
        self.amount = amount
        self.currency = "IRR"
        self.balance = amount
        self.wallet_id = "wallet-1"
        self.label = "label"
        self.description = "description"
        self.proposal_id = "proposal-1"


@pytest.mark.parametrize(
    ("direction", "amount_from", "amount_to", "expected"),
    [
        (None, None, None, {}),
        (
            TransactionDirection.DEPOSIT,
            None,
            None,
            {"direction": TransactionDirection.DEPOSIT},
        ),
        (
            TransactionDirection.WITHDRAW,
            Decimal("100"),
            Decimal("500"),
            {
                "direction": TransactionDirection.WITHDRAW,
                "amount_from": Decimal("-500"),
                "amount_to": Decimal("-100"),
            },
        ),
        (
            TransactionDirection.DEPOSIT,
            Decimal("100"),
            Decimal("500"),
            {
                "direction": TransactionDirection.DEPOSIT,
                "amount_from": Decimal("100"),
                "amount_to": Decimal("500"),
            },
        ),
        (
            None,
            Decimal("10"),
            Decimal("20"),
            {"amount_from": Decimal("10"), "amount_to": Decimal("20")},
        ),
        (
            TransactionDirection.WITHDRAW,
            Decimal("100"),
            None,
            {
                "direction": TransactionDirection.WITHDRAW,
                "amount_to": Decimal("-100"),
            },
        ),
    ],
)
def test_amount_filter_kwargs(
    direction: TransactionDirection | None,
    amount_from: Decimal | None,
    amount_to: Decimal | None,
    expected: dict[str, object],
) -> None:
    """Test amount filter kwargs mapping."""
    assert (
        _amount_filter_kwargs(
            direction=direction,
            amount_from=amount_from,
            amount_to=amount_to,
        )
        == expected
    )


def test_build_transaction_filter_kwargs_combines_filters() -> None:
    """Test combined list/export filter kwargs."""
    created_at = datetime(2026, 1, 1, tzinfo=UTC)
    filters = build_transaction_filter_kwargs(
        currency=Currency.IRR,
        created_at_from=created_at,
        direction=TransactionDirection.DEPOSIT,
        amount_from=Decimal("100"),
        amount_to=Decimal("1000"),
        wallet_id="wallet-1",
    )
    assert filters == {
        "currency": "IRR",
        "created_at_from": created_at.replace(tzinfo=None),
        "direction": TransactionDirection.DEPOSIT,
        "amount_from": Decimal("100"),
        "amount_to": Decimal("1000"),
        "wallet_id": "wallet-1",
    }


def test_build_transaction_filter_kwargs_normalizes_timezone_aware_dates() -> None:
    """Timezone-aware datetimes should be converted to naive UTC."""
    # +03:00 should become 17:30 UTC.
    created_at_from = datetime(2026, 6, 16, 20, 30, tzinfo=timezone(timedelta(hours=3)))
    filters = build_transaction_filter_kwargs(
        created_at_from=created_at_from,
    )
    assert filters["created_at_from"] == datetime(2026, 6, 16, 17, 30)  # naive UTC


def test_build_transaction_filter_kwargs_rejects_invalid_range() -> None:
    """Test invalid amount range raises 400."""
    with pytest.raises(BaseHTTPException) as exc_info:
        build_transaction_filter_kwargs(
            amount_from=Decimal("500"),
            amount_to=Decimal("100"),
        )
    assert exc_info.value.status_code == 400
    assert exc_info.value.error_code == "invalid_amount_range"


def test_build_transactions_excel_writes_rows() -> None:
    """Test Excel export includes transaction rows and notes."""
    items = [
        _Tx(uid="d1", amount=Decimal("1000")),
        _Tx(uid="w1", amount=Decimal("-250")),
    ]
    notes = {"d1": "deposit note", "w1": None}

    excel_file, filename = build_transactions_excel(items, notes)

    assert filename.endswith(".xlsx")
    workbook = load_workbook(BytesIO(excel_file.getvalue()))
    rows = list(workbook.active.iter_rows(values_only=True))
    assert rows[0][0] == "uid"
    assert rows[1] == (
        "d1",
        items[0].created_at.isoformat(),
        "deposit",
        Decimal("1000"),
        "IRR",
        Decimal("1000"),
        "wallet-1",
        "label",
        "description",
        "deposit note",
        "proposal-1",
    )
    assert rows[2][2] == "withdraw"
    assert rows[2][9] in (None, "")
