"""Owner-only finance routes. HTTP validation lives here; accounting stays in Store."""

from uuid import UUID

from aiohttp import web

from .http import ACTOR, ApiError, body, identifier, positive, string


def register_finance(app, platform, service):
    async def owned(request):
        try:
            await platform.registry.owned(request[ACTOR].id, identifier(request, "shop"))
        except ValueError as exc:
            raise ApiError(403, "Финансы доступны только владельцу магазина.") from exc
        return await service(request)

    async def overview(request):
        current = await owned(request)
        return web.json_response(await current.store.finance_overview())

    async def dashboard(request):
        current = await owned(request)
        try:
            days = int(request.query.get("days", "30"))
        except ValueError as exc:
            raise ApiError(400, "Выберите период: 7, 30 или 90 дней.") from exc
        return web.json_response(
            await current.store.finance_dashboard(
                days, timezone_name=request.query.get("timezone", "UTC")
            )
        )

    async def operations(request):
        current = await owned(request)
        try:
            limit = int(request.query.get("limit", "50"))
            offset = int(request.query.get("offset", "0"))
        except ValueError as exc:
            raise ApiError(400, "Некорректная пагинация.") from exc
        records = await current.store.finance_list_operations(limit, offset)
        return web.json_response({"operations": records, "limit": limit, "offset": offset})

    async def expense(request):
        current = await owned(request)
        data = await body(
            request,
            {"amount_cents", "category", "memo", "account", "idempotency_key"},
            {"amount_cents", "category", "idempotency_key"},
        )
        amount = positive(data["amount_cents"])
        category = string(data["category"], maximum=32, name="Категория")
        memo = string(data.get("memo", ""), maximum=500, name="Описание")
        account = string(data.get("account", "cash"), maximum=32, name="Счёт")
        request_id = string(data["idempotency_key"], maximum=64, name="Ключ запроса")
        try:
            UUID(request_id)
        except ValueError as exc:
            raise ApiError(400, "Некорректный ключ запроса.") from exc
        result = await current.store.finance_add_expense(
            amount, category, memo, account, request_id, request[ACTOR].id
        )
        return web.json_response(result, status=201)

    async def reverse(request):
        current = await owned(request)
        result = await current.store.finance_reverse_expense(
            identifier(request, "operation"), request[ACTOR].id
        )
        return web.json_response(result)

    async def delete_expense(request):
        current = await owned(request)
        result = await current.store.finance_delete_expense(
            identifier(request, "operation"), request[ACTOR].id
        )
        return web.json_response(result)

    def stock_kind(request):
        result = request.query.get("stock_kind", "main")
        if result not in {"main", "bonus"}:
            raise ApiError(400, "Неизвестный тип склада.")
        return result

    async def product_cost(request):
        current = await owned(request)
        return web.json_response(
            await current.store.finance_product_cost(
                identifier(request, "product"), stock_kind(request)
            )
        )

    async def update_product_cost(request):
        current = await owned(request)
        data = await body(
            request,
            {"stock_kind", "mode", "fixed_cost_cents", "revision"},
            {"stock_kind", "mode", "fixed_cost_cents", "revision"},
        )
        result = await current.store.finance_set_product_cost(
            identifier(request, "product"),
            data["stock_kind"],
            data["mode"],
            data["fixed_cost_cents"],
            data["revision"],
            request[ACTOR].id,
            apply_to_unpriced=True,
        )
        return web.json_response(result)

    async def batches(request):
        current = await owned(request)
        try:
            product_id = positive(int(request.query.get("product_id", "")))
        except ValueError as exc:
            raise ApiError(400, "Укажите товар для просмотра закупок.") from exc
        result = await current.store.finance_batches(product_id, stock_kind(request))
        return web.json_response({"batches": result})

    async def create_batch(request):
        current = await owned(request)
        data = await body(
            request,
            {
                "product_id",
                "stock_kind",
                "title",
                "quantity",
                "total_cents",
                "purchased_at",
                "note",
                "account",
                "idempotency_key",
            },
            {
                "product_id",
                "stock_kind",
                "title",
                "quantity",
                "total_cents",
                "purchased_at",
                "idempotency_key",
            },
        )
        result = await current.store.finance_create_batch(
            positive(data["product_id"]),
            data["stock_kind"],
            data["title"],
            data["quantity"],
            data["total_cents"],
            data["purchased_at"],
            data.get("note", ""),
            data.get("account", "cash"),
            request[ACTOR].id,
            idempotency_key=data["idempotency_key"],
        )
        return web.json_response(result, status=201)

    async def batch(request):
        current = await owned(request)
        return web.json_response(await current.store.finance_batch(identifier(request, "batch")))

    async def assign_batch(request):
        current = await owned(request)
        data = await body(request, {"unit_ids"}, {"unit_ids"})
        result = await current.store.finance_assign_batch(
            identifier(request, "batch"), data["unit_ids"], request[ACTOR].id
        )
        return web.json_response(result)

    async def assignable_units(request):
        current = await owned(request)
        try:
            offset = int(request.query.get("offset", "0"))
        except ValueError as exc:
            raise ApiError(400, "Некорректная страница склада.") from exc
        result = await current.store.finance_assignable_units(
            identifier(request, "product"), stock_kind(request), offset
        )
        return web.json_response(result)

    async def wallet_report(request):
        current = await owned(request)
        return web.json_response(await current.store.finance_wallet_report())

    async def wallet_observations(request):
        current = await owned(request)
        try:
            limit = int(request.query.get("limit", "50"))
            offset = int(request.query.get("offset", "0"))
        except ValueError as exc:
            raise ApiError(400, "Некорректная пагинация.") from exc
        return web.json_response(await current.store.finance_wallet_observations(limit, offset))

    async def wallet_sync(request):
        current = await owned(request)
        return web.json_response(await current.finance_sync_wallet_page())

    async def reconcile_pending(request):
        current = await owned(request)
        await body(request, set(), set())
        return web.json_response(await current.finance_reconcile_pending())

    async def wallet_match(request):
        current = await owned(request)
        data = await body(request, {"deal_id"}, {"deal_id"})
        deal_id = string(data["deal_id"], maximum=128, name="ID сделки")
        return web.json_response(await current.finance_reconcile_deal(deal_id))

    async def wallet_match_cost(request):
        current = await owned(request)
        data = await body(
            request,
            {"kind", "target", "transaction_id", "confirmed", "expected_target"},
            {"kind", "target", "transaction_id", "confirmed"},
        )
        return web.json_response(
            await current.store.finance_match_wallet_cost(
                string(data["kind"], maximum=20, name="Тип операции"),
                string(data["target"], maximum=128, name="Связанная операция"),
                string(data["transaction_id"], maximum=128, name="Транзакция"),
                data["confirmed"],
                request[ACTOR].id,
                expected_target=data.get("expected_target"),
            )
        )

    async def wallet_unmatch_cost(request):
        current = await owned(request)
        data = await body(
            request,
            {"kind", "transaction_id", "expected_target", "confirmed"},
            {"kind", "transaction_id", "expected_target", "confirmed"},
        )
        return web.json_response(
            await current.store.finance_unmatch_wallet_cost(
                string(data["kind"], maximum=20, name="Тип операции"),
                string(data["transaction_id"], maximum=128, name="Транзакция"),
                string(data["expected_target"], maximum=128, name="Предыдущая связь"),
                data["confirmed"],
                request[ACTOR].id,
            )
        )

    async def playerok_transactions(request):
        current = await owned(request)
        cursor = request.query.get("cursor")
        if cursor is not None and not 1 <= len(cursor) <= 512:
            raise ApiError(400, "Некорректный курсор истории.")
        return web.json_response(await current.finance_transactions(cursor))

    async def promotion_audit(request):
        current = await owned(request)
        try:
            limit = int(request.query.get("limit", "50"))
            offset = int(request.query.get("offset", "0"))
        except ValueError as exc:
            raise ApiError(400, "Некорректная пагинация.") from exc
        return web.json_response(await current.store.finance_promotion_audit(limit, offset))

    async def delivery_costs(request):
        current = await owned(request)
        try:
            limit = int(request.query.get("limit", "50"))
            offset = int(request.query.get("offset", "0"))
        except ValueError as exc:
            raise ApiError(400, "Некорректная пагинация.") from exc
        return web.json_response(await current.store.finance_delivery_costs(limit, offset))

    async def stock_cost(request):
        current = await owned(request)
        return web.json_response(
            await current.store.finance_unit_cost(stock_kind(request), identifier(request, "unit"))
        )

    async def capture_sale_cost(request):
        current = await owned(request)
        deal_id = string(request.match_info["deal"], maximum=100, name="Сделка")
        data = await body(request, {"stock_kind"}, {"stock_kind"})
        result = await current.store.finance_snapshot_sale_cost(deal_id, data["stock_kind"])
        return web.json_response(result)

    async def set_delivery_cost(request):
        current = await owned(request)
        deal_id = string(request.match_info["deal"], maximum=128, name="Сделка")
        data = await body(
            request,
            {"stock_kind", "cost_cents", "revision"},
            {"stock_kind", "cost_cents", "revision"},
        )
        result = await current.store.finance_set_delivery_cost(
            deal_id, data["stock_kind"], data["cost_cents"], data["revision"], request[ACTOR].id
        )
        return web.json_response(result)

    async def order_deliveries(request):
        current = await owned(request)
        deal = string(request.match_info["deal"], maximum=128, name="Сделка")
        return web.json_response(
            await current.store.finance_order_deliveries(deal),
            headers={"Cache-Control": "no-store"},
        )

    async def add_order_delivery(request):
        current = await owned(request)
        deal = string(request.match_info["deal"], maximum=128, name="Сделка")
        data = await body(
            request,
            {"kind", "quantity", "unit_cost_cents", "note", "idempotency_key"},
            {"kind", "quantity", "unit_cost_cents", "idempotency_key"},
        )
        result = await current.store.finance_add_extra_delivery(
            deal,
            data["kind"],
            data["quantity"],
            data["unit_cost_cents"],
            data.get("note", ""),
            data["idempotency_key"],
            request[ACTOR].id,
        )
        return web.json_response(result, status=201)

    async def return_order_delivery(request):
        current = await owned(request)
        deal = string(request.match_info["deal"], maximum=128, name="Сделка")
        data = await body(
            request, {"quantity", "revision", "confirmed"}, {"quantity", "revision", "confirmed"}
        )
        if data["confirmed"] is not True:
            raise ApiError(400, "Подтвердите, что аккаунты пригодны для продажи.")
        result = await current.store.finance_return_extra_delivery(
            deal,
            identifier(request, "entry"),
            data["quantity"],
            data["revision"],
            request[ACTOR].id,
        )
        return web.json_response(result)

    async def return_base_delivery(request):
        current = await owned(request)
        deal = string(request.match_info["deal"], maximum=128, name="Сделка")
        data = await body(
            request, {"returned", "revision", "confirmed"}, {"returned", "revision", "confirmed"}
        )
        if data["confirmed"] is not True:
            raise ApiError(400, "Подтвердите пригодность аккаунта и исправление затрат.")
        result = await current.store.finance_return_base_delivery(
            deal, request.match_info["kind"], data["returned"], data["revision"], request[ACTOR].id
        )
        return web.json_response(result)

    prefix = "/api/shops/{shop}/finance"
    app.router.add_put(prefix + "/orders/{deal}/base/{kind}/return", return_base_delivery)
    app.router.add_get(prefix + "/orders/{deal}/deliveries", order_deliveries)
    app.router.add_post(prefix + "/orders/{deal}/deliveries", add_order_delivery)
    app.router.add_put(prefix + "/orders/{deal}/deliveries/{entry}/return", return_order_delivery)
    app.router.add_get(prefix + "/overview", overview)
    app.router.add_get(prefix + "/dashboard", dashboard)
    app.router.add_put(prefix + "/deliveries/{deal}/cost", set_delivery_cost)
    app.router.add_get(prefix + "/operations", operations)
    app.router.add_post(prefix + "/expenses", expense)
    app.router.add_delete(prefix + "/expenses/{operation}", delete_expense)
    app.router.add_post(prefix + "/expenses/{operation}/reverse", reverse)
    app.router.add_get(prefix + "/products/{product}/cost", product_cost)
    app.router.add_put(prefix + "/products/{product}/cost", update_product_cost)
    app.router.add_get(prefix + "/batches", batches)
    app.router.add_post(prefix + "/batches", create_batch)
    app.router.add_get(prefix + "/batches/{batch}", batch)
    app.router.add_post(prefix + "/batches/{batch}/assign", assign_batch)
    app.router.add_get(prefix + "/products/{product}/assignable-units", assignable_units)
    app.router.add_get(prefix + "/wallet/report", wallet_report)
    app.router.add_get(prefix + "/wallet/observations", wallet_observations)
    app.router.add_post(prefix + "/wallet/sync", wallet_sync)
    app.router.add_post(prefix + "/wallet/match", wallet_match)
    app.router.add_post(prefix + "/wallet/reconcile", reconcile_pending)
    app.router.add_post(prefix + "/wallet/match-cost", wallet_match_cost)
    app.router.add_post(prefix + "/wallet/unmatch-cost", wallet_unmatch_cost)
    app.router.add_get(prefix + "/playerok/transactions", playerok_transactions)
    app.router.add_get(prefix + "/promotions", promotion_audit)
    app.router.add_get(prefix + "/deliveries", delivery_costs)
    app.router.add_get(prefix + "/stock/{unit}/cost", stock_cost)
    app.router.add_post(prefix + "/sales/{deal}/cost/snapshot", capture_sale_cost)
