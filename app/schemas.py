"""Shared Pydantic v2 schemas across API, ingestion, CV, and spatial modules."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class BoundingBox(BaseModel):
    """Geographic bounding box in WGS84 degrees."""

    south: float = Field(..., ge=-90.0, le=90.0)
    west: float = Field(..., ge=-180.0, le=180.0)
    north: float = Field(..., ge=-90.0, le=90.0)
    east: float = Field(..., ge=-180.0, le=180.0)


class ScanRequest(BaseModel):
    """Request payload for triggering or checking a spatial area scan."""

    lat: float = Field(..., ge=-90.0, le=90.0, description="Center latitude (WGS84)")
    lon: float = Field(..., ge=-180.0, le=180.0, description="Center longitude (WGS84)")
    radius: float = Field(
        default=500.0,
        ge=50.0,
        le=5000.0,
        description="Search radius in meters (50 - 5000)",
    )


class ScanResponse(BaseModel):
    """Response from POST /scan indicating cache hit or background job dispatch."""

    status: Literal["cached", "queued", "in_progress"]
    job_id: str | None = None
    total_cells: int
    cached_cells: int
    missing_cells: int
    message: str


class ScanStatusResponse(BaseModel):
    """Response from GET /status/{job_id} describing Celery task status."""

    job_id: str
    state: str
    stage: str | None = None
    progress: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None


class MapillaryImage(BaseModel):
    """Metadata for a single Mapillary street-level image."""

    id: str
    thumb_1024_url: str
    lat: float
    lon: float
    compass_angle: float | None = None


class CameraDetection(BaseModel):
    """Single CCTV/dome camera detection produced by CV inference."""

    camera_type: str = "cctv"
    confidence: float = Field(..., ge=0.0, le=1.0)
    bbox: tuple[float, float, float, float] | None = None


class CVImageResult(BaseModel):
    """Combined two-stage CV inference output for one street-level image."""

    image_id: str
    lat: float
    lon: float
    compass_angle: float | None = None
    person_count: int = 0
    vehicle_count: int = 0
    cameras: list[CameraDetection] = Field(default_factory=list)


class OSMIngestionResult(BaseModel):
    """Summary counts of records upserted from Overpass API."""

    segments_upserted: int = 0
    pois_upserted: int = 0
    cameras_upserted: int = 0
    mapillary_cameras: int = 0
    street_lights: int = 0


class GeoJSONFeature(BaseModel):
    """Standard GeoJSON Feature object."""

    type: Literal["Feature"] = "Feature"
    id: int | str | None = None
    geometry: dict[str, Any]
    properties: dict[str, Any]


class GeoJSONFeatureCollection(BaseModel):
    """Standard GeoJSON FeatureCollection with optional GhostMap metadata."""

    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[GeoJSONFeature] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class HealthResponse(BaseModel):
    """Health and capability status response."""

    status: str
    mapillary_enabled: bool
    cctv_model_loaded: bool


class SettingsResponse(BaseModel):
    """Current user-editable settings (the token itself is never returned)."""

    mapillary_enabled: bool
    mapillary_token_hint: str | None = None
    language: Literal["en", "tr"] = "en"


class LanguageRequest(BaseModel):
    """Request payload for PUT /settings/language."""

    language: Literal["en", "tr"]


class CacheResponse(BaseModel):
    """Freshness of the database cache for a requested circle (GET /cache)."""

    total_cells: int
    valid_cells: int
    scanned_at: datetime | None = None
    expires_at: datetime | None = None
    ttl_hours: int


class MapillaryTokenRequest(BaseModel):
    """Request payload for PUT /settings/mapillary; an empty token removes the saved one."""

    model_config = ConfigDict(str_strip_whitespace=True)

    # No whitespace, quotes, '#', '$' or backslashes: the value is written unquoted into .env.
    token: str = Field(..., max_length=512, pattern=r"^[^\s\"'#$\\]*$")


class MapillaryTokenResponse(SettingsResponse):
    """Result of saving the Mapillary token."""

    validated: bool | None = None
    message: str
