import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from shopbot.miniapp.app import ASSETS, create_app
from tests.miniapp_support import LocalPlatform, signed


@pytest.fixture
async def panel(tmp_path):
    platform = LocalPlatform(tmp_path / "panel.sqlite")
    client = TestClient(TestServer(create_app(platform.settings, platform)))
    await client.start_server()
    yield client, platform
    await client.close()
    platform.close()


def headers(actor=123, **extra):
    return {"Authorization": "tma " + signed(actor), **extra}


async def test_import_stock_reports_source_without_credentials_and_requires_opt_in_for_transfer(panel):
    client, platform = panel
    source = platform.backend.create_product("Gift source", "account")
    target = platform.backend.create_product("New listing", "account")
    platform.backend.add_stock(source, ["buyer@example.test:secret-value"], 123)
    url = f"/api/shops/1/products/{target}/stock"

    response = await client.post(
        url, json={"text": "buyer@example.test:secret-value"}, headers=headers()
    )
    assert response.status == 200
    data = await response.json()
    assert data["other_product"] == data["duplicates"] == 1
    assert data["transferred"] == 0
    assert data["diagnostics"][0]["source_product_id"] == source
    assert data["diagnostics"][0]["source_product_name"] == "Gift source"
    assert data["diagnostics"][0]["can_transfer"] is True
    assert "buyer@example.test" not in await response.text()
    assert "secret-value" not in await response.text()

    invalid = await client.post(
        url,
        json={"text": "buyer@example.test:secret-value", "transfer_free": "true"},
        headers=headers(),
    )
    assert invalid.status == 400
    assert platform.backend.stock_count(source) == 1

    transferred = await client.post(
        url,
        json={"text": "buyer@example.test:secret-value", "transfer_free": True},
        headers=headers(),
    )
    assert transferred.status == 200
    assert (await transferred.json())["transferred"] == 1
    assert platform.backend.stock_count(source) == 0
    assert platform.backend.stock_count(target) == 1


async def test_product_republication_policy_round_trips_without_publishing(panel):
    client, platform = panel
    response = await client.post(
        "/api/shops/1/products", json={"name": "Keys", "kind": "account"}, headers=headers()
    )
    product = await response.json()
    path = f"/api/shops/1/products/{product['id']}"
    assert product["republication_mode"] == "free"
    response = await client.patch(
        path,
        headers=headers(),
        json={
            "revision": product["revision"],
            "republication_mode": "premium",
            "republication_max_cost": 2500,
        },
    )
    assert response.status == 200
    saved = await response.json()
    assert saved["republication_mode"] == "premium"
    assert saved["republication_max_cost"] == 2500
    assert await (await client.get(path, headers=headers())).json() == saved
    response = await client.patch(
        path,
        headers=headers(),
        json={
            "revision": product["revision"],
            "republication_mode": "free",
        },
    )
    assert response.status == 409
    response = await client.patch(
        path,
        headers=headers(),
        json={
            "revision": saved["revision"],
            "republication_max_cost": 0,
        },
    )
    assert response.status == 200
    unlimited = await response.json()
    assert unlimited["republication_mode"] == "premium"
    assert unlimited["republication_max_cost"] == 0
    assert platform.backend.all("SELECT * FROM promotions") == []


async def test_failed_miniapp_requests_log_sanitized_route_status_and_error(panel, caplog):
    client, _ = panel
    caplog.set_level(logging.INFO, logger="shopbot.miniapp.app")
    path = "/api/shops/1/products/18446744073709551615"
    response = await client.get(path + "?email=private@example.com", headers=headers())
    assert response.status in (400, 404)
    events = [
        record.getMessage()
        for record in caplog.records
        if "vendora_api_error " in record.getMessage()
    ]
    assert len(events) == 1
    assert "source=miniapp" in events[0]
    assert "method=GET" in events[0]
    assert "route=/api/shops/{shop}/products/{product}" in events[0]
    assert f"status={response.status}" in events[0]
    assert "error_type=" in events[0]
    assert "18446744073709551615" not in caplog.text
    assert "private@example.com" not in caplog.text

    caplog.clear()
    result = await client.get("/api/session")
    assert result.status == 401
    events = [
        record.getMessage()
        for record in caplog.records
        if "vendora_api_error " in record.getMessage()
    ]
    assert len(events) == 1
    assert "route=/api/session" in events[0]
    assert "status=401 error_type=AuthenticationError" in events[0]


async def test_miniapp_unexpected_503_identifies_route_without_exception_message(
    panel, caplog, monkeypatch
):
    client, platform = panel
    caplog.set_level(logging.WARNING, logger="shopbot.miniapp.app")
    monkeypatch.setattr(
        platform,
        "service_for",
        AsyncMock(side_effect=RuntimeError("private-data-and-account-secret")),
    )
    response = await client.get("/api/shops/1/products?token=hidden", headers=headers())
    assert response.status == 503
    events = [
        record.getMessage()
        for record in caplog.records
        if "vendora_api_error " in record.getMessage()
    ]
    assert len(events) == 1
    assert "method=GET" in events[0]
    assert "route=/api/shops/{shop}/products" in events[0]
    assert "status=503 error_type=RuntimeError" in events[0]
    assert "private-data-and-account-secret" not in caplog.text
    assert "token=hidden" not in caplog.text


