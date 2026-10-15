import json

import httpx
import pytest
from PlayerokAPI import Account
from PlayerokAPI.exceptions import NetworkError, RateLimitError, ServerError, TokenError

from shopbot.playerok.http import install_playerok_trace
from shopbot.playerok.login import PlayerokLogin


@pytest.fixture
async def login_transport(monkeypatch):
    clients = []

    def wire(login, handler):
        def account(user_agent, proxy):
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            clients.append(client)
            install_playerok_trace(client, context="login")
            return Account(client=client, retries=0)

        monkeypatch.setattr(login, "_account", account)

    yield wire
    for client in clients:
        await client.aclose()


async def test_email_login_and_cookie_session_use_installed_sdk(login_transport):
    requests = []

    def handler(request):
        requests.append((request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/send-otp"):
            return httpx.Response(200, json={})
        return httpx.Response(
            200, json={}, headers={"set-cookie": "token=fake-session; Path=/; Secure"}
        )

    login = PlayerokLogin()
    login_transport(login, handler)
    await login.send_code(123, " owner@example.com ", transport="bff")
    result = await login.confirm_code("owner@example.com", "000123")
    assert result.token == "fake-session" and result.second_factor_session is None
    assert requests == [
        ("/rest-api/public/auth/send-otp", {"email": "owner@example.com"}),
        ("/rest-api/public/auth/confirm-otp", {"email": "owner@example.com", "otpCode": "000123"}),
    ]
    assert "fake-session" not in repr(result)


async def test_two_factor_login_uses_session_returned_by_otp(login_transport):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if request.url.path.endswith("/confirm-otp"):
            return httpx.Response(
                200,
                json={
                    "requiresTwoFactor": True,
                    "secondFactorSession": {"token": "private-challenge"},
                },
            )
        assert request.url.path.endswith("/confirm-second-factor")
        return httpx.Response(200, json={"token": "private-session"})

    login = PlayerokLogin()
    login_transport(login, handler)
    first = await login.confirm_code("owner@example.com", "123456")
    assert first.token is None and first.second_factor_session == "private-challenge"
    assert "private-challenge" not in repr(first)
    result = await login.confirm_second_factor(first.second_factor_session, "000001")
    assert result.token == "private-session"
    assert requests[-1] == {"token": "private-challenge", "totpCode": "000001"}
    assert "private-session" not in repr(result)


async def test_email_resend_limit_covers_mode_switches_and_is_per_owner(
    login_transport, monkeypatch
):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content)["email"])
        return httpx.Response(200, json={})

    login = PlayerokLogin()
    login_transport(login, handler)
    now = [100.0]
    monkeypatch.setattr("shopbot.playerok.login.time.monotonic", lambda: now[0])
    await login.send_code(123, "first@example.com", transport="bff")
    with pytest.raises(ValueError, match="60 сек"):
        await login.send_code(123, "second@example.com", transport="bff")
    await login.send_code(456, "second@example.com", transport="bff")
    now[0] += 61
    await login.send_code(123, "first@example.com", transport="bff")
    assert requests == ["first@example.com", "second@example.com", "first@example.com"]


async def test_email_timeout_does_not_repeat_code_send(login_transport):
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.ReadTimeout("private-error", request=request)

    login = PlayerokLogin()
    login_transport(login, handler)
    with pytest.raises(NetworkError):
        await login.send_code(123, "owner@example.com", transport="bff")
    with pytest.raises(ValueError, match="сек"):
        await login.send_code(123, "owner@example.com", transport="bff")
    assert len(requests) == 1


async def test_server_rate_limit_delays_new_email_requests(login_transport, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            429, json={"message": "private-server-error"}, headers={"retry-after": "180"}
        )

    login = PlayerokLogin()
    login_transport(login, handler)
    now = [100.0]
    monkeypatch.setattr("shopbot.playerok.login.time.monotonic", lambda: now[0])
    with pytest.raises(RateLimitError):
        await login.send_code(123, "owner@example.com", transport="bff")
    now[0] += 61
    with pytest.raises(ValueError, match="119 сек"):
        await login.send_code(123, "owner@example.com", transport="bff")
    assert len(requests) == 1


@pytest.mark.parametrize("email", ["", "username", "a@@example.com", "a b@example.com", "a@b"])
def test_login_rejects_invalid_email_without_echoing_it(email):
    with pytest.raises(ValueError):
        PlayerokLogin.validate_email(email)


@pytest.mark.parametrize("code", ["12345", "1234567", "12a456", "１２３４５６"])
def test_login_rejects_invalid_codes_without_echoing_them(code):
    with pytest.raises(ValueError) as error:
        PlayerokLogin.validate_code(code)
    assert code not in str(error.value)


@pytest.mark.parametrize(
    "auth,viewer,expected",
    [("off", "off", "graphql"), ("off", "on", "bff"), ("on", "on", "auth-http")],
)
async def test_login_follows_current_website_transport_and_pins_it_until_confirmation(
    login_transport, auth, viewer, expected
):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append((request.url.host, request.url.path, body))
        if request.url.path == "/rest-api/feature-flags":
            return httpx.Response(
                201,
                json={
                    "evaluationResults": {
                        "public-auth-http-migration": {"variantKey": auth},
                        "public-viewer-rest-migration": {"variantKey": viewer},
                    }
                },
            )
        if expected == "graphql":
            assert request.url.host == "playerok.com" and request.url.path == "/graphql"
            if body["operationName"] == "getEmailAuthCode":
                assert body["variables"] == {"email": "owner@example.com"}
                return httpx.Response(200, json={"data": {"getEmailAuthCode": None}})
            assert body["operationName"] == "checkEmailAuthCode"
            assert body["variables"] == {"input": {"email": "owner@example.com", "code": "000123"}}
            return httpx.Response(
                200,
                json={"data": {"checkEmailAuthCode": {"id": "seller"}}},
                headers={"set-cookie": "token=fake-session; Path=/; Secure"},
            )
        host = "sapi.playerok.com" if expected == "auth-http" else "bff.playerok.com"
        prefix = "/auth/v1/auth/" if expected == "auth-http" else "/rest-api/public/auth/"
        assert request.url.host == host and request.url.path.startswith(prefix)
        if request.url.path.endswith("send-otp"):
            assert body == {"email": "owner@example.com"}
            return httpx.Response(201, json={})
        assert body == {"email": "owner@example.com", "otpCode": "000123"}
        return httpx.Response(200, json={"token": "fake-session"})

    login = PlayerokLogin()
    login_transport(login, handler)
    mode = await login.send_code(123, "owner@example.com")
    assert mode == expected
    result = await login.confirm_code("owner@example.com", "000123", transport=mode)
    assert result.token == "fake-session" and len(requests) == 3


async def test_server_error_never_retries_email_on_another_transport(login_transport):
    requests = []

    def handler(request):
        requests.append(request.url)
        return httpx.Response(503, json={"message": "private-error"})

    login = PlayerokLogin()
    login_transport(login, handler)
    with pytest.raises(ServerError) as error:
        await login.send_code(123, "owner@example.com", transport="auth-http")
    assert len(requests) == 1 and requests[0].host == "sapi.playerok.com"
    assert error.value.login_transport == "auth-http"


async def test_graphql_profile_without_session_cookie_does_not_complete_login(login_transport):
    def handler(request):
        return httpx.Response(200, json={"data": {"checkEmailAuthCode": {"id": "seller"}}})

    login = PlayerokLogin()
    login_transport(login, handler)
    with pytest.raises(TokenError):
        await login.confirm_code("owner@example.com", "000123", transport="graphql")
