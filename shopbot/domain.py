from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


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


class Marketplace(Protocol):
    async def connect(self) -> str: ...
    async def check_connection(self) -> str: ...
    async def sales(self) -> list[Sale]: ...
    async def sale(self, deal_id: str) -> Sale: ...
    async def resolve_lot(self, reference: str) -> Lot: ...
    async def send_delivery(self, sale: Sale, text: str) -> str: ...
    async def delivery_message_ids(self, sale: Sale, text: str) -> list[str]: ...
    async def mark_sent(self, sale: Sale) -> None: ...
    async def promotion(self, item_id: str, max_cost: int) -> Promotion | None: ...
    async def promote(self, item_id: str, promotion: Promotion) -> None: ...
    async def discontinue(self, item_id: str) -> None: ...
    async def close(self) -> None: ...
