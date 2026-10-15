import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC
from urllib.parse import urlsplit
from uuid import UUID

from PlayerokAPI import Account
from PlayerokAPI.enums import ItemDealDirection, ItemPriority, ItemStatus
from PlayerokAPI.exceptions import NetworkError, ServerError

from ..config import Settings
from ..contracts import cents as cents
from ..domain import Lot, Promotion, Sale
from .http import install_playerok_trace

log = logging.getLogger(__name__)


class PlayerokMarketplace:
    def __init__(
        self,
        settings: Settings,
        *,
        store_id: int | None = None,
        profile_updated: Callable[[str, str], Awaitable[None]] | None = None,
    ):
        self.store_id = store_id
        self.profile_updated = profile_updated
        options = {"user_agent": settings.user_agent} if settings.user_agent else {}
        self.account = Account(
            token=settings.playerok_token,
            proxy=settings.proxy or None,
            timeout=settings.playerok_request_timeout,
            retries=0,
            rate_limit=(5, 1.0),
            **options,
        )
        self.seller_id = ""
        install_playerok_trace(self.account.http.client, context="marketplace", store_id=store_id)

    async def _read(self, stage: str, operation, *args, **kwargs):
        """Retry a known read only; GraphQL uses POST for both reads and mutations."""
        for attempt in (1, 2):
            try:
                return await operation(*args, **kwargs)
            except (NetworkError, ServerError) as exc:
                exc.shopbot_operation = stage
                cause = exc.__cause__ or exc.__context__
                log.warning(
                    "Playerok read stage=%s: %s cause=%s attempt=%s/2 HTTP=%s shop_id=%s",
                    stage,
                    type(exc).__name__,
                    type(cause).__name__ if cause else "-",
                    attempt,
                    getattr(exc, "status_code", "-"),
                    self.store_id if self.store_id is not None else "-",
                )
                if attempt == 2:
                    raise
                await asyncio.sleep(1)
            except Exception as exc:
                exc.shopbot_operation = stage
                raise

    async def connect(self) -> str:
        me = await self._read("profile", self.account.get_me)
        if not me.id:
            raise ValueError("Playerok не вернул ID продавца")
        name = me.username or me.id
        if self.profile_updated:
            await self.profile_updated(me.id, name)
        self.seller_id = me.id
        return name

    async def check_connection(self) -> str:
        name = await self.connect()
        await self._read(
            "sales-check",
            self.account.deals.search,
            first=1,
            filter={"userId": self.seller_id, "direction": "OUT"},
        )
        return name

    async def sales(self) -> list[Sale]:
        if not self.seller_id:
            await self.connect()
        result, after, seen = ([], None, set())
        while True:
            page = await self._read(
                "sales",
                self.account.deals.search,
                first=50,
                after=after,
                filter={"userId": self.seller_id, "direction": "OUT"},
            )
            for deal in page:
                if (
                    deal.direction == ItemDealDirection.OUT
                    and deal.status
                    and (deal.status.value == "PAID")
                ):
                    result.append(await self._sale(deal))
            if not page.has_next_page:
                return result
            if not page.end_cursor or page.end_cursor in seen:
                raise ValueError("Playerok вернул некорректную пагинацию сделок")
            after = page.end_cursor
            seen.add(after)

    async def sale(self, deal_id: str) -> Sale:
        if not self.seller_id:
            await self.connect()
        return await self._sale(await self._read("sale", self.account.deals.get, deal_id))

    async def _sale(self, deal) -> Sale:
        item_id = deal.item.id if deal.item else ""
        owned = False
        if item_id and deal.direction == ItemDealDirection.OUT:
            item = await self._read("item", self.account.items.get, item_id=item_id)
            owned = bool(item.user and item.user.id == self.seller_id)
        created_at = deal.created_at.astimezone(UTC).isoformat() if deal.created_at else ""
        return Sale(
            deal.id,
            item_id,
            deal.chat_id or "",
            deal.user.username if deal.user else "Покупатель",
            deal.item.price if deal.item else 0,
            deal.status.value if deal.status else "UNKNOWN",
            created_at,
            owned,
            deal.has_problem,
            deal.is_automated,
        )

    async def resolve_lot(self, reference: str) -> Lot:
        if not self.seller_id:
            await self.connect()
        reference = reference.strip()
        parsed = urlsplit(reference)
        if parsed.scheme:
            if parsed.scheme != "https" or parsed.hostname not in {
                "playerok.com",
                "www.playerok.com",
            }:
                raise ValueError("Нужна ссылка https://playerok.com/products/... или UUID лота")
            parts = parsed.path.strip("/").split("/")
            if len(parts) != 2 or parts[0] != "products":
                raise ValueError("Скопируйте ссылку на конкретный товар Playerok")
            item = await self._read("item", self.account.items.get, slug=parts[1])
        else:
            try:
                item_id = str(UUID(reference))
            except ValueError as exc:
                raise ValueError("Укажите UUID лота либо полную ссылку на товар") from exc
            item = await self._read("item", self.account.items.get, item_id=item_id)
        return Lot(
            item.id,
            item.name or "Лот",
            item.price,
            item.status.value if item.status else "",
            bool(item.user and item.user.id == self.seller_id),
        )

    async def send_delivery(self, sale: Sale, text: str):
        message = await self.account.send_message(sale.chat_id, text)
        if not message.id:
            raise ValueError("Playerok не вернул ID отправленного сообщения")
        return message.id

    async def delivery_message_ids(self, sale: Sale, text: str) -> list[str]:
        after, seen = (None, set())
        matches = set()
        while True:
            page = await self._read(
                "chat", self.account.chats.messages, sale.chat_id, limit=50, after=after
            )
            for message in page:
                if message.author_id == self.seller_id and message.text == text:
                    if not message.id:
                        raise ValueError("Не удалось получить ID сообщения для проверки выдачи")
                    matches.add(message.id)
            if not page.has_next_page:
                return sorted(matches)
            if not page.end_cursor or page.end_cursor in seen:
                raise ValueError("Неполная история чата: проверить выдачу не удалось")
            after = page.end_cursor
            seen.add(after)

    async def mark_sent(self, sale: Sale):
        result = await self.account.deals.update(sale.id, {"status": "SENT"})
        if not result.status or result.status.value not in {"SENT", "CONFIRMED"}:
            raise ValueError("Playerok не подтвердил статус SENT")

    async def promotion(self, item_id: str, max_cost: int) -> Promotion | None:
        item = await self._read("item", self.account.items.get, item_id=item_id)
        if not item.user or item.user.id != self.seller_id:
            raise ValueError("Лот не принадлежит подключённому продавцу")
        restore = item.status == ItemStatus.EXPIRED
        if item.status != ItemStatus.APPROVED and (not restore):
            return None
        candidates = []
        for tariff in await self._read(
            "promotion-prices", self.account.items.priority_statuses, item.price, item_id=item.id
        ):
            if tariff.raw.get("price") is None or not tariff.id:
                continue
            cost = cents(tariff.raw["price"])
            if restore:
                if tariff.type == ItemPriority.DEFAULT and cost == 0:
                    return Promotion(tariff.id, 0, restore=True)
            elif tariff.type != ItemPriority.DEFAULT and cost <= max_cost:
                candidates.append(Promotion(tariff.id, cost))
        return min(candidates, key=lambda p: p.cost) if candidates else None

    async def promote(self, item_id: str, promotion: Promotion):
        item = await self._read("item", self.account.items.get, item_id=item_id)
        if not item.user or item.user.id != self.seller_id:
            raise ValueError("Лот больше не принадлежит продавцу")
        tariffs = await self._read(
            "promotion-prices", self.account.items.priority_statuses, item.price, item_id=item_id
        )
        found = next((t for t in tariffs if t.id == promotion.tariff_id), None)
        if (
            not found
            or found.raw.get("price") is None
            or cents(found.raw["price"]) != promotion.cost
        ):
            raise ValueError("Стоимость тарифа изменилась; операция отменена")
        if promotion.restore:
            if item.status != ItemStatus.EXPIRED or promotion.cost:
                raise ValueError("Лот нельзя восстановить бесплатно")
            await self.account.items.publish(item_id, priority_statuses=[promotion.tariff_id])
        else:
            if item.status != ItemStatus.APPROVED:
                raise ValueError("Лот уже не активен")
            await self.account.items.promote(
                item_id, priority_statuses=[promotion.tariff_id], transaction_provider_id="LOCAL"
            )

    async def discontinue(self, item_id: str):
        lot = await self.resolve_lot(item_id)
        if not lot.owned:
            raise ValueError("Лот не принадлежит продавцу")
        await self.account.items.discontinue(item_id)

    async def close(self):
        await self.account.aclose()
