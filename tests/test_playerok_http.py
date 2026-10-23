import asyncio
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from shopbot.playerok.http import install_playerok_trace


async def test_debug_logs_request_and_response_metadata_without_secrets(caplog):
    caplog.set_level(logging.DEBUG, logger="shopbot.playerok.http")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={"private-response": "response-secret"},
            headers={"set-cookie": "token=cookie-secret; Path=/"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=30) as client:
        install_playerok_trace(client, context="marketplace", store_id=3)
        response = await client.post(
            "https://url-user:url-password@playerok.com/graphql?token=query-secret#fragment-secret",
            json={
                "operationName": "Deals",
                "variables": {
                    "email": "private-email@example.com",
                    "code": "123456",
                    "payload": "account-secret",
                },
            },
            headers={"Authorization": "Bearer header-secret", "Cookie": "token=request-secret"},
        )
        assert response.json()["private-response"] == "response-secret" and len(calls) == 1
    assert "request start" in caplog.text and "request finished" in caplog.text
    assert "shop_id=3" in caplog.text and "operation=Deals" in caplog.text
    assert "endpoint=https://playerok.com/graphql" in caplog.text
    assert (
        "HTTP=200" in caplog.text and "duration_ms=" in caplog.text and "timeout=30" in caplog.text
    )
    ids = re.findall(r"request=(\d+)", caplog.text)
    assert len(ids) == 2 and ids[0] == ids[1]
    for secret in [
        "url-user",
        "url-password",
        "query-secret",
        "fragment-secret",
        "header-secret",
        "request-secret",
        "response-secret",
        "cookie-secret",
        "account-secret",
        "private-email@example.com",
        "123456",
    ]:
        assert secret not in caplog.text


async def test_timeout_has_exact_request_metadata_even_without_response(caplog):
    caplog.set_level(logging.DEBUG, logger="shopbot.playerok.http")
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("private-error-body", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        install_playerok_trace(client, context="marketplace", store_id=7)
        with pytest.raises(httpx.ReadTimeout):
            await client.get("https://bff.playerok.com/rest-api/public/viewer/balance")
    assert len(calls) == 1
    assert "request failed" in caplog.text and "error=ReadTimeout" in caplog.text
    assert "shop_id=7" in caplog.text
    assert "endpoint=https://bff.playerok.com/rest-api/public/viewer/balance" in caplog.text
    assert "duration_ms=" in caplog.text and "private-error-body" not in caplog.text


@pytest.mark.parametrize("status,graphql_errors", [(503, 0), (200, 1)])
async def test_http_and_graphql_failures_are_visible_without_debug(caplog, status, graphql_errors):
    caplog.set_level(logging.WARNING, logger="shopbot.playerok.http")

    def handler(request):
        return httpx.Response(
            status,
            json={
                "errors": [
                    {"message": "private-error-details", "extensions": {"token": "private-token"}},
                ]
                if graphql_errors
                else [],
                "data": {"secret": "private-payload"},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        install_playerok_trace(client, context="login")
        await client.post(
            "https://playerok.com/graphql", json={"operationName": "checkEmailAuthCode"}
        )
    assert "request finished" in caplog.text
    assert f"HTTP={status}" in caplog.text and f"graphql_errors={graphql_errors}" in caplog.text
    assert "private-" not in caplog.text and "request start" not in caplog.text


async def test_structured_playerok_http_error_logs_only_safe_endpoint_and_status(caplog):
    caplog.set_level(logging.WARNING, logger="shopbot.playerok.http")
    secret = "private-customer-password"

    def handler(request):
        return httpx.Response(
            503, text=secret, headers={"set-cookie": "session=" + secret}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        install_playerok_trace(client, context="marketplace", store_id=18)
        await client.get(
            "https://bff.playerok.com/rest-api/public/viewer/balance"
            "?token=never-print-this"
        )
    rows = [r.getMessage() for r in caplog.records if "vendora_http_error " in r.getMessage()]
    assert len(rows) == 1
    assert "source=playerok" in rows[0]
    assert "operation=REST" in rows[0]
    assert "method=GET" in rows[0]
    assert "endpoint=https://bff.playerok.com/rest-api/public/viewer/balance" in rows[0]
    assert "status=503" in rows[0]
    assert "error_type=HTTPStatusError" in rows[0]
    assert "shop_id=18" in rows[0]
    assert "never-print-this" not in caplog.text
    assert secret not in caplog.text


async def test_structured_playerok_timeout_and_graphql_errors(caplog):
    caplog.set_level(logging.WARNING, logger="shopbot.playerok.http")

    def timeout(request):
        raise httpx.ReadTimeout("credential-secret", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        install_playerok_trace(client, context="marketplace", store_id=9)
        with pytest.raises(httpx.ReadTimeout):
            await client.get("https://bff.playerok.com/rest-api/public/viewer")
    rows = [r.getMessage() for r in caplog.records if "vendora_http_error " in r.getMessage()]
    assert len(rows) == 1
    assert "status=0" in rows[0]
    assert "error_type=ReadTimeout" in rows[0]
    assert "credential-secret" not in caplog.text
    caplog.clear()

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={
                    "errors": [
                        {
                            "message": "hidden-graphql-details",
                            "extensions": {"code": "FORBIDDEN", "secret": "never-log-me"},
                        }
                    ]
                }
            )
        )
    ) as client:
        install_playerok_trace(client, context="marketplace", store_id=9)
        await client.post(
            "https://playerok.com/graphql",
            json={"operationName": "Deals"},
        )
    rows = [r.getMessage() for r in caplog.records if "vendora_http_error " in r.getMessage()]
    assert len(rows) == 1
    assert "operation=Deals" in rows[0]
    assert "status=200" in rows[0]
    assert "error_type=GraphQLResponseError" in rows[0]
    assert "graphql_errors=1" in rows[0]
    assert "graphql_code=FORBIDDEN" in rows[0]
    assert "hidden-graphql-details" not in caplog.text
    assert "never-log-me" not in caplog.text


async def test_untrusted_graphql_error_code_cannot_enter_logs(caplog):
    caplog.set_level(logging.WARNING, logger="shopbot.playerok.http")
    secret = "TOKEN-FROM-PRIVATE-PAYLOAD"

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "errors": [
                        {
                            "message": secret,
                            "extensions": {"code": secret, "email": "private@example.com"},
                        }
                    ]
                },
            )
        )
    ) as client:
        install_playerok_trace(client, context="marketplace", store_id=23)
        await client.post("https://playerok.com/graphql", json={"operationName": "Deals"})
    messages = [r.getMessage() for r in caplog.records if "vendora_http_error " in r.getMessage()]
    assert len(messages) == 1
    assert "graphql_code=unknown" in messages[0]
    assert "graphql_errors=1" in messages[0]
    assert secret not in caplog.text
    assert "private@example.com" not in caplog.text


