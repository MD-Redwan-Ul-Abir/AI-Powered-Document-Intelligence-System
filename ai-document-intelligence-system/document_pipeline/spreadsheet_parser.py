"""Multi-sheet XLSX, XLS, and CSV parser with header normalization."""

from __future__ import annotations

import csv
import logging
import re
from typing import TYPE_CHECKING, Any

import openpyxl  # type: ignore[import-untyped]
import xlrd  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict

from document_pipeline.exceptions import CorruptedFileError, UnsupportedFormatError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

logger = logging.getLogger(__name__)

_CSV_ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
_CSV_DELIMITERS = ",;\t|"
_CSV_SNIFF_BYTES = 4096

COLUMN_ALIASES: dict[str, str] = {
    "invoice_number": "invoice_number",
    "invoice_no": "invoice_number",
    "inv_no": "invoice_number",
    "inv_number": "invoice_number",
    "invoice_id": "invoice_number",
    "bill_no": "invoice_number",
    "document_number": "invoice_number",
    "invoice_date": "invoice_date",
    "date": "invoice_date",
    "inv_date": "invoice_date",
    "bill_date": "invoice_date",
    "issue_date": "invoice_date",
    "supplier": "supplier_name",
    "supplier_name": "supplier_name",
    "vendor": "supplier_name",
    "vendor_name": "supplier_name",
    "seller": "supplier_name",
    "customer": "customer_name",
    "customer_name": "customer_name",
    "client": "customer_name",
    "client_name": "customer_name",
    "buyer": "customer_name",
    "bill_to": "customer_name",
    "subtotal": "subtotal",
    "sub_total": "subtotal",
    "net_amount": "subtotal",
    "amount_before_tax": "subtotal",
    "tax": "tax",
    "tax_amount": "tax",
    "vat": "tax",
    "gst": "tax",
    "sales_tax": "tax",
    "total": "total",
    "total_amount": "total",
    "grand_total": "total",
    "amount_due": "total",
    "invoice_total": "total",
    "currency": "currency",
    "curr": "currency",
    "currency_code": "currency",
    "line_items": "line_items",
    "items": "line_items",
    "description": "description",
    "item_description": "description",
    "quantity": "quantity",
    "qty": "quantity",
    "unit_price": "unit_price",
    "price": "unit_price",
    "amount": "amount",
    "line_total": "amount",
}


class SpreadsheetRow(BaseModel):
    """Normalized spreadsheet row with sheet and row-number provenance."""

    model_config = ConfigDict(frozen=True)

    sheet_name: str
    row_number: int
    normalized_data: dict[str, str | None]
    raw_data: dict[str, str | None]


class SpreadsheetParseResult(BaseModel):
    """Complete parsed output across all sheets of a spreadsheet file."""

    model_config = ConfigDict(frozen=True)

    file_name: str
    sheet_names: list[str]
    rows: list[SpreadsheetRow]


def _detect_csv_delimiter(sample: str) -> str:
    """Detect CSV delimiter using csv.Sniffer with safe fallback."""
    if not sample.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=_CSV_DELIMITERS)
        return dialect.delimiter
    except csv.Error:
        counts = {delim: sample.count(delim) for delim in _CSV_DELIMITERS}
        best = max(counts, key=lambda key: counts[key])
        return best if counts[best] > 0 else ","


def _normalize_header(raw_header: Any, column_index: int) -> str:
    """Normalize a column header string to snake_case and map known aliases."""
    text = str(raw_header).strip() if raw_header is not None else ""
    if not text:
        return f"column_{column_index + 1}"
    cleaned = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return COLUMN_ALIASES.get(cleaned, cleaned or f"column_{column_index + 1}")


