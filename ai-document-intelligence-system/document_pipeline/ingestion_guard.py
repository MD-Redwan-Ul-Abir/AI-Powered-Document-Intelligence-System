"""Magic-byte MIME validation, SHA-256 hashing, and corrupted-file isolation."""

from __future__ import annotations

import hashlib
import logging
import zipfile
from enum import StrEnum
from pathlib import Path  # noqa: TC003

from pydantic import BaseModel, ConfigDict

from document_pipeline.exceptions import (
    CorruptedFileError,
    DocumentProcessingError,
    UnsupportedFormatError,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_FILE_SIZE_BYTES = 250 * 1024 * 1024  # 250 MB
_HASH_CHUNK_SIZE_BYTES = 65_536
_HEADER_READ_BYTES = 32
_TEXT_PROBE_BYTES = 4096
_MAX_XLSX_ZIP_ENTRIES = 10_000
_MAX_XLSX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024  # 512 MB
_MAX_XLSX_COMPRESSION_RATIO = 100


class DocumentFormat(StrEnum):
    """Supported document formats detected by file signature."""

    PDF = "pdf"
    JPEG = "jpeg"
    PNG = "png"
    TIFF = "tiff"
    XLSX = "xlsx"
    XLS = "xls"
    CSV = "csv"


_MIME_BY_FORMAT: dict[DocumentFormat, str] = {
    DocumentFormat.PDF: "application/pdf",
    DocumentFormat.JPEG: "image/jpeg",
    DocumentFormat.PNG: "image/png",
    DocumentFormat.TIFF: "image/tiff",
    DocumentFormat.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    DocumentFormat.XLS: "application/vnd.ms-excel",
    DocumentFormat.CSV: "text/csv",
}

_EXPECTED_FORMAT_BY_EXTENSION: dict[str, DocumentFormat] = {
    ".pdf": DocumentFormat.PDF,
    ".jpg": DocumentFormat.JPEG,
    ".jpeg": DocumentFormat.JPEG,
    ".png": DocumentFormat.PNG,
    ".tif": DocumentFormat.TIFF,
    ".tiff": DocumentFormat.TIFF,
    ".xlsx": DocumentFormat.XLSX,
    ".xls": DocumentFormat.XLS,
    ".csv": DocumentFormat.CSV,
}


class IngestedFileMetadata(BaseModel):
    """Immutable metadata produced after validating an ingested file."""

    model_config = ConfigDict(frozen=True)

    file_path: Path
    file_name: str
    file_size_bytes: int
    sha256_hash: str
    detected_format: DocumentFormat
    mime_type: str


def _validate_path_and_size(file_path: Path, max_size_bytes: int) -> int:
    """Verify the file exists, is non-empty, and does not exceed max_size_bytes."""
    if not file_path.exists() or not file_path.is_file():
        raise CorruptedFileError(f"File does not exist: {file_path}", file_path=str(file_path))

    file_size = file_path.stat().st_size
    if file_size == 0:
        raise CorruptedFileError(f"File is empty: {file_path}", file_path=str(file_path))

    if file_size > max_size_bytes:
        raise DocumentProcessingError(
            f"File size ({file_size} bytes) exceeds limit ({max_size_bytes} bytes).",
            file_path=str(file_path),
        )
    return file_size


def _is_valid_xlsx_zip(file_path: Path) -> bool:
    """Verify XLSX ZIP structure and guard against decompression bombs."""
    try:
        with zipfile.ZipFile(file_path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_XLSX_ZIP_ENTRIES:
                raise CorruptedFileError(
                    f"XLSX archive has too many entries ({len(infos)} > {_MAX_XLSX_ZIP_ENTRIES}).",
                    file_path=str(file_path),
                )
            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                if info.file_size > _MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise CorruptedFileError(
                        "XLSX archive entry exceeds maximum uncompressed size limit.",
                        file_path=str(file_path),
                    )
                total_uncompressed += info.file_size
                total_compressed += max(0, info.compress_size)
                if total_uncompressed > _MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise CorruptedFileError(
                        "XLSX archive uncompressed size exceeds limit (possible zip bomb).",
                        file_path=str(file_path),
                    )
            if total_uncompressed > 10 * 1024 * 1024 and (
                total_compressed == 0
                or (total_uncompressed / total_compressed) > _MAX_XLSX_COMPRESSION_RATIO
            ):
                raise CorruptedFileError(
                    "XLSX archive compression ratio exceeds safe limits (possible zip bomb).",
                    file_path=str(file_path),
                )
            names = {info.filename for info in infos}
            return "[Content_Types].xml" in names and any(name.startswith("xl/") for name in names)
    except (zipfile.BadZipFile, OSError):
        return False


def _is_valid_csv_text(file_path: Path) -> bool:
    """Verify that a candidate CSV file contains decodable text without binary NUL bytes."""
    with file_path.open("rb") as handle:
        sample = handle.read(_TEXT_PROBE_BYTES)

    if b"\x00" in sample:
        return False

    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            sample.decode(encoding)
            return True
        except UnicodeDecodeError:
            continue
    return False


def _detect_format_from_bytes(file_path: Path, header: bytes) -> DocumentFormat:
    """Inspect magic bytes and container structure to determine actual file format."""
    if header.startswith(b"%PDF-"):
        return DocumentFormat.PDF
    if header.startswith(b"\xff\xd8\xff"):
        return DocumentFormat.JPEG
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return DocumentFormat.PNG
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return DocumentFormat.TIFF
    if header.startswith(b"PK\x03\x04"):
        if _is_valid_xlsx_zip(file_path):
            return DocumentFormat.XLSX
        raise CorruptedFileError(
            f"ZIP container is corrupted or not a valid XLSX workbook: {file_path}",
            file_path=str(file_path),
        )
    if header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return DocumentFormat.XLS

    ext = file_path.suffix.lower()
    if ext == ".csv":
        if _is_valid_csv_text(file_path):
            return DocumentFormat.CSV
        raise CorruptedFileError(
            f"CSV file contains binary or undecodable content: {file_path}",
            file_path=str(file_path),
        )

    if ext in _EXPECTED_FORMAT_BY_EXTENSION:
        raise CorruptedFileError(
            f"File header does not match expected {ext} signature: {file_path}",
            file_path=str(file_path),
        )

    raise UnsupportedFormatError(
        f"Unsupported or unrecognized file signature for: {file_path}",
        file_path=str(file_path),
    )


def _compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest using bounded chunked reads."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_SIZE_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def validate_ingested_file(
    file_path: Path,
    max_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> IngestedFileMetadata:
    """Validate file integrity, detect format by magic bytes, and compute SHA-256."""
    resolved_path = file_path.resolve()
    file_size = _validate_path_and_size(resolved_path, max_size_bytes)

    try:
        with resolved_path.open("rb") as handle:
            header = handle.read(_HEADER_READ_BYTES)
    except OSError as exc:
        raise CorruptedFileError(
            f"Unable to read file header: {resolved_path}",
            file_path=str(resolved_path),
        ) from exc

    detected_format = _detect_format_from_bytes(resolved_path, header)
    sha256_hash = _compute_sha256(resolved_path)

    logger.info(
        "Validated ingested file",
        extra={
            "file_name": resolved_path.name,
            "file_size_bytes": file_size,
            "detected_format": detected_format.value,
            "sha256_prefix": sha256_hash[:12],
        },
    )

    return IngestedFileMetadata(
        file_path=resolved_path,
        file_name=resolved_path.name,
        file_size_bytes=file_size,
        sha256_hash=sha256_hash,
        detected_format=detected_format,
        mime_type=_MIME_BY_FORMAT[detected_format],
    )
