"""Structured invoice and line-item LLM extraction service."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from ai_engine.prompts import EXTRACTION_SYSTEM_PROMPT, build_extraction_user_prompt
from ai_engine.schemas import ExtractedInvoice
from document_pipeline.exceptions import DocumentProcessingError

logger = logging.getLogger(__name__)


class TransientLLMError(DocumentProcessingError):
    """Retryable error raised on transient LLM API failures or rate limits."""


class ExtractionError(DocumentProcessingError):
    """Non-retryable error raised when structured extraction fails validation."""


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

    model_name: str = "gemini-2.5-flash"
    temperature: float = 0.0
    timeout_seconds: float = 30.0
    max_retries: int = 3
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

    def extract(self, document_text: str) -> list[ExtractedInvoice]:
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
            invoice = self._extract_chunk_with_retry(
                chunk,
                chunk_index=index,
                total_chunks=total_chunks,
            )
            results.append(invoice)
        return results

    def _extract_chunk_with_retry(
        self,
        chunk: str,
        *,
        chunk_index: int,
        total_chunks: int,
    ) -> ExtractedInvoice:
        """Execute structured extraction for one chunk with exponential backoff."""
        user_prompt = build_extraction_user_prompt(
            chunk,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
        )
        retrying = Retrying(
            retry=retry_if_exception_type((TimeoutError, ConnectionError, TransientLLMError)),
            wait=wait_exponential(multiplier=1, min=1, max=10),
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
                        model_name=self._config.model_name,
                        temperature=self._config.temperature,
                        timeout_seconds=self._config.timeout_seconds,
                    )
                    return _coerce_invoice(raw_output)
        except ValidationError as exc:
            raise ExtractionError(
                f"LLM output failed ExtractedInvoice schema validation: {exc}"
            ) from exc
        except (TimeoutError, ConnectionError, TransientLLMError) as exc:
            logger.error(
                "Transient LLM failure exhausted retries",
                extra={"chunk_index": chunk_index, "total_chunks": total_chunks},
            )
            raise ExtractionError(
                f"LLM extraction failed after {self._config.max_retries} attempts: {exc}"
            ) from exc

        raise ExtractionError("Unexpected termination of retry loop.")
