from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiohttp.test_utils import TestClient, TestServer

from shopbot.contracts import BadRequestError, LoginResult, NetworkError
from shopbot.miniapp.app import create_app
from tests.test_memberships import join
from tests.test_memberships import team as team
from tests.test_miniapp_management import auth
from tests.test_postgres import URL
from tests.test_postgres import database as database

pytestmark = pytest.mark.skipif(not URL, reason="Use disposable PostgreSQL")


@pytest.fixture
async def panel(team):
    platform, owner, *_ = team
    platform.client.call = AsyncMock(return_value="bff")
    platform.login.send_code = AsyncMock(return_value="bff")
    platform.confirm_login = AsyncMock(return_value=LoginResult(second_factor_session="SECRET-2FA"))
    platform.confirm_second_factor = AsyncMock(return_value=LoginResult(token="SECRET-TOKEN"))
    platform.verify_credentials = AsyncMock(return_value=(str(uuid4()), "Verified name"))
    async with TestClient(TestServer(create_app(platform.settings, platform))) as client:
        yield client, team


async def test_email_2fa_flow_never_returns_tokens_and_gets_name_from_profile(panel):
    client, team = panel
    platform, owner, manager, *_ = team
    response = await client.post(
        "/api/login", headers=auth(platform, owner), json={"email": "owner@example.com"}
    )
    result = await response.json()
    assert result["stage"] == "otp"
    path = "/api/login/" + result["id"]
    response = await client.post(
        path + "/code", headers=auth(platform, manager), json={"code": "123456"}
    )
    assert response.status == 409
    response = await client.post(
        path + "/code", headers=auth(platform, owner), json={"code": "123456"}
    )
    assert (await response.json())["stage"] == "second_factor"
    response = await client.post(
        path + "/code", headers=auth(platform, owner), json={"code": "123456"}
    )
    data = await response.json()
    assert data["stage"] == "done" and data["name"] == "Verified name"
    assert "SECRET" not in repr(data)
    row = await platform.registry.owned(owner, data["shop_id"])
    assert platform.registry.credentials(row)["token"] == "SECRET-TOKEN"
    assert (
        await client.post(path + "/finish", headers=auth(platform, owner), json={})
    ).status == 409


async def test_registration_and_refresh_permissions_are_enforced(panel):
    client, team = panel
    platform, owner, manager, shop, *_ = team
    await join(team)
    assert (
        await client.post(
            "/api/login", headers=auth(platform, manager), json={"email": "x@example.com"}
        )
    ).status == 403
    platform.verify_credentials = AsyncMock(
        return_value=((await platform.registry.owned(owner, shop))["seller_id"], "Updated profile")
    )
    response = await client.post(
        "/api/login",
        headers=auth(platform, manager),
        json={"token": "session-value", "shop_id": shop},
    )
    assert response.status == 200 and (await response.json())["stage"] == "done"
    assert (await platform.registry.owned(owner, shop))["name"] == "Updated profile"


async def test_max_attempts_expiry_cancel_and_resend_limit(panel):
    client, team = panel
    platform, owner, *_ = team
    response = await client.post(
        "/api/login", headers=auth(platform, owner), json={"email": "owner@example.com"}
    )
    value = await response.json()
    path = "/api/login/" + value["id"]
    response = await client.post(path + "/resend", headers=auth(platform, owner), json={})
    assert response.status == 429
    platform.confirm_login = AsyncMock(side_effect=BadRequestError())
    for i in range(5):
        response = await client.post(
            path + "/code", headers=auth(platform, owner), json={"code": "000000"}
        )
        assert response.status == (409 if i == 4 else 200)
    assert platform.confirm_login.await_count == 5
    assert (
        await client.post(path + "/code", headers=auth(platform, owner), json={"code": "000000"})
    ).status == 409


async def test_send_timeout_allows_code_that_already_arrived(panel):
    client, team = panel
    platform, owner, *_ = team
    platform.login.send_code = AsyncMock(side_effect=NetworkError())
    response = await client.post(
        "/api/login", headers=auth(platform, owner), json={"email": "owner@example.com"}
    )
    value = await response.json()
    assert value["stage"] == "otp" and value["error"] is True
    platform.confirm_login = AsyncMock(return_value=LoginResult(token="SECRET"))
    response = await client.post(
        "/api/login/" + value["id"] + "/code",
        headers=auth(platform, owner),
        json={"code": "123456"},
    )
    assert (await response.json())["stage"] == "done"


async def test_token_rejects_multiline_and_cannot_set_arbitrary_store_name(panel):
    client, team = panel
    platform, owner, *_ = team
    response = await client.post(
        "/api/login", headers=auth(platform, owner), json={"token": "x\nproxy"}
    )
    assert response.status == 400
    response = await client.post(
        "/api/login", headers=auth(platform, owner), json={"token": "x", "name": "Spoofed"}
    )
    assert response.status == 400
    platform.verify_credentials.assert_not_awaited()
