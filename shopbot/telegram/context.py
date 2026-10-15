from contextvars import ContextVar

from ..contracts import ShopControl

request_service: ContextVar[ShopControl | None] = ContextVar("request_service", default=None)


def shop_tag(shop_id: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    result = ""
    while shop_id:
        shop_id, digit = divmod(shop_id, 36)
        result = digits[digit] + result
    return "s" + (result or "0")


def callback_data(value: str) -> str:
    service = request_service.get()
    if not service or not service.store.store_id or value.startswith("p:"):
        return value
    tagged = f"{shop_tag(service.store.store_id)}|{value}"
    if len(tagged.encode()) > 64:
        raise ValueError("Слишком длинная команда Telegram")
    return tagged
