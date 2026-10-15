"""Login and tenant regression scenarios migrated from the retired Telegram UI."""

import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiohttp.test_utils import TestClient, TestServer
from cryptography.fernet import Fernet, InvalidToken

from shopbot.config import Settings
from shopbot.contracts import BadRequestError, LoginResult, NetworkError, ServerError
from shopbot.control import ControlPlatform
from shopbot.miniapp.app import create_app
from tests.miniapp_support import signed
from tests.test_postgres import database as database

URL = os.getenv("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="Use disposable PostgreSQL")


def panel_headers(platform, actor):
    return {"Authorization": "tma " + signed(actor, token=platform.settings.telegram_token)}


async def begin_login(console, email, shop=None):
    platform, client, owner, *_ = console
    payload = {"email": email}
    if shop is not None:
        payload["shop_id"] = shop
    response = await client.post("/api/login", headers=panel_headers(platform, owner), json=payload)
    assert response.status == 200
    return await response.json()


@pytest.fixture
async def email_console(database, monkeypatch):
    owner = int(uuid4().hex[:12], 16)
    settings = Settings(
        "98765:test-token",
        (owner,),
        "",
        Fernet.generate_key().decode(),
        database_url=URL,
        registration_open=True,
    )
    platform = ControlPlatform(database, settings)
    calls = []
    platform.client.call = AsyncMock(return_value="bff")

    async def send_code(actor, email, **options):
        calls.append(("send", actor, email))
        return options["transport"]

    async def confirm_code(actor, email, code, **options):
        calls.append(("confirm", actor, email, code))
        return LoginResult(token="session:" + email)

    async def verify_credentials(token, **options):
        return f"{owner}:{token}", "Verified seller"

    monkeypatch.setattr(platform.login, "send_code", send_code)
    monkeypatch.setattr(platform, "confirm_login", confirm_code)
    monkeypatch.setattr(platform, "verify_credentials", verify_credentials)
    app = create_app(settings, platform)
    flows = next(
        route.handler.__self__
        for route in app.router.routes()
        if route.method == "POST" and route.resource.canonical == "/api/login"
    )
    async with TestClient(TestServer(app)) as client:
        try:
            yield platform, client, owner, calls, flows
        finally:
            await platform.close()


async def test_miniapp_multishop_selection_and_foreign_requests(email_console):
    platform, client, owner, _, _ = email_console
    first = await platform.registry.create(owner, "First", "live", str(uuid4()), {"token": "first"})
    third = await platform.registry.create(owner, "Third", "live", str(uuid4()), {"token": "third"})
    foreign = await platform.registry.create(
        owner + 1, "Foreign", "live", str(uuid4()), {"token": "foreign"}
    )
    response = await client.post(
        f"/api/shops/{first}/select", headers=panel_headers(platform, owner)
    )
    assert response.status == 200
    session = await (
        await client.get("/api/session", headers=panel_headers(platform, owner))
    ).json()
    assert session["selected_shop"] == first
    response = await client.post(
        f"/api/shops/{first}/products",
        json={"name": "First only", "kind": "account"},
        headers=panel_headers(platform, owner),
    )
    assert response.status == 201
    assert await (await platform.service_for(owner, third)).store.products() == []
    assert (
        await client.get(
            f"/api/shops/{first}/products",
            headers=panel_headers(platform, owner + 1),
        )
    ).status == 403
    assert (await platform.registry.selected(owner + 1))["id"] == foreign


async def test_email_onboarding_connects_store_without_browser_token(email_console):
    platform, client, owner, calls, flows = email_console
    state = await begin_login(email_console, "owner@example.com")
    assert state["stage"] == "otp"
    response = await client.post(
        "/api/login/" + state["id"] + "/code",
        headers=panel_headers(platform, owner),
        json={"code": "000123"},
    )
    result = await response.json()
    assert result["stage"] == "done"
    assert (await platform.registry.owned(owner, result["shop_id"]))["name"] == "Verified seller"
    assert (await (await platform.service_for(owner, result["shop_id"])).store.products()) == []
    assert owner not in flows.sessions


async def test_token_input_accepts_one_line_and_uses_server_connection_options(email_console):
    platform, client, owner, _, _ = email_console
    for token in ("token\nproxy", "token\nUser-Agent"):
        response = await client.post(
            "/api/login",
            headers=panel_headers(platform, owner),
            json={"token": token},
        )
        assert response.status == 400
    response = await client.post(
        "/api/login",
        headers=panel_headers(platform, owner),
        json={"token": "valid-token"},
    )
    assert response.status == 200
    row = await platform.registry.owned(owner, (await response.json())["shop_id"])
    credentials = platform.registry.credentials(row)
    assert credentials["token"] == "valid-token"
    assert credentials["proxy"] == platform.settings.proxy
    assert credentials["user_agent"] == platform.settings.user_agent


async def test_token_refresh_preserves_existing_shop_connection_options(email_console, monkeypatch):
    platform, client, owner, _, _ = email_console
    seller = str(uuid4())
    shop = await platform.registry.create(
        owner,
        "Existing",
        "live",
        seller,
        {
            "token": "old",
            "user_agent": "saved-agent",
            "proxy": "http://127.0.0.1:8080",
        },
    )
    verify = AsyncMock(return_value=(seller, "Updated"))
    monkeypatch.setattr(platform, "verify_credentials", verify)
    response = await client.post(
        "/api/login",
        headers=panel_headers(platform, owner),
        json={"token": "new", "shop_id": shop},
    )
    assert (await response.json())["stage"] == "done"
    verify.assert_awaited_once_with(
        owner_id=owner,
        token="new",
        user_agent="saved-agent",
        proxy="http://127.0.0.1:8080",
    )
    row = await platform.registry.owned(owner, shop)
    assert platform.registry.credentials(row)["token"] == "new"


async def test_email_two_factor_challenge_is_encrypted_and_scoped_to_owner(
    email_console, monkeypatch
):
    platform, client, owner, _, flows = email_console
    monkeypatch.setattr(
        platform,
        "confirm_login",
        AsyncMock(return_value=LoginResult(second_factor_session="private-challenge")),
    )
    second = AsyncMock(return_value=LoginResult(token="private-2fa-token"))
    monkeypatch.setattr(platform, "confirm_second_factor", second)
    state = await begin_login(email_console, "owner@example.com")
    path = "/api/login/" + state["id"] + "/code"
    response = await client.post(
        path, headers=panel_headers(platform, owner), json={"code": "123456"}
    )
    assert (await response.json())["stage"] == "second_factor"
    cipher = flows.sessions[owner].cipher
    assert platform.vault.scoped(owner).decrypt(cipher) == "private-challenge"
    with pytest.raises(InvalidToken):
        platform.vault.scoped(owner + 1).decrypt(cipher)
    assert (
        await client.post(path, headers=panel_headers(platform, owner + 1), json={"code": "000001"})
    ).status == 409
    second.assert_not_awaited()
    response = await client.post(
        path, headers=panel_headers(platform, owner), json={"code": "000001"}
    )
    result = await response.json()
    assert result["stage"] == "done" and "private-" not in repr(result)
    assert owner not in flows.sessions


async def test_email_login_retries_verification_without_reusing_consumed_otp(
    email_console, monkeypatch, caplog
):
    platform, client, owner, calls, flows = email_console
    verify = AsyncMock(side_effect=[NetworkError("private-error"), (str(uuid4()), "Verified")])
    monkeypatch.setattr(platform, "verify_credentials", verify)
    state = await begin_login(email_console, "owner@example.com")
    path = "/api/login/" + state["id"]
    response = await client.post(
        path + "/code", headers=panel_headers(platform, owner), json={"code": "123456"}
    )
    assert (await response.json())["stage"] == "ready"
    assert (
        platform.vault.scoped(owner).decrypt(flows.sessions[owner].cipher)
        == "session:owner@example.com"
    )
    response = await client.post(path + "/finish", headers=panel_headers(platform, owner), json={})
    assert (await response.json())["stage"] == "done"
    assert len([row for row in calls if row[0] == "confirm"]) == 1
    assert verify.await_count == 2 and "private-error" not in caplog.text


async def test_email_request_timeout_still_allows_a_code_that_arrived(email_console, monkeypatch):
    platform, client, owner, _, _ = email_console
    monkeypatch.setattr(
        platform.login, "send_code", AsyncMock(side_effect=NetworkError("private-error"))
    )
    state = await begin_login(email_console, "owner@example.com")
    assert state["stage"] == "otp" and state["error"] is True
    response = await client.post(
        "/api/login/" + state["id"] + "/code",
        headers=panel_headers(platform, owner),
        json={"code": "123456"},
    )
    assert (await response.json())["stage"] == "done"


async def test_email_transport_is_pinned_across_resend_and_confirmation(email_console, monkeypatch):
    platform, client, owner, _, flows = email_console
    platform.client.call = AsyncMock(return_value="graphql")
    send = AsyncMock(return_value="graphql")
    confirm = AsyncMock(return_value=LoginResult(token="pinned-token"))
    monkeypatch.setattr(platform.login, "send_code", send)
    monkeypatch.setattr(platform, "confirm_login", confirm)
    state = await begin_login(email_console, "owner@example.com")
    path = "/api/login/" + state["id"]
    flows.sessions[owner].next_send = 0
    assert (
        await client.post(path + "/resend", headers=panel_headers(platform, owner), json={})
    ).status == 200
    response = await client.post(
        path + "/code", headers=panel_headers(platform, owner), json={"code": "123456"}
    )
    assert (await response.json())["stage"] == "done"
    assert all(call.kwargs["transport"] == "graphql" for call in send.await_args_list)
    assert confirm.await_args.kwargs["transport"] == "graphql"


async def test_email_server_error_preserves_route_for_a_delivered_code(
    email_console, monkeypatch, caplog
):
    platform, client, owner, _, _ = email_console
    error = ServerError("private-server-error")
    error.login_transport = "graphql"
    monkeypatch.setattr(platform.login, "send_code", AsyncMock(side_effect=error))
    confirm = AsyncMock(return_value=LoginResult(token="private-token"))
    monkeypatch.setattr(platform, "confirm_login", confirm)
    state = await begin_login(email_console, "owner@example.com")
    assert state["stage"] == "otp" and "private-" not in repr(state)
    response = await client.post(
        "/api/login/" + state["id"] + "/code",
        headers=panel_headers(platform, owner),
        json={"code": "123456"},
    )
    assert (await response.json())["stage"] == "done"
    assert confirm.await_args.kwargs["transport"] == "graphql"
    assert "private-server-error" not in caplog.text


@pytest.mark.parametrize("expired", [False, True])
async def test_email_login_expiry_and_attempt_limit_clear_pending_secrets(
    email_console, monkeypatch, caplog, expired
):
    platform, client, owner, _, flows = email_console
    confirm = AsyncMock(side_effect=BadRequestError("private-code-error"))
    monkeypatch.setattr(platform, "confirm_login", confirm)
    state = await begin_login(email_console, "owner@example.com")
    path = "/api/login/" + state["id"] + "/code"
    if expired:
        flows.sessions[owner].expires = 0
    for _ in range(1 if expired else 5):
        response = await client.post(
            path, headers=panel_headers(platform, owner), json={"code": "123456"}
        )
    assert response.status == 409
    assert confirm.await_count == (0 if expired else 5)
    assert owner not in flows.sessions and await platform.registry.shops(owner) == []
    assert "private-code-error" not in caplog.text


async def test_cancelled_login_does_not_accept_old_resend_request(email_console):
    platform, client, owner, calls, flows = email_console
    state = await begin_login(email_console, "owner@example.com")
    path = "/api/login/" + state["id"]
    assert (await client.delete(path, headers=panel_headers(platform, owner))).status == 200
    assert (
        await client.post(path + "/resend", headers=panel_headers(platform, owner), json={})
    ).status == 409
    assert len([row for row in calls if row[0] == "send"]) == 1
    assert owner not in flows.sessions


async def test_email_reconnect_cannot_replace_store_with_another_seller(email_console):
    platform, client, owner, _, _ = email_console
    shop = await platform.registry.create(
        owner, "Original", "live", str(uuid4()), {"token": "original"}
    )
    before = (await platform.registry.owned(owner, shop))["credentials_cipher"]
    state = await begin_login(email_console, "other@example.com", shop)
    response = await client.post(
        "/api/login/" + state["id"] + "/code",
        headers=panel_headers(platform, owner),
        json={"code": "123456"},
    )
    assert response.status == 400
    assert (await platform.registry.owned(owner, shop))["credentials_cipher"] == before


async def test_reconnect_updates_name_from_profile_and_preserves_products(
    email_console, monkeypatch
):
    platform, client, owner, _, _ = email_console
    seller = str(uuid4())
    shop = await platform.registry.create(owner, "Original", "live", seller, {"token": "old"})
    service = await platform.service_for(owner, shop)
    product = await service.store.create_product("Existing product", "account", owner)
    monkeypatch.setattr(
        platform, "verify_credentials", AsyncMock(return_value=(seller, "RenamedUser"))
    )
    state = await begin_login(email_console, "owner@example.com", shop)
    response = await client.post(
        "/api/login/" + state["id"] + "/code",
        headers=panel_headers(platform, owner),
        json={"code": "123456"},
    )
    assert (await response.json())["stage"] == "done"
    assert (await platform.registry.owned(owner, shop))["name"] == "RenamedUser"
    assert (await service.store.product(product))["name"] == "Existing product"
