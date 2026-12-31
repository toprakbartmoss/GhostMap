"""SQLAlchemy 2.0 + GeoAlchemy2 ORM models matching docker/postgis/init.sql."""

from datetime import datetime
from typing import Any

from geoalchemy2 import Geometry
from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, SmallInteger, String, false, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for GhostMap ORM models."""


class ScannedCell(Base):
    """Cached Uber H3 hexagon cell index."""

    __tablename__ = "scanned_cells"

    h3_index: Mapped[str] = mapped_column(String(20), primary_key=True)
    resolution: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=10)
    last_scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )
    mapillary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())


class StreetSegment(Base):
    """Topologically split OSM street segment for scoring and pgRouting."""

    __tablename__ = "street_segments"

    way_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    highway_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    lit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    target: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    geom: Mapped[Any] = mapped_column(
        Geometry(geometry_type="LINESTRING", srid=4326, spatial_index=True),
        nullable=False,
    )


class POI(Base):
    """Point of Interest extracted from OpenStreetMap."""

    __tablename__ = "pois"

    osm_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    geom: Mapped[Any] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True),
        nullable=False,
    )


class DetectedCamera(Base):
    """Surveillance camera from OSM tags or Mapillary CV detection."""

    __tablename__ = "detected_cameras"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    camera_type: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    geom: Mapped[Any] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True),
        nullable=False,
    )


class StreetLight(Base):
    """Street light reported by Mapillary map features."""

    __tablename__ = "street_lights"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    geom: Mapped[Any] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True),
        nullable=False,
    )


class SegmentScore(Base):
    """Computed activity, surveillance, and ghost blind-spot scores per street segment."""

    __tablename__ = "segment_scores"

    way_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("street_segments.way_id", ondelete="CASCADE"),
        primary_key=True,
    )
    surveillance_score: Mapped[float] = mapped_column(Float, nullable=False)
    activity_score: Mapped[float] = mapped_column(Float, nullable=False)
    ghost_score: Mapped[float] = mapped_column(Float, nullable=False)
    confidence_level: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class CVObservation(Base):
    """In-memory CV crowd/vehicle observation tied to a street-level image coordinate."""

    __tablename__ = "cv_observations"

    image_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    person_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vehicle_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    camera_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    compass_angle: Mapped[float | None] = mapped_column(Float, nullable=True)
    geom: Mapped[Any] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True),
        nullable=False,
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