async def test_public_assets_and_private_api(panel):
    client, platform = panel
    assert (await client.get("/")).status == 200
    for asset in ASSETS:
        response = await client.get("/assets/" + asset)
        assert response.status == 200, asset
        assert response.headers["Cache-Control"] == (
            "no-store" if asset.endswith(".js") else "public, max-age=0, must-revalidate"
        )
        if asset.endswith(".png"):
            assert response.content_type == "image/png"
        if asset.endswith(".js"):
            assert "javascript" in response.content_type
    for path in ["/assets/auth.py", "/assets/../auth.py", "/api/session"]:
        response = await client.get(path)
        assert response.status in {401, 404}
    response = await client.get("/api/session", headers=headers())
    data = await response.json()
    assert data["user"]["id"] == 123 and data["shops"] == [platform.row]
    assert response.headers["Cache-Control"] == "no-store"
    assert "object-src 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"


async def test_wrong_identity_origin_and_credential_cannot_access_shop(panel):
    client, _ = panel
    assert (await client.get("/api/shops/1/products", headers=headers(456))).status == 403
    assert (await client.get("/api/shops/2/products", headers=headers())).status == 403
    assert (
        await client.get("/api/session", headers=headers(Origin="https://evil.example"))
    ).status == 403
    forged = {"Authorization": "tma " + signed(token="different-bot")}
    assert (await client.get("/api/session", headers=forged)).status == 401
    expired = {"Authorization": "tma " + signed(timestamp=1)}
    assert (await client.get("/api/session", headers=expired)).status == 401


async def test_full_catalog_flow_conflicts_and_clear(panel):
    client, platform = panel
    base = "/api/shops/1/products"
    response = await client.post(base, json={"name": "Keys", "kind": "account"}, headers=headers())
    assert response.status == 201
    product = await response.json()
    path = base + "/" + str(product["id"])
    response = await client.patch(
        path,
        headers=headers(),
        json={
            "revision": product["revision"],
            "template": "Ключ: {key}",
            "schema": {"fields": ["key"], "format": "delimited", "delimiter": "|"},
        },
    )
    assert response.status == 200
    response = await client.patch(
        path, headers=headers(), json={"revision": product["revision"], "name": "Stale overwrite"}
    )
    assert response.status == 409
    response = await client.post(
        path + "/stock", headers=headers(), json={"text": "KEY-001\nKEY-002\nKEY-001"}
    )
    assert (await response.json())["added"] == 2
    data = await (await client.get(path + "/stock", headers=headers())).json()
    response = await client.post(
        path + "/preview",
        headers=headers(),
        json={
            "template": "Ключ: {key}",
            "schema": {"fields": ["key"], "format": "delimited", "delimiter": "|"},
        },
    )
    assert await response.json() == {"text": "Ключ: KEY-001", "real": True}
    response = await client.delete(
        path + "/stock/" + str(data["units"][0]["id"]), headers=headers()
    )
    assert response.status == 200
    response = await client.post(
        path + "/stock/clear", headers=headers(), json={"revision": data["revision"]}
    )
    assert response.status == 409
    updated = await (await client.get(path + "/stock", headers=headers())).json()
    response = await client.post(
        path + "/stock/clear", headers=headers(), json={"revision": updated["revision"]}
    )
    assert (await response.json())["deleted"] == 2
    assert (await client.delete(path, headers=headers())).status == 200
    assert (await (await client.get(base, headers=headers())).json())["products"] == []
    assert platform.backend.stock_count(product["id"]) == 0


async def test_catalog_bulk_is_atomic_versioned_and_cleans_up_archived_stock(panel):
    client, platform = panel
    url = "/api/shops/1/products"
    created = []
    for name in ("First", "Second"):
        response = await client.post(url, headers=headers(), json={"name": name, "kind": "account"})
        assert response.status == 201
        created.append(await response.json())
    first, second = created
    response = await client.post(
        f"{url}/{first['id']}/stock", headers=headers(), json={"text": "FIRST-KEY"}
    )
    assert response.status == 200
    response = await client.get(url, headers=headers())
    rows = (await response.json())["products"]
    assert all(len(row["revision"]) == 64 for row in rows)
    assert all("link_cipher" not in row and "template" not in row for row in rows)
    items = [{"id": row["id"], "revision": row["revision"]} for row in rows]

    response = await client.post(
        url + "/bulk", headers=headers(), json={"action": "pause", "items": items}
    )
    assert response.status == 200
    assert (await response.json())["updated"] == 2
    response = await client.get(url, headers=headers())
    assert all(not row["enabled"] for row in (await response.json())["products"])

    # One stale revision must roll back the complete update, not just that item.
    response = await client.post(
        url + "/bulk", headers=headers(), json={"action": "enable", "items": items}
    )
    assert response.status == 409
    response = await client.get(f"{url}/{second['id']}", headers=headers())
    assert not (await response.json())["enabled"]

    response = await client.get(url, headers=headers())
    refreshed = (await response.json())["products"]
    items = [{"id": row["id"], "revision": row["revision"]} for row in refreshed]
    response = await client.post(
        url + "/bulk", headers=headers(), json={"action": "enable", "items": items}
    )
    assert response.status == 200
    response = await client.get(url, headers=headers())
    assert all(row["enabled"] for row in (await response.json())["products"])

    response = await client.get(url, headers=headers())
    refreshed = (await response.json())["products"]
    items = [{"id": row["id"], "revision": row["revision"]} for row in refreshed]
    response = await client.post(
        url + "/bulk", headers=headers(), json={"action": "archive", "items": items}
    )
    assert response.status == 200
    assert (await response.json())["deleted_stock"] == 1
    response = await client.get(url, headers=headers())
    assert (await response.json())["products"] == []
    assert platform.backend.stock_count(first["id"]) == 0


