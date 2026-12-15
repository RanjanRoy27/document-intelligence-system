"""Environment-backed application configuration."""

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    database_url: str
    gemini_api_key: str | None
    gemini_model: str
    gemini_timeout_seconds: float
    worker_poll_seconds: float
    upload_dir: str
    max_file_size_bytes: int


def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://docsys:docsys-local-only@localhost:5432/docsys",
        ),
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
        gemini_timeout_seconds=float(os.getenv("GEMINI_TIMEOUT_SECONDS", "120")),
        worker_poll_seconds=float(os.getenv("WORKER_POLL_SECONDS", "2")),
        upload_dir=os.getenv("UPLOAD_DIR", "./uploads"),
        max_file_size_bytes=int(os.getenv("MAX_FILE_SIZE_BYTES", "26214400")),
    )


settings = get_settings()
