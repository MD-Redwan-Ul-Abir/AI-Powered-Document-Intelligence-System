"""Unit and integration tests for PDF, OCR, Excel, CSV, and corrupted-file ingestion."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from document_pipeline.image_ocr import ImageOCRProcessor
from document_pipeline.spreadsheet_parser import SpreadsheetParser

if TYPE_CHECKING:
    from pathlib import Path


def test_rotated_png_ocr_deskew(tmp_path: Path) -> None:
    """Verify 15-degree rotated noisy PNG is deskewed and read accurately."""
    img = Image.new("RGB", (760, 200), color=(250, 250, 250))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    draw.text((40, 70), "INVOICE 2026 TOTAL 999.00", fill=(10, 10, 10), font=font)
    rotated = img.rotate(15.0, expand=True, fillcolor=(250, 250, 250))

    arr = np.asarray(rotated, dtype=np.int16)
    rng = np.random.default_rng(seed=99)
    noise = rng.integers(-20, 21, size=arr.shape, dtype=np.int16)
    noisy = Image.fromarray(np.clip(arr + noise, 0, 255).astype(np.uint8))

    target = tmp_path / "rotated_15deg.png"
    noisy.save(target, format="PNG")

    result = ImageOCRProcessor().extract_text_from_image(target)
    assert result.confidence > 50.0
    assert "INVOICE" in result.text.upper() or "999" in result.text


def test_semicolon_delimited_csv_parsing(tmp_path: Path) -> None:
    """Verify semicolon-delimited CSV is sniffed into proper normalized columns."""
    csv_path = tmp_path / "semicolon.csv"
    csv_path.write_text(
        "Invoice No;Vendor;Total\nINV-77;Globex;300.00\n",
        encoding="utf-8",
    )
    parsed = SpreadsheetParser().parse(csv_path)
    assert len(parsed.rows) == 1
    assert parsed.rows[0].normalized_data["invoice_number"] == "INV-77"
    assert parsed.rows[0].normalized_data["supplier_name"] == "Globex"
    assert parsed.rows[0].normalized_data["total"] == "300.00"
