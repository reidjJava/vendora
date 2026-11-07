import asyncio
import hashlib
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from time import monotonic
from urllib.parse import quote, urlsplit
from uuid import UUID
from weakref import WeakValueDictionary

from PlayerokAPI import Account
from PlayerokAPI.common.endpoints import Service
from PlayerokAPI.enums import (
    ChatType,
    ItemDealDirection,
    ItemPriority,
    ItemStatus,
)
from PlayerokAPI.exceptions import (
    AuthRequiredError,
    ForbiddenError,
    GraphQLError,
    NetworkError,
    NotFoundError,
    ServerError,
    TokenError,
    UnauthorizedError,
)
from PlayerokAPI.transport import Upload
from PlayerokAPI.types import Chat, ChatMessage, Deal, Page, Transaction, User

from ..chat import chat_cursor, chat_id, chat_reply, reply_images
from ..config import Settings
from ..contracts import ResultUnknown
from ..contracts import cents as cents
from ..domain import BuyerChat, BuyerMessage, Lot, Promotion, Sale
from .chat_content import (
    MESSAGES_QUERY,
    deal_content,
    message_content,
)
from .chat_events import TEMPLATE, present_message
from .finance_transactions import (
    WALLET_PAGE_QUERY,
    WALLET_TRANSACTION_QUERY,
    project_transaction,
)
from .http import install_playerok_trace

log = logging.getLogger(__name__)

# Playerok rejects chat-history pages larger than 24 with FORBIDDEN.
CHAT_MESSAGES_PAGE_SIZE = 24
CHAT_DELIVERY_TIMEOUT = 8
# Allow Playerok to settle a previous delivery mutation before another send
# to the same chat. Never repeat a mutation after an ambiguous error.
CHAT_DELIVERY_SEND_GAP_SECONDS = 2.0
CHAT_DELIVERY_PACE_CACHE_SIZE = 512
ACCOUNT_SOURCE_TIMEOUT = 5
ACCOUNT_SNAPSHOT_TIMEOUT = 12
ACCOUNT_WALLET_TIMEOUT = 8
ACCOUNT_IDENTITY_TTL = 15
ACCOUNT_AUTH_ERRORS = (AuthRequiredError, TokenError, UnauthorizedError)

# The list does not need totalCount, avatars, agents or presence. In particular,
# asking for a total adds work unrelated to displaying the current page.
CHAT_LIST_QUERY = """
query Chats($pagination: Pagination, $filter: ChatFilter) {
    chats(pagination: $pagination, filter: $filter) {
        edges { node {
            id type unreadMessagesCounter isTextingAllowed
            lastMessage { id text createdAt isRead event user { id username } }
            participants { id username }
            deals { id status direction hasProblem }
        } }
        pageInfo { endCursor hasNextPage }
    }
}
"""

# The SDK's default deal selection omits the snapshot's owner and original slug.
# Playerok copies an item when it is purchased; that copy is not available via item(id).
DEAL_FIELDS = """
    id status direction hasProblem isAutomated createdAt completedAt
    item { id slug name price user { id } }
    user { id username }
    chat { id }
    transaction { id itemId operation direction status value fee createdAt completedAt }
"""
SELLER_DEALS_QUERY = """
query Deals($pagination: Pagination, $filter: ItemDealFilter!) {
    deals(pagination: $pagination, filter: $filter) {
        edges { node { DEAL_FIELDS } }
        pageInfo { hasNextPage endCursor }
    }
}
""".replace("DEAL_FIELDS", DEAL_FIELDS)
SELLER_DEAL_QUERY = """
query Deal($id: UUID!) { deal(id: $id) { DEAL_FIELDS } }
""".replace("DEAL_FIELDS", DEAL_FIELDS)
BONUS_REVIEW_QUERY = """
query BonusReview($id: UUID!) {
    deal(id: $id) { DEAL_FIELDS testimonial { id status } }
}
""".replace("DEAL_FIELDS", DEAL_FIELDS)
CHAT_DELIVERY_QUERY = """
query Deal($id: UUID!) {
    deal(id: $id) {
        id direction status obtaining
        obtainingFields { id label value }
        chat { id }
        item { id comment user { id } dataFields { id label value } }
    }
}
"""
CHAT_DEAL_QUERY = """
query Deal($id: UUID!) {
    deal(id: $id) {
        id direction status hasProblem isAutomated statusDescription
        commentFromBuyer createdAt statusExpirationDate
        chat { id }
        item { id slug name price user { id } }
        user { id username }
    }
}
"""


ITEM_PROMOTION_DIAGNOSTICS_POSITION_QUERY = """
query ItemPromotionDiagnosticsPosition($id: UUID!) {
    item(id: $id) {
        id price status priority priorityPosition
        user { id }
    }
}
"""


ITEM_PROMOTION_DIAGNOSTICS_FALLBACK_QUERY = """
query ItemPromotionDiagnosticsFallback($id: UUID!) {
    item(id: $id) {
        id price status priority
        user { id }
    }
}
"""


