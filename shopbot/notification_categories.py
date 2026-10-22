"""Stable notification categories used by the queue and personal preferences."""

CATEGORIES = {
    "purchases": "Новые покупки",
    "orders": "Статусы заказов и выдача",
    "errors": "Ошибки обработки",
    "messages": "Сообщения покупателей",
    "stock": "Низкий остаток",
    "promotions": "Продвижение и поднятия",
    "other": "Прочие события",
}


def category_for_event(key: str) -> str:
    if key.startswith("sale:"):
        return "purchases"
    if key.startswith(("processing-error:", "monitor:")):
        return "errors"
    if key.startswith("order:"):
        return "orders"
    if key.startswith("buyer-message:"):
        return "messages"
    if key.startswith("low:"):
        return "stock"
    if key.startswith(("bump-", "promotion:")):
        return "promotions"
    return "other"
