"""Same-origin HTTP API for the catalog. No Telegram or Playerok SDK imports."""

import asyncio
import base64
import gzip
import hashlib
import logging
import re
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from time import monotonic

from aiohttp import web

from ..catalog import CatalogConflict
from ..config import Settings
from ..contracts import PlayerokError, ResultUnknown
from ..control import ControlPlatform
from ..lifecycle import run_sync
from ..permissions import require_permission
from .auth import Actor, AuthenticationError, authenticate
from .autoreplies import register_autoreplies
from .chats import register_chats
from .finance import register_finance
from .http import ACTOR, ApiError, body, identifier, string, validate_origin
from .login import register_login
from .management import register_management

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
ASSETS = {
    "app.js",
    "api.js",
    "ui.js",
    "catalog.js",
    "editor.js",
    "stock.js",
    "actions.js",
    "orders.js",
    "order-deliveries.js",
    "promotions.js",
    "bonuses.js",
    "bonus-stock.js",
    "shops.js",
    "messages.js",
    "autoreplies.js",
    "accounting.js",
    "finance-ui.js",
    "product-costs.js",
    "accounting-overview.js",
    "accounting-chart.js",
    "accounting-format.js",
    "accounting-profit.js",
    "chat-content.js",
    "chat-controls.js",
    "chat-list-cache.js",
    "style.css",
    "icon.svg",
    "vendora-robot.png",
}
# Cache version changes whenever any shipped asset changes; HTML is never cached.
ASSET_VERSION = hashlib.sha256(
    b"versioned-module-graph-v1\0"
    + b"".join(
        name.encode("utf-8") + hashlib.sha256((STATIC / name).read_bytes()).digest()
        for name in sorted(ASSETS)
    )
).hexdigest()[:12]


def _module_source(name: str) -> str:
    source = (STATIC / name).read_text(encoding="utf-8")

    def fingerprint(match):
        dependency = match["path"][2:]
        if dependency not in ASSETS:
            raise ValueError(f"Unpublished module imported by {name}: {dependency}")
        return f"{match['prefix']}{match['quote']}{match['path']}?v={ASSET_VERSION}{match['quote']}"

    # A version on app.js does not propagate to its relative ES module imports.
    # Pin every dependency to the same release as the stylesheet and entry module.
    return re.sub(
        r'(?P<prefix>\b(?:from|import)\s+)(?P<quote>["\'])(?P<path>\./[\w.-]+\.js)(?P=quote)',
        fingerprint,
        source,
    )


MODULE_SOURCES = {name: _module_source(name) for name in ASSETS if name.endswith(".js")}
MODULE_GZIP = {
    name: gzip.compress(source.encode("utf-8"), compresslevel=6, mtime=0)
    for name, source in MODULE_SOURCES.items()
}
INDEX_TEMPLATE = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_HTML = INDEX_TEMPLATE.replace("__ASSET_VERSION__", ASSET_VERSION)


def _inline_hashes(tag: str) -> str:
    # Only the exact, reviewed boot CSS/JS is allowed inline; no unsafe-inline.
    blocks = re.findall(rf"<{tag}>(.*?)</{tag}>", INDEX_HTML, re.DOTALL)
    return " ".join(
        "'sha256-" + base64.b64encode(hashlib.sha256(block.encode()).digest()).decode() + "'"
        for block in blocks
    )


CSP = (
    "default-src 'self'; script-src 'self' https://telegram.org "
    + _inline_hashes("script")
    + "; style-src 'self' "
    + _inline_hashes("style")
    + "; img-src 'self' data: blob: https:; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors https://web.telegram.org https://*.telegram.org"
)


def _accepts_gzip(value):
    qualities = {}
    for part in value.lower().split(","):
        name, *parameters = part.strip().split(";")
        quality = 1.0
        for parameter in parameters:
            key, _, raw = parameter.strip().partition("=")
            if key.strip() == "q":
                try:
                    quality = float(raw)
                except ValueError:
                    quality = 0.0
        qualities[name.strip()] = quality if 0 < quality <= 1 else 0
    return qualities.get("gzip", qualities.get("*", 0)) > 0


