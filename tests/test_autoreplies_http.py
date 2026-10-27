from unittest.mock import AsyncMock

from tests.test_chats import CHAT
from tests.test_miniapp_http import headers
from tests.test_miniapp_http import panel as panel

BASE = "/api/shops/1/automation"


async def test_rules_templates_simulation_and_no_playerok_sends(panel):
    client, platform = panel
    platform.service.reply = AsyncMock()
    response = await client.post(
        BASE + "/templates",
        headers=headers(),
        json={
            "name": "Помощь",
            "text": "Здравствуйте, {buyer_name}!",
            "keywords": ["войти"],
        },
    )
    assert response.status == 201
    template = await response.json()
    response = await client.post(
        BASE + "/rules",
        headers=headers(),
        json={
            "name": "Ответ",
            "event": "keywords",
            "keywords": ["войти"],
            "template_id": template["id"],
        },
    )
    assert response.status == 201
    rule = await response.json()
    response = await client.post(
        BASE + "/rules/" + str(rule["id"]) + "/duplicate", headers=headers(), json={}
    )
    assert response.status == 201 and not (await response.json())["enabled"]
    response = await client.post(
        BASE + "/test",
        headers=headers(),
        json={
            "message": "КАК ВОЙТИ?",
            "rule": {
                "name": "Проверка",
                "event": "keywords",
                "keywords": ["войти"],
                "template_id": template["id"],
            },
        },
    )
    result = await response.json()
    assert response.status == 200 and result["test_only"]
    assert (
        next(row for row in result["decisions"] if row["is_draft"])["text"]
        == "Здравствуйте, Алексей!"
    )
    platform.service.reply.assert_not_awaited()
    assert platform.backend.reply_history() == []
    # Editing a linked template is explicit and uses an optimistic revision.
    response = await client.patch(
        BASE + "/templates/" + str(template["id"]),
        headers=headers(),
        json={
            "name": "Помощь",
            "text": "Новый ответ",
            "revision": 999,
        },
    )
    assert response.status == 409
    response = await client.delete(BASE + "/templates/" + str(template["id"]), headers=headers())
    assert response.status == 400
    response = await client.get(BASE, headers=headers())
    assert (await response.json())["templates"][0]["rules"]


async def test_manager_can_use_quick_replies_but_cannot_edit_shared_configuration(panel):
    client, platform = panel
    template = platform.backend.reply_template_save(
        {"name": "Привет", "text": "Здравствуйте, {buyer_name}"}, 123
    )
    platform.service.role = "manager"
    for path, method, data in [
        ("/settings", "patch", {"enabled": True}),
        ("/rules", "post", {"name": "Нет", "event": "message", "text": "Нет"}),
        ("/templates", "post", {"name": "Нет", "text": "Нет"}),
        ("/categories", "post", {"name": "Нет", "product_ids": []}),
        ("/templates/" + str(template["id"]), "delete", None),
    ]:
        response = await getattr(client, method)(
            BASE + path, headers=headers(), **({"json": data} if data else {})
        )
        assert response.status == 403
    platform.service.chat_history = AsyncMock(
        return_value={"chat": {"id": CHAT, "buyer": "Иван"}, "messages": []}
    )
    response = await client.post(
        BASE + f"/templates/{template['id']}/render", headers=headers(), json={"chat": CHAT}
    )
    assert response.status == 200 and (await response.json())["text"] == "Здравствуйте, Иван"
    response = await client.post(
        BASE + f"/templates/{template['id']}/usage", headers=headers(), json={"favorite": True}
    )
    assert response.status == 200
    response = await client.patch(
        BASE + "/chats/" + CHAT, headers=headers(), json={"paused": True, "needs_attention": True}
    )
    assert response.status == 200 and not (await response.json())["active"]


async def test_category_delete_owner_only_and_category_links(panel):
    client, platform = panel
    product = platform.backend.create_product("Аккаунт", "account")
    response = await client.post(
        BASE + "/categories",
        headers=headers(),
        json={"name": "Игры", "product_ids": [product]},
    )
    assert response.status == 200
    category = (await response.json())["categories"][0]
    path = BASE + "/categories/" + str(category["id"])

    platform.service.role = "manager"
    response = await client.delete(path, headers=headers())
    assert response.status == 403
    platform.service.role = "owner"
    assert platform.backend.reply_categories() == [category]

    rule = platform.backend.reply_rule_save(
        {
            "name": "Ответ для игр",
            "scope": "categories",
            "category_ids": [category["id"]],
            "text": "Ответ",
        },
        123,
    )
    response = await client.delete(path, headers=headers())
    assert response.status == 400
    assert "Ответ для игр" in (await response.json())["error"]
    assert platform.backend.reply_categories() == [category]
    platform.backend.reply_rule_delete(rule["id"], 123)

    response = await client.delete(path, headers=headers())
    assert response.status == 200 and (await response.json()) == {"deleted": True}
    assert platform.backend.reply_categories() == []
    assert platform.backend.product(product)["id"] == product
    response = await client.delete(path, headers=headers())
    assert response.status == 400
    response = await client.delete(BASE + "/categories/0", headers=headers())
    assert response.status == 400


async def test_shop_resource_ids_and_unknown_variables_are_rejected(panel):
    client, _ = panel
    for path in ["/api/shops/2/automation", BASE, BASE + "/history", BASE + "/templates"]:
        response = await client.get(
            path, headers=headers(456) if "/shops/1/" in path else headers()
        )
        assert response.status == 403
    response = await client.post(
        BASE + "/rules",
        headers=headers(),
        json={"name": "Нет", "event": "message", "text": "{payload}"},
    )
    assert response.status == 400
    for data in [
        dict(name="Нет", event="message", text="Текст", product_ids=[True]),
        dict(name="Нет", event="message", template_id=999),
        dict(name="Нет", event="message", text="Текст", enabled=1),
    ]:
        response = await client.post(BASE + "/rules", headers=headers(), json=data)
        assert response.status == 400


