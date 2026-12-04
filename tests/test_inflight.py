"""Tests for Redis-backed in-flight scan tracking (requires the local Redis instance)."""

import uuid

import pytest
import redis

from app.workers import inflight


@pytest.fixture
def cells():
    """Unique cell ids so tests never collide with real in-flight claims; cleaned up afterwards."""
    ids = [f"test-{uuid.uuid4().hex}" for _ in range(3)]
    yield ids
    inflight.release_cells(ids)


@pytest.fixture(autouse=True)
def _require_redis():
    try:
        inflight._get_client().ping()
    except redis.exceptions.RedisError:
        pytest.skip("Redis not available")


def test_claim_cells_is_exclusive_and_releasable(cells):
    claimed, existing = inflight.claim_cells(cells[:2], "job-a")
    assert claimed == cells[:2]
    assert existing is None

    claimed, existing = inflight.claim_cells(cells, "job-b")
    assert claimed == cells[2:]
    assert existing == "job-a"

    inflight.release_cells(cells)
    claimed, existing = inflight.claim_cells(cells, "job-c")
    assert claimed == cells
    assert existing is None


def test_register_job_and_job_exists():
    job_id = f"test-{uuid.uuid4().hex}"
    assert inflight.job_exists(job_id) is False
    try:
        inflight.register_job(job_id)
        assert inflight.job_exists(job_id) is True
    finally:
        inflight._get_client().delete(f"{inflight.JOB_KEY_PREFIX}{job_id}")
