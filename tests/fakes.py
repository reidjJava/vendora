import json
from dataclasses import asdict, replace
from uuid import uuid4

from shopbot.async_store import asynchronous
from shopbot.domain import BuyerChat, BuyerMessage, Lot, Promotion, Sale, utcnow
from shopbot.store import Store


class MockMarketplace:
    """Persistent local simulator. Never performs a Playerok request."""

    def __init__(self, store: Store):
        self.store = asynchronous(store)

    async def connect(self) -> str:
        return "Демонстрационный магазин"

    async def check_connection(self) -> str:
        return await self.connect()

    async def create_sale(self, item_id: str) -> Sale:
        sale = Sale(
            str(uuid4()),
            item_id,
            f"demo-chat-{uuid4()}",
            "Демо-покупатель",
            100,
            "PAID",
            utcnow(),
            True,
        )
        await self._save(sale)
        return sale

    async def _save(self, sale: Sale):
        await self.store.setting(f"mock:sale:{sale.id}", json.dumps(asdict(sale)))

    async def sales(self) -> list[Sale]:
        return [
            Sale(**json.loads(row["value"]))
            for row in await self.store.all(
                "SELECT value FROM settings WHERE key LIKE 'mock:sale:%'"
            )
        ]

    async def sale(self, deal_id: str) -> Sale:
        raw = await self.store.setting(f"mock:sale:{deal_id}")
        if not raw:
            raise ValueError("Демо-сделка не найдена")
        return Sale(**json.loads(raw))

    async def buyer_chats(self) -> list[BuyerChat]:
        return []

    async def buyer_messages(self, chat: BuyerChat, since: str) -> list[BuyerMessage]:
        return []

    async def resolve_lot(self, reference: str) -> Lot:
        if not reference.startswith("demo:") or len(reference) > 100:
            raise ValueError("В mock укажите demo:rockstar, demo:ccd или demo:program")
        status = await self.store.setting(f"mock:lot:{reference}") or "APPROVED"
        return Lot(reference, reference.removeprefix("demo:"), 100, status, True)

    async def review_confirmed_for_bonus(self, sale: Sale) -> bool:
        return await self.store.setting(f"mock:review:{sale.id}") == "1"

    async def send_delivery(self, sale: Sale, text: str):
        bonus = await self.store.one(
            "SELECT message_cipher FROM bonus_deliveries WHERE order_id=? AND state='sending'",
            (sale.id,),
        )
        is_bonus = bool(
            bonus
            and bonus["message_cipher"]
            and self.store.vault.decrypt(bonus["message_cipher"]) == text
        )
        key = f"mock:bonus:{sale.id}" if is_bonus else f"mock:message:{sale.id}"
        await self.store.setting(key, self.store.vault.encrypt(text))
        return f"bonus-message-{sale.id}" if is_bonus else f"message-{sale.id}"

    async def delivery_message_ids(self, sale: Sale, text: str) -> list[str]:
        result = []
        for row in await self.store.all("SELECT value FROM settings WHERE key LIKE 'mock:sale:%'"):
            other = Sale(**json.loads(row["value"]))
            for prefix in ("message", "bonus"):
                raw = await self.store.setting(f"mock:{prefix}:{other.id}")
                if other.chat_id == sale.chat_id and raw and self.store.vault.decrypt(raw) == text:
                    label = "bonus-message" if prefix == "bonus" else "message"
                    result.append(f"{label}-{other.id}")
        return result

    async def mark_sent(self, sale: Sale):
        await self._save(replace(sale, status="SENT"))

    async def promotion_diagnostics(self, item_id: str) -> dict:
        lot = await self.resolve_lot(item_id)
        return {
            "item_id": lot.id,
            "checked_at": utcnow(),
            "status": lot.status,
            "priority": "PREMIUM",
            "priority_position": 3,
            "sequence": None,
            "status_expiration_date": None,
            "tariffs": [
                {
                    "id": "demo-premium",
                    "name": "Демо Premium",
                    "type": "PREMIUM",
                    "booster_type": "POSITION",
                    "period": None,
                    "cost": 100,
                }
            ],
        }

    async def promotion(self, item_id: str, max_cost: int) -> Promotion | None:
        lot = await self.resolve_lot(item_id)
        return Promotion("demo-free", 0) if lot.status == "APPROVED" else None

    async def position_renewal(
        self, item_id: str, tariff_id: str, threshold: int, max_cost: int
    ) -> Promotion | None:
        result = await self.promotion_diagnostics(item_id)
        if (
            result["status"] != "APPROVED"
            or result["priority"] != "PREMIUM"
            or result["priority_position"] <= threshold
            or tariff_id != "demo-premium"
            or max_cost < 100
        ):
            return None
        return Promotion(tariff_id, 100, position_before=result["priority_position"])

    async def republication_offer(
        self, item_id: str, mode: str, max_cost: int | None = None
    ) -> Promotion:
        if mode == "premium" and (max_cost is None or max_cost >= 100):
            return Promotion("demo-publish-premium", 100)
        if mode == "free":
            return Promotion("demo-free", 0)
        raise ValueError("Нет тарифа публикации Premium в пределах лимита товара")

    async def republish(self, item_id: str, *, premium: Promotion | None = None):
        await self.resolve_lot(item_id)
        await self.store.setting(f"mock:lot:{item_id}", "APPROVED")

    async def promote(self, item_id: str, promotion: Promotion, *, require_premium=False):
        return None

    async def discontinue(self, item_id: str):
        await self.resolve_lot(item_id)
        await self.store.setting(f"mock:lot:{item_id}", "DISCONTINUED")

    async def close(self):
        return None
