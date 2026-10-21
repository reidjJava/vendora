import hashlib
import json
import re
import secrets
from contextlib import contextmanager

import psycopg

from .lifecycle import run_sync
from .notification_categories import CATEGORIES, category_for_event
from .permissions import CAPABILITIES, managed_shop
from .postgres import PostgresDatabase, lock_key
from .security import Vault

SHOP_DATA_TABLES = (
    "finance_base_delivery_returns",
    "finance_extra_deliveries",
    "finance_sale_cost_inputs",
    "finance_expense_deletions",
    "finance_refund_matches",
    "finance_promotion_matches",
    "finance_wallet_heads",
    "finance_deal_confirmations",
    "finance_wallet_matches",
    "finance_wallet_events",
    "finance_sale_costs",
    "finance_unit_costs",
    "finance_bonus_costs",
    "finance_batches",
    "finance_product_cost_policies",
    "finance_postings",
    "finance_operations",
    "finance_sync_state",
    "reply_usage",
    "reply_history",
    "reply_events",
    "reply_chats",
    "reply_rules",
    "reply_templates",
    "reply_category_products",
    "reply_categories",
    "bonus_deliveries",
    "bonus_review_checks",
    "bonus_stock",
    "bonus_rules",
    "outbox",
    "orders",
    "promotions",
    "stock",
    "listings",
    "products",
    "settings",
    "audit",
)


