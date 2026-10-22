from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

ORDER_STATES = {
    "received": "Новая",
    "waiting_stock": "Ожидает склад",
    "unmapped": "Лот не привязан",
    "paused": "Пауза",
    "queued": "В резерве",
    "sending": "Отправка",
    "uncertain": "Нужна проверка",
    "sent": "Данные отправлены",
    "delivered": "Выдано",
    "held": "Остановлено",
    "cancelled": "Возврат",
}


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class Sale:
    id: str
    item_id: str
    chat_id: str
    buyer: str
    amount: float
    status: str
    created_at: str
    seller_owned: bool
    has_problem: bool = False
    automated: bool = False
    item_name: str = ""
    completed_at: str = ""
    wallet_transaction: dict | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class Lot:
    id: str
    name: str
    price: float
    status: str
    owned: bool


@dataclass(frozen=True)
class Promotion:
    tariff_id: str
    cost: int  # kopecks; zero is verified from the raw API response
    restore: bool = False
    position_before: int | None = None


@dataclass(frozen=True)
class BuyerChat:
    id: str
    buyer_id: str
    buyer: str
    last_message_id: str
    last_message_at: str


@dataclass(frozen=True)
class BuyerMessage:
    id: str
    chat_id: str
    buyer: str
    text: str
    created_at: str
    kind: str = "message"


class Marketplace(Protocol):
    async def connect(self) -> str: ...
    async def check_connection(self) -> str: ...
    async def sales(self) -> list[Sale]: ...
    async def sale(self, deal_id: str) -> Sale: ...
    async def review_confirmed_for_bonus(self, sale: Sale) -> bool: ...
    async def buyer_chats(self) -> list[BuyerChat]: ...
    async def buyer_messages(self, chat: BuyerChat, since: str) -> list[BuyerMessage]: ...
    async def conversations(self, cursor=None): ...
    async def conversation(self, target, cursor=None): ...
    async def reply(self, target, text): ...
    async def read_conversation(self, target): ...
    async def resolve_lot(self, reference: str) -> Lot: ...
    async def send_delivery(self, sale: Sale, text: str) -> str: ...
    async def delivery_message_ids(self, sale: Sale, text: str) -> list[str]: ...
    async def mark_sent(self, sale: Sale) -> None: ...
    async def republication_offer(
        self, item_id: str, mode: str, max_cost: int | None = None
    ) -> Promotion: ...
    async def republish(self, item_id: str, *, premium: Promotion | None = None) -> None: ...
    async def promotion(self, item_id: str, max_cost: int) -> Promotion | None: ...
    async def promotion_diagnostics(self, item_id: str) -> dict: ...
    async def position_renewal(
        self, item_id: str, tariff_id: str, threshold: int, max_cost: int
    ) -> Promotion | None: ...
    async def promote(
        self, item_id: str, promotion: Promotion, *, require_premium: bool = False
    ) -> None: ...
    async def discontinue(self, item_id: str) -> None: ...
    async def close(self) -> None: ...
