"""Application settings loaded from environment variables and .env files."""

import os
from pathlib import Path
import tempfile

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for GhostMap."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    postgres_user: str = "ghostmap"
    postgres_password: str = "ghostmap"
    postgres_db: str = "ghostmap"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    database_url: str = "postgresql+asyncpg://ghostmap:ghostmap@localhost:5432/ghostmap"

    # Redis & Celery
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"

    # External APIs
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    mapillary_token: str = ""
    mapillary_max_images_per_scan: int = 40

    # Spatial Caching
    h3_resolution: int = 10
    scan_cache_ttl_hours: int = 24

    # UI / API message language ("en" or "tr")
    ui_language: str = "en"

    # Computer Vision (RTX 3050 4GB VRAM)
    cctv_model_path: str = "models/cctv_detector.onnx"
    yolo_model_path: str = "yolo11n.pt"
    cv_confidence_threshold: float = 0.35
    cv_device: str = "auto"

    @property
    def mapillary_enabled(self) -> bool:
        """Return True when a non-empty Mapillary access token is configured."""
        return bool(self.mapillary_token and self.mapillary_token.strip())

    @property
    def cctv_model_exists(self) -> bool:
        """Return True when the custom ONNX CCTV model file exists on disk."""
        return Path(self.cctv_model_path).is_file()


settings = Settings()


def env_file_path() -> Path:
    """Return the .env file Settings reads (relative to the current working directory)."""
    return Path.cwd() / ".env"


def current_mapillary_token() -> str:
    """Return the Mapillary token as of now (re-reads .env/environment, so API and worker agree)."""
    return Settings().mapillary_token.strip()


def current_language() -> str:
    """Return the UI language as of now ("en" or "tr"; anything else falls back to "en")."""
    language = Settings().ui_language.strip().lower()
    return language if language in ("en", "tr") else "en"


def set_env_value(key: str, value: str | None) -> None:
    """Atomically set KEY=value in the .env file, or remove the line when value is empty/None."""
    if value and ("\n" in value or "\r" in value):
        raise ValueError("value must not contain newlines")
    path = env_file_path()
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    new_line = f"{key}={value}" if value else None
    out: list[str] = []
    replaced = False
    for line in lines:
        if line.split("=", 1)[0].strip() == key and "=" in line:
            if new_line is not None and not replaced:
                out.append(new_line)
            replaced = True
        else:
            out.append(line)
    if new_line is not None and not replaced:
        out.append(new_line)

    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out) + "\n" if out else "")
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
