"""Application settings loaded from environment variables and .env files."""

from pathlib import Path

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
    scan_cache_ttl_hours: int = 168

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
