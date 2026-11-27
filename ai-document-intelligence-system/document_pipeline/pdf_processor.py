"""Memory-safe streaming processor for large digital and scanned PDFs."""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import TYPE_CHECKING

import pymupdf
from pydantic import BaseModel, ConfigDict

from document_pipeline.exceptions import CorruptedFileError
from document_pipeline.image_ocr import ImageOCRProcessor, OCRResult

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_MIN_DIGITAL_TEXT_CHARS = 40
DEFAULT_OCR_DPI = 200
_STORE_SHRINK_INTERVAL_PAGES = 50


class PageSourceType(StrEnum):
    """Indicates whether a PDF page's text came from native text or image OCR."""

    DIGITAL = "digital"
    OCR = "ocr"


class PDFPageResult(BaseModel):
    """Structured extraction result for a single PDF page."""

    model_config = ConfigDict(frozen=True)

    page_number: int
    text: str
    source_type: PageSourceType
    ocr_confidence: float | None = None


class PDFProcessor:
    """Streams PDF pages one at a time to keep memory bounded on ~1000-page files."""

    def __init__(
        self,
        *,
        min_digital_text_chars: int = DEFAULT_MIN_DIGITAL_TEXT_CHARS,
        ocr_dpi: int = DEFAULT_OCR_DPI,
        ocr_fn: Callable[[bytes], OCRResult] | None = None,
    ) -> None:
        """Initialize processor thresholds and an optional injectable OCR callable."""
        self._min_digital_text_chars = min_digital_text_chars
        self._ocr_dpi = ocr_dpi
        self._ocr_fn = ocr_fn or ImageOCRProcessor().extract_text_from_bytes

    def stream_pages(self, pdf_path: Path) -> Iterator[PDFPageResult]:
        """Yield page results one by one, freeing page and pixmap memory immediately."""
        try:
            doc = pymupdf.open(str(pdf_path))  # type: ignore[no-untyped-call]
        except (pymupdf.FileDataError, RuntimeError, OSError) as exc:
            raise CorruptedFileError(
                f"Failed to open PDF document: {pdf_path}",
                file_path=str(pdf_path),
            ) from exc

        try:
            total_pages = len(doc)
            if total_pages == 0:
                raise CorruptedFileError(
                    f"PDF document has zero pages: {pdf_path}",
                    file_path=str(pdf_path),
                )

            logger.info(
                "Streaming PDF pages",
                extra={"file_name": pdf_path.name, "total_pages": total_pages},
            )

            for page_index in range(total_pages):
                yield self._process_single_page(doc, page_index)
                if (page_index + 1) % _STORE_SHRINK_INTERVAL_PAGES == 0:
                    pymupdf.TOOLS.store_shrink(100)  # type: ignore[no-untyped-call]
        finally:
            doc.close()  # type: ignore[no-untyped-call]

    def process_pdf(self, pdf_path: Path) -> list[PDFPageResult]:
        """Collect all streamed page results for smaller PDFs."""
        return list(self.stream_pages(pdf_path))

    def _process_single_page(self, doc: pymupdf.Document, page_index: int) -> PDFPageResult:
        """Extract digital text from one page or fall back to OCR, releasing buffers."""
        page = doc.load_page(page_index)  # type: ignore[no-untyped-call]
        page_number = page_index + 1
        try:
            native_text = page.get_text("text").strip()
            if len(native_text) >= self._min_digital_text_chars:
                return PDFPageResult(
                    page_number=page_number,
                    text=native_text,
                    source_type=PageSourceType.DIGITAL,
                    ocr_confidence=None,
                )

            pix = page.get_pixmap(dpi=self._ocr_dpi)
            try:
                image_bytes: bytes = pix.tobytes("png")
            finally:
                del pix

            ocr_result = self._ocr_fn(image_bytes)
            del image_bytes

            return PDFPageResult(
                page_number=page_number,
                text=ocr_result.text,
                source_type=PageSourceType.OCR,
                ocr_confidence=ocr_result.confidence,
            )
        finally:
            del page
