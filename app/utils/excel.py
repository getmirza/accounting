"""Shared helpers for Excel export downloads."""

from collections.abc import Sequence
from datetime import datetime
from io import BytesIO

from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel


def _excel_cell_value(value: object) -> object:
    """Normalize values before writing them to an Excel worksheet."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.isoformat()
    return value


def model_export_fields(
    model: type[BaseModel],
    *,
    exclude: set[str] | None = None,
) -> list[str]:
    """Return model field names to include in an export."""
    excluded = exclude or set()
    return [name for name in model.model_fields if name not in excluded]


def build_excel_from_models(
    *,
    model: type[BaseModel],
    items: Sequence[BaseModel],
    sheet_title: str,
    filename_prefix: str,
    exclude: set[str] | None = None,
) -> tuple[BytesIO, str]:
    """Build an Excel workbook from a list of Pydantic model instances."""
    fields = model_export_fields(model, exclude=exclude)
    rows = [
        [
            _excel_cell_value(item.model_dump(mode="python").get(field))
            for field in fields
        ]
        for item in items
    ]
    return build_excel_file(
        sheet_title=sheet_title,
        filename_prefix=filename_prefix,
        headers=fields,
        rows=rows,
    )


def build_excel_file(
    *,
    sheet_title: str,
    filename_prefix: str,
    headers: list[str],
    rows: list[list[object]],
) -> tuple[BytesIO, str]:
    """Build an Excel workbook from tabular data."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_title
    worksheet.append(headers)
    for row in rows:
        worksheet.append([_excel_cell_value(cell) for cell in row])

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{filename_prefix}_{timestamp}.xlsx"
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output, filename


def excel_streaming_response(file_content: BytesIO, filename: str) -> StreamingResponse:
    """Return a downloadable Excel file response."""
    return StreamingResponse(
        file_content,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
