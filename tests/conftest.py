"""Shared pytest fixtures for GhostMap unit and API tests."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.db.session import get_db


@pytest.fixture
def mock_db_session() -> AsyncMock:
    """Provide an AsyncMock SQLAlchemy session."""
    return AsyncMock()


@pytest.fixture
def api_client(mock_db_session: AsyncMock):
    """FastAPI TestClient with `get_db` overridden by `mock_db_session`."""

    async def _override_get_db():
        yield mock_db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
