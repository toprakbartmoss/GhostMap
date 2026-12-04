"""Redis-backed in-flight scan tracking to dedupe overlapping /scan requests per H3 cell."""

import redis

from app.config import settings
from app.workers.celery_app import celery_app

CELL_KEY_PREFIX = "ghostmap:inflight:"
JOB_KEY_PREFIX = "ghostmap:job:"
CELL_CLAIM_TTL_SECONDS = 1800

_client: redis.Redis | None = None


def _get_client() -> redis.Redis:
    """Return the lazily created module-level Redis client."""
    global _client
    if _client is None:
        _client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    return _client


def claim_cells(cells: list[str], job_id: str) -> tuple[list[str], str | None]:
    """Atomically claim each cell for `job_id`; return (claimed, job id holding the first unclaimed cell)."""
    if not cells:
        return [], None

    client = _get_client()
    pipe = client.pipeline()
    for cell in cells:
        pipe.set(f"{CELL_KEY_PREFIX}{cell}", job_id, nx=True, ex=CELL_CLAIM_TTL_SECONDS)
    results = pipe.execute()

    claimed = [cell for cell, ok in zip(cells, results) if ok]
    first_unclaimed = next((cell for cell, ok in zip(cells, results) if not ok), None)
    existing_job_id = client.get(f"{CELL_KEY_PREFIX}{first_unclaimed}") if first_unclaimed else None
    return claimed, existing_job_id


def release_cells(cells: list[str]) -> None:
    """Delete in-flight claims for the given cells."""
    if not cells:
        return
    _get_client().delete(*(f"{CELL_KEY_PREFIX}{cell}" for cell in cells))


def register_job(job_id: str) -> None:
    """Record that `job_id` was issued by this API so /status can tell it from unknown ids."""
    _get_client().set(f"{JOB_KEY_PREFIX}{job_id}", 1, ex=celery_app.conf.result_expires)


def job_exists(job_id: str) -> bool:
    """Return True when `job_id` was registered and has not expired."""
    return bool(_get_client().exists(f"{JOB_KEY_PREFIX}{job_id}"))