async def test_catalog_bulk_rejects_invalid_selections_and_other_shops(panel):
    client, _ = panel
    base = "/api/shops/1/products"
    response = await client.post(
        base, headers=headers(), json={"name": "Protected", "kind": "link"}
    )
    product = await response.json()
    item = {"id": product["id"], "revision": product["revision"]}
    for payload in (
        {"action": "enable", "items": []},
        {"action": "delete", "items": [item]},
        {"action": "pause", "items": [item, item]},
        {"action": "pause", "items": [{"id": 0, "revision": "x" * 64}]},
    ):
        response = await client.post(base + "/bulk", headers=headers(), json=payload)
        assert response.status == 400
    response = await client.post(
        base + "/bulk",
        headers=headers(456),
        json={"action": "archive", "items": [item]},
    )
    assert response.status == 403
    response = await client.post(
        "/api/shops/2/products/bulk",
        headers=headers(),
        json={"action": "archive", "items": [item]},
    )
    assert response.status == 403
    response = await client.get(f"{base}/{product['id']}", headers=headers())
    assert (await response.json())["name"] == "Protected"


async def test_review_bonus_import_is_visible_on_repeated_api_reads(panel):
    client, _ = panel
    response = await client.post(
        "/api/shops/1/products",
        json={"name": "Review gifts", "kind": "account"},
        headers=headers(),
    )
    product = await response.json()
    path = f"/api/shops/1/products/{product['id']}/bonus"
    details = await (await client.get(path, headers=headers())).json()
    response = await client.patch(
        path,
        headers=headers(),
        json={
            "enabled": True,
            "trigger": "review",
            "kind": "unique",
            "template": "Спасибо! {bonus}",
            "payload": "",
            "revision": details["revision"],
        },
    )
    assert response.status == 200
    response = await client.post(
        path + "/stock",
        headers=headers(),
        json={"text": "first:gift\nsecond:gift"},
    )
    assert response.status == 200
    assert (await response.json())["added"] == 2
    response = await client.get(f"/api/shops/1/products/{product['id']}", headers=headers())
    card = await response.json()
    assert card["available"] == 0 and card["bonus_available"] == 2
    response = await client.get("/api/shops/1/products", headers=headers())
    listing = (await response.json())["products"][0]
    assert listing["available"] == 0 and listing["bonus_available"] == 2
    for _ in range(3):
        response = await client.get(path + "/stock?offset=0", headers=headers())
        assert response.status == 200
        inventory = await response.json()
        assert inventory["total"] == 2
        assert [unit["payload"] for unit in inventory["units"]] == ["first:gift", "second:gift"]
        details = await (await client.get(path, headers=headers())).json()
        assert details["available"] == 2
        assert details["history"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Keys", "kind": "account", "actor": 456},
        {"name": "Keys", "kind": []},
        {"name": 12, "kind": "account"},
        [],
        None,
    ],
)
async def test_json_body_cannot_spoof_actor_or_expand_api(panel, payload):
    client, platform = panel
    response = await client.post("/api/shops/1/products", json=payload, headers=headers())
    assert response.status in {400, 415}
    assert platform.backend.catalog_products() == []


async def test_content_limits_and_unknown_api_are_safe(panel):
    client, _ = panel
    response = await client.post("/api/shops/1/products", data="not-json", headers=headers())
    assert response.status == 415
    response = await client.post(
        "/api/shops/1/products", data="{", headers=headers(**{"Content-Type": "application/json"})
    )
    assert response.status == 400
    response = await client.post(
        "/api/shops/1/products",
        data="a" * 2_200_000,
        headers=headers(**{"Content-Type": "application/json"}),
    )
    assert response.status == 413
    assert (
        await client.post("/api/shops/1/unexposed-action", json={}, headers=headers())
    ).status == 404


async def test_link_pause_and_overview(panel):
    client, _ = panel
    response = await client.post(
        "/api/shops/1/products", headers=headers(), json={"name": "App", "kind": "link"}
    )
    product = await response.json()
    response = await client.put(
        f"/api/shops/1/products/{product['id']}/link",
        headers=headers(),
        json={"payload": "https://example.com/app", "revision": product["revision"]},
    )
    assert response.status == 200
    assert (await response.json())["download_payload"] == "https://example.com/app"
    response = await client.post("/api/shops/1/pause", headers=headers(), json={"paused": True})
    assert response.status == 200
    response = await client.get("/api/shops/1/overview", headers=headers())
    assert (await response.json())["paused"] is True


async def test_overview_daily_orders_are_utc_and_finances_owner_only(panel):
    client, platform = panel
    now = datetime.now(UTC)
    with platform.backend.transaction():
        for deal_id, created in [
            ("today-sale", now.isoformat()),
            ("yesterday-sale", (now - timedelta(days=1)).isoformat()),
        ]:
            platform.backend.db.execute(
                "INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,"
                "item_name,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (deal_id, "item", "chat", "buyer", 125.0, "PAID", "Product", created, created),
            )

    url = "/api/shops/1/overview"
    response = await client.get(url, headers=headers())
    assert response.status == 200
    owner = await response.json()
    assert owner["today_orders"] == 1
    assert "today_revenue_cents" not in owner
    # Order prices are not verified receipts. The separate finance endpoint
    # must use wallet evidence rather than the unconfirmed 125 RUB order price.
    revenue_url = url + "/revenue"
    response = await client.get(revenue_url, headers=headers())
    assert response.status == 200
    assert (await response.json())["today_revenue_cents"] == 0

    platform.service.role = "manager"
    response = await client.get(url, headers=headers())
    assert response.status == 200
    member = await response.json()
    assert member["today_orders"] == 1
    assert "today_revenue_cents" not in member
    assert (await client.get(revenue_url, headers=headers())).status == 403


