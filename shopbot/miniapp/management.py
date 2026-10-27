"""Shop, team, order and promotion routes. Playerok calls use the shared command facade."""

from aiohttp import web

from ..contracts import TokenError, UnauthorizedError
from ..management import revision
from ..notification_categories import CATEGORIES
from .confirmations import Confirmations
from .http import ACTOR, ApiError, body, identifier, positive, string


def register_management(app, settings, platform, service):
    registry = platform.registry
    confirmations = Confirmations()

    async def managed(request, *, owner=False, disabled=True):
        try:
            actor, shop = request[ACTOR].id, identifier(request, "shop")
            if owner:
                return await registry.owned(actor, shop, include_disabled=disabled)
            return await registry.managed(actor, shop, include_disabled=disabled)
        except ValueError as exc:
            raise ApiError(403, "Магазин недоступен или недостаточно прав.") from exc

    async def detail(request):
        row = await managed(request)
        result = {key: row[key] for key in ("id", "name", "enabled", "role", "seller_id")}
        if row["enabled"]:
            current = await service(request)
            result.update(last_poll=current.last_poll, last_error=current.last_error)
        return web.json_response(result)

    async def seller_profile(request):
        # Wallet is financial account information. Never expose it to store managers.
        await managed(request, owner=True, disabled=False)
        current = await service(request)
        section = request.query.get("section", "all")
        if section not in {"all", "balance", "rating"}:
            raise ApiError(400, "Неизвестный раздел профиля")
        try:
            result = await (
                current.account_snapshot()
                if section == "all"
                else current.account_snapshot(section=section)
            )
        except (TokenError, UnauthorizedError) as exc:
            raise ApiError(409, "Сессия Playerok истекла. Переподключите магазин.") from exc
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def seller_reviews(request):
        await managed(request, owner=True, disabled=False)
        cursor = request.query.get("cursor")
        if cursor is not None:
            cursor = string(cursor, maximum=256, name="Курсор отзывов")
        current = await service(request)
        return web.json_response(await current.seller_reviews(cursor))

    async def snapshot(request, action, target, parameters):
        if not isinstance(parameters, dict):
            raise ApiError(400, "Проверьте параметры.")
        row = await managed(request, owner=action in {"delete", "member_revoke", "revoke_invites"})
        base = revision({key: row[key] for key in ("id", "name", "enabled", "seller_id")})
        if action in {"delete", "disable", "revoke_invites"}:
            if target is not None or parameters:
                raise ApiError(400, "Лишние параметры действия.")
            summaries = {
                "delete": (
                    f"Удалить магазин «{row['name']}»? "
                    "Подключение, товары, весь склад, история сделок и настройки "
                    "будут удалены без восстановления в боте. "
                    "Объявления и сделки на самом Playerok останутся."
                ),
                "disable": (
                    f"Отключить магазин «{row['name']}»? "
                    "Выдача и поднятия остановятся. Товары, склад и история сохранятся."
                ),
                "revoke_invites": (
                    "Отозвать все неиспользованные приглашения этого магазина? "
                    "Уже принятые участники сохранят доступ."
                ),
            }
            if action == "disable" and not row["enabled"]:
                raise ApiError(409, "Магазин уже отключён.")
            return base, summaries[action]
        if action == "member_revoke":
            positive(target)
            if parameters or target == row["owner_id"]:
                raise ApiError(400, "Нельзя отозвать доступ владельца.")
            member = next(
                (
                    item
                    for item in await registry.members(request[ACTOR].id, row["id"])
                    if item["user_id"] == target
                ),
                None,
            )
            if not member:
                raise ApiError(409, "Участник уже удалён.")
            return (
                revision(member),
                (
                    f"Отозвать доступ участника «{member['display_name'] or target}»? "
                    "Он больше не сможет управлять этим магазином."
                ),
            )
        current = await service(request)
        store = current.store
        if action == "budget":
            amount = parameters.get("cents")
            if (
                target is not None
                or set(parameters) != {"cents", "revision"}
                or type(amount) is not int
                or not 0 <= amount <= 1000000
            ):
                raise ApiError(400, "Дневной бюджет: 0–10000 ₽.")
            value = await store.management_budget()
            if parameters["revision"] != value["revision"]:
                raise ApiError(409, "Бюджет изменился. Обновите раздел.")
            return (
                value["revision"],
                (
                    f"Установить дневной бюджет {amount / 100:g} ₽? "
                    "Это разрешает списания за поднятия и перевыставления с Premium "
                    "в пределах бюджета и лимитов товаров и лотов. "
                    "Сутки считаются по UTC. Ноль запрещает платное продвижение."
                ),
            )
        if action == "retry":
            deal = string(target, maximum=128, name="Сделка")
            value = await store.management_order(deal)
            if (
                set(parameters) != {"reviewed"}
                or parameters["reviewed"] is not True
                or not value["can_retry"]
            ):
                raise ApiError(409, "Для этой сделки ручной повтор недоступен.")
            return (
                value["revision"],
                (
                    f"Повторить выдачу для сделки {deal}? "
                    "Вы подтвердили ручную сверку всех частей в чате Playerok. "
                    "Задержанное сообщение может появиться позже: при сомнении отмените повтор. "
                    "Будут отправлены те же данные, новая единица склада не расходуется."
                ),
            )
        if action not in {"listing_save", "bump", "discontinue", "review"}:
            raise ApiError(400, "Неизвестное действие.")
        positive(target)
        value = await store.management_listing(target)
        if action == "listing_save":
            legacy = set(parameters) == {"enabled", "interval", "cost", "revision"}
            fields = {
                "enabled",
                "interval",
                "cost",
                "mode",
                "threshold",
                "renewal_tariff_id",
                "confirmed",
                "revision",
            }
            if not legacy and set(parameters) != fields:
                raise ApiError(400, "Проверьте настройки лота.")
            mode = "interval" if legacy else parameters["mode"]
            threshold = 5 if legacy else parameters["threshold"]
            tariff_id = "" if legacy else parameters["renewal_tariff_id"]
            confirmed = False if legacy else parameters["confirmed"]
            if (
                type(parameters["enabled"]) is not bool
                or type(parameters["interval"]) is not int
                or (parameters["interval"] != 0 and not 30 <= parameters["interval"] <= 10080)
                or type(parameters["cost"]) is not int
                or not 0 <= parameters["cost"] <= 100000
                or type(mode) is not str
                or mode not in {"off", "interval", "position"}
                or type(threshold) is not int
                or not 1 <= threshold <= 1000
                or not isinstance(tariff_id, str)
                or len(tariff_id) > 128
                or type(confirmed) is not bool
                or (mode == "off" and parameters["interval"] != 0)
                or (mode != "off" and parameters["interval"] == 0)
                or (mode == "position" and (not tariff_id or not confirmed))
            ):
                raise ApiError(400, "Проверьте режим, порог, интервал и подтверждённый тариф.")
            if parameters["revision"] != value["revision"]:
                raise ApiError(409, "Лот изменился. Обновите карточку.")
            if mode == "position":
                schedule = (
                    f"проверять позицию каждые 10 мин, поднимать при позиции хуже "
                    f"{threshold}; минимум {parameters['interval']} мин между платежами"
                )
                payment_note = (
                    f"Вы явно подтвердили, что тариф {tariff_id} соответствует "
                    "кнопке «Обновить Премиум» на Playerok. "
                    "Платёж возможен только при активном Premium, совпадении тарифа "
                    "и соблюдении всех лимитов."
                )
            else:
                schedule = (
                    f"каждые {parameters['interval']} мин"
                    if mode == "interval" and parameters["enabled"]
                    else "выключено"
                )
                payment_note = (
                    "Платное расписание разрешает списания с баланса Playerok."
                    if mode == "interval" and parameters["enabled"] and parameters["cost"]
                    else "При нулевом лимите используются только бесплатные тарифы."
                    if not parameters["cost"]
                    else "Автоматические платные поднятия выключены."
                )
            return (
                value["revision"],
                (
                    f"Сохранить лот «{value['name']}»? "
                    f"Привязка: {'включена' if parameters['enabled'] else 'отключена'}. "
                    f"Автоподнятие: {schedule}. До {parameters['cost'] / 100:g} ₽ за операцию "
                    f"в пределах дневного бюджета. {payment_note}"
                ),
            )
        if action == "review":
            if (
                set(parameters) != {"charged"}
                or type(parameters["charged"]) is not bool
                or not value["uncertain"]
            ):
                raise ApiError(400, "Нет операции для проверки.")
            return value["revision"], "Вы проверили историю операций Playerok? " + (
                "Подтвердить, что списание было, и снять блокировку повторов."
                if parameters["charged"]
                else "Подтвердить отсутствие списания и разрешить новые поднятия."
            )
        if action == "bump":
            if (
                set(parameters) != {"max_cost"}
                or type(parameters["max_cost"]) is not int
                or parameters["max_cost"] != value["bump_max_cost"]
            ):
                raise ApiError(409, "Лимит лота изменился. Обновите карточку.")
            return (
                value["revision"],
                (
                    f"Поднять «{value['name']}» сейчас? "
                    f"Стоимость — до {value['bump_max_cost'] / 100:g} ₽ "
                    "в пределах дневного бюджета. Операция может списать средства "
                    "с баланса Playerok."
                ),
            )
        if parameters:
            raise ApiError(400, "Лишние параметры действия.")
        return value[
            "revision"
        ], f"Снять «{value['name']}» с продажи на Playerok? Привязка и автоподнятие отключатся."

    async def issue(request):
        value = await body(request, {"action", "target", "parameters"}, {"action"})
        action = string(value["action"], maximum=40, name="Действие")
        target, parameters = value.get("target"), value.get("parameters", {})
        version, summary = await snapshot(request, action, target, parameters)
        return web.json_response(
            confirmations.issue(
                request[ACTOR].id,
                identifier(request, "shop"),
                action,
                target,
                parameters,
                version,
                summary,
            )
        )

    async def perform(request):
        value = await body(
            request, {"action", "target", "parameters", "confirmation"}, {"action", "confirmation"}
        )
        action = string(value["action"], maximum=40, name="Действие")
        target, parameters = value.get("target"), value.get("parameters", {})
        version, _ = await snapshot(request, action, target, parameters)
        actor, shop = request[ACTOR].id, identifier(request, "shop")
        confirmations.consume(
            value["confirmation"], actor, shop, action, target, parameters, version
        )
        if action == "delete":
            await platform.delete(actor, shop)
        elif action == "disable":
            await platform.disable(actor, shop)
        elif action == "member_revoke":
            await registry.revoke_member(actor, shop, target)
        elif action == "revoke_invites":
            await registry.revoke_invites(actor, shop)
        else:
            current = await service(request)
            if action == "bump":
                message = await current.bump(target, manual=True, max_cost=parameters["max_cost"])
                return web.json_response({"message": message})
            if action == "discontinue":
                await current.discontinue(target, actor)
            elif action == "retry":
                await current.process(target, manual_retry=True, actor=actor)
            elif action == "review":
                await current.store.management_review(target, parameters["charged"], version, actor)
            elif action == "budget":
                await current.store.management_save_budget(parameters["cents"], version, actor)
            elif action == "listing_save":
                await current.store.management_save_listing(
                    target,
                    {key: val for key, val in parameters.items() if key != "revision"},
                    version,
                    actor,
                )
        return web.json_response({"done": True})

    async def restore(request):
        await managed(request)
        await body(request, set())
        await registry.restore(request[ACTOR].id, identifier(request, "shop"))
        return web.json_response({"restored": True})

    async def check(request):
        current = await service(request)
        await body(request, set())
        name = await current.check_connection()
        return web.json_response(
            {"name": name, "last_poll": current.last_poll, "last_error": current.last_error}
        )

    async def listings(request):
        current = await service(request)
        return web.json_response(
            {
                "listings": await current.store.management_listings(),
                "budget": await current.store.management_budget(),
            }
        )

    async def listing(request):
        current = await service(request)
        return web.json_response(
            await current.store.management_listing(identifier(request, "listing"))
        )

    async def promotion_diagnostics(request):
        current = await service(request)
        listing_id = identifier(request, "listing")
        await current.store.management_listing(listing_id)
        return web.json_response(await current.promotion_diagnostics(listing_id))

    async def bind(request):
        current = await service(request)
        value = await body(request, {"reference"}, {"reference"})
        reference = string(value["reference"], maximum=500, name="Ссылка лота")
        product = identifier(request, "product")
        await current.store.product(product)
        await current.bind(product, reference, request[ACTOR].id)
        return web.json_response({"bound": True})

    async def orders(request):
        current = await service(request)
        offset = request.query.get("offset", "0")
        if len(offset) > 7 or not offset.isascii() or not offset.isdigit():
            raise ApiError(400, "Неверная страница.")
        query = string(request.query.get("q", ""), maximum=120, name="Поиск сделок")
        return web.json_response(
            await current.store.management_orders(
                int(offset), request.query.get("state", ""), query
            )
        )

    async def order(request):
        current = await service(request)
        deal = string(request.match_info["deal"], maximum=128, name="Сделка")
        return web.json_response(await current.store.management_order(deal))

    async def process(request):
        current = await service(request)
        await body(request, set())
        deal = string(request.match_info["deal"], maximum=128, name="Сделка")
        await current.store.management_order(deal)
        await current.process(deal)
        return web.json_response(await current.store.management_order(deal))

    async def notification_settings(request):
        await managed(request)
        preferences = await registry.notification_settings(
            request[ACTOR].id, identifier(request, "shop")
        )
        return web.json_response({**preferences, "labels": CATEGORIES})

    async def update_notification_settings(request):
        await managed(request)
        values = await body(request, {"enabled", "categories"})
        previous = await registry.notification_settings(
            request[ACTOR].id, identifier(request, "shop")
        )
        enabled = values.get("enabled", previous["enabled"])
        categories = values.get("categories", previous["categories"])
        try:
            await registry.set_notification_settings(
                request[ACTOR].id, identifier(request, "shop"), enabled, categories
            )
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        return web.json_response({"enabled": enabled, "categories": categories})

    async def members(request):
        await managed(request, owner=True)
        values = await registry.members(request[ACTOR].id, identifier(request, "shop"))
        return web.json_response(
            {"members": [{**row, "created_at": str(row["created_at"])} for row in values]}
        )

    async def update_permissions(request):
        await managed(request, owner=True)
        values = await body(request, {"permissions"}, {"permissions"})
        permissions = values["permissions"]
        if not isinstance(permissions, list):
            raise ApiError(400, "Укажите список прав.")
        try:
            await registry.update_member_permissions(
                request[ACTOR].id,
                identifier(request, "shop"),
                identifier(request, "member"),
                permissions,
            )
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        return web.json_response({"permissions": permissions})

    async def invite(request):
        await managed(request, owner=True, disabled=False)
        await body(request, set())
        username = await registry.bot_username(int(settings.telegram_token.split(":")[0]))
        if not username:
            raise ApiError(
                503, "Перезапустите Telegram-модуль: он сохранит имя бота для ссылок приглашения."
            )
        token = await registry.invite(request[ACTOR].id, identifier(request, "shop"))
        return web.json_response(
            {"url": f"https://t.me/{username}?start=join_{token}", "expires_in": 86400}
        )

    async def accept(request):
        value = await body(request, {"token"}, {"token"})
        token = string(value["token"], maximum=43, name="Приглашение")
        row = await registry.accept_invite(request[ACTOR].id, token, request[ACTOR].name)
        return web.json_response({"shop_id": row["id"]})

    prefix = "/api/shops/{shop}"
    app.router.add_get(prefix, detail)
    app.router.add_get(prefix + "/profile", seller_profile)
    app.router.add_get(prefix + "/reviews", seller_reviews)
    app.router.add_post(prefix + "/confirmations", issue)
    app.router.add_post(prefix + "/actions", perform)
    app.router.add_post(prefix + "/restore", restore)
    app.router.add_post(prefix + "/check", check)
    app.router.add_get(prefix + "/listings", listings)
    app.router.add_get(prefix + "/listings/{listing}", listing)
    app.router.add_get(prefix + "/listings/{listing}/promotion-diagnostics", promotion_diagnostics)
    app.router.add_post(prefix + "/products/{product}/bind", bind)
    app.router.add_get(prefix + "/orders", orders)
    app.router.add_get(prefix + "/orders/{deal}", order)
    app.router.add_post(prefix + "/orders/{deal}/process", process)
    app.router.add_get(prefix + "/notification-settings", notification_settings)
    app.router.add_put(prefix + "/notification-settings", update_notification_settings)
    app.router.add_get(prefix + "/members", members)
    app.router.add_put(prefix + "/members/{member}/permissions", update_permissions)
    app.router.add_post(prefix + "/invitations", invite)
    app.router.add_post("/api/invitations/accept", accept)
