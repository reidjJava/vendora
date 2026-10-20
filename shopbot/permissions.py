"""Authoritative, per-shop employee capabilities.

Missing permissions mean the legacy manager policy until a specific policy is saved.
Owners always have full access. Never accept permission names from arbitrary callers.
"""

import json

CAPABILITIES = {
    "catalog": "Товары",
    "stock": "Основной и бонусный склад",
    "orders": "Заказы и выдача",
    "chats": "Чаты покупателей",
    "automation": "Автоответы",
    "promotions": "Продвижение",
    "settings": "Настройки магазина",
    "notifications": "Уведомления Telegram",
}
DEFAULT_PERMISSIONS = tuple(CAPABILITIES)


def member_permissions(raw):
    if raw is None:
        return set(DEFAULT_PERMISSIONS)
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError) as exc:
        raise ValueError("Некорректные права сотрудника") from exc
    if (
        not isinstance(values, list)
        or len(values) != len(set(map(str, values)))
        or any(not isinstance(value, str) or value not in CAPABILITIES for value in values)
    ):
        raise ValueError("Некорректные права сотрудника")
    return set(values)


def require_permission(conn, actor: int, shop: int, capability: str):
    if capability not in CAPABILITIES:
        raise ValueError("Неизвестное право")
    row = conn.execute(
        "SELECT s.owner_id,m.permissions FROM shops s "
        "LEFT JOIN shop_members m ON m.store_id=s.id AND m.user_id=%s "
        "WHERE s.id=%s AND s.mode='live'",
        (actor, shop),
    ).fetchone()
    if not row or (
        row["owner_id"] != actor
        and (row["permissions"] is None or capability not in member_permissions(row["permissions"]))
    ):
        raise ValueError("Недостаточно прав для этого действия")


def managed_shop(
    conn, actor: int, shop: int, *, include_disabled: bool = False, owner_only: bool = False
) -> dict:
    row = conn.execute(
        "SELECT s.*,CASE WHEN s.owner_id=%s THEN 'owner' ELSE m.role END AS role "
        "FROM shops s LEFT JOIN shop_members m ON m.store_id=s.id AND m.user_id=%s "
        "WHERE s.id=%s AND s.mode='live' AND (s.owner_id=%s OR m.role='manager')",
        (actor, actor, shop, actor),
    ).fetchone()
    if not row or (not row["enabled"] and not include_disabled):
        raise ValueError("Магазин недоступен или доступ отозван")
    if owner_only and row["owner_id"] != actor:
        raise ValueError("Действие доступно только владельцу магазина")
    return {**row, "actor_id": actor}