class ShopRegistry:
    """Platform metadata; each operation checks the actor's ownership or membership."""

    def __init__(self, database: PostgresDatabase, vault: Vault, max_shops: int = 5):
        self.database, self.vault, self.max_shops = database, vault, max_shops

    async def shops(self, owner_id: int) -> list[dict]:
        return await run_sync(self._shops, owner_id)

    def _shops(self, owner_id):
        with self.database.platform() as conn:
            return conn.execute(
                "SELECT s.id,s.name,s.mode,s.seller_id,s.enabled, "
                "CASE WHEN s.owner_id=%s THEN 'owner' ELSE m.role END AS role "
                "FROM shops s LEFT JOIN shop_members m ON m.store_id=s.id AND m.user_id=%s "
                "WHERE (s.owner_id=%s OR m.user_id IS NOT NULL) AND s.mode='live' ORDER BY s.id",
                (owner_id, owner_id, owner_id),
            ).fetchall()

    async def has_access(self, actor: int) -> bool:
        return await run_sync(self._has_access, actor)

    def _has_access(self, actor):
        with self.database.platform() as conn:
            return conn.execute(
                "SELECT EXISTS(SELECT 1 FROM shops s LEFT JOIN shop_members m "
                "ON m.store_id=s.id AND m.user_id=%s WHERE s.mode='live' "
                "AND (s.owner_id=%s OR m.user_id IS NOT NULL)) AS allowed",
                (actor, actor),
            ).fetchone()["allowed"]

    async def accessible(self, actor: int, shop_id: int) -> dict:
        return await run_sync(self._accessible, actor, shop_id)

    def _accessible(self, actor, shop_id):
        row = self._managed(actor, shop_id, False)
        return {
            key: row[key]
            for key in (
                "id",
                "name",
                "owner_id",
                "mode",
                "seller_id",
                "enabled",
                "role",
                "actor_id",
            )
        }

    async def managed(self, actor: int, shop_id: int, include_disabled=False) -> dict:
        return await run_sync(self._managed, actor, shop_id, include_disabled)

    def _managed(self, actor, shop_id, include_disabled):
        with self.database.platform() as conn:
            return managed_shop(conn, actor, shop_id, include_disabled=include_disabled)

    async def owned(self, owner_id: int, shop_id: int, include_disabled=False) -> dict:
        return await run_sync(self._owned, owner_id, shop_id, include_disabled)

    def _owned(self, owner_id, shop_id, include_disabled):
        with self.database.platform() as conn:
            row = conn.execute(
                "SELECT * FROM shops WHERE id=%s AND owner_id=%s", (shop_id, owner_id)
            ).fetchone()
        if not row or row["mode"] != "live" or (not row["enabled"] and not include_disabled):
            raise ValueError("Магазин недоступен")
        return row

    async def selected(self, owner_id: int) -> dict | None:
        return await run_sync(self._selected, owner_id)

    def _selected(self, owner_id):
        with self.database.platform() as conn:
            selected = conn.execute(
                "SELECT selected_shop_id FROM user_preferences WHERE owner_id=%s",
                (owner_id,),
            ).fetchone()
        if not selected:
            return None
        try:
            return self._accessible(owner_id, selected["selected_shop_id"])
        except ValueError:
            return None

    async def select(self, owner_id: int, shop_id: int):
        await run_sync(self._select, owner_id, shop_id)

    def _select(self, owner_id, shop_id):
        with self.database.platform() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"owner:{owner_id}"),))
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{shop_id}"),))
            managed_shop(conn, owner_id, shop_id)
            conn.execute(
                "INSERT INTO user_preferences(owner_id,selected_shop_id) VALUES (%s,%s) "
                "ON CONFLICT(owner_id) DO UPDATE SET selected_shop_id=excluded.selected_shop_id",
                (owner_id, shop_id),
            )

    @contextmanager
    def _team(self, owner: int, shop: int, *, owner_only: bool = False):
        with self.database.platform() as conn:
            initial = conn.execute("SELECT owner_id FROM shops WHERE id=%s", (shop,)).fetchone()
            if not initial:
                raise ValueError("Магазин недоступен")
            conn.execute(
                "SELECT pg_advisory_xact_lock(%s)", (lock_key(f"owner:{initial['owner_id']}"),)
            )
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{shop}"),))
            row = managed_shop(conn, owner, shop, include_disabled=True, owner_only=owner_only)
            conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(shop),))
            yield conn, row

    async def invite(self, owner: int, shop: int) -> str:
        return await run_sync(self._invite, owner, shop)

    def _invite(self, owner, shop):
        token = secrets.token_urlsafe(32)
        with self._team(owner, shop, owner_only=True) as (conn, row):
            if not row["enabled"]:
                raise ValueError("Сначала восстановите магазин")
            conn.execute(
                "INSERT INTO shop_invites(token_hash,store_id,created_by,expires_at) "
                "VALUES (%s,%s,%s,clock_timestamp()+interval '24 hours')",
                (hashlib.sha256(token.encode()).hexdigest(), shop, owner),
            )
            conn.execute(
                "INSERT INTO audit(actor,action,reference,created_at) "
                "VALUES (%s,'member.invite',%s,now()::text)",
                (owner, str(shop)),
            )
        return token

    async def accept_invite(self, actor: int, token: str, display_name: str) -> dict:
        return await run_sync(self._accept_invite, actor, token, display_name)

    def _accept_invite(self, actor, token, display_name):
        if actor <= 0 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise ValueError("Приглашение недействительно")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.database.platform() as conn:
            initial = conn.execute(
                "SELECT s.owner_id,s.id FROM shop_invites i JOIN shops s ON s.id=i.store_id "
                "WHERE i.token_hash=%s",
                (digest,),
            ).fetchone()
            if not initial:
                raise ValueError("Приглашение недействительно или магазин удалён")
            owner, shop = initial["owner_id"], initial["id"]
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"owner:{owner}"),))
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{shop}"),))
            row = conn.execute(
                "SELECT s.id,s.name FROM shop_invites i JOIN shops s ON s.id=i.store_id "
                "WHERE i.token_hash=%s AND NOT i.revoked AND i.used_at IS NULL "
                "AND i.expires_at>clock_timestamp() AND i.created_by=s.owner_id "
                "AND s.enabled=true AND s.mode='live'",
                (digest,),
            ).fetchone()
            if not row:
                raise ValueError("Приглашение использовано, отозвано или срок истёк")
            if actor == owner:
                raise ValueError("Вы уже владелец этого магазина")
            conn.execute(
                "INSERT INTO platform_users(telegram_id) VALUES (%s) ON CONFLICT DO NOTHING",
                (actor,),
            )
            member = conn.execute(
                "SELECT user_id FROM shop_members WHERE store_id=%s AND user_id=%s",
                (shop, actor),
            ).fetchone()
            if not member:
                conn.execute(
                    "INSERT INTO shop_members(store_id,user_id,display_name) VALUES (%s,%s,%s)",
                    (shop, actor, " ".join(display_name.split())[:100]),
                )
                conn.execute(
                    "UPDATE shop_invites SET used_by=%s,used_at=now() WHERE token_hash=%s",
                    (actor, digest),
                )
                conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(shop),))
                conn.execute(
                    "INSERT INTO audit(actor,action,reference,created_at) "
                    "VALUES (%s,'member.accept',%s,now()::text)",
                    (actor, str(actor)),
                )
            conn.execute(
                "INSERT INTO user_preferences(owner_id,selected_shop_id) VALUES (%s,%s) "
                "ON CONFLICT(owner_id) DO UPDATE SET selected_shop_id=excluded.selected_shop_id",
                (actor, shop),
            )
            return row

    async def notification_preference(self, actor: int, shop: int) -> bool:
        return await run_sync(self._notification_preference, actor, shop)

    def _notification_preference(self, actor, shop):
        with self.database.platform() as conn:
            managed_shop(conn, actor, shop, include_disabled=True)
            row = conn.execute(
                "SELECT enabled FROM shop_notification_preferences "
                "WHERE store_id=%s AND user_id=%s",
                (shop, actor),
            ).fetchone()
            return row["enabled"] if row else True

    async def set_notification_preference(self, actor: int, shop: int, enabled: bool):
        await run_sync(self._set_notification_preference, actor, shop, enabled)

    def _set_notification_preference(self, actor, shop, enabled):
        if type(enabled) is not bool:
            raise ValueError("Неверная настройка уведомлений")
        with self.database.platform() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{shop}"),))
            managed_shop(conn, actor, shop, include_disabled=True)
            conn.execute(
                "INSERT INTO shop_notification_preferences(store_id,user_id,enabled) "
                "VALUES (%s,%s,%s) ON CONFLICT(store_id,user_id) DO UPDATE "
                "SET enabled=excluded.enabled,updated_at=now()",
                (shop, actor, enabled),
            )
            if not enabled:
                conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(shop),))
                conn.execute(
                    "DELETE FROM outbox WHERE store_id=%s AND admin_id=%s AND sent=0",
                    (shop, actor),
                )

    async def notification_settings(self, actor: int, shop: int) -> dict:
        return await run_sync(self._notification_settings, actor, shop)

    def _notification_settings(self, actor, shop):
        with self.database.platform() as conn:
            managed_shop(conn, actor, shop, include_disabled=True)
            row = conn.execute(
                "SELECT enabled,disabled_categories FROM shop_notification_preferences "
                "WHERE store_id=%s AND user_id=%s",
                (shop, actor),
            ).fetchone()
            return {
                "enabled": row["enabled"] if row else True,
                "categories": {
                    key: key not in (row["disabled_categories"] or []) if row else True
                    for key in CATEGORIES
                },
            }

    async def set_notification_settings(
        self, actor: int, shop: int, enabled: bool, categories: dict
    ):
        await run_sync(self._set_notification_settings, actor, shop, enabled, categories)

    def _set_notification_settings(self, actor, shop, enabled, categories):
        if (
            type(enabled) is not bool
            or not isinstance(categories, dict)
            or set(categories) != set(CATEGORIES)
            or any(type(value) is not bool for value in categories.values())
        ):
            raise ValueError("Некорректные настройки уведомлений")
        disabled = [key for key, value in categories.items() if not value]
        with self.database.platform() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{shop}"),))
            managed_shop(conn, actor, shop, include_disabled=True)
            conn.execute(
                "INSERT INTO shop_notification_preferences "
                "(store_id,user_id,enabled,disabled_categories) VALUES (%s,%s,%s,%s::jsonb) "
                "ON CONFLICT(store_id,user_id) DO UPDATE SET "
                "enabled=excluded.enabled,disabled_categories=excluded.disabled_categories,"
                "updated_at=now()",
                (shop, actor, enabled, json.dumps(disabled)),
            )
            conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(shop),))
            # Cancel pending notifications which were queued before the preferences changed.
            pending = conn.execute(
                "SELECT id,event_key FROM outbox WHERE store_id=%s AND admin_id=%s AND sent=0",
                (shop, actor),
            ).fetchall()
            for item in pending:
                if not enabled or category_for_event(item["event_key"]) in disabled:
                    conn.execute(
                        "DELETE FROM outbox WHERE store_id=%s AND id=%s AND admin_id=%s AND sent=0",
                        (shop, item["id"], actor),
                    )

    async def members(self, owner: int, shop: int) -> list[dict]:
        return await run_sync(self._members, owner, shop)

    def _members(self, owner, shop):
        with self._team(owner, shop, owner_only=True) as (conn, _):
            return conn.execute(
                "SELECT user_id,role,display_name,created_at,permissions FROM shop_members "
                "WHERE store_id=%s ORDER BY created_at,user_id",
                (shop,),
            ).fetchall()

    async def update_member_permissions(
        self, owner: int, shop: int, member: int, permissions: list[str]
    ):
        await run_sync(self._update_member_permissions, owner, shop, member, permissions)

    def _update_member_permissions(self, owner, shop, member, permissions):
        if (
            not isinstance(permissions, list)
            or any(not isinstance(value, str) or value not in CAPABILITIES for value in permissions)
            or len(set(permissions)) != len(permissions)
        ):
            raise ValueError("Некорректные права сотрудника")
        with self._team(owner, shop, owner_only=True) as (conn, row):
            if member == row["owner_id"]:
                raise ValueError("Нельзя изменять права владельца")
            changed = conn.execute(
                "UPDATE shop_members SET permissions=%s::jsonb WHERE store_id=%s AND user_id=%s",
                (json.dumps(permissions), shop, member),
            ).rowcount
            if not changed:
                raise ValueError("Сотрудник не найден")
            if "notifications" not in permissions:
                conn.execute(
                    "DELETE FROM outbox WHERE store_id=%s AND admin_id=%s AND sent=0",
                    (shop, member),
                )
            conn.execute(
                "INSERT INTO audit(actor,action,reference,created_at) "
                "VALUES (%s,'member.permissions',%s,now()::text)",
                (owner, str(member)),
            )

    async def revoke_member(self, owner: int, shop: int, member: int):
        await run_sync(self._revoke_member, owner, shop, member)

    def _revoke_member(self, owner, shop, member):
        with self._team(owner, shop, owner_only=True) as (conn, row):
            if member == row["owner_id"]:
                raise ValueError("Нельзя отозвать доступ владельца магазина")
            conn.execute(
                "DELETE FROM shop_members WHERE store_id=%s AND user_id=%s", (shop, member)
            )
            conn.execute(
                "DELETE FROM outbox WHERE store_id=%s AND admin_id=%s AND sent=0", (shop, member)
            )
            conn.execute(
                "UPDATE shop_invites SET revoked=true WHERE store_id=%s AND created_by=%s "
                "AND used_at IS NULL",
                (shop, member),
            )
            conn.execute(
                "DELETE FROM user_preferences WHERE owner_id=%s AND selected_shop_id=%s",
                (member, shop),
            )
            conn.execute("SELECT set_config('shopbot.command_owner',%s,true)", (str(member),))
            conn.execute(
                "UPDATE worker_commands SET status='cancelled',payload_cipher=NULL,"
                "result_cipher=NULL,completed_at=now() WHERE owner_id=%s AND store_id=%s "
                "AND status IN ('pending','claimed')",
                (member, shop),
            )
            conn.execute(
                "INSERT INTO audit(actor,action,reference,created_at) "
                "VALUES (%s,'member.revoke',%s,now()::text)",
                (owner, str(member)),
            )

    async def revoke_invites(self, owner: int, shop: int):
        await run_sync(self._revoke_invites, owner, shop)

    def _revoke_invites(self, owner, shop):
        with self._team(owner, shop, owner_only=True) as (conn, _):
            conn.execute(
                "UPDATE shop_invites SET revoked=true WHERE store_id=%s AND used_at IS NULL",
                (shop,),
            )
            conn.execute(
                "INSERT INTO audit(actor,action,reference,created_at) "
                "VALUES (%s,'member.revoke_invites',%s,now()::text)",
                (owner, str(shop)),
            )

    async def registered(self, owner_id: int) -> bool:
        return await run_sync(self._registered, owner_id)

    def _registered(self, owner_id: int) -> bool:
        with self.database.platform() as conn:
            return conn.execute(
                "SELECT EXISTS(SELECT 1 FROM platform_users WHERE telegram_id=%s) AS registered",
                (owner_id,),
            ).fetchone()["registered"]

    async def delete(self, owner_id: int, shop_id: int) -> dict[str, int]:
        return await run_sync(self._delete, owner_id, shop_id)

    def _delete(self, owner_id: int, shop_id: int) -> dict[str, int]:
        """Only the owner can purge a tenant, including its session."""
        with self._team(owner_id, shop_id, owner_only=True) as (conn, _):
            counts = {}
            # Owner-authorized full tenant deletion is the only journal purge.
            conn.execute("SELECT set_config('shopbot.finance_purge','1',true)")
            for table in SHOP_DATA_TABLES:
                # Names are fixed repository constants; values remain bound parameters.
                counts[table] = conn.execute(
                    f"DELETE FROM {table} WHERE store_id=%s", (shop_id,)
                ).rowcount
            conn.execute("SELECT set_config('shopbot.command_worker','1',true)")
            conn.execute(
                "DELETE FROM worker_commands WHERE store_id=%s AND status IN ('pending','claimed')",
                (shop_id,),
            )
            conn.execute("DELETE FROM user_preferences WHERE selected_shop_id=%s", (shop_id,))
            conn.execute("DELETE FROM shops WHERE id=%s", (shop_id,))
            return counts

    async def create(
        self,
        owner_id: int,
        name: str,
        mode: str,
        seller_id: str | None = None,
        credentials: dict | None = None,
    ) -> int:
        return await run_sync(self._create, owner_id, name, mode, seller_id, credentials)

    def _create(self, owner_id, name, mode, seller_id, credentials):
        if owner_id <= 0 or not 1 <= len(name.strip()) <= 100 or mode != "live":
            raise ValueError("Проверьте название и тип магазина")
        if not seller_id or not credentials or not credentials.get("token"):
            raise ValueError("Сначала проверьте сессию Playerok")
        try:
            with self.database.platform() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"owner:{owner_id}"),))
                conn.execute(
                    "INSERT INTO platform_users(telegram_id) VALUES (%s) ON CONFLICT DO NOTHING",
                    (owner_id,),
                )
                count = conn.execute(
                    "SELECT COUNT(*) AS n FROM shops WHERE owner_id=%s AND mode='live'", (owner_id,)
                ).fetchone()["n"]
                if count >= self.max_shops:
                    raise ValueError(f"Лимит: {self.max_shops} магазинов на пользователя")
                row = conn.execute(
                    "INSERT INTO shops(owner_id,name,mode,seller_id) "
                    "VALUES (%s,%s,%s,%s) RETURNING id",
                    (owner_id, name.strip(), mode, seller_id),
                ).fetchone()
                shop_id = row["id"]
                if credentials:
                    cipher = self.vault.scoped(shop_id).encrypt(json.dumps(credentials))
                    conn.execute(
                        "UPDATE shops SET credentials_cipher=%s WHERE id=%s", (cipher, shop_id)
                    )
                conn.execute(
                    "INSERT INTO user_preferences(owner_id,selected_shop_id) VALUES (%s,%s) "
                    "ON CONFLICT(owner_id) DO UPDATE "
                    "SET selected_shop_id=excluded.selected_shop_id",
                    (owner_id, shop_id),
                )
                return shop_id
        except psycopg.errors.UniqueViolation as exc:
            raise ValueError("Этот аккаунт Playerok уже подключён к платформе") from exc

    async def enabled(self) -> list[dict]:
        return await run_sync(self._enabled)

    def _enabled(self):
        with self.database.platform() as conn:
            return conn.execute(
                "SELECT * FROM shops WHERE enabled=true AND mode='live' ORDER BY id"
            ).fetchall()

    def credentials(self, row: dict) -> dict:
        return json.loads(self.vault.scoped(row["id"]).decrypt(row["credentials_cipher"]))

    async def disable(self, owner_id: int, shop_id: int):
        await run_sync(self._disable, owner_id, shop_id)

    def _disable(self, owner_id, shop_id):
        with self._team(owner_id, shop_id) as (conn, _):
            conn.execute("UPDATE shops SET enabled=false WHERE id=%s", (shop_id,))
            conn.execute(
                "DELETE FROM user_preferences WHERE selected_shop_id=%s",
                (shop_id,),
            )
            conn.execute(
                "INSERT INTO audit(actor,action,reference,created_at) "
                "VALUES (%s,'shop.disable',%s,now()::text)",
                (owner_id, str(shop_id)),
            )

    async def restore(self, owner_id: int, shop_id: int):
        await run_sync(self._restore, owner_id, shop_id)

    def _restore(self, owner_id, shop_id):
        with self._team(owner_id, shop_id) as (conn, _):
            conn.execute("UPDATE shops SET enabled=true WHERE id=%s", (shop_id,))
            conn.execute(
                "INSERT INTO audit(actor,action,reference,created_at) "
                "VALUES (%s,'shop.restore',%s,now()::text)",
                (owner_id, str(shop_id)),
            )

    async def replace_credentials(
        self,
        owner_id: int,
        shop_id: int,
        seller_id: str,
        credentials: dict,
        *,
        name: str | None = None,
    ):
        cipher = self.vault.scoped(shop_id).encrypt(json.dumps(credentials))
        await run_sync(self._update_profile, owner_id, shop_id, seller_id, name, cipher)

    async def sync_name(self, owner_id: int, shop_id: int, seller_id: str, name: str):
        """Persist a name obtained from the authenticated, matching Playerok profile."""
        await run_sync(self._update_profile, owner_id, shop_id, seller_id, name, None)

    def _update_profile(self, owner_id, shop_id, seller_id, name, cipher):
        if name is not None:
            name = name.strip()
            if not 1 <= len(name) <= 100:
                raise ValueError("Playerok вернул некорректное имя аккаунта")
        with self._team(owner_id, shop_id) as (conn, row):
            if row["seller_id"] != seller_id:
                raise ValueError("Сессия должна принадлежать тому же аккаунту Playerok")
            conn.execute(
                "UPDATE shops SET name=COALESCE(%s,name), "
                "credentials_cipher=COALESCE(%s,credentials_cipher) "
                "WHERE id=%s "
                "AND (name IS DISTINCT FROM COALESCE(%s,name) "
                "OR credentials_cipher IS DISTINCT FROM COALESCE(%s,credentials_cipher))",
                (name, cipher, shop_id, name, cipher),
            )
            if cipher is not None:
                conn.execute(
                    "INSERT INTO audit(actor,action,reference,created_at) "
                    "VALUES (%s,'shop.credentials',%s,now()::text)",
                    (owner_id, str(shop_id)),
                )

    async def set_bot_username(self, bot_id: int, username: str):
        if bot_id <= 0 or not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
            raise ValueError("Проверьте имя Telegram-бота")
        await run_sync(self._bot_username, bot_id, username)

    async def bot_username(self, bot_id: int):
        return await run_sync(self._bot_username, bot_id, None)

    def _bot_username(self, bot_id, value):
        key = f"telegram:{bot_id}:username"
        with self.database.platform() as conn:
            if value is not None:
                conn.execute(
                    "INSERT INTO platform_metadata(key,value) VALUES (%s,%s) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
            row = conn.execute(
                "SELECT value FROM platform_metadata WHERE key=%s", (key,)
            ).fetchone()
            return row["value"] if row else None
