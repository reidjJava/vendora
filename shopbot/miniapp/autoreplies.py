"""Tenant-authorized message automation API. Simulation never calls Playerok sends."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from aiohttp import web

from ..autoreplies import (
    CATEGORIES,
    DEFAULT_RULE,
    EVENTS,
    SCENARIOS,
    STATUSES,
    VARIABLES,
    render,
)
from ..chat import chat_id
from ..domain import utcnow
from .http import ACTOR, ApiError, body, identifier, positive


def register_autoreplies(app, service):
    prefix = "/api/shops/{shop}/automation"

    async def current(request, *, edit=False):
        value = await service(request)
        if edit and value.role != "owner":
            raise ApiError(403, "Настройки автоответов и общие шаблоны изменяет владелец магазина.")
        return value

    async def overview(request):
        value = await current(request)
        return web.json_response(
            dict(
                settings=await value.store.reply_settings(),
                rules=await value.store.reply_rules(),
                templates=await value.store.reply_templates(request[ACTOR].id),
                categories=await value.store.reply_categories(),
                products=await value.store.catalog_products(),
                variables=VARIABLES,
                events=EVENTS,
                template_categories=CATEGORIES,
                scenarios=SCENARIOS,
                statuses=STATUSES,
                stats=await value.store.reply_stats(),
                can_edit=value.role == "owner",
                health=await value.store.setting("health:Сообщения") or "unknown",
            )
        )

    async def settings(request):
        value = await current(request, edit=True)
        data = await body(
            request,
            {
                "enabled",
                "manual_pause_minutes",
                "chat_interval",
                "timezone",
                "days",
                "start",
                "end",
            },
        )
        return web.json_response(await value.store.reply_settings_save(data, request[ACTOR].id))

    async def rules(request):
        value = await current(request)
        return web.json_response({"rules": await value.store.reply_rules()})

    async def rule_save(request):
        value = await current(request, edit=True)
        data = await body(request, set(DEFAULT_RULE) | {"name", "revision"}, {"name", "event"})
        revision = data.pop("revision", None)
        rule = identifier(request, "rule") if "rule" in request.match_info else None
        if rule is not None:
            positive(revision)
        result = await value.store.reply_rule_save(data, request[ACTOR].id, rule, revision)
        return web.json_response(result, status=200 if rule else 201)

    async def rule_delete(request):
        value = await current(request, edit=True)
        await value.store.reply_rule_delete(identifier(request, "rule"), request[ACTOR].id)
        return web.json_response({"deleted": True})

    async def rule_duplicate(request):
        value = await current(request, edit=True)
        await body(request, set())
        row = next(
            (r for r in await value.store.reply_rules() if r["id"] == identifier(request, "rule")),
            None,
        )
        if not row:
            raise ApiError(404, "Правило недоступно.")
        data = {k: row[k] for k in DEFAULT_RULE}
        data.update(name=row["name"][:90] + " (копия)", enabled=False)
        return web.json_response(
            await value.store.reply_rule_save(data, request[ACTOR].id), status=201
        )

    async def templates(request):
        value = await current(request)
        return web.json_response(
            {"templates": await value.store.reply_templates(request[ACTOR].id)}
        )

    async def template_save(request):
        value = await current(request, edit=True)
        data = await body(
            request,
            {"name", "text", "category", "keywords", "product_ids", "revision"},
            {"name", "text"},
        )
        revision = data.pop("revision", None)
        target = identifier(request, "template") if "template" in request.match_info else None
        if target is not None:
            positive(revision)
        return web.json_response(
            await value.store.reply_template_save(data, request[ACTOR].id, target, revision),
            status=200 if target else 201,
        )

    async def template_delete(request):
        value = await current(request, edit=True)
        await value.store.reply_template_delete(identifier(request, "template"), request[ACTOR].id)
        return web.json_response({"deleted": True})

    async def template_duplicate(request):
        value = await current(request, edit=True)
        await body(request, set())
        row = next(
            (
                r
                for r in await value.store.reply_templates(request[ACTOR].id)
                if r["id"] == identifier(request, "template")
            ),
            None,
        )
        if not row:
            raise ApiError(404, "Шаблон недоступен.")
        data = {k: row[k] for k in ("name", "text", "category", "keywords", "product_ids")}
        data["name"] = row["name"][:90] + " (копия)"
        return web.json_response(
            await value.store.reply_template_save(data, request[ACTOR].id), status=201
        )

    async def template_use(request):
        value = await current(request)
        data = await body(request, {"favorite"})
        if "favorite" in data and type(data["favorite"]) is not bool:
            raise ApiError(400, "Проверьте отметку избранного.")
        await value.store.reply_template_use(
            identifier(request, "template"), request[ACTOR].id, **data
        )
        return web.json_response({"saved": True})

    async def template_render(request):
        value = await current(request)
        data = await body(request, {"chat", "deal_id"}, {"chat"})
        target = chat_id(data["chat"])
        history = await value.chat_history(target)
        row = next(
            (
                r
                for r in await value.store.reply_templates(request[ACTOR].id)
                if r["id"] == identifier(request, "template")
            ),
            None,
        )
        if not row:
            raise ApiError(404, "Шаблон недоступен.")
        messages = sorted(
            (
                m
                for m in history["messages"]
                if not m.get("deleted") and not m.get("outgoing") and not m.get("system")
            ),
            key=lambda m: (m["created_at"], m["id"]),
        )
        last = messages[-1] if messages else {}
        # Use an explicitly selected, seller-owned deal. In a multi-order
        # conversation, do not silently guess which credentials or order number
        # belong in the quick response.
        deals = history["chat"].get("deals") or []
        allowed = {deal["id"] for deal in deals}
        selected = data.get("deal_id")
        if selected is not None:
            selected = chat_id(selected)
            if selected not in allowed:
                raise ApiError(400, "Указанный заказ не относится к переписке.")
        elif len(deals) == 1:
            selected = deals[0]["id"]
        elif last.get("deal_id") in allowed:
            selected = last["deal_id"]
        details = await value.chat_deal(target, selected) if selected else {}
        context = dict(
            buyer_name=history["chat"]["buyer"],
            shop_name=value.shop_name,
            product_name=details.get("name") or (last.get("item") or {}).get("name", ""),
            order_id=details.get("id") or "",
        )
        text, variables = render(row["text"], context)
        return web.json_response({"text": text, "variables": variables})

    async def test(request):
        value = await current(request)
        data = await body(
            request,
            {
                "rule",
                "rule_id",
                "message",
                "event",
                "product_id",
                "deal_status",
                "first",
                "has_delivery",
                "at",
            },
            {"message"},
        )
        if not isinstance(data["message"], str) or len(data["message"]) > 4000:
            raise ApiError(400, "Введите пример сообщения до 4000 символов.")
        kind = data.get("event", "message")
        if kind not in {"message", "paid", "delivered", "completed", "problem", "refund"}:
            raise ApiError(400, "Выберите тестовое событие.")
        for key in ("first", "has_delivery"):
            if key in data and type(data[key]) is not bool:
                raise ApiError(400, "Проверьте тестовые условия.")
        if data.get("deal_status", "PAID") not in {
            "PAID",
            "SENT",
            "CONFIRMED",
            "ROLLED_BACK",
            "FAILED",
            "",
        }:
            raise ApiError(400, "Проверьте состояние сделки.")
        simulated_at = utcnow()
        if "at" in data:
            raw_at = data["at"]
            if not isinstance(raw_at, str) or len(raw_at) != 16:
                raise ApiError(400, "Укажите дату и время примера в формате ГГГГ-ММ-ДД ЧЧ:ММ.")
            try:
                local_at = datetime.fromisoformat(raw_at)
                if (
                    local_at.tzinfo is not None
                    or local_at.isoformat(timespec="minutes") != raw_at
                    or not 2000 <= local_at.year <= 2100
                ):
                    raise ValueError("Invalid local timestamp")
                settings = await value.store.reply_settings()
                simulated_at = (
                    local_at.replace(tzinfo=ZoneInfo(settings["timezone"]))
                    .astimezone(UTC)
                    .isoformat()
                )
            except (ValueError, TypeError):
                raise ApiError(400, "Проверьте дату и время примера.") from None
        event = dict(
            kind=kind,
            key="preview",
            chat_id="preview",
            created_at=simulated_at,
            buyer_id="preview",
            buyer_name="Алексей",
            shop_name=value.shop_name,
            order_id="Пример заказа",
            product_name="Пример товара",
            text=data["message"],
            deal_status=data.get("deal_status", "PAID"),
            first=data.get("first", True),
            has_delivery=data.get("has_delivery", False),
        )
        if data.get("product_id") is not None:
            product_id = positive(data["product_id"])
            product = await value.store.catalog_product(product_id)
            event["product_name"] = product["name"]
            event["test_product_id"] = product_id
            if product["listings"]:
                event["item_id"] = product["listings"][0]["item_id"]
        ruleset = await value.store.reply_rules()
        if "rule" in data:
            from ..autoreplies import rule_config

            edited_id = positive(data["rule_id"]) if "rule_id" in data else None
            if edited_id is not None and not any(r["id"] == edited_id for r in ruleset):
                raise ApiError(404, "Правило недоступно.")
            simulated_id = edited_id or (max((r["id"] for r in ruleset), default=0) + 1)
            rule = rule_config(data["rule"])
            rule.update(
                id=simulated_id,
                revision=1,
                activated_at=event["created_at"],
                enabled=True,
                _draft=True,
            )
            ruleset = [rule] + [r for r in ruleset if r["id"] != edited_id]
            from ..autoreplies import rank

            ruleset.sort(key=rank)
        _, decisions = await value.store.reply_decisions(event, rules=ruleset, preview=True)
        for position, row in enumerate(decisions, start=1):
            row["is_draft"] = bool(row["rule"].get("_draft"))
            row["priority"] = row["rule"]["priority"]
            row["scope"] = row["rule"]["scope"]
            row["position"] = position
            row.pop("rule")
        return web.json_response({"decisions": decisions, "test_only": True})

    async def history(request):
        value = await current(request)
        before = request.query.get("before", str(2**63 - 1))
        if not before.isascii() or not before.isdigit() or len(before) > 19:
            raise ApiError(400, "Неверная страница журнала.")
        return web.json_response(
            {"history": await value.store.reply_history(positive(int(before)))}
        )

    async def stats(request):
        value = await current(request)
        return web.json_response(await value.store.reply_stats())

    async def resolve(request):
        value = await current(request)
        await body(request, set())
        target = identifier(request, "record")
        row = await value.store.one("SELECT chat_id FROM reply_history WHERE id=?", (target,))
        if not row:
            raise ApiError(404, "Отправка недоступна.")
        await value.chat_history(row["chat_id"])
        await value.store.reply_resolve(target, request[ACTOR].id)
        return web.json_response({"resolved": True})

    async def chat_settings(request):
        value = await current(request)
        target = chat_id(request.match_info["chat"])
        await value.chat_history(target)  # Verify actual Playerok conversation ownership.
        if request.method == "GET":
            return web.json_response(await value.store.reply_chat(target))
        data = await body(request, {"paused", "needs_attention"})
        return web.json_response(await value.store.reply_chat_save(target, data, request[ACTOR].id))

    async def category_save(request):
        value = await current(request, edit=True)
        data = await body(request, {"name", "product_ids"}, {"name", "product_ids"})
        category = identifier(request, "category") if "category" in request.match_info else None
        return web.json_response(
            {
                "categories": await value.store.reply_category_save(
                    data["name"], data["product_ids"], request[ACTOR].id, category
                )
            }
        )

    async def category_delete(request):
        value = await current(request, edit=True)
        await value.store.reply_category_delete(identifier(request, "category"), request[ACTOR].id)
        return web.json_response({"deleted": True})

    app.router.add_get(prefix, overview)
    app.router.add_patch(prefix + "/settings", settings)
    app.router.add_get(prefix + "/rules", rules)
    app.router.add_post(prefix + "/rules", rule_save)
    app.router.add_patch(prefix + "/rules/{rule}", rule_save)
    app.router.add_delete(prefix + "/rules/{rule}", rule_delete)
    app.router.add_post(prefix + "/rules/{rule}/duplicate", rule_duplicate)
    app.router.add_get(prefix + "/templates", templates)
    app.router.add_post(prefix + "/templates", template_save)
    app.router.add_patch(prefix + "/templates/{template}", template_save)
    app.router.add_delete(prefix + "/templates/{template}", template_delete)
    app.router.add_post(prefix + "/templates/{template}/duplicate", template_duplicate)
    app.router.add_post(prefix + "/templates/{template}/usage", template_use)
    app.router.add_post(prefix + "/templates/{template}/render", template_render)
    app.router.add_post(prefix + "/test", test)
    app.router.add_get(prefix + "/history", history)
    app.router.add_post(prefix + "/history/{record}/resolve", resolve)
    app.router.add_get(prefix + "/stats", stats)
    app.router.add_get(prefix + "/chats/{chat}", chat_settings)
    app.router.add_patch(prefix + "/chats/{chat}", chat_settings)
    app.router.add_post(prefix + "/categories", category_save)
    app.router.add_patch(prefix + "/categories/{category}", category_save)
    app.router.add_delete(prefix + "/categories/{category}", category_delete)