def create_app(settings: Settings, platform: ControlPlatform) -> web.Application:
    slots = asyncio.Semaphore(32)

    @web.middleware
    async def boundary(request, handler):
        started = monotonic()
        queue_wait = 0.0
        error_kind = "HTTPError"
        try:
            if request.path.startswith("/api/"):
                try:
                    validate_origin(request, settings.miniapp_url)
                except ApiError:
                    log.warning(
                        "Mini App origin rejected method=%s public_url_configured=%s; "
                        "check MINIAPP_URL and proxy Host forwarding",
                        request.method,
                        bool(settings.miniapp_url),
                    )
                    raise
                header = request.headers.get("Authorization", "")
                if not header.startswith("tma "):
                    raise AuthenticationError("Откройте панель через Telegram.")
                request[ACTOR] = authenticate(header[4:], settings.telegram_token)
                # Enforce capabilities for direct HTTP calls, not just hidden UI tabs.
                parts = request.path.strip("/").split("/")
                if len(parts) >= 4 and parts[0:2] == ["api", "shops"] and parts[2].isdigit():
                    shop_id = int(parts[2])
                    section = parts[3]
                    capability = (
                        "automation"
                        if section == "autoreplies"
                        else "chats"
                        if section == "chats"
                        else "stock"
                        if section in {"stock", "bonus-stock"}
                        else "catalog"
                        if section == "products"
                        else "orders"
                        if section == "orders"
                        else "promotions"
                        if section in {"promotions", "listings"}
                        else "settings"
                        if section in {"check", "pause", "restore"}
                        else None
                    )
                    # Product stock and bonus endpoints belong to the stock permission.
                    if (
                        section == "products"
                        and len(parts) >= 6
                        and (parts[5] in {"stock", "bonus"})
                    ):
                        capability = "stock"
                    if capability and hasattr(platform, "database"):

                        def validate_capability():
                            with platform.database.platform() as conn:
                                require_permission(conn, request[ACTOR].id, shop_id, capability)

                        try:
                            await run_sync(validate_capability)
                        except ValueError as exc:
                            raise ApiError(403, "Недостаточно прав для этого раздела.") from exc
                waiting = monotonic()
                async with slots:
                    queue_wait = monotonic() - waiting
                    response = await handler(request)
            else:
                response = await handler(request)
        except AuthenticationError as exc:
            error_kind = type(exc).__name__
            response = web.json_response({"error": str(exc)}, status=401)
        except ApiError as exc:
            error_kind = type(exc).__name__
            response = web.json_response({"error": exc.message}, status=exc.status)
        except CatalogConflict as exc:
            error_kind = type(exc).__name__
            response = web.json_response({"error": str(exc)}, status=409)
        except PlayerokError as exc:
            error_kind = type(exc).__name__
            response = web.json_response(
                {
                    "error": (
                        "Результат операции неизвестен. Проверьте Playerok перед повтором."
                        if isinstance(exc, ResultUnknown)
                        else f"Playerok недоступен ({type(exc).__name__}). Повторите позже."
                    )
                },
                status=503,
            )
        except ValueError as exc:
            error_kind = type(exc).__name__
            response = web.json_response({"error": str(exc)[:1000]}, status=400)
        except web.HTTPException as exc:
            error_kind = type(exc).__name__
            response = web.json_response(
                {"error": "Запрос слишком большой." if exc.status == 413 else "Запрос недоступен."},
                status=exc.status,
            )
        except Exception as exc:
            error_kind = type(exc).__name__
            log.warning(
                "Mini App request failed method=%s error=%s", request.method, type(exc).__name__
            )
            response = web.json_response(
                {
                    "error": (
                        "Не удалось выполнить действие. Обновите страницу и проверьте результат."
                    )
                },
                status=503,
            )
        if request.path.startswith("/api/"):
            elapsed = monotonic() - started
            resource = request.match_info.route.resource
            route = resource.canonical if resource is not None else "unmatched"
            # Canonical routes exclude shop/chat IDs and query strings. Never log auth headers.
            # Structured failure event deliberately excludes raw paths, query,
            # request/response bodies, authentication, and buyer identifiers.
            if response.status >= 400:
                log.log(
                    logging.WARNING if response.status >= 500 else logging.INFO,
                    "vendora_api_error source=miniapp method=%s route=%s "
                    "status=%s error_type=%s duration_ms=%.0f",
                    request.method,
                    route,
                    response.status,
                    error_kind,
                    elapsed * 1000,
                )
            log.log(
                logging.INFO if elapsed >= 0.5 else logging.DEBUG,
                "Mini App request method=%s route=%s status=%s duration_ms=%.0f queue_wait_ms=%.0f",
                request.method,
                route,
                response.status,
                elapsed * 1000,
                queue_wait * 1000,
            )
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.update(
            {
                "Content-Security-Policy": CSP,
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            }
        )
        return response

    app = web.Application(middlewares=[boundary], client_max_size=2_100_000)

    async def service(request):
        actor: Actor = request[ACTOR]
        try:
            result = await platform.service_for(actor.id, identifier(request, "shop"))
        except ValueError as exc:
            raise ApiError(403, "Магазин недоступен или доступ отозван.") from exc
        if not result:
            raise ApiError(403, "Магазин недоступен или доступ отозван.")
        return result

    async def session(request):
        actor = request[ACTOR]
        selected = await platform.registry.selected(actor.id)
        return web.json_response(
            {
                "selected_shop": selected["id"] if selected else None,
                "user": {"id": actor.id, "name": actor.name},
                "shops": await platform.registry.shops(actor.id),
                "can_register": settings.registration_open or actor.id in settings.admin_ids,
            }
        )

    async def select(request):
        current = await service(request)
        await platform.registry.select(request[ACTOR].id, current.store.store_id)
        return web.json_response({"selected": current.store.store_id})

    async def overview(request):
        current = await service(request)
        store = current.store
        counts = await store.one(
            "SELECT (SELECT COUNT(*) FROM products WHERE archived=0) AS products,"
            "(SELECT COUNT(*) FROM stock WHERE state='available') AS available,"
            "(SELECT COUNT(*) FROM orders WHERE state IN "
            "('received','waiting_stock','unmapped','paused','queued','sending',"
            "'uncertain')) AS waiting"
        )
        # Operational counts use the store's UTC timestamps. Financial amounts
        # are never inferred from order.price: only verified seller receipts
        # from the finance reconciliation are suitable for an overview.
        today = datetime.now(UTC).date()
        start = datetime.combine(today, time.min, tzinfo=UTC).isoformat()
        end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=UTC).isoformat()
        daily_orders = await store.one(
            "SELECT COUNT(*) AS count FROM orders WHERE created_at>=? AND created_at<?",
            (start, end),
        )
        return web.json_response(
            {
                "shop": {"id": store.store_id, "name": current.shop_name, "role": current.role},
                "paused": await store.setting("fulfillment_paused") == "1",
                "last_poll": current.last_poll,
                "last_error": current.last_error,
                "today_orders": daily_orders["count"],
                **counts,
            }
        )

    async def overview_revenue(request):
        current = await service(request)
        if current.role != "owner":
            raise ApiError(403, "Финансовые показатели доступны только владельцу магазина.")
        try:
            await platform.registry.owned(request[ACTOR].id, identifier(request, "shop"))
        except ValueError as exc:
            raise ApiError(
                403, "Финансовые показатели доступны только владельцу магазина."
            ) from exc
        # A potentially expensive reconciliation must not block the operational dashboard.
        today = datetime.now(UTC).date().isoformat()
        report = await current.store.finance_profit_period(today, today, {}, timezone_name="UTC")
        return web.json_response({"today_revenue_cents": report["net_sales_cents"]})

    async def pause(request):
        current = await service(request)
        value = await body(request, {"paused"}, {"paused"})
        await current.store.catalog_pause(value["paused"], request[ACTOR].id)
        return web.json_response({"paused": value["paused"]})

    async def products(request):
        current = await service(request)
        return web.json_response({"products": await current.store.catalog_products()})

    async def bulk_products(request):
        current = await service(request)
        values = await body(request, {"action", "items"}, {"action", "items"})
        action = string(values["action"], maximum=16, name="Действие")
        result = await current.store.catalog_bulk(action, values["items"], request[ACTOR].id)
        return web.json_response(result)

    async def create_product(request):
        current = await service(request)
        value = await body(request, {"name", "kind"}, {"name", "kind"})
        name = string(value["name"], maximum=100, name="Название")
        kind = string(value["kind"], maximum=20, name="Тип товара")
        product = await current.store.create_product(name, kind, request[ACTOR].id)
        return web.json_response(await current.store.catalog_product(product), status=201)

    async def product(request):
        current = await service(request)
        return web.json_response(
            await current.store.catalog_product(identifier(request, "product"))
        )

    async def save_product(request):
        current = await service(request)
        allowed = {
            "name",
            "enabled",
            "low_stock",
            "template",
            "schema",
            "revision",
            "republication_mode",
            "republication_max_cost",
        }
        value = await body(request, allowed, {"revision"})
        revision = string(value.pop("revision"), maximum=64, name="Версия товара")
        product = identifier(request, "product")
        await current.store.catalog_save(product, value, revision, request[ACTOR].id)
        return web.json_response(await current.store.catalog_product(product))

    async def archive(request):
        current = await service(request)
        count = await current.store.archive_product(
            identifier(request, "product"), request[ACTOR].id
        )
        return web.json_response({"deleted": count})

    async def preview(request):
        current = await service(request)
        value = await body(request, {"template", "schema"}, {"template", "schema"})
        text = string(value["template"], maximum=3500, name="Текст выдачи")
        return web.json_response(
            await current.store.catalog_preview(
                identifier(request, "product"), text, value["schema"]
            )
        )

    async def inventory(request):
        current = await service(request)
        offset = request.query.get("offset", "0")
        if not offset.isascii() or not offset.isdigit() or len(offset) > 7:
            raise ApiError(400, "Неверная страница склада.")
        return web.json_response(
            await current.store.catalog_inventory(identifier(request, "product"), int(offset))
        )

    async def import_stock(request):
        current = await service(request)
        value = await body(request, {"text", "transfer_free"}, {"text"})
        text = string(value["text"], maximum=1_000_000, name="Данные товара")
        if len(text.encode("utf-8")) > 1_000_000:
            raise ApiError(400, "Размер данных не должен превышать 1 МБ.")
        transfer_free = value.get("transfer_free", False)
        if type(transfer_free) is not bool:
            raise ApiError(400, "Неверный параметр переноса свободных единиц.")
        rows = [row.strip() for row in text.splitlines() if row.strip()]
        return web.json_response(
            await current.store.import_stock(
                identifier(request, "product"),
                rows,
                request[ACTOR].id,
                transfer_free=transfer_free,
            )
        )

    async def remove_stock(request):
        current = await service(request)
        product = identifier(request, "product")
        await current.store.remove_stock(product, identifier(request, "unit"), request[ACTOR].id)
        return web.json_response({"removed": True})

    async def clear_stock(request):
        current = await service(request)
        value = await body(request, {"revision"}, {"revision"})
        revision = string(value["revision"], maximum=64, name="Версия склада")
        count = await current.store.clear_stock(
            identifier(request, "product"), request[ACTOR].id, revision=revision
        )
        return web.json_response({"deleted": count})

    async def link(request):
        current = await service(request)
        value = await body(request, {"payload", "revision"}, {"payload", "revision"})
        payload = string(value["payload"], maximum=1500, name="Ссылка и данные")
        revision = string(value["revision"], maximum=64, name="Версия товара")
        product = identifier(request, "product")
        await current.store.catalog_link(product, payload, revision, request[ACTOR].id)
        return web.json_response(await current.store.catalog_product(product))

    async def bonus_details(request):
        current = await service(request)
        return web.json_response(await current.store.bonus_details(identifier(request, "product")))

    async def bonus_configure(request):
        current = await service(request)
        value = await body(
            request,
            {"enabled", "trigger", "kind", "template", "payload", "revision"},
            {"enabled", "trigger", "kind", "template", "payload", "revision"},
        )
        expected = string(value.pop("revision"), maximum=64, name="Версия бонуса")
        return web.json_response(
            await current.store.bonus_configure(
                identifier(request, "product"), value, expected, request[ACTOR].id
            )
        )

    async def bonus_inventory(request):
        current = await service(request)
        offset = request.query.get("offset", "0")
        if not offset.isascii() or not offset.isdigit() or len(offset) > 7:
            raise ApiError(400, "Неверная страница бонусного склада.")
        return web.json_response(
            await current.store.bonus_inventory(identifier(request, "product"), int(offset))
        )

    async def bonus_import(request):
        current = await service(request)
        value = await body(request, {"text"}, {"text"})
        text = string(value["text"], maximum=1_000_000, name="Данные подарков")
        if len(text.encode("utf-8")) > 1_000_000:
            raise ApiError(400, "Размер файла должен быть не больше 1 МБ.")
        items = [line.strip() for line in text.splitlines() if line.strip()]
        return web.json_response(
            await current.store.bonus_import(
                identifier(request, "product"), items, request[ACTOR].id
            )
        )

    async def bonus_remove(request):
        current = await service(request)
        await current.store.bonus_remove(
            identifier(request, "product"), identifier(request, "unit"), request[ACTOR].id
        )
        return web.json_response({"removed": True})

    async def bonus_clear(request):
        current = await service(request)
        await body(request, set(), set())
        removed = await current.store.bonus_clear(identifier(request, "product"), request[ACTOR].id)
        return web.json_response({"removed": removed})

    async def bonus_manual_complete(request):
        current = await service(request)
        await body(request, set(), set())
        deal_id = string(request.match_info["deal"], maximum=128, name="Сделка")
        await current.store.bonus_complete_manual(
            identifier(request, "product"), deal_id, request[ACTOR].id
        )
        return web.json_response({"completed": True})

    async def index(request):
        return web.Response(text=INDEX_HTML, content_type="text/html", charset="utf-8")

    async def asset(request):
        name = request.match_info["name"]
        if name not in ASSETS:
            raise web.HTTPNotFound()
        version = request.query.get("v")
        if version is not None and version != ASSET_VERSION and name.endswith((".js", ".css")):
            # Never serve current code under an old immutable URL. A cached old
            # entry module must trigger boot recovery instead of mixing releases.
            raise web.HTTPConflict(headers={"Cache-Control": "no-store"})
        if "retry" in request.query:
            cache = "no-store"
        elif request.query.get("v") == ASSET_VERSION:
            cache = "public, max-age=31536000, immutable"
        else:
            cache = "public, max-age=0, must-revalidate"
        if name in MODULE_SOURCES:
            compressed = _accepts_gzip(request.headers.get("Accept-Encoding", ""))
            headers = {
                "Cache-Control": cache if version else "no-store",
                "X-Vendora-Asset-Version": ASSET_VERSION,
                "Vary": "Accept-Encoding",
            }
            if compressed:
                headers["Content-Encoding"] = "gzip"
            return web.Response(
                body=MODULE_GZIP[name] if compressed else MODULE_SOURCES[name].encode("utf-8"),
                content_type="application/javascript",
                charset="utf-8",
                headers=headers,
            )
        return web.FileResponse(
            STATIC / name,
            headers={"Cache-Control": cache, "X-Vendora-Asset-Version": ASSET_VERSION},
        )

    async def health(request):
        return web.json_response({"status": "ok"})

    app.router.add_get("/", index)
    app.router.add_get("/assets/{name}", asset)
    app.router.add_get("/healthz", health)
    app.router.add_get("/api/session", session)
    prefix = "/api/shops/{shop}"
    app.router.add_post(prefix + "/select", select)
    app.router.add_get(prefix + "/overview", overview)
    app.router.add_get(prefix + "/overview/revenue", overview_revenue)
    app.router.add_post(prefix + "/pause", pause)
    app.router.add_get(prefix + "/products", products)
    app.router.add_post(prefix + "/products", create_product)
    app.router.add_post(prefix + "/products/bulk", bulk_products)
    item = prefix + "/products/{product}"
    app.router.add_get(item, product)
    app.router.add_patch(item, save_product)
    app.router.add_delete(item, archive)
    app.router.add_post(item + "/preview", preview)
    app.router.add_get(item + "/stock", inventory)
    app.router.add_post(item + "/stock", import_stock)
    app.router.add_post(item + "/stock/clear", clear_stock)
    app.router.add_delete(item + "/stock/{unit}", remove_stock)
    app.router.add_put(item + "/link", link)
    app.router.add_get(item + "/bonus", bonus_details)
    app.router.add_patch(item + "/bonus", bonus_configure)
    app.router.add_get(item + "/bonus/stock", bonus_inventory)
    app.router.add_post(item + "/bonus/stock", bonus_import)
    app.router.add_post(item + "/bonus/stock/clear", bonus_clear)
    app.router.add_delete(item + "/bonus/stock/{unit}", bonus_remove)
    app.router.add_post(item + "/bonus/manual/{deal}", bonus_manual_complete)
    register_management(app, settings, platform, service)
    register_chats(app, service)
    register_autoreplies(app, service)
    register_finance(app, platform, service)
    register_login(app, settings, platform)
    return app