async def test_unexpected_errors_do_not_expose_credentials(panel, caplog):
    client, platform = panel
    platform.service_for = AsyncMock(side_effect=RuntimeError("secret-token-and-password"))
    response = await client.get("/api/shops/1/products", headers=headers())
    assert response.status == 503
    assert "secret-token" not in await response.text()
    assert "secret-token" not in caplog.text
    assert "RuntimeError" in caplog.text


async def test_https_proxy_reads_and_writes_use_the_same_public_host(panel):
    client, platform = panel
    host = {"Host": "panel.example"}
    read = await client.get("/api/session", headers=headers(**host))
    assert read.status == 200
    response = await client.post(
        "/api/shops/1/products",
        json={"name": "Proxy keys", "kind": "account"},
        headers=headers(**host, Origin="https://panel.example"),
    )
    assert response.status == 201
    product = await response.json()
    path = "/api/shops/1/products/" + str(product["id"])
    proxy_headers = headers(**host, Origin="https://panel.example")
    response = await client.patch(
        path,
        json={"name": "Updated through proxy", "revision": product["revision"]},
        headers=proxy_headers,
    )
    assert response.status == 200
    assert (await response.json())["name"] == "Updated through proxy"
    assert (await client.delete(path, headers=proxy_headers)).status == 200
    assert platform.backend.catalog_products() == []


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "https://panel.example.evil.example",
        "https://panel.example:8443",
        "null",
        "https://user@panel.example",
        "https://panel.example/path",
    ],
)
async def test_https_proxy_still_rejects_foreign_and_malformed_origins(panel, origin):
    client, platform = panel
    response = await client.post(
        "/api/shops/1/products",
        json={"name": "Blocked", "kind": "account"},
        headers=headers(Host="panel.example", Origin=origin),
    )
    assert response.status == 403
    assert platform.backend.catalog_products() == []


@pytest.mark.parametrize(
    ("public_url", "origin", "expected"),
    [
        ("https://panel.example", "https://panel.example", 201),
        ("https://panel.example/", "https://PANEL.EXAMPLE:443", 201),
        ("https://panel.example", "http://panel.example", 403),
        ("https://panel.example", "https://other.example", 403),
        ("https://panel.example:8443", "https://panel.example", 403),
        ("https://panel.example:8443", "https://panel.example:8443", 201),
    ],
)
async def test_configured_public_origin_works_with_internal_proxy_host(
    panel, public_url, origin, expected
):
    _, platform = panel
    settings = replace(platform.settings, miniapp_url=public_url)
    async with TestClient(TestServer(create_app(settings, platform))) as client:
        response = await client.post(
            "/api/shops/1/products",
            json={"name": "Configured origin", "kind": "account"},
            headers=headers(Host="internal:8080", Origin=origin),
        )
        assert response.status == expected
        assert len(platform.backend.catalog_products()) == (expected == 201)


async def test_https_proxy_origin_does_not_replace_telegram_authentication(panel):
    client, platform = panel
    for credential in ["", "tma " + signed(token="wrong-bot")]:
        response = await client.post(
            "/api/shops/1/products",
            json={"name": "Blocked", "kind": "account"},
            headers={
                "Host": "panel.example",
                "Origin": "https://panel.example",
                "Authorization": credential,
            },
        )
        assert response.status == 401
    assert platform.backend.catalog_products() == []


async def test_forwarded_headers_cannot_authorize_another_origin(panel, caplog):
    client, platform = panel
    response = await client.post(
        "/api/shops/1/products",
        json={"name": "Blocked", "kind": "account"},
        headers=headers(
            Host="internal:8080",
            Origin="https://evil.example",
            **{"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"},
        ),
    )
    assert response.status == 403
    assert "Адрес панели" in (await response.json())["error"]
    assert "origin rejected" in caplog.text
    assert "Authorization" not in caplog.text and "auth_date=" not in caplog.text
    assert platform.backend.catalog_products() == []


@pytest.mark.parametrize("amount", [0, 1255])
async def test_finance_overview_serializes_postgres_sum_as_integer_kopecks(
    panel, monkeypatch, amount
):
    client, platform = panel
    if amount:
        from uuid import uuid4

        platform.backend.finance_add_expense(
            amount, "other", "Проверка суммы", "cash", str(uuid4()), 123
        )
    original = platform.backend.one

    def postgres_sum(sql, args=()):
        row = original(sql, args)
        if row and "expenses_cents" in row:
            # PostgreSQL SUM(bigint) is NUMERIC, decoded by psycopg as Decimal.
            row["expenses_cents"] = Decimal(row["expenses_cents"])
        return row

    monkeypatch.setattr(platform.backend, "one", postgres_sum)
    response = await client.get("/api/shops/1/finance/overview", headers=headers())
    assert response.status == 200
    data = await response.json()
    assert type(data["expenses_cents"]) is int
    assert data["expenses_cents"] == amount
    assert data["revenue_cents"] is None and data["profit_cents"] is None


