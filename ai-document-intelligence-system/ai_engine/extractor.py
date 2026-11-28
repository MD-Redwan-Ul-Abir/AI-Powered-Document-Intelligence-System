"""Structured invoice and line-item LLM extraction service."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from ai_engine.prompts import EXTRACTION_SYSTEM_PROMPT, build_extraction_user_prompt
from ai_engine.schemas import ExtractedInvoice
from document_pipeline.exceptions import DocumentProcessingError

logger = logging.getLogger(__name__)

_KEY_INVOICE_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "subtotal",
    "tax",
    "total",
)


class TransientLLMError(DocumentProcessingError):
    """Retryable error raised on transient LLM API failures or rate limits."""


class ExtractionError(DocumentProcessingError):
    """Non-retryable error raised when structured extraction fails validation."""


class TransientExtractionError(ExtractionError, TransientLLMError):
    """Retryable ExtractionError raised after transient primary/fallback LLM exhaustion."""


class LLMClientProtocol(Protocol):
    """Dependency-injectable interface for structured LLM extraction clients."""

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[ExtractedInvoice],
        model_name: str,
        temperature: float,
        timeout_seconds: float,
    ) -> ExtractedInvoice | dict[str, Any] | str:
        """Invoke the underlying LLM and return structured output."""


class ExtractorConfig(BaseModel):
    """Immutable configuration for InvoiceExtractor."""

    model_config = ConfigDict(frozen=True)

    model_name: str = "gemini-4-hydrogen"
    fallback_model_name: str | None = "gemini-3.5-flash-lite"
    temperature: float = 0.0
    timeout_seconds: float = 30.0
    max_retries: int = 5
    backoff_min_seconds: float = 1.0
    backoff_max_seconds: float = 16.0
    low_ocr_confidence_threshold: float = 60.0
    max_chunk_chars: int = 12_000
    chunk_overlap_chars: int = 400


def chunk_text(text: str, *, max_chars: int, overlap_chars: int = 0) -> list[str]:
    """Split text into bounded chunks, preferring newline boundaries."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    text_len = len(cleaned)
    safe_overlap = min(overlap_chars, max_chars // 4)

    while start < text_len:
        end = min(start + max_chars, text_len)
        if end < text_len:
            newline_pos = cleaned.rfind("\n", start + (max_chars // 2), end)
            if newline_pos != -1:
                end = newline_pos

        segment = cleaned[start:end].strip()
        if segment:
            chunks.append(segment)

        if end >= text_len:
            break
        start = max(end - safe_overlap, start + 1)

    return chunks


def _coerce_invoice(raw_output: ExtractedInvoice | dict[str, Any] | str) -> ExtractedInvoice:
    """Validate and coerce LLM output into an ExtractedInvoice model."""
    if isinstance(raw_output, ExtractedInvoice):
        return raw_output
    if isinstance(raw_output, str):
        return ExtractedInvoice.model_validate_json(raw_output)
    return ExtractedInvoice.model_validate(raw_output)


def _apply_low_ocr_uncertainty(
    invoice: ExtractedInvoice,
    *,
    ocr_confidence: float | None,
    threshold: float,
) -> ExtractedInvoice:
    """Mark key fields in uncertain_fields when extraction came from low-confidence OCR."""
    if ocr_confidence is None or ocr_confidence >= threshold:
        return invoice

    flagged = list(invoice.uncertain_fields)
    for field_name in _KEY_INVOICE_FIELDS:
        if field_name not in flagged:
            flagged.append(field_name)
    return invoice.model_copy(update={"uncertain_fields": flagged})


class InvoiceExtractor:
    """Stateless, dependency-injectable invoice extraction orchestrator."""

    def __init__(
        self,
        llm_client: LLMClientProtocol,
        config: ExtractorConfig | None = None,
    ) -> None:
        """Initialize with an injectable LLM client and optional ExtractorConfig."""
        self._llm_client = llm_client
        self._config = config or ExtractorConfig()

    def extract(
        self,
        document_text: str,
        *,
        ocr_confidence: float | None = None,
    ) -> list[ExtractedInvoice]:
        """Chunk document text safely and extract structured invoices per segment."""
        chunks = chunk_text(
            document_text,
            max_chars=self._config.max_chunk_chars,
            overlap_chars=self._config.chunk_overlap_chars,
        )
        if not chunks:
            return []

        results: list[ExtractedInvoice] = []
        total_chunks = len(chunks)
        for index, chunk in enumerate(chunks, start=1):
            invoice = self._extract_chunk_with_fallback(
                chunk,
                chunk_index=index,
                total_chunks=total_chunks,
            )
            results.append(
                _apply_low_ocr_uncertainty(
                    invoice,
                    ocr_confidence=ocr_confidence,
                    threshold=self._config.low_ocr_confidence_threshold,
                )
            )
        return results

    def _extract_chunk_with_fallback(
        self,
        chunk: str,
        *,
        chunk_index: int,
        total_chunks: int,
    ) -> ExtractedInvoice:
        """Try primary model with backoff, then optional fallback model on transient errors."""
        user_prompt = build_extraction_user_prompt(
            chunk,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
        )
        try:
            return self._invoke_model_with_retry(
                user_prompt,
                model_name=self._config.model_name,
                chunk_index=chunk_index,
                total_chunks=total_chunks,
            )
        except (TimeoutError, ConnectionError, TransientLLMError) as primary_exc:
            fallback = self._config.fallback_model_name
            if not fallback or fallback == self._config.model_name:
                raise TransientExtractionError(
                    f"LLM extraction failed after {self._config.max_retries} attempts: "
                    f"{primary_exc}"
                ) from primary_exc

            logger.warning(
                "Primary model exhausted retries; switching to fallback model",
                extra={
                    "primary_model": self._config.model_name,
                    "fallback_model": fallback,
                    "chunk_index": chunk_index,
                },
            )
            try:
                return self._invoke_model_with_retry(
                    user_prompt,
                    model_name=fallback,
                    chunk_index=chunk_index,
                    total_chunks=total_chunks,
                )
            except (TimeoutError, ConnectionError, TransientLLMError) as fallback_exc:
                raise TransientExtractionError(
                    f"LLM extraction failed on primary ('{self._config.model_name}') and "
                    f"fallback ('{fallback}'): {fallback_exc}"
                ) from fallback_exc

    def _invoke_model_with_retry(
        self,
        user_prompt: str,
        *,
        model_name: str,
        chunk_index: int,
        total_chunks: int,
    ) -> ExtractedInvoice:
        """Invoke a specific model with exponential backoff and jitter."""
        retrying = Retrying(
            retry=retry_if_exception_type((TimeoutError, ConnectionError, TransientLLMError)),
            wait=wait_random_exponential(
                multiplier=1,
                min=self._config.backoff_min_seconds,
                max=self._config.backoff_max_seconds,
            ),
            stop=stop_after_attempt(self._config.max_retries),
            reraise=True,
        )

        try:
            for attempt in retrying:
                with attempt:
                    raw_output = self._llm_client.extract_structured(
                        system_prompt=EXTRACTION_SYSTEM_PROMPT,
                        user_prompt=user_prompt,
                        response_schema=ExtractedInvoice,
                        model_name=model_name,
                        temperature=self._config.temperature,
                        timeout_seconds=self._config.timeout_seconds,
                    )
                    invoice = _coerce_invoice(raw_output)
                    logger.info(
                        "LLM extraction succeeded",
                        extra={
                            "model_name": model_name,
                            "chunk_index": chunk_index,
                            "total_chunks": total_chunks,
                        },
                    )
                    return invoice
        except ValidationError as exc:
            raise ExtractionError(
                f"LLM output failed ExtractedInvoice schema validation: {exc}"
            ) from exc

        raise ExtractionError("Unexpected termination of retry loop.")
