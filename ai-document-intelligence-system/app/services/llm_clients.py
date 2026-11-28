"""Injectable LLM and embedding clients wrapping Gemini/OpenAI HTTP APIs."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from typing import TYPE_CHECKING, Any, Protocol

import httpx

from ai_engine.extractor import ExtractionError, LLMClientProtocol, TransientLLMError
from app.core.logging import sanitize_error_message

if TYPE_CHECKING:
    from ai_engine.schemas import ExtractedInvoice
    from app.core.config import Settings

logger = logging.getLogger(__name__)

_PLACEHOLDER_MARKERS: tuple[str, ...] = ("paste-your-", "your-api-key", "changeme")
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _raise_for_llm_http_error(provider: str, response: httpx.Response) -> None:
    """Translate HTTP error responses into sanitized transient or permanent LLM errors."""
    safe_detail = sanitize_error_message(response.text, max_length=300)
    if response.status_code in (429, 500, 502, 503, 504):
        raise TransientLLMError(f"{provider} HTTP {response.status_code}: {safe_detail}")
    if response.status_code >= 400:
        raise ExtractionError(f"{provider} HTTP {response.status_code}: {safe_detail}")


def is_usable_api_key(raw_value: str | None) -> bool:
    """Return True if an API key is populated and not a template placeholder."""
    if not raw_value:
        return False
    cleaned = raw_value.strip().lower()
    return bool(cleaned) and not any(marker in cleaned for marker in _PLACEHOLDER_MARKERS)


class EmbeddingProvider(Protocol):
    """Async interface for text-to-vector embedding generators."""

    async def embed_text(self, text: str) -> list[float]:
        """Generate a normalized dense vector for the supplied text."""


class DeterministicHashEmbeddingClient:
    """Offline feature-hashing embedding client for local testing and fallback."""

    def __init__(self, dimensions: int = 768) -> None:
        """Configure target embedding vector length."""
        self._dimensions = dimensions

    async def embed_text(self, text: str) -> list[float]:
        """Hash unigrams and bigrams into a unit-normalized dense float vector."""
        vec = [0.0] * self._dimensions
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            return vec

        grams = list(tokens) + [f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)]
        for gram in grams:
            digest = hashlib.sha256(gram.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            return vec
        return [v / norm for v in vec]


class GeminiEmbeddingClient:
    """Async REST client for Gemini text embedding generation."""

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-embedding-001",
        dimensions: int = 768,
        timeout_seconds: float = 15.0,
    ) -> None:
        """Configure Gemini embedding endpoint credentials and model."""
        self._api_key = api_key
        self._model_name = model_name
        self._dimensions = dimensions
        self._timeout = timeout_seconds

    async def embed_text(self, text: str) -> list[float]:
        """Request an embedding vector from Gemini embedContent API."""
        snippet = text.strip()[:8000]
        if not snippet:
            return [0.0] * self._dimensions

        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self._model_name}:embedContent"
        )
        headers = {"x-goog-api-key": self._api_key}
        payload = {
            "model": f"models/{self._model_name}",
            "content": {"parts": [{"text": snippet}]},
            "outputDimensionality": self._dimensions,
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.RequestError as exc:
            raise TransientLLMError(
                f"Network error contacting Gemini embedding API: {sanitize_error_message(exc)}"
            ) from exc

        if response.status_code >= 400:
            safe_detail = sanitize_error_message(response.text, max_length=300)
            raise TransientLLMError(f"Embedding API HTTP {response.status_code}: {safe_detail}")
        data: dict[str, Any] = response.json()
        values = data.get("embedding", {}).get("values")
        if not isinstance(values, list):
            raise ExtractionError("Unexpected embedding payload returned by Gemini API.")
        vec = [float(v) for v in values[: self._dimensions]]
        if len(vec) < self._dimensions:
            vec.extend([0.0] * (self._dimensions - len(vec)))
        return vec


class FallbackEmbeddingProvider:
    """Resilient wrapper falling back to deterministic embeddings on remote API error."""

    def __init__(self, primary: EmbeddingProvider, fallback: EmbeddingProvider) -> None:
        """Store primary remote provider and deterministic fallback provider."""
        self._primary = primary
        self._fallback = fallback

    async def embed_text(self, text: str) -> list[float]:
        """Try primary embedding provider, falling back with warning log on failure."""
        try:
            return await self._primary.embed_text(text)
        except Exception as exc:
            logger.warning(
                "Primary embedding provider failed; using deterministic fallback",
                extra={"error": sanitize_error_message(exc)},
            )
            return await self._fallback.embed_text(text)


class GeminiHTTPXClient:
    """Synchronous httpx client conforming to ai_engine.extractor.LLMClientProtocol."""

    def __init__(self, api_key: str) -> None:
        """Store Gemini API key."""
        self._api_key = api_key

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[ExtractedInvoice],
        model_name: str,
        temperature: float,
        timeout_seconds: float,
    ) -> str:
        """Call Gemini generateContent endpoint and return raw JSON text."""
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent"
        )
        headers = {"x-goog-api-key": self._api_key}
        schema_json = json.dumps(response_schema.model_json_schema())
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {"role": "user", "parts": [{"text": f"{user_prompt}\nSchema:\n{schema_json}"}]}
            ],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                response = client.post(url, json=payload, headers=headers)
        except httpx.RequestError as exc:
            raise TransientLLMError(
                f"Network error contacting Gemini: {sanitize_error_message(exc)}"
            ) from exc

        if response.status_code >= 400:
            _raise_for_llm_http_error("Gemini", response)

        body: dict[str, Any] = response.json()
        return str(body["candidates"][0]["content"]["parts"][0]["text"])


class OpenAIHTTPXClient:
    """Synchronous httpx client for OpenAI structured JSON extraction."""

    def __init__(self, api_key: str) -> None:
        """Store OpenAI API key."""
        self._api_key = api_key

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[ExtractedInvoice],
        model_name: str,
        temperature: float,
        timeout_seconds: float,
    ) -> str:
        """Call OpenAI Chat Completions with json_object response format."""
        schema_json = json.dumps(response_schema.model_json_schema())
        payload = {
            "model": model_name,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": f"{system_prompt}\nJSON Schema:\n{schema_json}"},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                response = client.post(
                    "https://api.openai.com/v1/chat/completions",
                    json=payload,
                    headers=headers,
                )
        except httpx.RequestError as exc:
            raise TransientLLMError(
                f"Network error contacting OpenAI: {sanitize_error_message(exc)}"
            ) from exc

        if response.status_code >= 400:
            _raise_for_llm_http_error("OpenAI", response)

        body: dict[str, Any] = response.json()
        return str(body["choices"][0]["message"]["content"])


def build_llm_client(settings: Settings) -> LLMClientProtocol | None:
    """Construct the configured LLM client or return None if no API key is set."""
    if is_usable_api_key(settings.gemini_api_key) and settings.gemini_api_key:
        return GeminiHTTPXClient(settings.gemini_api_key.strip())
    if is_usable_api_key(settings.openai_api_key) and settings.openai_api_key:
        return OpenAIHTTPXClient(settings.openai_api_key.strip())
    return None


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Construct resilient GeminiEmbeddingClient when configured, else deterministic fallback."""
    fallback = DeterministicHashEmbeddingClient(dimensions=settings.embedding_dimension)
    if is_usable_api_key(settings.gemini_api_key) and settings.gemini_api_key:
        primary = GeminiEmbeddingClient(
            api_key=settings.gemini_api_key.strip(),
            model_name=settings.embedding_model_name,
            dimensions=settings.embedding_dimension,
        )
        return FallbackEmbeddingProvider(primary=primary, fallback=fallback)
    return fallback
