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

    prefix = "/api/shops/{shop}/finance"
    app.router.add_get(prefix + "/overview", overview)
    app.router.add_get(prefix + "/operations", operations)
    app.router.add_post(prefix + "/expenses", expense)
    app.router.add_post(prefix + "/expenses/{operation}/reverse", reverse)