async def test_finance_expense_api_is_owner_only_and_idempotent(panel):
    from uuid import uuid4

    client, _ = panel
    base = "/api/shops/1/finance"
    assert (await client.get(base + "/overview", headers=headers(456))).status == 403
    assert (await client.get(base + "/operations", headers=headers())).status == 200
    overview = await (await client.get(base + "/overview", headers=headers())).json()
    assert overview["revenue_cents"] is None
    assert overview["profit_cents"] is None

    payload = {
        "amount_cents": 2599,
        "category": "advertising",
        "memo": "Тест объявления",
        "idempotency_key": str(uuid4()),
    }
    first = await client.post(base + "/expenses", headers=headers(), json=payload)
    assert first.status == 201
    operation = await first.json()
    replay = await client.post(base + "/expenses", headers=headers(), json=payload)
    assert (await replay.json())["id"] == operation["id"]
    changed = await client.post(
        base + "/expenses", headers=headers(), json={**payload, "amount_cents": 2600}
    )
    assert changed.status == 400
    listing = await (await client.get(base + "/operations", headers=headers())).json()
    assert len(listing["operations"]) == 1
    assert (await client.post(base + "/expenses", headers=headers(456), json=payload)).status == 403
    response = await client.post(
        base + "/expenses/" + str(operation["id"]) + "/reverse", headers=headers()
    )
    assert response.status == 200
    assert (await (await client.get(base + "/overview", headers=headers())).json())[
        "expenses_cents"
    ] == 0


async def test_delete_expense_api_is_owner_only_and_idempotent(panel):
    from uuid import uuid4

    client, platform = panel
    base = "/api/shops/1/finance"
    expense = platform.backend.finance_add_expense(
        2599, "advertising", "Ошибка", "cash", str(uuid4()), 123
    )
    url = base + "/expenses/" + str(expense["id"])
    assert (await client.delete(url, headers=headers(456))).status == 403
    assert platform.backend.finance_overview()["expenses_cents"] == 2599
    for _ in range(2):
        response = await client.delete(url, headers=headers())
        assert response.status == 200
        assert await response.json() == {"deleted": True, "operation_id": expense["id"]}
    assert (await client.delete(base + "/expenses/999999", headers=headers())).status == 400
    data = await (await client.get(base + "/operations", headers=headers())).json()
    assert data["operations"] == []
    overview = await (await client.get(base + "/overview", headers=headers())).json()
    assert overview["expenses_cents"] == 0
    report = await (await client.get(base + "/dashboard?days=7", headers=headers())).json()
    assert report["expenses_cents"] == 0


async def test_past_delivery_cost_api_is_owner_only_and_recalculates_profit(panel):
    from tests.test_finance_profit import sale

    client, platform = panel
    shop = platform.backend, platform.worker.marketplace, platform.worker
    _, order, _ = await sale(shop, cost=None)
    url = f"/api/shops/1/finance/deliveries/{order.id}/cost"
    payload = {"stock_kind": "main", "cost_cents": 2000, "revision": 0}
    assert (await client.put(url, headers=headers(456), json=payload)).status == 403
    for invalid in (True, -1, "2000", None):
        assert (
            await client.put(url, headers=headers(), json={**payload, "cost_cents": invalid})
        ).status == 400
    response = await client.put(url, headers=headers(), json=payload)
    assert response.status == 200
    assert (await response.json())["revision"] == 1
    assert (await client.put(url, headers=headers(), json=payload)).status == 200
    assert (
        await client.put(url, headers=headers(), json={**payload, "cost_cents": 1000})
    ).status == 400
    assert (
        await client.put(url, headers=headers(), json={**payload, "stock_kind": []})
    ).status == 400
    report = await (
        await client.get("/api/shops/1/finance/dashboard?days=7", headers=headers())
    ).json()
    assert report["profit_cents"] == 5200
    assert report["unpriced_count"] == 0
    deliveries = await (
        await client.get("/api/shops/1/finance/deliveries", headers=headers())
    ).json()
    assert deliveries["entries"][0]["source"] == "owner_confirmed"
    assert deliveries["entries"][0]["cost_revision"] == 1
    detail = await (
        await client.get(f"/api/shops/1/finance/orders/{order.id}/deliveries", headers=headers())
    ).json()
    assert detail["total_cost_cents"] == 2000
    assert detail["base"][0]["cost_revision"] == 1
    assert detail["base"][0]["source"] == "owner_confirmed"


@pytest.mark.parametrize("price", [0, 2000])
async def test_product_cost_api_recalculates_profit_for_past_sales(panel, price):
    from tests.test_finance_profit import sale

    client, platform = panel
    shop = platform.backend, platform.worker.marketplace, platform.worker
    product, order, _ = await sale(shop, cost=None)
    path = f"/api/shops/1/finance/products/{product}/cost"
    payload = {"stock_kind": "main", "mode": "combined", "fixed_cost_cents": price, "revision": 1}
    assert (await client.put(path, headers=headers(456), json=payload)).status == 403
    assert platform.backend.finance_dashboard(7)["profit_cents"] is None
    response = await client.put(path, headers=headers(), json=payload)
    assert response.status == 200
    assert (await response.json())["updated_deliveries"] == 1
    report = await (
        await client.get("/api/shops/1/finance/dashboard?days=7", headers=headers())
    ).json()
    assert report["profit_cents"] == 7200 - price
    assert report["unpriced_count"] == 0
    assert platform.backend.finance_snapshot_sale_cost(order.id)["cost_cents"] is None


