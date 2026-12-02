"""External spatial data ingestion clients (Overpass OSM and Mapillary)."""

from app.ingestion.mapillary import fetch_mapillary_images_for_cells
from app.ingestion.osm import ingest_osm_for_bbox, parse_overpass_payload

__all__ = [
    "fetch_mapillary_images_for_cells",
    "ingest_osm_for_bbox",
    "parse_overpass_payload",
]
