"""Send or reconcile frozen delivery parts without replaying confirmed messages."""

from .fulfillment_metrics import reconcile_ids


async def send_delivery_parts(service, order, sale, *, manual_retry=False, reconcile_only=False):
    plan = await service.store.delivery_part_plan(sale.id)
    if not plan:
        return None
    last_message = None
    for index, part in enumerate(plan["parts"]):
        if part["message_id"]:
            last_message = part["message_id"]
            continue
        text = service.store.vault.decrypt(part["cipher"])
        if part["state"] == "sending":
            matches = set(await reconcile_ids(service, sale, text))
            matches -= set(part["baseline"])
            if len(matches) > 1:
                raise ValueError("Найдено несколько одинаковых частей; проверьте выдачу вручную")
            if matches:
                last_message = next(iter(matches))
                await service.store.confirm_delivery_part(sale.id, index, last_message)
                continue
            if not manual_retry or reconcile_only:
                return None
            await service.store.retry_delivery_part(sale.id, index)
        if reconcile_only:
            return None
        if not service.active or not await service.store.delivery_allowed(order):
            await service.store.state(sale.id, "paused", "Выдача приостановлена; резерв сохранён")
            return None
        baseline = await service.marketplace.delivery_message_ids(sale, text)
        # The shop can be disabled while the history request is in flight.
        if not service.active:
            await service.store.state(sale.id, "paused", "Магазин отключён; резерв сохранён")
            return None
        if not await service.store.claim_delivery_part(sale.id, index, baseline):
            return None
        if not service.active:
            # The durable claim is already 'sending'. Leave it unresolved for
            # read-only reconciliation; never retry a claimed send automatically.
            await service.store.state(
                sale.id, "uncertain", "Магазин отключён при подготовке выдачи; проверьте чат"
            )
            return None
        try:
            last_message = await service.marketplace.send_delivery(sale, text)
            if not isinstance(last_message, str) or not last_message:
                raise ValueError("Не получен ID части выдачи Playerok")
            await service.store.confirm_delivery_part(sale.id, index, last_message)
        except BaseException:
            await service.store.state(
                sale.id, "uncertain", "Результат отправки части неизвестен; резерв сохранён"
            )
            raise
    return last_message
