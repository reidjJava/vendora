"""Playerok stores some system events as text, even with a human author and no event field."""

import re

TEMPLATE = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
EVENT_TEXT = {
    "ITEM_PAID": "Покупатель оплатил товар.",
    "ITEM_SENT": "Продавец отметил товар как переданный покупателю.",
    "DEAL_CONFIRMED": "Покупатель подтвердил получение товара. Сделка завершена.",
    "CHAT_STARTED": "Чат открыт.",
    "CHAT_FINISHED": "Чат закрыт.",
    "CHAT_REASSIGNMENT": "Назначен другой сотрудник поддержки.",
    "ASK_FOR_EXTERNAL_REVIEW": "Playerok предлагает оставить отзыв о площадке.",
    "INVITE_FRIEND": "Playerok предлагает пригласить друга.",
    "PHONE_VERIFICATION_COMPLETED": "Номер телефона подтверждён.",
    "PL_TOKEN_CREDITED": "Начислены токены Playerok.",
}
UNKNOWN_EVENT = "Системное сообщение Playerok. Подробности доступны на площадке."


def present_message(text: str | None, event: str | None, system: bool) -> tuple[str, bool]:
    text = text or ""
    template = TEMPLATE.fullmatch(text.strip())
    # Match a whole reserved marker, preserving placeholders embedded in a person's text.
    if template:
        return EVENT_TEXT.get(template[1], UNKNOWN_EVENT), True
    if not system:
        return text, False
    if text.strip():
        return TEMPLATE.sub(lambda match: EVENT_TEXT.get(match[1], UNKNOWN_EVENT), text), True
    return EVENT_TEXT.get(event, UNKNOWN_EVENT), True
