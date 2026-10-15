"""Shop access shared by Telegram, repositories and the Playerok command queue."""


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
