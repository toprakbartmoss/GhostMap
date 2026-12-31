-- Enable PostGIS and pgRouting extensions
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pgrouting;

-- 1. H3 Resolution 10 spatial cache registry
CREATE TABLE IF NOT EXISTS scanned_cells (
    h3_index VARCHAR(20) PRIMARY KEY,
    resolution SMALLINT NOT NULL DEFAULT 10,
    last_scanned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    mapillary BOOLEAN NOT NULL DEFAULT FALSE
);

-- Upgrade path for databases created before the column existed
ALTER TABLE scanned_cells ADD COLUMN IF NOT EXISTS mapillary BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_scanned_cells_last_scanned_at
    ON scanned_cells (last_scanned_at);

-- 2. Street segments graph (pgRouting-compatible source/target vertices)
CREATE TABLE IF NOT EXISTS street_segments (
    way_id BIGINT PRIMARY KEY,
    highway_type VARCHAR(64) NOT NULL,
    lit VARCHAR(32),
    source BIGINT,
    target BIGINT,
    geom GEOMETRY(LineString, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_street_segments_geom_gist
    ON street_segments USING GIST (geom);

CREATE INDEX IF NOT EXISTS idx_street_segments_geog_gist
    ON street_segments USING GIST ((geom::geography));

CREATE INDEX IF NOT EXISTS idx_street_segments_source
    ON street_segments (source);

CREATE INDEX IF NOT EXISTS idx_street_segments_target
    ON street_segments (target);

CREATE INDEX IF NOT EXISTS idx_street_segments_highway_type
    ON street_segments (highway_type);

-- 3. Points of Interest (POIs)
CREATE TABLE IF NOT EXISTS pois (
    osm_id BIGINT PRIMARY KEY,
    category VARCHAR(64) NOT NULL,
    weight DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    geom GEOMETRY(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pois_geom_gist
    ON pois USING GIST (geom);

CREATE INDEX IF NOT EXISTS idx_pois_geog_gist
    ON pois USING GIST ((geom::geography));

CREATE INDEX IF NOT EXISTS idx_pois_category
    ON pois (category);

-- 4. Surveillance cameras (OSM + Mapillary CV detections)
CREATE TABLE IF NOT EXISTS detected_cameras (
    id VARCHAR(128) PRIMARY KEY,
    source VARCHAR(32) NOT NULL,
    camera_type VARCHAR(64) NOT NULL,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    geom GEOMETRY(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_detected_cameras_geom_gist
    ON detected_cameras USING GIST (geom);

CREATE INDEX IF NOT EXISTS idx_detected_cameras_geog_gist
    ON detected_cameras USING GIST ((geom::geography));

CREATE INDEX IF NOT EXISTS idx_detected_cameras_source
    ON detected_cameras (source);

-- 5. Computed segment scores
CREATE TABLE IF NOT EXISTS segment_scores (
    way_id BIGINT PRIMARY KEY REFERENCES street_segments (way_id) ON DELETE CASCADE,
    surveillance_score DOUBLE PRECISION NOT NULL,
    activity_score DOUBLE PRECISION NOT NULL,
    ghost_score DOUBLE PRECISION NOT NULL,
    confidence_level DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. Street-level CV crowd observations
CREATE TABLE IF NOT EXISTS cv_observations (
    image_id VARCHAR(128) PRIMARY KEY,
    person_count INTEGER NOT NULL DEFAULT 0,
    vehicle_count INTEGER NOT NULL DEFAULT 0,
    camera_count INTEGER NOT NULL DEFAULT 0,
    compass_angle DOUBLE PRECISION,
    geom GEOMETRY(Point, 4326) NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_cv_observations_geom_gist
    ON cv_observations USING GIST (geom);

CREATE INDEX IF NOT EXISTS idx_cv_observations_geog_gist
    ON cv_observations USING GIST ((geom::geography));

-- 7. Street lights (Mapillary map features)
CREATE TABLE IF NOT EXISTS street_lights (
    id VARCHAR(128) PRIMARY KEY,
    geom GEOMETRY(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_street_lights_geom_gist
    ON street_lights USING GIST (geom);

CREATE INDEX IF NOT EXISTS idx_street_lights_geog_gist
    ON street_lights USING GIST ((geom::geography));
