"""Polling schedule and retry policy for a single Playerok shop."""

import asyncio
import logging

from .service import ShopService

log = logging.getLogger(__name__)


async def periodic(name: str, callback, interval: int, service: ShopService):
    backoff = interval
    while True:
        try:
            await callback()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            code = type(exc).__name__
            log.warning(
                "Worker %s: %s stage=%s shop_id=%s",
                name,
                code,
                getattr(exc, "shopbot_operation", "-"),
                service.store.store_id,
            )
            if name == "Playerok":
                service.last_error = code
                await service.save_health()
                await service.record_playerok_error(exc)
            await service.store.setting(f"health:{name}", "failed")
            backoff = min(300, max(interval, backoff * 2))
            log.debug(
                "Worker %s retry shop_id=%s in_seconds=%s", name, service.store.store_id, backoff
            )
        else:
            if name == "Playerok":
                service.last_error = ""
                await service.save_health()
            await service.store.setting(f"health:{name}", "ok")
            backoff = interval
        await asyncio.sleep(backoff)
