"""External spatial data ingestion clients (Overpass OSM and Mapillary)."""

from app.ingestion.mapillary import fetch_mapillary_images_for_cells
from app.ingestion.osm import parse_overpass_payload
from app.ingestion.persist import persist_scan

__all__ = [
    "fetch_mapillary_images_for_cells",
    "parse_overpass_payload",
    "persist_scan",
]