async def test_simulation_can_select_an_unbound_local_product(panel):
    client, platform = panel
    product = platform.backend.create_product("Инструкция", "account")
    response = await client.post(
        BASE + "/test",
        headers=headers(),
        json={
            "message": "Войти",
            "product_id": product,
            "rule": {
                "name": "Товар",
                "event": "message",
                "scope": "products",
                "product_ids": [product],
                "text": "{product_name}",
            },
        },
    )
    result = await response.json()
    assert response.status == 200 and result["decisions"][0]["matched"]
    assert result["decisions"][0]["text"] == "Инструкция"


async def test_chat_access_is_verified_before_quick_reply_render_or_pause(panel):
    client, platform = panel
    template = platform.backend.reply_template_save({"name": "Привет", "text": "Ответ"}, 123)
    platform.service.chat_history = AsyncMock(side_effect=ValueError("Чат недоступен"))
    response = await client.patch(BASE + "/chats/" + CHAT, headers=headers(), json={"paused": True})
    assert response.status == 400
    assert not platform.backend.reply_chat(CHAT)["paused"]
    response = await client.post(
        BASE + f"/templates/{template['id']}/render", headers=headers(), json={"chat": CHAT}
    )
    assert response.status == 400


async def test_simulation_uses_real_tie_order_and_replaces_edited_rule(panel):
    client, platform = panel
    first = platform.backend.reply_rule_save(
        {"name": "Первый", "event": "message", "text": "Первый", "enabled": True}, 123
    )
    second = platform.backend.reply_rule_save(
        {"name": "Второй", "event": "message", "text": "Второй", "enabled": True}, 123
    )
    data = {
        "message": "Привет",
        "rule": {"name": "Черновик", "event": "message", "text": "Черновик"},
    }
    response = await client.post(BASE + "/test", headers=headers(), json=data)
    result = await response.json()
    assert [row["rule_id"] for row in result["decisions"] if row["matched"]] == [first["id"]]
    assert len([row for row in result["decisions"] if row["is_draft"]]) == 1
    response = await client.post(
        BASE + "/test", headers=headers(), json=data | {"rule_id": second["id"]}
    )
    result = await response.json()
    assert len(result["decisions"]) == 2
    assert next(row for row in result["decisions"] if row["is_draft"])["rule_id"] == second["id"]


async def test_simulation_explains_priority_and_uses_shop_timezone_for_schedule(panel):
    client, platform = panel
    product = platform.backend.create_product("Игра", "account")
    category = platform.backend.reply_category_save("Игры", [product], 123)[0]
    platform.backend.reply_settings_save(
        {
            "timezone": "Europe/Moscow",
            "days": [0],
            "start": "09:00",
            "end": "18:00",
        },
        123,
    )
    global_rule = platform.backend.reply_rule_save(
        {
            "name": "Весь магазин",
            "event": "message",
            "scope": "shop",
            "priority": 1000,
            "enabled": True,
            "text": "Общий ответ",
        },
        123,
    )
    category_rule = platform.backend.reply_rule_save(
        {
            "name": "Категория",
            "event": "message",
            "scope": "categories",
            "category_ids": [category["id"]],
            "priority": 0,
            "schedule": "outside",
            "enabled": True,
            "text": "Ответ вне рабочего времени",
        },
        123,
    )
    product_rule = platform.backend.reply_rule_save(
        {
            "name": "Конкретный товар",
            "event": "message",
            "scope": "products",
            "product_ids": [product],
            "priority": -1000,
            "schedule": "working",
            "enabled": True,
            "text": "Ответ в рабочее время",
        },
        123,
    )

    for at, expected in [
        ("2026-10-26T10:00", product_rule["id"]),
        ("2026-10-26T20:00", category_rule["id"]),
    ]:
        response = await client.post(
            BASE + "/test",
            headers=headers(),
            json={"message": "Когда придёт товар?", "product_id": product, "at": at},
        )
        assert response.status == 200
        result = await response.json()
        assert result["test_only"] is True
        decisions = result["decisions"]
        assert [row["rule_id"] for row in decisions] == [
            product_rule["id"],
            category_rule["id"],
            global_rule["id"],
        ]
        assert [row["position"] for row in decisions] == [1, 2, 3]
        assert [row["scope"] for row in decisions] == ["products", "categories", "shop"]
        assert [row["priority"] for row in decisions] == [-1000, 0, 1000]
        chosen = [row for row in decisions if row["matched"]]
        assert [row["rule_id"] for row in chosen] == [expected]
        # Past preview times do not hide rules on account of their activation date.
        assert all("до включения правила" not in row["reason"] for row in decisions)
        assert expected == global_rule["id"] or any(
            "Первым выбрано правило «" in row["reason"]
            for row in decisions
            if row["rule_id"] == global_rule["id"]
        )

    assert platform.backend.reply_history() == []


async def test_simulation_rejects_invalid_shop_local_timestamps(panel):
    client, _ = panel
    for at in [
        None,
        "",
        "2026-10-26",
        "2026-02-30T12:00",
        "2026-10-26T12:00+03:00",
        "2026-10-26T12:00:00",
        "1850-10-26T12:00",
    ]:
        response = await client.post(
            BASE + "/test",
            headers=headers(),
            json={"message": "Пример сообщения", "at": at},
        )
        assert response.status == 400, (at, await response.text())
