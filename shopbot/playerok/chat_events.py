"""Playerok stores some system events as text, even with a human author and no event field."""

import re

TEMPLATE = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
EVENT_TEXT = {
    "ITEM_PAID": "Покупатель оплатил товар.",
    "OFFICIAL_ITEM_PAID": "Покупатель оплатил товар официального продавца.",
    "ITEM_SENT": "Продавец отметил товар как переданный покупателю.",
    "ITEM_SENT_AUTOMATICALLY": "Playerok автоматически передал данные товара покупателю.",
    "DEAL_CONFIRMED": "Покупатель подтвердил получение товара. Сделка завершена.",
    "DEAL_CONFIRMED_AUTOMATICALLY": "Playerok автоматически завершил сделку.",
    "DEAL_CONFIRMED_AFTER_PROBLEM": "Сделка завершена после рассмотрения проблемы.",
    "DEAL_ROLLED_BACK": "По сделке выполнен возврат средств покупателю.",
    "DEAL_FAILED": "Сделка отменена или оплата не завершена.",
    "DEAL_HAS_PROBLEM": "По сделке открыта проблема. Требуется её рассмотрение.",
    "DEAL_PROBLEM_RESOLVED": "Проблема по сделке решена.",
    "CHAT_STARTED": "Чат открыт.",
    "CHAT_FINISHED": "Чат закрыт.",
    "CHAT_REASSIGNMENT": "Назначен другой сотрудник поддержки.",
    "ASK_FOR_EXTERNAL_REVIEW": "Playerok предлагает оставить отзыв о площадке.",
    "INVITE_FRIEND": "Playerok предлагает пригласить друга.",
    "PHONE_VERIFICATION_COMPLETED": "Номер телефона подтверждён.",
    "PL_TOKEN_CREDITED": "Начислены токены Playerok.",
}


def event_text(code: str | None) -> str:
    # Preserve new platform events instead of hiding all of them behind the same placeholder.
    return EVENT_TEXT.get(code, f"Событие Playerok: {code}" if code else "Событие Playerok")


def present_message(text: str | None, event: str | None, system: bool) -> tuple[str, bool]:
    text = text or ""
    template = TEMPLATE.fullmatch(text.strip())
    # Match a whole reserved marker, preserving placeholders embedded in a person's text.
    if template:
        return event_text(template[1]), True
    if not system:
        return text, False
    if text.strip():
        return TEMPLATE.sub(lambda match: event_text(match[1]), text), True
    return event_text(event), True
