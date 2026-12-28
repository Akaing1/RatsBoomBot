from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from web.admin.auth import CSRF_SESSION_KEY
from web.channel.auth import CHANNEL_USER_ID_KEY
from web.channel.routers import youtube


@pytest.fixture
def dashboard(monkeypatch):
    app = FastAPI()
    app.include_router(youtube.router)
    service = SimpleNamespace(set_youtube_discovery=AsyncMock(), recheck_youtube=AsyncMock())
    monkeypatch.setattr(youtube, "get_bot", lambda: SimpleNamespace(services=SimpleNamespace(live_chat=service)))

    @app.middleware("http")
    async def session(request, call_next):
        request.scope["session"] = {CHANNEL_USER_ID_KEY: "owner", CSRF_SESSION_KEY: "token"}
        request.state.channel_access = request.headers.get("x-test-moderator")
        return await call_next(request)

    with TestClient(app, follow_redirects=False) as client:
        yield client, service


@pytest.mark.parametrize("action", ["check", "enable", "disable"])
def test_discovery_form(dashboard, action):
    client, service = dashboard
    data = dict(action=action, csrf_token="token", channel_id="linked", broadcaster_id="other")
    response = client.post("/channel/youtube/discovery", data=data)
    assert response.status_code == 303 and "youtube_result=success" in response.headers["location"]
    if action == "check":
        service.recheck_youtube.assert_awaited_once_with("owner", expected_channel_id="linked")
    else:
        service.set_youtube_discovery.assert_awaited_once_with("owner", action == "enable", expected_channel_id="linked")


def test_discovery_form_rejects_csrf_and_reports_cooldown(dashboard):
    client, service = dashboard
    data = dict(action="check", csrf_token="wrong", channel_id="linked")
    assert client.post("/channel/youtube/discovery", data=data).status_code == 403
    denied = client.post("/channel/youtube/discovery", data={**data, "csrf_token": "token"}, headers={"x-test-moderator": "true"})
    assert "youtube_result=error" in denied.headers["location"]
    service.recheck_youtube.assert_not_awaited()
    service.recheck_youtube.side_effect = ValueError("Cooldown")
    response = client.post("/channel/youtube/discovery", data={**data, "csrf_token": "token"})
    assert "youtube_result=error" in response.headers["location"] and "Cooldown" in response.headers["location"]


def test_discovery_settings_visibility():
    template = Environment(loader=FileSystemLoader("web/templates"), autoescape=True).get_template("shared/youtube_settings.html")
    def render(**changes):
        return template.render(settings_notebook=True, youtube_chat={"connected": True, **changes})
    assert "/channel/youtube/discovery" not in render()
    assert ">Linked</span>" in render(status="waiting")
    assert ">Receiving chat</span>" in render(status="live")
    assert "Enable independent checks" in render(discovery_available=True)
    assert "Check YouTube now" in render(discovery_available=True, independent=True)
    assert "Check YouTube now" not in render(discovery_available=True, independent=True, status="live")
