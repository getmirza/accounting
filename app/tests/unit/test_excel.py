"""Unit tests for Excel export utilities."""

from decimal import Decimal
from io import BytesIO

from openpyxl import load_workbook
from pydantic import BaseModel

from utils.excel import build_excel_from_models, model_export_fields


class _SampleRow(BaseModel):
    name: str
    amount: Decimal
    hidden: str = "skip"


def test_model_export_fields_respects_exclude() -> None:
    """Test field selection with optional exclusions."""
    assert model_export_fields(_SampleRow) == ["name", "amount", "hidden"]
    assert model_export_fields(_SampleRow, exclude={"hidden"}) == ["name", "amount"]


def test_build_excel_from_models_writes_headers_and_rows() -> None:
    """Test workbook generation from Pydantic model instances."""
    items = [
        _SampleRow(name="first", amount=Decimal("10"), hidden="x"),
        _SampleRow(name="second", amount=Decimal("20"), hidden="y"),
    ]
    excel_file, filename = build_excel_from_models(
        model=_SampleRow,
        items=items,
        sheet_title="sample",
        filename_prefix="sample",
        exclude={"hidden"},
    )

    assert filename.startswith("sample_")
    assert filename.endswith(".xlsx")
    workbook = load_workbook(BytesIO(excel_file.getvalue()))
    rows = list(workbook.active.iter_rows(values_only=True))
    assert rows[0] == ("name", "amount")
    assert rows[1] == ("first", Decimal("10"))
    assert rows[2] == ("second", Decimal("20"))
