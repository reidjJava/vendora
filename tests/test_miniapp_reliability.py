"""Smoke tests for Mini App loading, immutable resources and restrictive CSP."""

import base64
import hashlib
import re
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from shopbot.config import Settings
from shopbot.miniapp.app import ASSET_VERSION, CSP, INDEX_HTML, create_app


def test_inline_recovery_assets_are_hashed_in_csp():
    assert "unsafe-inline" not in CSP
    assert "https://telegram.org" in CSP
    for tag in ("script", "style"):
        blocks = re.findall(rf"<{tag}>(.*?)</{tag}>", INDEX_HTML, re.DOTALL)
        assert len(blocks) == 1
        digest = base64.b64encode(hashlib.sha256(blocks[0].encode()).digest()).decode()
        assert f"'sha256-{digest}'" in CSP
    assert "Повторить загрузку" in INDEX_HTML
    assert "/assets/style.css?v=" + ASSET_VERSION in INDEX_HTML
    assert "/assets/app.js?v=" + ASSET_VERSION in INDEX_HTML
    assert "__ASSET_VERSION__" not in INDEX_HTML


@pytest.mark.asyncio
async def test_versioned_static_resources_and_fallback_are_served():
    settings = Settings(
        telegram_token="test:token",
        admin_ids=(123,),
        playerok_token="",
        inventory_key="",
        database_url="postgresql://example",
    )
    platform = SimpleNamespace(registry=SimpleNamespace())
    async with TestClient(TestServer(create_app(settings, platform))) as client:
        response = await client.get("/")
        assert response.status == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Content-Security-Policy"] == CSP
        html = await response.text()
        assert "boot-error" in html

        versioned = await client.get(f"/assets/style.css?v={ASSET_VERSION}")
        assert versioned.status == 200
        assert "immutable" in versioned.headers["Cache-Control"]
        css = await versioned.text()
        assert ":root" in css
        assert ".sidebar" in css

        retried = await client.get(f"/assets/style.css?v={ASSET_VERSION}&retry=123")
        assert retried.status == 200
        assert retried.headers["Cache-Control"] == "no-store"

        stale = await client.get("/assets/app.js?v=old")
        assert stale.status == 200
        assert "immutable" not in stale.headers["Cache-Control"]
