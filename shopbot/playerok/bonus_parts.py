"""Deliver a frozen gift in bounded messages, reconciling each uncertain part."""

from PlayerokAPI.exceptions import RateLimitError


async def send_bonus_parts(service, sale, plan):
    last_message = None
    for index, part in enumerate(plan["parts"]):
        if part["message_id"]:
            last_message = part["message_id"]
            continue
        text = service.store.vault.decrypt(part["cipher"])
        if part["state"] == "sending":
            matches = set(await service.marketplace.delivery_message_ids(sale, text))
            matches -= set(part["baseline"])
            if len(matches) != 1:
                await service.store.bonus_undetermined(
                    sale.id,
                    "Часть бонуса не подтверждена однозначно; повторная отправка заблокирована",
                )
                return None
            last_message = next(iter(matches))
            await service.store.bonus_confirm_part(sale.id, index, last_message)
            continue
        if not service.active or not await service.store.bonus_delivery_allowed(sale.id):
            return None
        baseline = await service.marketplace.delivery_message_ids(sale, text)
        # The seller can disable this shop while Playerok history is in flight.
        if not service.active:
            return None
        if not await service.store.bonus_claim_part(sale.id, index, baseline):
            return None
        # The claim is durable. If we stop before starting HTTP, requeue only
        # this unsent part; do not drop receipts of earlier delivered parts.
        if not service.active or not await service.store.bonus_delivery_allowed(sale.id):
            await service.store.bonus_abort_part_before_send(sale.id, index)
            return None
        try:
            last_message = await service.marketplace.send_delivery(sale, text)
            await service.store.bonus_confirm_part(sale.id, index, last_message)
        except BaseException as exc:
            if isinstance(exc, RateLimitError) and exc.status_code == 429:
                await service.store.bonus_rate_limited(sale.id, exc.retry_after, index)
                return None
            await service.store.bonus_undetermined(
                sale.id, "Неизвестно, дошла ли часть бонуса до Playerok"
            )
            raise
    return last_message