def _cell_to_str(value: Any) -> str | None:
    """Convert a cell value to a stripped string or None when empty."""
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _parse_sheet_rows(
    sheet_name: str,
    raw_rows: Iterable[Sequence[Any]],
) -> list[SpreadsheetRow]:
    """Extract header row and build normalized SpreadsheetRow records, skipping blanks."""
    iterator = iter(raw_rows)
    header_raw: Sequence[Any] | None = None
    header_row_number = 0

    for row_idx, candidate in enumerate(iterator, start=1):
        if any(_cell_to_str(cell) is not None for cell in candidate):
            header_raw = candidate
            header_row_number = row_idx
            break

    if header_raw is None:
        return []

    raw_headers = [
        str(cell).strip() if _cell_to_str(cell) is not None else f"column_{idx + 1}"
        for idx, cell in enumerate(header_raw)
    ]
    normalized_headers = [_normalize_header(cell, idx) for idx, cell in enumerate(header_raw)]

    parsed_rows: list[SpreadsheetRow] = []
    for row_idx, row_values in enumerate(iterator, start=header_row_number + 1):
        if not any(_cell_to_str(cell) is not None for cell in row_values):
            continue

        raw_data: dict[str, str | None] = {}
        normalized_data: dict[str, str | None] = {}
        for col_idx, raw_key in enumerate(raw_headers):
            val = _cell_to_str(row_values[col_idx]) if col_idx < len(row_values) else None
            raw_data[raw_key] = val
            norm_key = normalized_headers[col_idx]
            if norm_key not in normalized_data or normalized_data[norm_key] is None:
                normalized_data[norm_key] = val

        parsed_rows.append(
            SpreadsheetRow(
                sheet_name=sheet_name,
                row_number=row_idx,
                normalized_data=normalized_data,
                raw_data=raw_data,
            )
        )
    return parsed_rows


class SpreadsheetParser:
    """Parser for .xlsx, .xls, and .csv files with multi-sheet support."""

    def parse(self, file_path: Path) -> SpreadsheetParseResult:
        """Parse all sheets/rows from an Excel or CSV file."""
        suffix = file_path.suffix.lower()
        if suffix == ".xlsx":
            return self._parse_xlsx(file_path)
        if suffix == ".xls":
            return self._parse_xls(file_path)
        if suffix == ".csv":
            return self._parse_csv(file_path)
        raise UnsupportedFormatError(
            f"Unsupported spreadsheet extension: {suffix}",
            file_path=str(file_path),
        )

    def _parse_xlsx(self, file_path: Path) -> SpreadsheetParseResult:
        """Stream all worksheets from an .xlsx workbook in read-only mode."""
        try:
            workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        except Exception as exc:
            raise CorruptedFileError(
                f"Failed to open XLSX workbook: {file_path}",
                file_path=str(file_path),
            ) from exc

        try:
            sheet_names = list(workbook.sheetnames)
            all_rows: list[SpreadsheetRow] = []
            for sheet_name in sheet_names:
                worksheet = workbook[sheet_name]
                rows = _parse_sheet_rows(sheet_name, worksheet.iter_rows(values_only=True))
                all_rows.extend(rows)
            return SpreadsheetParseResult(
                file_name=file_path.name,
                sheet_names=sheet_names,
                rows=all_rows,
            )
        finally:
            workbook.close()

    def _parse_xls(self, file_path: Path) -> SpreadsheetParseResult:
        """Read all worksheets from a legacy .xls workbook."""
        try:
            workbook = xlrd.open_workbook(str(file_path))
        except Exception as exc:
            raise CorruptedFileError(
                f"Failed to open XLS workbook: {file_path}",
                file_path=str(file_path),
            ) from exc

        sheet_names = list(workbook.sheet_names())
        all_rows: list[SpreadsheetRow] = []
        for sheet_name in sheet_names:
            sheet = workbook.sheet_by_name(sheet_name)
            row_iter = (sheet.row_values(row_idx) for row_idx in range(sheet.nrows))
            all_rows.extend(_parse_sheet_rows(sheet_name, row_iter))

        return SpreadsheetParseResult(
            file_name=file_path.name,
            sheet_names=sheet_names,
            rows=all_rows,
        )

    def _parse_csv(self, file_path: Path) -> SpreadsheetParseResult:
        """Read a CSV file using safe encoding fallbacks and delimiter sniffing."""
        for encoding in _CSV_ENCODINGS:
            try:
                with file_path.open("r", encoding=encoding, newline="") as handle:
                    sample = handle.read(_CSV_SNIFF_BYTES)
                    handle.seek(0)
                    delimiter = _detect_csv_delimiter(sample)
                    reader = csv.reader(handle, delimiter=delimiter)
                    rows = _parse_sheet_rows("csv", reader)
                    return SpreadsheetParseResult(
                        file_name=file_path.name,
                        sheet_names=["csv"],
                        rows=rows,
                    )
            except UnicodeDecodeError:
                continue
            except (csv.Error, OSError) as exc:
                raise CorruptedFileError(
                    f"Failed to parse CSV file: {file_path}",
                    file_path=str(file_path),
                ) from exc

        raise CorruptedFileError(
            f"Unable to decode CSV with supported encodings: {file_path}",
            file_path=str(file_path),
        )