async def test_unknown_operations_and_urls_are_hidden(caplog):
    caplog.set_level(logging.DEBUG, logger="shopbot.playerok.http")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200))
    ) as client:
        install_playerok_trace(client, context="login")
        await client.post(
            "https://playerok.com/graphql", json={"operationName": "private-operation"}
        )
        await client.get("https://private-host.example/private-path?token=private-query")
    assert "operation=GraphQL" in caplog.text
    assert "https://[hidden-host]/[hidden-path]" in caplog.text
    assert "private-" not in caplog.text


async def test_debug_does_not_consume_streamed_response(caplog):
    caplog.set_level(logging.DEBUG, logger="shopbot.playerok.http")
    reads = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            reads.append(1)
            yield b'{"data":{"secret":"private-response"}}'

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Stream()))
    ) as client:
        install_playerok_trace(client, context="marketplace", store_id=1)
        request = client.build_request(
            "POST", "https://playerok.com/graphql", json={"operationName": "Deals"}
        )
        response = await client.send(request, stream=True)
        assert reads == [] and not response.is_stream_consumed
        await response.aread()
        assert reads == [1] and response.json()["data"]["secret"] == "private-response"
        await response.aclose()
    assert "private-response" not in caplog.text


async def test_cancellation_is_logged_and_not_converted_to_failure(caplog):
    caplog.set_level(logging.DEBUG, logger="shopbot.playerok.http")

    async def handler(request):
        raise asyncio.CancelledError

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        install_playerok_trace(client, context="marketplace", store_id=3)
        with pytest.raises(asyncio.CancelledError):
            await client.get("https://bff.playerok.com/rest-api/public/viewer")
    assert "request cancelled" in caplog.text and "request failed" not in caplog.text


def test_file_logging_keeps_debug_metadata_and_suppresses_third_party_secrets(tmp_path):
    script = """
import logging
from shopbot.logging_config import configure_logging
configure_logging('DEBUG')
logging.getLogger('shopbot.playerok.http').debug('safe request operation=Deals shop_id=3')
logging.getLogger('PlayerokAPI.http').debug('private-sdk-secret')
logging.getLogger('httpx').warning('private-header-secret')
logging.shutdown()
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    content = (tmp_path / "data/logs/shopbot.log").read_text(encoding="utf-8")
    assert "operation=Deals shop_id=3" in content
    assert "operation=Deals shop_id=3" in result.stderr
    assert "private-" not in content and "private-" not in result.stderr
