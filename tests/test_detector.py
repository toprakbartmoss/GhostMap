"""Tests for GhostCVPipeline image persistence error handling."""

import asyncio
from unittest.mock import AsyncMock

import httpx

from app.schemas import MapillaryImage
from app.ml.detector import GhostCVPipeline


def test_process_and_persist_images_skips_corrupt_image():
    # 200 response whose body is not a decodable image
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"not-an-image"))
    image = MapillaryImage(
        id="img-1",
        lat=41.0082,
        lon=28.9784,
        compass_angle=90.0,
        thumb_1024_url="https://example.test/img-1.jpg",
    )
    session = AsyncMock()

    async def _run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await GhostCVPipeline().process_and_persist_images(session, [image], client=client)

    assert asyncio.run(_run()) == (0, 0)
    session.execute.assert_not_called()
    session.commit.assert_not_called()
