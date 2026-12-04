"""Tests for Celery worker task helpers."""

from app.workers import tasks


def test_get_cv_pipeline_is_lazy_singleton(monkeypatch):
    class _StubPipeline:
        pass

    monkeypatch.setattr(tasks, "GhostCVPipeline", _StubPipeline)
    monkeypatch.setattr(tasks, "_cv_pipeline", None)

    first = tasks._get_cv_pipeline()
    second = tasks._get_cv_pipeline()

    assert isinstance(first, _StubPipeline)
    assert first is second