async def test_cost_policy_and_batch_http_owner_flow(panel):
    from uuid import uuid4

    client, _ = panel
    product_result = await client.post(
        "/api/shops/1/products",
        headers=headers(),
        json={"name": "Batch Product", "kind": "account"},
    )
    product = (await product_result.json())["id"]
    prefix = "/api/shops/1/finance"
    cost_url = f"{prefix}/products/{product}/cost"
    assert (await client.get(cost_url, headers=headers(456))).status == 403
    cost = await (await client.get(cost_url, headers=headers())).json()
    assert cost["revision"] == 0 and cost["fixed_cost_cents"] == 0
    updated = await client.put(
        cost_url,
        headers=headers(),
        json={"mode": "combined", "stock_kind": "main", "fixed_cost_cents": 50, "revision": 0},
    )
    assert updated.status == 200
    assert (await updated.json())["revision"] == 1
    assert (
        await client.put(
            cost_url,
            headers=headers(),
            json={"mode": "fixed", "stock_kind": "main", "fixed_cost_cents": 100, "revision": 0},
        )
    ).status == 400
    inventory = f"/api/shops/1/products/{product}/stock"
    imported = await client.post(inventory, headers=headers(), json={"text": "a:pass\nb:pass"})
    assert (await imported.json())["added"] == 2
    units = (await (await client.get(inventory, headers=headers())).json())["units"]
    created = await client.post(
        prefix + "/batches",
        headers=headers(),
        json={
            "product_id": product,
            "stock_kind": "main",
            "title": "A",
            "quantity": 2,
            "total_cents": 101,
            "purchased_at": "2026-10-19",
            "idempotency_key": str(uuid4()),
        },
    )
    assert created.status == 201
    batch = await created.json()
    assert batch["remaining"] == 2
    response = await client.post(
        f"{prefix}/batches/{batch['id']}/assign",
        headers=headers(),
        json={"unit_ids": [row["id"] for row in units]},
    )
    assert response.status == 200
    amounts = []
    for unit in units:
        result = await client.get(f"{prefix}/stock/{unit['id']}/cost", headers=headers())
        amounts.append((await result.json())["cost_cents"])
    assert sorted(amounts) == [50, 51]
    assert (
        await client.post(
            f"{prefix}/batches/{batch['id']}/assign",
            headers=headers(456),
            json={"unit_ids": [units[0]["id"]]},
        )
    ).status == 403

    candidates_url = f"{prefix}/products/{product}/assignable-units?stock_kind=main"
    available = await client.get(candidates_url, headers=headers())
    assert available.status == 200
    assert (await available.json())["total"] == 0
    assert (await client.get(candidates_url, headers=headers(456))).status == 403
    assert (await client.get(candidates_url + "&offset=-1", headers=headers())).status == 400


async def test_finance_wallet_preview_rejects_managers_and_oversized_cursors(panel):
    client, _ = panel
    route = "/api/shops/1/finance/playerok/transactions"
    assert (await client.get(route, headers=headers(456))).status == 403
    assert (await client.get(route + "?cursor=" + "x" * 513, headers=headers())).status == 400


async def test_finance_wallet_reconciliation_is_owner_only_and_requires_server_evidence(panel):
    client, platform = panel
    route = "/api/shops/1/finance/wallet"
    for endpoint in ("/observations", "/sync", "/match"):
        request = (
            client.get(route + endpoint, headers=headers(456))
            if endpoint == "/observations"
            else client.post(route + endpoint, headers=headers(456), json={})
        )
        assert (await request).status == 403
    assert (await client.get(route + "/observations", headers=headers())).status == 200
    assert (await client.get(route + "/observations?limit=101", headers=headers())).status == 400
    assert (await client.post(route + "/match", headers=headers(), json={})).status == 400
    assert (
        await client.post(route + "/match", headers=headers(), json={"deal_id": "not-a-local-deal"})
    ).status == 400
    assert platform.backend.finance_wallet_observations()["total"] == 0


async def test_wallet_report_http_is_owner_only_and_discloses_no_fake_profit(panel):
    client, _ = panel
    url = "/api/shops/1/finance/wallet/report"
    assert (await client.get(url, headers=headers(456))).status == 403
    response = await client.get(url, headers=headers())
    assert response.status == 200
    body = await response.json()
    assert body["observed_count"] == 0
    assert body["revenue_cents"] is None
    assert body["profit_cents"] is None
    assert body["refunds_matched_to_deals"] is False


async def test_finance_dashboard_is_owner_only_and_validates_period(panel):
    client, _ = panel
    url = "/api/shops/1/finance/dashboard"
    assert (await client.get(url, headers=headers(456))).status == 403
    response = await client.get(url + "?days=7", headers=headers())
    assert response.status == 200
    data = await response.json()
    assert len(data["daily"]) == 7
    assert data["expenses_cents"] == 0
    assert data["profit_cents"] is None
    assert data["timezone"] == "UTC"
    response = await client.get(url + "?days=7&timezone=Europe%2FMoscow", headers=headers())
    assert response.status == 200
    assert (await response.json())["timezone"] == "Europe/Moscow"
    assert (await client.get(url + "?timezone=invalid", headers=headers())).status == 400
    for days in ("-1", "365", "oops", "30.0"):
        assert (await client.get(url + "?days=" + days, headers=headers())).status == 400


