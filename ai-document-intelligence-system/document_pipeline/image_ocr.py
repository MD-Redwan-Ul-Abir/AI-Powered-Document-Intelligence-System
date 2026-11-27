"""OpenCV image preprocessing and OCR extraction for JPG, PNG, and multi-frame TIFF."""

from __future__ import annotations

import io
import logging
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
import pytesseract  # type: ignore[import-untyped]
from PIL import Image, ImageSequence, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict

from document_pipeline.exceptions import CorruptedFileError, DocumentProcessingError

if TYPE_CHECKING:
    from pathlib import Path

    from numpy.typing import NDArray

logger = logging.getLogger(__name__)

_DEFAULT_MIN_WIDTH_PX = 1000
_DEFAULT_TESSERACT_CONFIG = "--oem 3 --psm 6"
_MAX_SCALE_FACTOR = 3.0
_MIN_DESKEW_ANGLE_DEG = 0.5
_MAX_DESKEW_ANGLE_DEG = 45.0
_MIN_FOREGROUND_PIXELS = 25


def _deskew_thresholded(thresholded: NDArray[Any]) -> NDArray[Any]:
    """Estimate text skew angle via minAreaRect and rotate back to horizontal."""
    coords = np.column_stack(np.where(thresholded < 128))
    if len(coords) < _MIN_FOREGROUND_PIXELS:
        return thresholded

    points_xy = coords[:, ::-1].astype(np.float32)
    rect = cv2.minAreaRect(points_xy)
    angle = float(rect[2])
    if angle > _MAX_DESKEW_ANGLE_DEG:
        angle -= 90.0
    elif angle < -_MAX_DESKEW_ANGLE_DEG:
        angle += 90.0

    if not (_MIN_DESKEW_ANGLE_DEG < abs(angle) <= _MAX_DESKEW_ANGLE_DEG):
        return thresholded

    height, width = thresholded.shape[:2]
    center = (width / 2.0, height / 2.0)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    return cv2.warpAffine(
        thresholded,
        matrix,
        (width, height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255,),
    )


class OCRResult(BaseModel):
    """Structured OCR output with normalized text and mean confidence score."""

    model_config = ConfigDict(frozen=True)

    text: str
    confidence: float
    frame_count: int


def _normalize_whitespace(raw_text: str) -> str:
    """Collapse redundant blank lines and trailing spaces while preserving line structure."""
    lines = [" ".join(line.split()) for line in raw_text.splitlines()]
    return "\n".join(line for line in lines if line)


class ImageOCRProcessor:
    """Stateless image preprocessor and Tesseract OCR runner."""

    def __init__(
        self,
        *,
        min_width_px: int = _DEFAULT_MIN_WIDTH_PX,
        tesseract_config: str = _DEFAULT_TESSERACT_CONFIG,
    ) -> None:
        """Configure preprocessing thresholds and Tesseract CLI flags."""
        self._min_width_px = min_width_px
        self._tesseract_config = tesseract_config

    def extract_text_from_image(self, image_path: Path) -> OCRResult:
        """Extract OCR text from JPG, PNG, or multi-frame TIFF files."""
        try:
            with Image.open(image_path) as pil_image:
                return self._process_pil_image(pil_image, source_label=str(image_path))
        except (UnidentifiedImageError, OSError) as exc:
            raise CorruptedFileError(
                f"Unable to decode image file: {image_path}",
                file_path=str(image_path),
            ) from exc

    def extract_text_from_bytes(self, image_bytes: bytes) -> OCRResult:
        """Extract OCR text from in-memory image bytes (e.g., rendered PDF pages)."""
        if not image_bytes:
            raise CorruptedFileError("Empty image bytes provided to OCR processor.")

        try:
            with Image.open(io.BytesIO(image_bytes)) as pil_image:
                return self._process_pil_image(pil_image, source_label="<memory>")
        except (UnidentifiedImageError, OSError) as exc:
            raise CorruptedFileError("Unable to decode in-memory image bytes.") from exc

    def _process_pil_image(self, pil_image: Image.Image, *, source_label: str) -> OCRResult:
        """Iterate safely across all frames, releasing buffers after each frame."""
        frame_texts: list[str] = []
        frame_confidences: list[float] = []
        frame_count = 0

        for frame in ImageSequence.Iterator(pil_image):
            frame_count += 1
            rgb_frame = frame.convert("RGB")
            np_frame = np.asarray(rgb_frame)
            rgb_frame.close()

            processed = self._preprocess_frame(np_frame)
            del np_frame

            text, confidence = self._run_tesseract(processed, source_label=source_label)
            del processed

            if text:
                frame_texts.append(text)
            frame_confidences.append(confidence)

        combined_text = "\n".join(frame_texts)
        mean_confidence = (
            round(sum(frame_confidences) / len(frame_confidences), 2) if frame_confidences else 0.0
        )

        logger.debug(
            "Completed image OCR",
            extra={
                "source": source_label,
                "frame_count": frame_count,
                "confidence": mean_confidence,
                "text_length": len(combined_text),
            },
        )
        return OCRResult(text=combined_text, confidence=mean_confidence, frame_count=frame_count)

    def _preprocess_frame(self, frame: NDArray[Any]) -> NDArray[Any]:
        """Apply grayscale conversion, upscaling, denoising, and adaptive thresholding."""
        gray: NDArray[Any] = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) if frame.ndim == 3 else frame

        height, width = gray.shape[:2]
        if 0 < width < self._min_width_px:
            scale = min(self._min_width_px / float(width), _MAX_SCALE_FACTOR)
            new_size = (int(width * scale), int(height * scale))
            gray = cv2.resize(gray, new_size, interpolation=cv2.INTER_CUBIC)

        denoised: NDArray[Any] = cv2.fastNlMeansDenoising(gray, h=10)
        del gray

        thresholded: NDArray[Any] = cv2.adaptiveThreshold(
            denoised,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            11,
        )
        del denoised
        deskewed = _deskew_thresholded(thresholded)
        del thresholded
        return deskewed

    def _run_tesseract(
        self,
        processed_frame: NDArray[Any],
        *,
        source_label: str,
    ) -> tuple[str, float]:
        """Run Tesseract OCR and compute mean word-level confidence."""
        try:
            data: dict[str, list[Any]] = pytesseract.image_to_data(
                processed_frame,
                config=self._tesseract_config,
                output_type=pytesseract.Output.DICT,
            )
            raw_text: str = pytesseract.image_to_string(
                processed_frame,
                config=self._tesseract_config,
            )
        except (pytesseract.TesseractError, OSError) as exc:
            raise DocumentProcessingError(
                f"Tesseract OCR execution failed for {source_label}: {exc}",
                file_path=source_label,
            ) from exc

        confidences = [float(conf) for conf in data.get("conf", []) if float(conf) >= 0.0]
        mean_conf = round(sum(confidences) / len(confidences), 2) if confidences else 0.0
        return _normalize_whitespace(raw_text), mean_conf
