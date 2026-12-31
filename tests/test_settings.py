"""Tests for the .env helpers and the /settings endpoints (Mapillary token)."""

import httpx
import pytest

from app.api import main as api_main
from app.config import current_mapillary_token, set_env_value, settings

LOCAL = {"Host": "127.0.0.1:8000"}
TOKEN = "MLY|123456|abcdef0123456789"


@pytest.fixture
def env_dir(tmp_path, monkeypatch):
    """Run inside an empty temp dir (so .env is a throwaway) and isolate the in-process settings."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MAPILLARY_TOKEN", raising=False)
    monkeypatch.delenv("UI_LANGUAGE", raising=False)
    monkeypatch.setattr(settings, "mapillary_token", "")
    return tmp_path


def _validator(monkeypatch, result):
    async def fake(token, client=None):
        return result

    monkeypatch.setattr(api_main, "validate_mapillary_token", fake)


def test_set_env_value_adds_updates_removes_and_preserves_other_lines(env_dir):
    env = env_dir / ".env"
    env.write_text("# comment\nA=1\nMAPILLARY_TOKEN=\n\nB=2\n", encoding="utf-8")

    set_env_value("MAPILLARY_TOKEN", "abc")
    assert env.read_text(encoding="utf-8") == "# comment\nA=1\nMAPILLARY_TOKEN=abc\n\nB=2\n"

    set_env_value("NEW_KEY", "x")
    assert env.read_text(encoding="utf-8").endswith("B=2\nNEW_KEY=x\n")

    set_env_value("MAPILLARY_TOKEN", None)
    assert env.read_text(encoding="utf-8") == "# comment\nA=1\n\nB=2\nNEW_KEY=x\n"


def test_set_env_value_creates_file_and_rejects_newlines(env_dir):
    set_env_value("K", "v")
    assert (env_dir / ".env").read_text(encoding="utf-8") == "K=v\n"
    with pytest.raises(ValueError):
        set_env_value("K", "a\nB=2")


def test_current_mapillary_token_follows_env_file(env_dir):
    assert current_mapillary_token() == ""
    (env_dir / ".env").write_text("MAPILLARY_TOKEN=  tok123  \n", encoding="utf-8")
    assert current_mapillary_token() == "tok123"
    set_env_value("MAPILLARY_TOKEN", None)
    assert current_mapillary_token() == ""


def test_get_settings_masks_token(api_client, env_dir):
    (env_dir / ".env").write_text(f"MAPILLARY_TOKEN={TOKEN}\n", encoding="utf-8")
    resp = api_client.get("/settings")
    assert resp.status_code == 200
    assert resp.json() == {
        "mapillary_enabled": True,
        "mapillary_token_hint": "…" + TOKEN[-4:],
        "language": "en",
    }
    assert TOKEN not in resp.text
    assert api_client.get("/health").json()["mapillary_enabled"] is True


def test_put_valid_token_saves_it(api_client, env_dir, monkeypatch):
    _validator(monkeypatch, True)
    resp = api_client.put("/settings/mapillary", json={"token": f"  {TOKEN} "}, headers=LOCAL)
    assert resp.status_code == 200
    body = resp.json()
    assert body["validated"] is True
    assert body["mapillary_enabled"] is True
    assert body["mapillary_token_hint"] == "…" + TOKEN[-4:]
    assert TOKEN not in resp.text
    assert (env_dir / ".env").read_text(encoding="utf-8") == f"MAPILLARY_TOKEN={TOKEN}\n"
    assert settings.mapillary_token == TOKEN


def test_put_invalid_token_returns_400_and_keeps_file(api_client, env_dir, monkeypatch):
    (env_dir / ".env").write_text("MAPILLARY_TOKEN=old\n", encoding="utf-8")
    _validator(monkeypatch, False)
    resp = api_client.put("/settings/mapillary", json={"token": "bad"}, headers=LOCAL)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Invalid Mapillary token."
    assert (env_dir / ".env").read_text(encoding="utf-8") == "MAPILLARY_TOKEN=old\n"


def test_put_unverifiable_token_is_saved_with_validated_false(api_client, env_dir, monkeypatch):
    _validator(monkeypatch, None)
    resp = api_client.put("/settings/mapillary", json={"token": TOKEN}, headers=LOCAL)
    assert resp.status_code == 200
    assert resp.json()["validated"] is False
    assert (env_dir / ".env").read_text(encoding="utf-8") == f"MAPILLARY_TOKEN={TOKEN}\n"


def test_put_empty_token_clears_it(api_client, env_dir):
    (env_dir / ".env").write_text(f"A=1\nMAPILLARY_TOKEN={TOKEN}\n", encoding="utf-8")
    resp = api_client.put("/settings/mapillary", json={"token": "  "}, headers=LOCAL)
    assert resp.status_code == 200
    assert resp.json()["mapillary_enabled"] is False
    assert resp.json()["mapillary_token_hint"] is None
    assert (env_dir / ".env").read_text(encoding="utf-8") == "A=1\n"


def test_put_rejects_unsafe_token_characters(api_client, env_dir):
    resp = api_client.put("/settings/mapillary", json={"token": "a b#c"}, headers=LOCAL)
    assert resp.status_code == 422
    assert not (env_dir / ".env").exists()


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "127.0.0.1:8000", "Origin": "https://evil.example"},
        {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:9999"},
        {"Host": "evil.example:8000"},
        {"Host": "testserver"},
    ],
)
def test_put_rejects_foreign_origin_and_host(api_client, env_dir, monkeypatch, headers):
    _validator(monkeypatch, True)
    resp = api_client.put("/settings/mapillary", json={"token": TOKEN}, headers=headers)
    assert resp.status_code == 403
    assert not (env_dir / ".env").exists()


def test_put_accepts_same_origin(api_client, env_dir, monkeypatch):
    _validator(monkeypatch, True)
    headers = {**LOCAL, "Origin": "http://localhost:8000"}
    assert api_client.put("/settings/mapillary", json={"token": TOKEN}, headers=headers).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"data": []}, True),
        (401, {}, False),
        (400, {"error": {"type": "OAuthException", "code": 190}}, False),
        (500, {}, None),
    ],
)
async def test_validate_mapillary_token_interprets_responses(status, body, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "OAuth tok"
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await api_main.validate_mapillary_token("tok", client) is expected


@pytest.mark.asyncio
async def test_validate_mapillary_token_network_error_is_unverifiable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await api_main.validate_mapillary_token("tok", client) is None