async def test_orders_search_covers_entire_history_and_filters_fulfillment(panel):
    client, platform = panel
    backend = platform.backend
    # A target older than the first 20 deals must be found without paging.
    for index in range(25):
        backend.db.execute(
            "INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,"
            "item_name,state,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                f"recent-{index:02d}",
                "demo:item",
                f"chat-{index}",
                f"Ordinary Buyer {index}",
                100,
                "PAID",
                "Regular product",
                "delivered",
                f"2026-10-25T10:{index:02d}:00+00:00",
                f"2026-10-25T10:{index:02d}:00+00:00",
            ),
        )
    backend.db.execute(
        "INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,"
        "item_name,state,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "hidden-target",
            "demo:item",
            "chat-hidden",
            "Specific Buyer",
            100,
            "PAID",
            "100%_ game keys",
            "uncertain",
            "2026-10-25T09:00:00+00:00",
            "2026-10-25T09:00:00+00:00",
        ),
    )
    endpoint = "/api/shops/1/orders"

    response = await client.get(endpoint, headers=headers())
    assert response.status == 200
    first = await response.json()
    assert len(first["orders"]) == 20
    assert first["next_offset"] == 20
    assert all(row["id"] != "hidden-target" for row in first["orders"])

    for parameters in (
        "q=specific",
        "q=hidden-target",
        "q=100%25%5F",
        "state=attention",
        "state=uncertain&q=specific",
        "state=PAID&q=specific",
    ):
        response = await client.get(endpoint + "?" + parameters, headers=headers())
        assert response.status == 200
        payload = await response.json()
        assert [row["id"] for row in payload["orders"]] == ["hidden-target"]
        assert payload["next_offset"] is None

    response = await client.get(endpoint + "?state=delivered&q=specific", headers=headers())
    assert response.status == 200
    assert (await response.json())["orders"] == []
    assert (await client.get(endpoint + "?q=" + "x" * 121, headers=headers())).status == 400
    assert (await client.get(endpoint + "?state=invalid", headers=headers())).status == 400
    assert (await client.get(endpoint + "?q=specific", headers=headers(456))).status == 403


async def test_old_completed_deals_appear_in_orders_and_finance_without_fulfillment(panel):
    from tests.test_finance_profit import transaction

    client, platform = panel
    backend, worker = platform.backend, platform.worker
    product = backend.create_product("Old accounts", "account")
    await worker.bind(product, "demo:old-accounts", 123)
    backend.add_stock(product, ["untouched:pw", "untouched2:pw"], 123)
    identifiers = []
    for days_ago in (6, 5, 4):
        sale = await worker.marketplace.create_sale("demo:old-accounts")
        paid = (datetime.now(UTC) - timedelta(days=days_ago, minutes=2)).isoformat()
        confirmed = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()
        evidence = {
            **transaction(sale.id, status="PROCESSING"),
            "item_id": sale.item_id,
            "created_at": paid,
            "completed_at": None,
        }
        await worker.marketplace._save(
            replace(
                sale,
                status="CONFIRMED",
                created_at=paid,
                completed_at=confirmed,
                wallet_transaction=evidence,
            )
        )
        identifiers.append(sale.id)
    await worker.tick()
    for _ in range(2):
        response = await client.get("/api/shops/1/orders?state=CONFIRMED", headers=headers())
        assert response.status == 200
        assert {row["id"] for row in (await response.json())["orders"]} == set(identifiers)
        await worker.tick()
    for deal_id in identifiers:
        details = await (
            await client.get(f"/api/shops/1/orders/{deal_id}", headers=headers())
        ).json()
        assert details["history_imported"] == 1
        assert details["can_retry"] is False
        response = await client.put(
            f"/api/shops/1/finance/deliveries/{deal_id}/cost",
            headers=headers(),
            json={"stock_kind": "main", "cost_cents": 400, "revision": 0},
        )
        assert response.status == 200
    data = await (
        await client.get("/api/shops/1/finance/dashboard?days=7", headers=headers())
    ).json()
    assert data["profit"]["net_sales_cents"] == 21600
    assert data["profit_cents"] == 20400
    assert data["profit"]["calculated_sales_count"] == 3
    assert backend.stock_count(product) == 2
    assert backend.all("SELECT * FROM bonus_deliveries") == []
    assert backend.all("SELECT * FROM promotions") == []


async def test_profit_wallet_cost_matching_cannot_be_requested_by_manager(panel):
    client, _ = panel
    url = "/api/shops/1/finance/wallet/match-cost"
    payload = {
        "kind": "refund",
        "transaction_id": "not-visible",
        "target": "other-order",
        "confirmed": True,
    }
    assert (await client.post(url, headers=headers(456), json=payload)).status == 403
    assert (await client.post(url, headers=headers(), json=payload)).status == 400
    assert (
        await client.post(url, headers=headers(), json={**payload, "confirmed": 1})
    ).status == 400


@pytest.mark.parametrize("days", [7, 30, 90])
async def test_finance_dashboard_serializes_postgres_replacement_totals(panel, monkeypatch, days):
    from uuid import uuid4

    from tests.test_finance_profit import sale

    client, platform = panel
    backend = platform.backend
    _, order, _ = await sale((backend, platform.worker.marketplace, platform.worker), cost=400)
    deliveries = backend.finance_add_extra_delivery(
        order.id, "replacement", 3, 400, "", str(uuid4()), 123
    )
    entry = deliveries["entries"][0]
    backend.finance_return_extra_delivery(order.id, entry["id"], 1, entry["revision"], 123)
    original_all = backend.all
    aggregated = []

    def postgres_aggregates(query, args=()):
        rows = original_all(query, args)
        if "SUM((x.quantity-x.returned_quantity)*x.unit_cost_cents) AS cost" in query:
            # psycopg returns PostgreSQL SUM(bigint) as Decimal, unlike SQLite.
            rows = [{**row, "cost": Decimal(row["cost"])} for row in rows]
            aggregated.extend(rows)
        return rows

    monkeypatch.setattr(backend, "all", postgres_aggregates)
    for _ in range(2):
        response = await client.get(
            f"/api/shops/1/finance/dashboard?days={days}&timezone=Europe%2FMoscow",
            headers=headers(),
        )
        assert response.status == 200, await response.text()
        data = await response.json()
        assert data["profit_cents"] == 6000
        assert data["profit"]["sale_cost_cents"] == 1200
        assert data["profit"]["replacement_cost_cents"] == 800
        assert type(data["profit"]["replacement_cost_cents"]) is int
        assert data["profit"]["products"][0]["replacement_cost_cents"] == 800
        assert sum(day["replacement_cost_cents"] for day in data["daily"]) == 800
    assert aggregated


