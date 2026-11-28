"""Unit tests for structured AI extraction schemas, comma normalization, and retries."""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from ai_engine.extractor import (
    ExtractionError,
    ExtractorConfig,
    InvoiceExtractor,
    TransientLLMError,
)
from ai_engine.schemas import ExtractedInvoice, LineItem
from ai_engine.validator import InvoiceValidator

if TYPE_CHECKING:
    from _pytest.logging import LogCaptureFixture


def test_comma_decimal_and_currency_normalization() -> None:
    """Verify comma-formatted OCR amounts normalize cleanly to Decimal and flag uncertainty."""
    invoice = ExtractedInvoice.model_validate(
        {
            "invoice_number": "INV-2026-1005",
            "invoice_date": "2026-11-21",
            "supplier_name": "Northstar Hardware Ltd",
            "customer_name": None,
            "subtotal": "200,00",
            "tax": "$ 20,00",
            "total": "1.234,56",
            "line_items": [
                {
                    "description": "Hardware Kit",
                    "quantity": "2",
                    "unit_price": "1,234.50",
                    "amount": "2469,00",
                }
            ],
        }
    )

    assert invoice.subtotal == Decimal("200.00")
    assert invoice.tax == Decimal("20.00")
    assert invoice.total == Decimal("1234.56")
    assert invoice.line_items[0].unit_price == Decimal("1234.50")
    assert invoice.line_items[0].amount == Decimal("2469.00")
    assert "subtotal" in invoice.uncertain_fields
    assert "tax" in invoice.uncertain_fields
    assert "total" in invoice.uncertain_fields


def test_invalid_decimal_and_boolean_rejected() -> None:
    """Verify non-numeric strings and booleans still fail strict schema validation."""
    with pytest.raises(ValidationError):
        ExtractedInvoice.model_validate({"subtotal": "not-a-number"})
    with pytest.raises(ValidationError):
        LineItem.model_validate({"amount": True})


def test_low_ocr_confidence_marks_uncertain_fields_and_manual_review() -> None:
    """Verify low-OCR extraction succeeds while setting uncertain_fields and review flag."""

    class StaticClient:
        def extract_structured(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "invoice_number": "INV-2026-1005",
                "invoice_date": None,
                "supplier_name": "Northstar Hardware Ltd",
                "customer_name": "Care Guide",
                "subtotal": "200,00",
                "tax": "20.00",
                "total": "220.00",
            }

    extractor = InvoiceExtractor(
        llm_client=StaticClient(),
        config=ExtractorConfig(low_ocr_confidence_threshold=60.0),
    )
    results = extractor.extract("Subietat 200,00", ocr_confidence=46.05)
    assert len(results) == 1
    invoice = results[0]
    assert invoice.subtotal == Decimal("200.00")
    assert invoice.invoice_date is None
    assert "subtotal" in invoice.uncertain_fields
    assert "invoice_date" in invoice.uncertain_fields

    report = InvoiceValidator().validate(invoice, ocr_confidence=46.05)
    assert report.needs_manual_review is True


def test_503_retry_and_fallback_model_succeeds(caplog: LogCaptureFixture) -> None:
    """Verify primary 503 exhaustion falls back to fallback_model_name and logs model used."""

    class FallbackTestClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def extract_structured(
            self,
            *,
            model_name: str,
            **kwargs: Any,
        ) -> dict[str, Any]:
            self.calls.append(model_name)
            if model_name == "primary-model":
                raise TransientLLMError("LLM API HTTP 503: UNAVAILABLE")
            return {"invoice_number": "INV-FALLBACK-OK", "total": "100.00"}

    client = FallbackTestClient()
    extractor = InvoiceExtractor(
        llm_client=client,
        config=ExtractorConfig(
            model_name="primary-model",
            fallback_model_name="fallback-model",
            max_retries=2,
            backoff_min_seconds=0.0,
            backoff_max_seconds=0.0,
        ),
    )

    with caplog.at_level(logging.INFO, logger="ai_engine.extractor"):
        results = extractor.extract("Invoice INV-FALLBACK-OK Total 100.00")

    assert len(results) == 1
    assert results[0].invoice_number == "INV-FALLBACK-OK"
    assert client.calls == ["primary-model", "primary-model", "fallback-model"]
    assert any(getattr(record, "model_name", None) == "fallback-model" for record in caplog.records)


def test_both_primary_and_fallback_exhausted_raises_extraction_error() -> None:
    """Verify ExtractionError is raised when both primary and fallback models fail with 503."""

    class Always503Client:
        def __init__(self) -> None:
            self.calls = 0

        def extract_structured(self, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            raise TransientLLMError("LLM API HTTP 503: UNAVAILABLE")

    client = Always503Client()
    extractor = InvoiceExtractor(
        llm_client=client,
        config=ExtractorConfig(
            model_name="primary-model",
            fallback_model_name="fallback-model",
            max_retries=2,
            backoff_min_seconds=0.0,
            backoff_max_seconds=0.0,
        ),
    )

    with pytest.raises(ExtractionError):
        extractor.extract("Invoice text")
    assert client.calls == 4
