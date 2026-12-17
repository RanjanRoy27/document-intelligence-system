"""Environment-backed application configuration."""

from dataclasses import dataclass
import math
import os


@dataclass(frozen=True)
class Settings:
    database_url: str
    gemini_api_key: str | None
    gemini_model: str
    gemini_embedding_model: str
    gemini_timeout_seconds: float
    worker_poll_seconds: float
    ocr_low_confidence_threshold: float
    upload_dir: str
    max_file_size_bytes: int


def _ocr_low_confidence_threshold() -> float:
    value = os.getenv("OCR_LOW_CONFIDENCE_THRESHOLD", "60")
    try:
        threshold = float(value)
    except ValueError as exc:
        raise ValueError(
            "OCR_LOW_CONFIDENCE_THRESHOLD must be a number between 0 and 100"
        ) from exc
    if not math.isfinite(threshold) or not 0 <= threshold <= 100:
        raise ValueError(
            "OCR_LOW_CONFIDENCE_THRESHOLD must be a number between 0 and 100"
        )
    return threshold


def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://docsys:docsys-local-only@localhost:5432/docsys",
        ),
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
        gemini_embedding_model=os.getenv(
            "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"
        ),
        gemini_timeout_seconds=float(os.getenv("GEMINI_TIMEOUT_SECONDS", "120")),
        worker_poll_seconds=float(os.getenv("WORKER_POLL_SECONDS", "2")),
        ocr_low_confidence_threshold=_ocr_low_confidence_threshold(),
        upload_dir=os.getenv("UPLOAD_DIR", "./uploads"),
        max_file_size_bytes=int(os.getenv("MAX_FILE_SIZE_BYTES", "26214400")),
    )


settings = get_settings()
