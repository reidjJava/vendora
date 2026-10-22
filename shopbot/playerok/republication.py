"""Post-sale republication uses each product's free or Premium publication policy."""

import asyncio
import logging

log = logging.getLogger(__name__)


async def republish_after_sales(service):
    # Share the delivery and listing locks; a republish must not race stock reservation
    # or an explicit command to discontinue the listing.
    async with service.lock, service.promotion_lock:
        if not service.active:
            return
        for listing in await service.store.republication_candidates():
            listing_id, deal_id = listing["id"], listing["deal_id"]
            try:
                checkpoint = await service.store.republication_checkpoint(listing_id)
                attempted = checkpoint and checkpoint["deal_id"] == deal_id
                if attempted and checkpoint["state"] == "confirmed":
                    continue
                lot = await service.marketplace.resolve_lot(listing["item_id"])
                if lot.id != listing["item_id"] or not lot.owned:
                    raise ValueError("Лот не принадлежит подключённому продавцу")
                if lot.status == "APPROVED":
                    if attempted:
                        await service.store.republication_result(listing_id, deal_id, "confirmed")
                        if checkpoint.get("promotion_id") and not checkpoint.get("published"):
                            await service.store.notify(
                                f"order:{deal_id}:republication-payment",
                                f"⚠️ Лот «{listing['name']}» снова в продаже. Результат оплаты "
                                "Premium неизвестен: проверьте списание в истории продвижения.",
                            )
                        log.info(
                            "Republication confirmed listing_id=%s deal_id=%s", listing_id, deal_id
                        )
                    continue
                if attempted:
                    if checkpoint["state"] == "sending":
                        await service.store.republication_result(listing_id, deal_id, "uncertain")
                    await _notify_uncertain(service, listing)
                    continue
                if lot.status != "SOLD":
                    continue
                if not service.active:
                    return
                mode = listing["republication_mode"]
                # A missing free tariff is a definite preflight refusal, not an
                # uncertain publish. Validate both modes before reserving the attempt.
                offer = await service.marketplace.republication_offer(
                    listing["item_id"], mode, listing["republication_max_cost"]
                )
                premium = offer if mode == "premium" else None
                if not service.active:
                    return
                if not await service.store.claim_republication(
                    listing_id, deal_id, mode=mode, cost=premium.cost if premium else 0
                ):
                    continue
                try:
                    if premium:
                        await service.marketplace.republish(listing["item_id"], premium=premium)
                    else:
                        await service.marketplace.republish(listing["item_id"])
                    await service.store.republication_sent(listing_id, deal_id)
                    updated = await service.marketplace.resolve_lot(listing["item_id"])
                    confirmed = (
                        updated.id == listing["item_id"]
                        and updated.owned
                        and updated.status == "APPROVED"
                    )
                except BaseException:
                    await service.store.republication_result(listing_id, deal_id, "uncertain")
                    raise
                await service.store.republication_result(
                    listing_id, deal_id, "confirmed" if confirmed else "uncertain"
                )
                if confirmed:
                    log.info(
                        "Republication confirmed listing_id=%s deal_id=%s", listing_id, deal_id
                    )
                else:
                    await _notify_uncertain(service, listing)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "Republication failed listing_id=%s deal_id=%s error=%s",
                    listing_id,
                    deal_id,
                    type(exc).__name__,
                )
                checkpoint = await service.store.republication_checkpoint(listing_id)
                if checkpoint and checkpoint["deal_id"] == deal_id:
                    await _notify_uncertain(service, listing)
                elif isinstance(exc, ValueError):
                    await service.store.notify(
                        f"order:{deal_id}:republication-unavailable",
                        f"⚠️ Лот «{listing['name']}» не перевыставлен: {exc}.",
                    )


async def _notify_uncertain(service, listing):
    await service.store.notify(
        f"order:{listing['deal_id']}:republication",
        f"⚠️ Повторная публикация «{listing['name']}» не подтверждена. "
        "Проверьте объявление на Playerok. Автоматический повтор запроса остановлен; "
        "если товар уже в продаже, бот подтвердит это при следующей проверке.",
    )