ITEM_PROMOTION_DIAGNOSTICS_QUERY = """
query ItemPromotionDiagnostics($id: UUID!) {
    item(id: $id) {
        id price status priority priorityPosition sequence statusExpirationDate
        user { id }
    }
}
"""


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
        self._identity_lock = asyncio.Lock()
        self._identity_cache = None
        self._identity_cached_at = 0.0
        self._identity_checked_at = ""
        self._delivery_send_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._delivery_send_completed_at: OrderedDict[str, float] = OrderedDict()
        install_playerok_trace(self.account.http.client, context="marketplace", store_id=store_id)

    def _delivery_send_lock(self, chat_id: str) -> asyncio.Lock:
        lock = self._delivery_send_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._delivery_send_locks[chat_id] = lock
        return lock

    async def _read(self, stage: str, operation, *args, **kwargs):
        """Retry a known read only; GraphQL uses POST for both reads and mutations."""
        for attempt in (1, 2):
            try:
                return await operation(*args, **kwargs)
            except (NetworkError, ServerError, NotFoundError) as exc:
                # Playerok can briefly return NOT_FOUND for existing deals/chats.
                # Retry only this read boundary; mutations must remain at-most-once.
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

    @staticmethod
    def _wallet_source_fields(payload: object) -> str:
        """Safe diagnostic: only known balance field *names*, never their values."""
        fields = (
            "value",
            "AllBalance",
            "total",
            "available",
            "frozen",
            "pendingIncome",
            "pending_income",
            "withdrawable",
        )
        containers = ("data", "balance", "accountBalance", "wallet", "viewerBalance", "user")
        if not isinstance(payload, dict):
            return "missing"
        found = set()
        pending = [(payload, 0)]
        while pending:
            data, depth = pending.pop()
            if depth > 5 or not isinstance(data, dict):
                continue
            found.update(key for key in fields if key in data)
            for key in containers:
                child = data.get(key)
                if isinstance(child, dict):
                    pending.append((child, depth + 1))
        return ",".join(key for key in fields if key in found) or "unrecognized"

    @staticmethod
    def _wallet_response_shape(payload: object) -> str:
        """Record only safe schema names and value types, never wallet contents.

        Paths are bounded to four levels; unknown/dynamic or sensitive names are
        redacted instead of being used as logging strings.
        """
        if not isinstance(payload, (dict, list)):
            return type(payload).__name__
        sensitive = (
            "token",
            "secret",
            "password",
            "cookie",
            "session",
            "auth",
            "email",
            "phone",
            "address",
            "credential",
            "csrf",
            "card",
            "identity",
            "username",
            "name",
            "key",
        )
        result = []
        queue = [("", payload, 0)]
        while queue and len(result) < 36:
            path, node, depth = queue.pop(0)
            if depth >= 4:
                continue
            if isinstance(node, list):
                result.append(f"{path or 'root'}:list")
                if node and isinstance(node[0], dict):
                    queue.append((path + "[]", node[0], depth + 1))
                continue
            if not isinstance(node, dict):
                continue
            for key, value in list(node.items())[:24]:
                if len(result) >= 36:
                    break
                if not isinstance(key, str):
                    continue
                if (
                    not key.isascii()
                    or not key.replace("_", "").isalnum()
                    or len(key) > 40
                    or any(blocked in key.lower() for blocked in sensitive)
                ):
                    continue
                leaf = f"{path}.{key}" if path else key
                kind = (
                    "object"
                    if isinstance(value, dict)
                    else "list"
                    if isinstance(value, list)
                    else "null"
                    if value is None
                    else "bool"
                    if isinstance(value, bool)
                    else "number"
                    if isinstance(value, (float, int))
                    else "text"
                    if isinstance(value, str)
                    else "other"
                )
                result.append(f"{leaf}:{kind}")
                if isinstance(value, (dict, list)):
                    queue.append((leaf, value, depth + 1))
        return ",".join(result) or "no-safe-fields"

    @staticmethod
    def _money_fields(*payloads: object) -> dict[str, int | None]:
        """Parse money in rubles from any supported envelope, without false zeros.

        Some Playerok responses carry an amount at the parent level and
        a separate breakdown in a nested balance object. Read *both*.
        """
        aliases = {
            "total": ("value", "AllBalance", "total"),
            "available": ("available",),
            "frozen": ("frozen",),
            "pending_income": ("pendingIncome", "pending_income"),
            "withdrawable": ("withdrawable",),
        }
        containers = ("data", "balance", "accountBalance", "wallet", "viewerBalance", "user")
        result: dict[str, int | None] = {key: None for key in aliases}
        for raw in payloads:
            pending = [(raw, 0)]
            while pending:
                data, depth = pending.pop(0)
                if depth > 5 or not isinstance(data, dict):
                    continue
                for field, names in aliases.items():
                    if result[field] is not None:
                        continue
                    for name in names:
                        raw_value = data.get(name)
                        if raw_value is None or isinstance(raw_value, bool):
                            continue
                        try:
                            value = Decimal(str(raw_value))
                            if not value.is_finite() or value < 0:
                                continue
                            result[field] = int((value * 100).quantize(Decimal("1")))
                            break
                        except (InvalidOperation, ValueError, OverflowError):
                            continue
                for key in containers:
                    child = data.get(key)
                    if isinstance(child, dict):
                        pending.append((child, depth + 1))
        return result

    async def _graphql_viewer_balance(self, seller_id: str) -> dict:
        """Read the authenticated viewer.balance per Playerok's GraphQL contract."""
        query = """
        query viewerBalance {
          viewer {
            id
            role
            balance {
              ...RegularUserBalance
              __typename
            }
            __typename
          }
        }

        fragment RegularUserBalance on UserBalance {
          id
          value
          frozen
          available
          withdrawable
          pendingIncome
          __typename
        }
        """
        result = await self._read(
            "viewer-balance-graphql",
            self.account.graphql.execute,
            query,
            operation_name="viewerBalance",
            auth=True,
        )
        viewer = result.get("viewer") if isinstance(result, dict) else None
        if not isinstance(viewer, dict):
            return {}
        if viewer.get("id") != seller_id:
            log.warning("Playerok viewer balance account mismatch shop_id=%s", self.store_id)
            return {}
        balance = viewer.get("balance")
        return balance if isinstance(balance, dict) else {}

    async def _graphql_seller_wallet(self, username: str, seller_id: str) -> dict:
        """The authenticated seller's GraphQL user profile also exposes balance."""
        query = """
        query VendoraSellerWallet($username: String!) {
          user(username: $username, hasSupportAccess: false) {
            __typename
            ... on User {
              id
              balance { value available frozen pendingIncome withdrawable }
            }
          }
        }
        """
        result = await self._read(
            "seller-wallet-graphql",
            self.account.graphql.execute,
            query,
            {"username": username},
            operation_name="VendoraSellerWallet",
            auth=True,
        )
        user = result.get("user") if isinstance(result, dict) else None
        if not isinstance(user, dict):
            return {}
        if user.get("__typename") != "User" or user.get("id") != seller_id:
            # Never attribute another account's balance to this store.
            log.warning("Playerok GraphQL wallet account mismatch shop_id=%s", self.store_id)
            return {}
        return user.get("balance") if isinstance(user.get("balance"), dict) else {}

    async def _public_seller_rating(self, username: str) -> float | None:
        """The current BFF exposes seller rating under /users/{username}, not /viewer."""
        data = await self._read(
            "seller-rating",
            self.account.rest.get,
            Service.BFF,
            "/users/" + quote(username, safe=""),
            auth=True,
        )
        if not isinstance(data, dict):
            raise ValueError("Playerok не вернул публичный профиль продавца")
        actual = data.get("username")
        if not isinstance(actual, str) or actual.casefold() != username.casefold():
            raise ValueError("Профиль Playerok не соответствует подключённому магазину")
        value = data.get("rating")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        result = float(value)
        return result if 0 <= result <= 5 else None

    async def _read_seller_rating(self, username: str | None, current: float | None):
        if not username:
            return current
        try:
            async with asyncio.timeout(ACCOUNT_SOURCE_TIMEOUT):
                rating = await self._public_seller_rating(username)
            return rating if rating is not None else current
        except ACCOUNT_AUTH_ERRORS:
            raise
        except Exception as exc:
            log.warning(
                "Playerok seller rating read unavailable shop_id=%s error=%s",
                self.store_id,
                type(exc).__name__,
            )
            return current

    async def _read_verified_wallet(self, me, username: str | None) -> dict:
        """Fetch only missing funds; the authenticated viewer is verified by ID."""
        deadline = monotonic() + ACCOUNT_WALLET_TIMEOUT

        def remaining():
            return max(0, min(ACCOUNT_SOURCE_TIMEOUT, deadline - monotonic()))

        profile_wallet = me.raw.get("balance")
        sdk_wallet = me.balance.raw if me.balance is not None else None
        wallet_raw = None
        viewer_wallet = None
        seller_wallet = None
        wallet = self._money_fields(profile_wallet, sdk_wallet)

        # The GraphQL viewer has both wallet fields. Do not call REST /balance
        # a second time if SDK get_me already supplied a total.
        if wallet["available"] is None:
            try:
                async with asyncio.timeout(remaining()):
                    viewer_wallet = await self._graphql_viewer_balance(me.id)
                wallet = self._money_fields(viewer_wallet, profile_wallet, sdk_wallet)
            except ACCOUNT_AUTH_ERRORS:
                raise
            except Exception as exc:
                log.warning(
                    "Playerok viewer balance unavailable shop_id=%s error=%s",
                    self.store_id,
                    type(exc).__name__,
                )

        if wallet["total"] is None or wallet["available"] is None:
            try:
                async with asyncio.timeout(remaining()):
                    wallet_raw = await self._read(
                        "seller-balance",
                        self.account.rest.get,
                        Service.BFF,
                        "/viewer/balance",
                        auth=True,
                    )
                wallet = self._money_fields(wallet_raw, viewer_wallet, profile_wallet, sdk_wallet)
            except ACCOUNT_AUTH_ERRORS:
                raise
            except Exception as exc:
                log.warning(
                    "Playerok wallet read unavailable shop_id=%s error=%s",
                    self.store_id,
                    type(exc).__name__,
                )

        # The older user(username) query is a fallback only, never part of
        # the normal fast path when both visible balance values are known.
        if username and (wallet["total"] is None or wallet["available"] is None):
            try:
                async with asyncio.timeout(remaining()):
                    seller_wallet = await self._graphql_seller_wallet(username, me.id)
                wallet = self._money_fields(
                    wallet_raw, viewer_wallet, seller_wallet, profile_wallet, sdk_wallet
                )
            except ACCOUNT_AUTH_ERRORS:
                raise
            except Exception as exc:
                log.warning(
                    "Playerok seller wallet unavailable shop_id=%s error=%s",
                    self.store_id,
                    type(exc).__name__,
                )

        if wallet["total"] is None or wallet["available"] is None:
            log.warning(
                "Playerok wallet incomplete shop_id=%s sources_fields "
                "bff=%s viewer=%s graphql_seller=%s sdk_viewer=%s "
                "has_total=%s has_available=%s",
                self.store_id,
                self._wallet_source_fields(wallet_raw),
                self._wallet_source_fields(viewer_wallet),
                self._wallet_source_fields(seller_wallet),
                self._wallet_source_fields(profile_wallet),
                wallet["total"] is not None,
                wallet["available"] is not None,
            )
            log.warning(
                "Playerok wallet response schema shop_id=%s bff=%s viewer=%s "
                "seller=%s sdk_viewer=%s",
                self.store_id,
                self._wallet_response_shape(wallet_raw),
                self._wallet_response_shape(viewer_wallet),
                self._wallet_response_shape(seller_wallet),
                self._wallet_response_shape(profile_wallet),
            )

        total, available = wallet["total"], wallet["available"]
        wallet["on_hold"] = (
            total - available
            if total is not None and available is not None and total >= available
            else None
        )
        if total is not None and available is not None and total < available:
            log.warning(
                "Playerok wallet inconsistent totals shop_id=%s total_below_available=true",
                self.store_id,
            )
        return wallet

    async def _account_identity(self):
        # Shared by concurrent wallet/rating reads, scoped to this credential session.
        async with self._identity_lock:
            if (
                self._identity_cache is not None
                and monotonic() - self._identity_cached_at < ACCOUNT_IDENTITY_TTL
            ):
                return User.from_dict(deepcopy(self._identity_cache))
            # Leave time to retry a stalled connection inside the snapshot deadline.
            # Only this read is retried; authentication errors still propagate.
            for attempt in (1, 2):
                try:
                    async with asyncio.timeout(ACCOUNT_SOURCE_TIMEOUT):
                        payload = await self._read(
                            "seller-profile",
                            self.account.rest.get,
                            Service.BFF,
                            "/viewer",
                            auth=True,
                        )
                    break
                except TimeoutError:
                    log.warning(
                        "Playerok profile read timed out shop_id=%s attempt=%s/2",
                        self.store_id,
                        attempt,
                    )
                    if attempt == 2:
                        raise
            if not isinstance(payload, dict) or not payload.get("id"):
                raise ValueError("Playerok не вернул профиль продавца")
            if self.seller_id and payload["id"] != self.seller_id:
                raise ValueError("Аккаунт Playerok изменился. Переподключите магазин.")
            self._identity_cache = deepcopy(payload)
            self._identity_cached_at = monotonic()
            self._identity_checked_at = datetime.now(UTC).isoformat()
            return User.from_dict(payload)

    async def seller_account_snapshot(self, section="all") -> dict:
        if section not in {"all", "balance", "rating"}:
            raise ValueError("Неизвестный раздел профиля")
        started = monotonic()
        try:
            async with asyncio.timeout(ACCOUNT_SNAPSHOT_TIMEOUT):
                return await self._seller_account_snapshot(section)
        finally:
            log.info(
                "Account snapshot shop_id=%s section=%s duration_ms=%.0f",
                self.store_id,
                section,
                (monotonic() - started) * 1000,
            )

    async def _seller_account_snapshot(self, section) -> dict:
        # Avoid SDK get_me's hidden sequential balance request.
        me = await self._account_identity()
        checked_at = self._identity_checked_at
        if not me.id:
            raise ValueError("Playerok не вернул ID продавца")
        if self.seller_id and me.id != self.seller_id:
            raise ValueError("Аккаунт Playerok изменился. Переподключите магазин.")
        self.seller_id = me.id
        username = me.username or (me.raw.get("profile") or {}).get("username")

        wallet = {}
        rating = None
        if section == "all":
            tasks = [
                asyncio.create_task(self._read_verified_wallet(me, username)),
                asyncio.create_task(self._read_seller_rating(username, me.rating)),
            ]
            try:
                wallet, rating = await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        elif section == "balance":
            wallet = await self._read_verified_wallet(me, username)
        else:
            rating = await self._read_seller_rating(username, me.rating)
        return {
            "username": username or me.id,
            "rating": rating,
            "reviews_count": (
                me.profile.testimonial_counter
                if me.profile and me.profile.testimonial_counter is not None
                else me.testimonial_counter
            ),
            "balance": wallet,
            "balance_verified": any(value is not None for value in wallet.values()),
            "checked_at": checked_at,
        }

    async def seller_reviews(self, cursor: str | None = None) -> dict:
        """Only approved feedback addressed to the authenticated shop seller."""
        if not self.seller_id:
            await self.connect()
        page = await self._read(
            "seller-reviews",
            self.account.testimonials.search,
            filter={"userId": self.seller_id, "status": "APPROVED"},
            sort={"field": "createdAt", "direction": "DESC"},
            first=12,
            after=cursor,
        )
        reviews = []
        for item in page:
            if not item.user or item.user.id != self.seller_id:
                continue
            if not item.status or item.status.value != "APPROVED":
                continue
            reviews.append(
                {
                    "id": item.id,
                    "rating": item.rating,
                    "text": (item.text or "")[:2000],
                    "buyer": (item.creator.username if item.creator else None) or "Покупатель",
                    "created_at": (
                        item.created_at.astimezone(UTC).isoformat() if item.created_at else None
                    ),
                }
            )
        return {
            "reviews": reviews,
            "total": page.total_count,
            "next_cursor": page.end_cursor if page.has_next_page and page.end_cursor else None,
        }

    async def finance_verified_deal_transaction(self, deal_id: str) -> dict:
        """Read Playerok's deal.transaction.id; never infer a match from equal amounts."""
        if not isinstance(deal_id, str) or not 1 <= len(deal_id) <= 128:
            raise ValueError("Некорректный ID сделки.")
        sale = await self.sale(deal_id)
        if not sale.seller_owned:
            raise ValueError("Сделка не подтверждена как продажа этого магазина.")
        query = """
        query FinanceDealTransaction($id: UUID!) {
          deal(id: $id) {
            id direction status completedAt
            item { user { id } }
            transaction { id }
          }
        }
        """
        data = await self._read(
            "finance-deal-transaction",
            self.account.graphql.execute,
            query,
            {"id": deal_id},
            operation_name="FinanceDealTransaction",
            auth=True,
        )
        deal = data.get("deal") if isinstance(data, dict) else None
        if not isinstance(deal, dict) or deal.get("id") != deal_id:
            raise ValueError("Playerok не подтвердил запрошенную сделку.")
        item = deal.get("item")
        owner = item.get("user") if isinstance(item, dict) else None
        if (
            deal.get("direction") != "OUT"
            or not isinstance(owner, dict)
            or owner.get("id") != self.seller_id
        ):
            raise ValueError("Сделка не принадлежит магазину.")
        reference = deal.get("transaction")
        transaction_id = reference.get("id") if isinstance(reference, dict) else None
        if not isinstance(transaction_id, str) or not 1 <= len(transaction_id) <= 128:
            raise ValueError("Playerok не предоставил ID транзакции для сделки.")
        return {
            "deal_id": deal_id,
            "transaction_id": transaction_id,
            "item_id": sale.item_id,
            "deal_status": deal.get("status"),
            "deal_completed_at": deal.get("completedAt"),
        }

    async def finance_transactions(self, cursor: str | None = None) -> dict:
        """Owner-initiated wallet read. No delivery changes and no financial postings."""
        if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 512):
            raise ValueError("Некорректный курсор истории операций.")
        if not self.seller_id:
            await self.connect()
        page = await self._read(
            "finance-transactions",
            self._finance_transactions_page,
            filter={"userId": self.seller_id},
            first=20,
            after=cursor,
        )
        if page.has_next_page and not page.end_cursor:
            raise ValueError("Playerok не вернул курсор следующей страницы транзакций.")
        return {
            "transactions": [project_transaction(item) for item in page],
            "next_cursor": page.end_cursor if page.has_next_page else None,
            "scope": "read_only_wallet_preview",
            "reconciliation": "not_imported",
        }

    async def _finance_transactions_page(self, *, filter, first, after):
        # The SDK selection omits the original itemId required to attribute promotion.
        pagination = {"first": first}
        if after is not None:
            pagination["after"] = after
        data = await self.account.graphql.execute(
            WALLET_PAGE_QUERY,
            {"pagination": pagination, "filter": filter},
            operation_name="FinanceTransactions",
            auth=True,
        )
        if not isinstance(data.get("transactions"), dict):
            raise ValueError("Playerok не вернул историю транзакций.")
        return Page.from_connection(data["transactions"], Transaction)

    async def _finance_transaction(self, transaction_id):
        data = await self.account.graphql.execute(
            WALLET_TRANSACTION_QUERY,
            {"id": transaction_id},
            operation_name="FinanceTransaction",
            auth=True,
        )
        if not isinstance(data.get("transaction"), dict):
            raise ValueError("Playerok не вернул транзакцию.")
        return Transaction.from_dict(data["transaction"])

    async def finance_transaction(self, transaction_id: str) -> dict:
        if not isinstance(transaction_id, str) or not 1 <= len(transaction_id) <= 128:
            raise ValueError("Некорректная транзакция.")
        if not self.seller_id:
            await self.connect()
        item = await self._read("finance-transaction", self._finance_transaction, transaction_id)
        result = project_transaction(item)
        if result["id"] != transaction_id:
            raise ValueError("Playerok вернул другую транзакцию.")
        return result

    async def sales(self) -> list[Sale]:
        if not self.seller_id:
            await self.connect()
        result, after, seen = ([], None, set())
        listing_cache = {}
        while True:
            page = await self._read(
                "sales",
                self._sales_page,
                first=50,
                after=after,
                filter={"userId": self.seller_id, "direction": "OUT"},
            )
            for deal in page:
                if deal.direction == ItemDealDirection.OUT and deal.status:
                    result.append(
                        await self._sale(
                            deal,
                            resolve_listing=deal.status.value == "PAID",
                            listing_cache=listing_cache,
                        )
                    )
            if not page.has_next_page:
                return result
            if not page.end_cursor or page.end_cursor in seen:
                raise ValueError("Playerok вернул некорректную пагинацию сделок")
            after = page.end_cursor
            seen.add(after)

    async def sale(self, deal_id: str) -> Sale:
        if not self.seller_id:
            await self.connect()
        return await self._sale(await self._read("sale", self._deal, deal_id))

    async def _sales_page(self, *, first: int, after: str | None, filter: dict) -> Page[Deal]:
        pagination = {"first": first}
        if after is not None:
            pagination["after"] = after
        data = await self.account.graphql.execute(
            SELLER_DEALS_QUERY,
            {"pagination": pagination, "filter": filter},
            operation_name="Deals",
            auth=True,
        )
        if not isinstance(data.get("deals"), dict):
            raise ValueError("Playerok не вернул список сделок")
        return Page.from_connection(data["deals"], Deal)

    async def _deal(self, deal_id: str) -> Deal:
        data = await self.account.graphql.execute(
            SELLER_DEAL_QUERY, {"id": deal_id}, operation_name="Deal", auth=True
        )
        if not isinstance(data.get("deal"), dict) or data["deal"].get("id") != deal_id:
            raise ValueError("Playerok не вернул запрошенную сделку")
        return Deal.from_dict(data["deal"])

    async def _bonus_review_deal(self, deal_id: str) -> Deal:
        data = await self.account.graphql.execute(
            BONUS_REVIEW_QUERY, {"id": deal_id}, operation_name="BonusReview", auth=True
        )
        if not isinstance(data.get("deal"), dict) or data["deal"].get("id") != deal_id:
            raise ValueError("Playerok не вернул сделку для проверки отзыва")
        return Deal.from_dict(data["deal"])

    async def _sale(self, deal, *, resolve_listing=True, listing_cache=None) -> Sale:
        item_id = deal.item.id if deal.item else ""
        item_name = (deal.item.name or "") if deal.item else ""
        owned = bool(
            item_id
            and deal.direction == ItemDealDirection.OUT
            and deal.item.user
            and deal.item.user.id == self.seller_id
        )
        transaction = project_transaction(deal.transaction) if deal.transaction else None
        # A purchased item is a snapshot. The deal's transaction keeps its original listing ID.
        if (
            owned
            and transaction
            and transaction["item_id"]
            and deal.status
            and deal.status.value != "PAID"
        ):
            item_id = transaction["item_id"]
        if resolve_listing and owned and deal.item.slug:
            slug = deal.item.slug
            if listing_cache is not None and slug in listing_cache:
                item = listing_cache[slug]
            else:
                try:
                    item = await self._read("item", self.account.items.get, slug=slug)
                except NotFoundError:
                    item = None
                if listing_cache is not None:
                    listing_cache[slug] = item
            if item is None:
                # Preserve deleted snapshots without guessing an original listing.
                log.warning("Original sale listing unavailable deal_id=%s", deal.id)
            else:
                owned = bool(item.user and item.user.id == self.seller_id)
                if owned:
                    item_id = item.id
                    item_name = item_name or item.name or ""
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
            item_name,
            deal.completed_at.astimezone(UTC).isoformat() if deal.completed_at else "",
            transaction,
        )

    async def buyer_chats(self) -> list[BuyerChat]:
        if not self.seller_id:
            await self.connect()
        result, after, seen = [], None, set()
        while True:
            page = await self._read("chats", self._panel_chats, first=50, after=after)
            for chat in page:
                # Include pre-sale conversations; exclude support, groups and purchase-only chats.
                if chat.type != ChatType.PM:
                    continue
                if chat.deals and not any(d.direction == ItemDealDirection.OUT for d in chat.deals):
                    continue
                companion, last = chat.companion(self.seller_id), chat.last_message
                if companion is None or last is None:
                    continue
                if not chat.id or not companion.id or not last.id or last.created_at is None:
                    raise ValueError("Playerok вернул неполные данные чата")
                result.append(
                    BuyerChat(
                        chat.id,
                        companion.id,
                        companion.username or "Покупатель",
                        last.id,
                        last.created_at.astimezone(UTC).isoformat(),
                    )
                )
            if not page.has_next_page:
                return result
            if not page.end_cursor or page.end_cursor in seen:
                raise ValueError("Playerok вернул некорректную пагинацию чатов")
            after = page.end_cursor
            seen.add(after)

    def _buyer_conversation(self, chat):
        return (
            chat.type == ChatType.PM
            and any(user.id == self.seller_id for user in chat.participants)
            and chat.companion(self.seller_id) is not None
            and (not chat.deals or any(d.direction == ItemDealDirection.OUT for d in chat.deals))
        )

    @staticmethod
    def _chat_message(message, seller_id):
        deleted = message.deleted_at is not None
        return {
            "id": message.id,
            "deal_id": message.deal.id if message.deal and not deleted else None,
            **message_content(message, seller_id),
            "deleted": deleted,
            "edited": message.is_edited,
            "created_at": message.created_at.astimezone(UTC).isoformat()
            if message.created_at
            else "",
            "attachment": not deleted
            and bool(message.images or message.image_links or message.file),
        }

    def _conversation_summary(self, chat):
        companion = chat.companion(self.seller_id)
        return {
            "id": chat.id,
            "buyer": companion.username or "Покупатель",
            "unread": chat.unread_messages_counter,
            "can_reply": chat.is_texting_allowed,
            "deals": [
                deal_content(deal) for deal in chat.deals if deal.direction == ItemDealDirection.OUT
            ],
            "last_message": self._chat_message(chat.last_message, self.seller_id)
            if chat.last_message
            else None,
            "url": f"https://playerok.com/chats/{chat.id}",
        }

    @staticmethod
    def _next_cursor(page, cursor):
        if not page.has_next_page:
            return None
        if not page.end_cursor or page.end_cursor == cursor:
            raise ValueError("Playerok вернул некорректную страницу переписки.")
        return page.end_cursor

    async def conversations(self, cursor=None):
        cursor = chat_cursor(cursor)
        if not self.seller_id:
            await self.connect()
        started = monotonic()
        page = await self._read("panel-chats", self._panel_chats, first=30, after=cursor)
        log.info(
            "Chat list loaded shop_id=%s duration_ms=%.0f count=%s",
            self.store_id,
            (monotonic() - started) * 1000,
            len(page.items),
        )
        return {
            "chats": [
                self._conversation_summary(chat) for chat in page if self._buyer_conversation(chat)
            ],
            "next_cursor": self._next_cursor(page, cursor),
        }

    async def _panel_chats(self, *, first, after=None):
        pagination = {"first": first}
        if after is not None:
            pagination["after"] = after
        data = await self.account.graphql.execute(
            CHAT_LIST_QUERY,
            {"pagination": pagination, "filter": {}},
            operation_name="Chats",
            auth=True,
        )
        if not isinstance(data.get("chats"), dict):
            raise ValueError("Playerok не вернул список переписок.")
        return Page.from_connection(data["chats"], Chat)

    async def _panel_chat(self, target):
        target = chat_id(target)
        if not self.seller_id:
            await self.connect()
        chat = await self._read("panel-chat", self.account.chats.get, target)
        if chat.id != target or not self._buyer_conversation(chat):
            raise ValueError("Переписка с покупателем недоступна этому магазину.")
        return chat

    async def conversation(self, target, cursor=None):
        cursor = chat_cursor(cursor)
        target = chat_id(target)
        if not self.seller_id:
            await self.connect()
        # History and metadata are independent reads. Never return history until
        # _panel_chat has verified the seller's access to this conversation.
        history = asyncio.create_task(
            self._read(
                "panel-messages",
                self._panel_messages,
                target,
                limit=CHAT_MESSAGES_PAGE_SIZE,
                after=cursor,
            )
        )
        try:
            chat = await self._panel_chat(target)
            page = await history
        finally:
            history.cancel()
            await asyncio.gather(history, return_exceptions=True)
        messages = [self._chat_message(message, self.seller_id) for message in page]
        await self._chat_deliveries(chat, page.items, messages)
        messages.sort(key=lambda message: (message["created_at"], message["id"]))
        return {
            "chat": self._conversation_summary(chat),
            "messages": messages,
            "next_cursor": self._next_cursor(page, cursor),
        }

    async def _panel_messages(self, target, *, limit=CHAT_MESSAGES_PAGE_SIZE, after=None):
        pagination = {"first": limit}
        if after is not None:
            pagination["after"] = after
        data = await self.account.graphql.execute(
            MESSAGES_QUERY,
            {"pagination": pagination, "filter": {"chatId": target}},
            operation_name="ChatMessages",
            auth=True,
        )
        if not isinstance(data.get("chatMessages"), dict):
            raise ValueError("Playerok не вернул историю переписки.")
        return Page.from_connection(data["chatMessages"], ChatMessage)

    async def _chat_deliveries(self, chat, source, rendered):
        candidates = {}
        for message, output in zip(source, rendered, strict=True):
            if message.deleted_at is not None or not message.deal or not message.deal.id:
                continue
            event = (message.text or "").strip()
            code = message.event.value if message.event else ""
            marker = TEMPLATE.fullmatch(event)
            code = code or (marker[1] if marker else "")
            sent = code in {"ITEM_SENT", "ITEM_SENT_AUTOMATICALLY"}
            paid = code in {"ITEM_PAID", "OFFICIAL_ITEM_PAID"}
            if not (sent or paid):
                continue
            previous = candidates.get(message.deal.id)
            # Playerok shows native product data at payment, before the later SENT event.
            if (
                previous is None
                or (paid and not previous[1])
                or (paid == previous[1] and output["created_at"] < previous[0]["created_at"])
            ):
                candidates[message.deal.id] = (output, paid)
        slots = asyncio.Semaphore(3)

        async def load(deal_id, output):
            try:
                # Include time waiting for a slot: optional data for the whole
                # page must not hold up messages through several timeout batches.
                async with asyncio.timeout(CHAT_DELIVERY_TIMEOUT), slots:
                    delivery = await self._read(
                        "panel-delivery", self._chat_delivery, chat.id, deal_id
                    )
                if delivery["fields"]:
                    output["delivery"] = {"deal_id": deal_id, "fields": delivery["fields"]}
            except Exception as exc:
                # Optional deal data must not prevent the rest of the conversation from loading.
                log.warning("Chat delivery read failed error=%s", type(exc).__name__)
                output["delivery_error"] = "Не удалось загрузить данные товара. Обновите переписку."

        await asyncio.gather(
            *(load(deal_id, output) for deal_id, (output, _) in candidates.items())
        )

    async def _chat_delivery(self, target, deal_id):
        data = await self.account.graphql.execute(
            CHAT_DELIVERY_QUERY, {"id": deal_id}, operation_name="Deal", auth=True
        )
        deal = Deal.from_dict(data.get("deal") or {})
        if (
            deal.id != deal_id
            or deal.chat_id != target
            or deal.direction != ItemDealDirection.OUT
            or not deal.item
            or not deal.item.user
            or deal.item.user.id != self.seller_id
            or not deal.status
            or deal.status.value not in {"PAID", "SENT", "CONFIRMED"}
        ):
            raise ValueError("Данные выдачи недоступны этому магазину или чату.")
        fields, seen = [], set()
        for field in [*deal.item.data_fields, *deal.obtaining_fields]:
            if not isinstance(field.value, str) or not field.value:
                continue
            key = (field.label or "Данные товара", field.value)
            if key not in seen:
                seen.add(key)
                fields.append({"label": key[0], "value": key[1]})
        # Native Playerok instructions may live only in the purchased item's free-text comment.
        comment = deal.item.comment
        if (
            isinstance(comment, str)
            and comment.strip()
            and not any(field["value"] == comment for field in fields)
        ):
            fields.append({"label": "Информация от продавца", "value": comment})
        if isinstance(deal.obtaining, str) and deal.obtaining and not fields:
            fields.append({"label": "Данные товара", "value": deal.obtaining})
        return {"fields": fields}

    async def reply(self, target, text, images=None):
        text = chat_reply(text, images)
        uploads = [
            Upload(content, name, mime)
            for content, name, mime in reply_images([] if images is None else images)
        ]
        chat = await self._panel_chat(target)
        if not chat.is_texting_allowed:
            raise ValueError("Playerok запретил отправку сообщений в этот чат.")
        # A lost mutation response may hide a successful send. Never retry it automatically.
        try:
            if uploads:
                message = await self.account.chats.send(chat.id, text or None, images=uploads)
            else:
                message = await self.account.send_message(chat.id, text)
        except (NetworkError, ServerError) as exc:
            raise ResultUnknown("Проверьте переписку перед повторной отправкой.") from exc
        if not message.id:
            raise ResultUnknown("Playerok не подтвердил отправку. Проверьте переписку.")
        return self._chat_message(message, self.seller_id)

    async def read_conversation(self, target):
        chat = await self._panel_chat(target)
        await self.account.chats.mark_read(chat.id)

    async def _chat_deal(self, target, deal_id):
        chat = await self._panel_chat(target)
        deal_id = chat_id(deal_id)
        limited = False
        try:
            data = await self._read(
                "panel-deal",
                self.account.graphql.execute,
                CHAT_DEAL_QUERY,
                {"id": deal_id},
                operation_name="Deal",
                auth=True,
            )
            deal = Deal.from_dict(data.get("deal") or {})
        except ForbiddenError:
            # Optional details can be restricted while the seller's core deal is readable.
            # The fallback must pass the same ownership checks and never authorize writes.
            limited = True
            log.warning("Chat deal details restricted shop_id=%s", self.store_id)
            deal = await self._read("panel-deal-basic", self._deal, deal_id)
        if (
            deal.id != deal_id
            or deal.chat_id != chat.id
            or deal.direction != ItemDealDirection.OUT
            or not deal.item
            or not deal.item.user
            or deal.item.user.id != self.seller_id
        ):
            raise ValueError("Сделка недоступна этому магазину или чату.")
        return deal, limited

    @staticmethod
    def _chat_deal_actions(deal):
        status = deal.status.value if deal.status else "UNKNOWN"
        actions = []
        if status == "PAID" and not deal.has_problem and not deal.is_automated:
            actions.append("sent")
        if status in {"PAID", "SENT"} and not deal.has_problem:
            actions.append("refund")
        return actions

    async def chat_deal(self, target, deal_id):
        deal, limited = await self._chat_deal(target, deal_id)
        result = {
            **deal_content(deal),
            "actions": [] if limited else self._chat_deal_actions(deal),
            "description": deal.status_description,
            "comment": deal.comment_from_buyer,
        }
        if limited:
            result["notice"] = (
                "Playerok ограничил доступ к подробностям сделки. "
                "Основные данные доступны; действия можно выполнить на Playerok."
            )
        return result

    async def chat_deal_action(self, target, deal_id, action):
        if action not in {"sent", "refund"}:
            raise ValueError("Выберите действие продавца: передать товар или вернуть оплату.")
        deal, limited = await self._chat_deal(target, deal_id)
        if limited or action not in self._chat_deal_actions(deal):
            raise ValueError("Действие недоступно при текущем состоянии сделки.")
        from ..contracts import ResultUnknown

        try:
            updated = await self.account.deals.update(
                deal.id, {"status": "SENT" if action == "sent" else "ROLLED_BACK"}
            )
        except (NetworkError, ServerError) as exc:
            raise ResultUnknown("Проверьте состояние сделки перед повторным действием.") from exc
        expected = "SENT" if action == "sent" else "ROLLED_BACK"
        if updated.id != deal.id or not updated.status or updated.status.value != expected:
            raise ResultUnknown("Playerok не подтвердил действие со сделкой.")
        return deal_content(updated)

    async def buyer_messages(self, chat: BuyerChat, since: str) -> list[BuyerMessage]:
        boundary = datetime.fromisoformat(since)
        result, after, seen = {}, None, set()
        snapshot_seen = datetime.fromisoformat(chat.last_message_at) < boundary
        verified_deals = {}
        while True:
            page = await self._read(
                "buyer-messages",
                self._panel_messages,
                chat.id,
                limit=CHAT_MESSAGES_PAGE_SIZE,
                after=after,
            )
            dates = []
            for message in page:
                if not message.id or message.created_at is None:
                    raise ValueError("Playerok вернул неполные данные сообщения")
                created_at = message.created_at.astimezone(UTC)
                dates.append(created_at)
                if message.id == chat.last_message_id:
                    snapshot_seen = True
                _, system = present_message(
                    message.text, message.event.value if message.event else None, message.is_system
                )
                if (
                    created_at < boundary
                    or message.deleted_at is not None
                    or message.is_auto_response
                    or message.is_bulk_messaging
                ):
                    continue
                marker = TEMPLATE.fullmatch((message.text or "").strip())
                event = message.event.value if message.event else marker[1] if marker else None
                kind = {"DEAL_HAS_PROBLEM": "problem", "DEAL_ROLLED_BACK": "refund"}.get(event)
                if system and kind and message.deal and message.deal.id:
                    deal_id = message.deal.id
                    if deal_id not in verified_deals:
                        verified_deals[deal_id] = await self._read(
                            "buyer-deal-event", self._deal, deal_id
                        )
                    deal = verified_deals[deal_id]
                    if (
                        deal.id != deal_id
                        or deal.chat_id != chat.id
                        or deal.direction != ItemDealDirection.OUT
                        or not deal.item
                        or not deal.item.user
                        or deal.item.user.id != self.seller_id
                        or (kind == "problem" and not deal.has_problem)
                        or (
                            kind == "refund"
                            and (not deal.status or deal.status.value != "ROLLED_BACK")
                        )
                    ):
                        continue
                    result[message.id] = BuyerMessage(
                        message.id,
                        chat.id,
                        chat.buyer,
                        f"Товар: {deal.item.name or 'Название недоступно'}\nСделка: {deal.id}",
                        created_at.isoformat(),
                        kind=kind,
                    )
                    continue
                if message.author_id != chat.buyer_id or system:
                    continue
                parts = [message.text] if message.text else []
                if message.images or message.image_links:
                    parts.append("📷 Изображение (откройте чат для просмотра)")
                if message.file:
                    parts.append("📎 Файл (откройте чат для просмотра)")
                if not parts:
                    parts.append("📎 Вложение (откройте чат для просмотра)")
                result[message.id] = BuyerMessage(
                    message.id, chat.id, chat.buyer, "\n".join(parts), created_at.isoformat()
                )
            # Chat history is returned newest first. Include the boundary itself for equal dates.
            if not page.has_next_page or (dates and max(dates) < boundary):
                if not snapshot_seen:
                    raise ValueError("История Playerok ещё не содержит последнее сообщение чата")
                return sorted(result.values(), key=lambda m: (m.created_at, m.id))
            if not page.end_cursor or page.end_cursor in seen:
                raise ValueError("Playerok вернул некорректную пагинацию сообщений")
            after = page.end_cursor
            seen.add(after)

    async def automation_events(
        self, chat: BuyerChat, since: str, *, initialized=False, first_message_id=""
    ):
        """Read verified events; the initial full scan proves the first buyer message.

        Old history is inspected for context only and never returned for processing.
        A message without an explicit item/deal association stays unscoped.
        """
        boundary = datetime.fromisoformat(since)
        rows, cursor, seen = {}, None, set()
        snapshot_seen = datetime.fromisoformat(chat.last_message_at) < boundary
        while True:
            page = await self._read(
                "automation-events",
                self._panel_messages,
                chat.id,
                limit=CHAT_MESSAGES_PAGE_SIZE,
                after=cursor,
            )
            dates = []
            for message in page:
                if not message.id or not message.created_at:
                    raise ValueError("Playerok вернул неполные данные события.")
                dates.append(message.created_at.astimezone(UTC))
                if message.id == chat.last_message_id:
                    snapshot_seen = True
                rows[message.id] = message
            if not initialized and not first_message_id:
                # Any verified buyer message before activation proves that a
                # subsequent message cannot be the first. No need to scan the
                # rest of a years-long history just to learn the *oldest* ID.
                for historic in rows.values():
                    if (
                        historic.created_at.astimezone(UTC) >= boundary
                        or historic.author_id != chat.buyer_id
                        or historic.deleted_at is not None
                        or historic.is_auto_response
                        or historic.is_bulk_messaging
                    ):
                        continue
                    _, historic_system = present_message(
                        historic.text,
                        historic.event.value if historic.event else None,
                        historic.is_system,
                    )
                    if not historic_system:
                        first_message_id = historic.id
                        break
            if first_message_id and not initialized:
                break
            if not page.has_next_page or (
                initialized and first_message_id and dates and max(dates) < boundary
            ):
                break
            cursor = page.end_cursor
            if not cursor or cursor in seen:
                raise ValueError("Playerok вернул некорректную историю событий.")
            seen.add(cursor)
        if not snapshot_seen:
            raise ValueError("История ещё не содержит последнее событие чата.")
        result = []
        lifecycle = {
            "ITEM_PAID": "paid",
            "OFFICIAL_ITEM_PAID": "paid",
            "DEAL_CONFIRMED": "completed",
            "DEAL_CONFIRMED_AUTOMATICALLY": "completed",
            "DEAL_CONFIRMED_AFTER_PROBLEM": "completed",
            "DEAL_HAS_PROBLEM": "problem",
            "DEAL_ROLLED_BACK": "refund",
        }
        messages = sorted(rows.values(), key=lambda m: (m.created_at, m.id))
        verified = {}
        for message in messages:
            content = self._chat_message(message, self.seller_id)
            human_buyer = not content["system"] and message.author_id == chat.buyer_id
            if human_buyer and not first_message_id:
                first_message_id = message.id
            if content["deleted"] or message.is_auto_response or message.is_bulk_messaging:
                continue
            if message.created_at.astimezone(UTC) < boundary:
                continue
            kind = (
                "message"
                if human_buyer
                else "manual"
                if content["outgoing"]
                else lifecycle.get(content.get("event"))
            )
            if not kind:
                continue
            event = dict(
                key="message:" + message.id,
                message_id=message.id,
                kind=kind,
                chat_id=chat.id,
                buyer_id=chat.buyer_id,
                buyer_name=chat.buyer,
                created_at=message.created_at.astimezone(UTC).isoformat(),
                first=human_buyer and message.id == first_message_id,
                text=message.text or "",
            )
            if kind == "manual":
                event["text_hash"] = hashlib.sha256(event.pop("text").encode()).hexdigest()
            if message.deal:
                if message.deal.id not in verified:
                    verified[message.deal.id] = await self.sale(message.deal.id)
                sale = verified[message.deal.id]
                if not sale.seller_owned or sale.chat_id != chat.id:
                    continue
                event.update(
                    order_id=sale.id,
                    item_id=sale.item_id,
                    product_name=sale.item_name,
                    deal_status=sale.status,
                    has_delivery=sale.automated,
                )
                # Lifecycle markers alone never prove a refund/payment/completion.
                expected = {
                    "paid": {"PAID", "SENT", "CONFIRMED"},
                    "completed": {"CONFIRMED"},
                    "refund": {"ROLLED_BACK"},
                }
                if kind in expected and sale.status not in expected[kind]:
                    continue
                if kind == "problem" and not sale.has_problem:
                    continue
            elif kind in lifecycle.values():
                continue
            elif message.item:
                # Exact listing IDs may match locally; snapshots that differ are safely skipped.
                event.update(item_id=message.item.id, product_name=message.item.name or "")
            result.append(event)
        return {"events": result, "first_message_id": first_message_id}

    async def automation_outgoing(self, target: str, *, since: str) -> list[dict]:
        """Read only recent outgoing messages for safe idempotency checks.

        Unlike conversation(), this deliberately avoids loading purchase delivery
        fields for every page. A bounded timestamp window preserves all candidates
        relevant to a prepared reply while avoiding the rest of a long chat history.
        """
        chat = await self._panel_chat(target)
        boundary = datetime.fromisoformat(since)
        outgoing, cursor, seen = [], None, set()
        while True:
            page = await self._read(
                "automation-outgoing",
                self._panel_messages,
                chat.id,
                limit=CHAT_MESSAGES_PAGE_SIZE,
                after=cursor,
            )
            dates = []
            for message in page:
                if not message.id or message.created_at is None:
                    raise ValueError("Playerok вернул неполные данные сообщения.")
                created_at = message.created_at.astimezone(UTC)
                dates.append(created_at)
                if created_at < boundary or message.deleted_at is not None:
                    continue
                _, system = present_message(
                    message.text,
                    message.event.value if message.event else None,
                    message.is_system,
                )
                if message.author_id == self.seller_id and not system:
                    outgoing.append(
                        {
                            "id": message.id,
                            "created_at": created_at.isoformat(),
                            "text": message.text or "",
                            "outgoing": True,
                            "deleted": False,
                            "system": False,
                        }
                    )
            if not page.has_next_page or (dates and max(dates) < boundary):
                return outgoing
            if not page.end_cursor or page.end_cursor in seen:
                raise ValueError("Playerok вернул некорректную пагинацию сообщений.")
            cursor = page.end_cursor
            seen.add(cursor)

    async def review_confirmed_for_bonus(self, sale: Sale) -> bool:
        """Verify the approved review on the exact seller-owned deal, never its rating."""
        if not self.seller_id:
            await self.connect()
        deal = await self._read("bonus-review", self._bonus_review_deal, sale.id)
        # Deals contain a snapshot (item.id) that may differ from the original
        # listing used for delivery. The existing _sale() verifies the original
        # listing via its slug and ensures that it belongs to this seller.
        verified = await self._sale(deal)
        return bool(
            verified.seller_owned
            and verified.id == sale.id
            and verified.item_id == sale.item_id
            and verified.chat_id == sale.chat_id
            and verified.buyer == sale.buyer
            and deal.testimonial
            and deal.testimonial.id
            and deal.testimonial.status
            and deal.testimonial.status.value == "APPROVED"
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
        # Sequential multipart deliveries can otherwise issue CreateChatMessage
        # mutations less than a second apart. Pace this chat only; do not delay
        # unrelated buyers or automatically replay a potentially accepted send.
        async with self._delivery_send_lock(sale.chat_id):
            previous = self._delivery_send_completed_at.get(sale.chat_id)
            if previous is not None:
                remaining = CHAT_DELIVERY_SEND_GAP_SECONDS - (monotonic() - previous)
                if remaining > 0:
                    log.info(
                        "Playerok delivery pacing shop_id=%s wait_ms=%.0f",
                        self.store_id if self.store_id is not None else "-",
                        remaining * 1000,
                    )
                    await asyncio.sleep(remaining)
            try:
                message = await self.account.send_message(sale.chat_id, text)
            finally:
                # Includes ambiguous failures: never immediately hammer the same
                # chat even when the server accepted a send but lost its response.
                self._delivery_send_completed_at[sale.chat_id] = monotonic()
                self._delivery_send_completed_at.move_to_end(sale.chat_id)
                if len(self._delivery_send_completed_at) > CHAT_DELIVERY_PACE_CACHE_SIZE:
                    self._delivery_send_completed_at.popitem(last=False)
            if not message.id:
                raise ValueError("Playerok не вернул ID отправленного сообщения")
            return message.id

    async def delivery_message_ids(self, sale: Sale, text: str) -> list[str]:
        after, seen = (None, set())
        matches = set()
        while True:
            page = await self._read(
                "chat",
                self.account.chats.messages,
                sale.chat_id,
                limit=CHAT_MESSAGES_PAGE_SIZE,
                after=after,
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

    async def republication_offer(
        self, item_id: str, mode: str, max_cost: int | None = None
    ) -> Promotion:
        lot = await self.resolve_lot(item_id)
        if lot.id != item_id:
            raise ValueError("Playerok вернул другой лот")
        return await self._republication_offer(lot, mode, max_cost)

    async def _republication_offer(self, lot: Lot, mode: str, max_cost: int | None) -> Promotion:
        if mode not in {"free", "premium"} or (
            max_cost is not None and (type(max_cost) is not int or max_cost < 0)
        ):
            raise ValueError("Некорректные настройки перевыставления")
        if not lot.owned:
            raise ValueError("Лот не принадлежит подключённому продавцу")
        if lot.status != "SOLD":
            raise ValueError("Повторно публиковать можно только проданный лот")
        # Sold items use the site's tariff-selection / publishItem flow. The REST
        # republish endpoint resumes paused items and rejects this flow with 400.
        # Verify the raw price: the SDK maps a missing price to zero.
        tariffs = await self._read(
            "republication-prices",
            self.account.items.priority_statuses,
            lot.price,
            item_id=lot.id,
        )
        offers = []
        for tariff in tariffs:
            if not tariff.id or tariff.raw.get("price") is None:
                continue
            if mode == "free" and tariff.type != ItemPriority.DEFAULT:
                continue
            if mode == "premium" and (
                tariff.type != ItemPriority.PREMIUM or tariff.raw.get("boosterType") == "POSITION"
            ):
                continue
            cost = cents(tariff.raw["price"])
            if (mode == "free" and cost == 0) or (
                mode == "premium" and (max_cost is None or cost <= max_cost)
            ):
                offers.append(Promotion(tariff.id, cost))
        if not offers:
            raise ValueError(
                "Playerok не предложил бесплатный тариф повторной публикации"
                if mode == "free"
                else "Playerok не предложил подходящий тариф публикации Premium"
            )
        return min(offers, key=lambda offer: offer.cost)

    async def republish(self, item_id: str, *, premium: Promotion | None = None):
        lot = await self.resolve_lot(item_id)
        if lot.id != item_id or not lot.owned:
            raise ValueError("Лот не принадлежит подключённому продавцу")
        if lot.status == "APPROVED" and premium is None:
            return
        # Re-read the offer immediately before sending; never accept a changed price or type.
        offer = await self._republication_offer(
            lot, "premium" if premium else "free", premium.cost if premium else 0
        )
        if premium and offer != premium:
            raise ValueError("Тариф Premium изменился; перевыставление отменено")
        await self.account.items.publish(item_id, priority_statuses=[offer.tariff_id])

    async def promotion_diagnostics(self, item_id: str) -> dict:
        """Best-effort read-only snapshot; unsupported optional fields are not fatal."""
        position_fields_available = False
        # The live schema can reject optional fields with either a GraphQL validation
        # error or HTTP 5xx. Fall back to smaller queries, never to paid mutations.
        queries = [
            ("promotion-diagnostics", ITEM_PROMOTION_DIAGNOSTICS_QUERY, "ItemPromotionDiagnostics"),
            (
                "promotion-diagnostics-position",
                ITEM_PROMOTION_DIAGNOSTICS_POSITION_QUERY,
                "ItemPromotionDiagnosticsPosition",
            ),
            (
                "promotion-diagnostics-fallback",
                ITEM_PROMOTION_DIAGNOSTICS_FALLBACK_QUERY,
                "ItemPromotionDiagnosticsFallback",
            ),
        ]
        data = None
        for index, (stage, query, operation_name) in enumerate(queries):
            try:
                data = await self._read(
                    stage,
                    self.account.items._graphql.execute,
                    query,
                    {"id": item_id},
                    operation_name=operation_name,
                    auth=True,
                )
                position_fields_available = index < 2
                if index:
                    log.info(
                        "Playerok diagnostics fallback succeeded shop_id=%s "
                        "item_id=%s stage=%s missing_position_fields=%s",
                        self.store_id if self.store_id is not None else "-",
                        item_id,
                        stage,
                        not position_fields_available,
                    )
                break
            except (GraphQLError, ServerError) as exc:
                if isinstance(exc, GraphQLError) and not (
                    exc.code == "GRAPHQL_VALIDATION_FAILED"
                    or "Cannot query field" in exc.message
                    or "Unknown field" in exc.message
                ):
                    raise
                log.warning(
                    "Playerok diagnostics snapshot failed shop_id=%s item_id=%s "
                    "stage=%s operation=%s error=%s http_status=%s graphql_code=%s "
                    "fallback=%s",
                    self.store_id if self.store_id is not None else "-",
                    item_id,
                    stage,
                    operation_name,
                    type(exc).__name__,
                    getattr(exc, "status_code", None),
                    getattr(exc, "code", None),
                    index < len(queries) - 1,
                )
                if index == len(queries) - 1:
                    raise
        item = data.get("item")
        if not isinstance(item, dict) or item.get("id") != item_id:
            raise ValueError("Playerok не вернул запрошенный лот")
        seller = item.get("user")
        if not isinstance(seller, dict) or seller.get("id") != self.seller_id:
            raise ValueError("Лот не принадлежит подключённому продавцу")
        price = item.get("price")
        if isinstance(price, bool) or not isinstance(price, (int, float)):
            raise ValueError("Playerok не вернул цену лота")

        offers = []
        tariffs_available = True
        try:
            tariffs = await self._read(
                "promotion-prices", self.account.items.priority_statuses, price, item_id=item_id
            )
        except (GraphQLError, ServerError) as exc:
            # Price lookup is optional for diagnostics. If it fails, keep the
            # already-validated lot status and position; never imply zero cost.
            if isinstance(exc, GraphQLError) and exc.code in {"FORBIDDEN", "UNAUTHORIZED"}:
                raise
            log.warning(
                "Playerok diagnostics tariffs unavailable shop_id=%s item_id=%s "
                "stage=promotion-prices error=%s http_status=%s graphql_code=%s",
                self.store_id if self.store_id is not None else "-",
                item_id,
                type(exc).__name__,
                getattr(exc, "status_code", None),
                getattr(exc, "code", None),
            )
            tariffs_available = False
        else:
            for tariff in tariffs:
                if not tariff.id or tariff.raw.get("price") is None:
                    continue
                offers.append(
                    {
                        "id": tariff.id,
                        "name": tariff.name,
                        "type": tariff.type.value if tariff.type else None,
                        "booster_type": (
                            tariff.booster_type.value if tariff.booster_type else None
                        ),
                        "period": tariff.period,
                        "cost": cents(tariff.raw["price"]),
                    }
                )
        position = item.get("priorityPosition")
        sequence = item.get("sequence")
        expiry = item.get("statusExpirationDate")
        return {
            "item_id": item_id,
            "checked_at": datetime.now(UTC).isoformat(),
            "status": item.get("status"),
            "priority": item.get("priority"),
            "priority_position": position if type(position) is int else None,
            "sequence": sequence if type(sequence) is int else None,
            "status_expiration_date": expiry if isinstance(expiry, str) else None,
            "position_fields_available": position_fields_available,
            "tariffs_available": tariffs_available,
            "tariffs": offers,
        }

    async def position_renewal(
        self, item_id: str, tariff_id: str, threshold: int, max_cost: int
    ) -> Promotion | None:
        """Only a seller-confirmed Premium renewal tariff may be used automatically."""
        snapshot = await self.promotion_diagnostics(item_id)
        position = snapshot["priority_position"]
        if (
            snapshot["status"] != "APPROVED"
            or snapshot["priority"] != "PREMIUM"
            or type(position) is not int
            or position < 1
            or position <= threshold
            or not snapshot.get("tariffs_available", True)
        ):
            return None
        matches = [tariff for tariff in snapshot["tariffs"] if tariff["id"] == tariff_id]
        if len(matches) != 1:
            return None
        tariff = matches[0]
        # PERIOD explicitly denotes a duration purchase, not a POSITION booster.
        # An unspecified booster is allowed only with an explicit seller-confirmed
        # tariff ID; the site currently omits boosterType for renewed Premium.
        if (
            tariff["type"] != "PREMIUM"
            or tariff["booster_type"] not in (None, "POSITION")
            or type(tariff["cost"]) is not int
            or not 0 < tariff["cost"] <= max_cost
        ):
            return None
        return Promotion(tariff_id, tariff["cost"], position_before=position)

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

    async def promote(self, item_id: str, promotion: Promotion, *, require_premium: bool = False):
        item = await self._read("item", self.account.items.get, item_id=item_id)
        if not item.user or item.user.id != self.seller_id:
            raise ValueError("Лот больше не принадлежит продавцу")
        if require_premium and item.priority != ItemPriority.PREMIUM:
            raise ValueError("Premium больше не активен; обновление отменено")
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
