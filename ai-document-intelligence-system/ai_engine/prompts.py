"""Versioned LLM system and structured extraction prompts."""

from __future__ import annotations

PROMPT_VERSION = "v1.0.0"

EXTRACTION_SYSTEM_PROMPT = (
    "You are a precision financial document extraction engine. "
    "Extract ONLY values that are explicitly present in the provided document text.\n"
    "Strict rules:\n"
    "1. If a field is missing, unreadable, or ambiguous, return null for that field.\n"
    "2. NEVER guess, infer, or calculate missing values (for example, do not compute "
    "subtotal + tax to fill total, and do not invent currency codes).\n"
    "3. Whenever a field is partially obscured, ambiguous, or has low confidence, "
    "add its exact field name to `uncertain_fields`.\n"
    "4. Output must strictly conform to the requested JSON schema."
)


def build_extraction_user_prompt(
    document_text: str,
    *,
    chunk_index: int = 1,
    total_chunks: int = 1,
) -> str:
    """Build a bounded user prompt for extracting invoice data from a text segment."""
    return (
        f"[Prompt Version: {PROMPT_VERSION} | Segment {chunk_index} of {total_chunks}]\n"
        "Extract the structured invoice fields from the document text below. "
        "Return null for any field not explicitly stated.\n\n"
        "--- DOCUMENT TEXT START ---\n"
        f"{document_text}\n"
        "--- DOCUMENT TEXT END ---"
    )