@pytest.mark.parametrize("section", ["balance", "rating"])
async def test_profile_sections_are_owner_only_and_not_http_cached(panel, section):
    client, platform = panel
    platform.service.account_snapshot = AsyncMock(return_value={"checked_at": "now"})
    path = f"/api/shops/1/profile?section={section}"
    denied = await client.get(path, headers=headers(actor=456))
    assert denied.status == 403
    platform.service.account_snapshot.assert_not_awaited()
    response = await client.get(path, headers=headers())
    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    platform.service.account_snapshot.assert_awaited_once_with(section=section)


async def test_invalid_profile_section_never_calls_playerok(panel):
    client, platform = panel
    platform.service.account_snapshot = AsyncMock()
    response = await client.get("/api/shops/1/profile?section=bad", headers=headers())
    assert response.status == 400
    platform.service.account_snapshot.assert_not_awaited()


async def test_expired_playerok_session_requests_reconnection_without_auth_loss(panel):
    from shopbot.contracts import UnauthorizedError

    client, platform = panel
    platform.service.account_snapshot = AsyncMock(side_effect=UnauthorizedError())
    response = await client.get("/api/shops/1/profile?section=balance", headers=headers())
    assert response.status == 409
    assert "Переподключите" in (await response.json())["error"]


@pytest.mark.parametrize(
    "accept,compressed",
    [
        ("gzip, deflate, br", True),
        ("gzip;q=0, *;q=1", False),
        ("identity", False),
        ("*;q=0.5", True),
        ("gzip;q=invalid", False),
    ],
)
async def test_versioned_modules_negotiate_precompressed_gzip_without_changing_content(
    panel, accept, compressed
):
    import gzip

    from shopbot.miniapp.app import ASSET_VERSION, MODULE_SOURCES

    client, _ = panel
    response = await client.get(
        f"/assets/app.js?v={ASSET_VERSION}",
        headers={"Accept-Encoding": accept},
        auto_decompress=False,
    )
    payload = await response.read()
    assert response.status == 200
    assert response.headers["Vary"] == "Accept-Encoding"
    assert "immutable" in response.headers["Cache-Control"]
    if compressed:
        assert response.headers["Content-Encoding"] == "gzip"
        payload = gzip.decompress(payload)
    else:
        assert "Content-Encoding" not in response.headers
    assert payload.decode() == MODULE_SOURCES["app.js"]


async def test_slow_api_log_uses_route_template_without_private_parameters(
    panel, monkeypatch, caplog
):
    import logging

    client, _ = panel
    times = iter([1.0, 1.01, 1.03, 2.0])
    monkeypatch.setattr("shopbot.miniapp.app.monotonic", lambda: next(times))
    with caplog.at_level(logging.INFO, logger="shopbot.miniapp.app"):
        response = await client.get(
            "/api/shops/1/overview?private=never-log-this", headers=headers()
        )
    assert response.status == 200
    assert "route=/api/shops/{shop}/overview" in caplog.text
    assert "duration_ms=" in caplog.text and "queue_wait_ms=" in caplog.text
    assert "never-log-this" not in caplog.text
    assert "Authorization" not in caplog.text


async def test_batch_finance_reconciliation_is_owner_only(panel):
    client, platform = panel
    platform.service.finance_reconcile_pending = AsyncMock(
        return_value={
            "checked": 10,
            "matched": 10,
            "failed": 0,
            "remaining": 0,
        }
    )
    path = "/api/shops/1/finance/wallet/reconcile"
    response = await client.post(path, headers=headers(actor=456), json={})
    assert response.status == 403
    platform.service.finance_reconcile_pending.assert_not_awaited()
    response = await client.post(path, headers=headers(), json={})
    assert response.status == 200
    assert (await response.json())["matched"] == 10
    platform.service.finance_reconcile_pending.assert_awaited_once_with()


async def test_extra_deliveries_require_owner_and_explicit_return_confirmation(panel):
    from uuid import uuid4

    from shopbot.domain import Sale, utcnow

    client, platform = panel
    order = Sale("extra-test", "item", "chat", "Buyer", 90, "SENT", utcnow(), True)
    platform.backend.observe(order)
    path = "/api/shops/1/finance/orders/extra-test/deliveries"
    payload = {
        "kind": "replacement",
        "quantity": 3,
        "unit_cost_cents": 400,
        "idempotency_key": str(uuid4()),
    }
    assert (await client.post(path, headers=headers(456), json=payload)).status == 403
    response = await client.post(path, headers=headers(), json=payload)
    assert response.status == 201
    result = await response.json()
    assert result["extra_cost_cents"] == 1200
    row = result["entries"][0]
    target = path + f"/{row['id']}/return"
    data = {"quantity": 1, "revision": row["revision"], "confirmed": False}
    assert (await client.put(target, headers=headers(), json=data)).status == 400
    data["confirmed"] = True
    assert (await client.put(target, headers=headers(456), json=data)).status == 403
    response = await client.put(target, headers=headers(), json=data)
    assert response.status == 200
    assert (await response.json())["extra_cost_cents"] == 800
    assert (await client.put(target, headers=headers(), json=data)).status == 400
