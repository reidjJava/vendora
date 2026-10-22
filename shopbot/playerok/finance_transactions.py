"""Strict, read-only projection of Playerok wallet transactions.

This is NOT a posting importer. SDK model float values are not trusted for
accounting: use the original GraphQL payload and reject ambiguous precision.
Never return buyer profiles, account identifiers or raw payment metadata.
"""

from decimal import Decimal, InvalidOperation

from ..finance.money import rubles_to_cents

WALLET_FIELDS = "id operation direction status value fee createdAt completedAt itemId"
WALLET_PAGE_QUERY = """
query FinanceTransactions($pagination: Pagination, $filter: TransactionFilter!) {
    transactions(pagination: $pagination, filter: $filter) {
        edges { node { WALLET_FIELDS } }
        pageInfo { hasNextPage endCursor }
    }
}
""".replace("WALLET_FIELDS", WALLET_FIELDS)
WALLET_TRANSACTION_QUERY = """
query FinanceTransaction($id: UUID!) { transaction(id: $id) { WALLET_FIELDS } }
""".replace("WALLET_FIELDS", WALLET_FIELDS)


def _field(value: object) -> str:
    if hasattr(value, "value"):
        value = value.value
    if not isinstance(value, str) or len(value) > 64:
        return "UNKNOWN"
    return value


def _amount(raw: dict, name: str) -> int | None:
    value = raw.get(name)
    if value is None or isinstance(value, bool) or type(value) not in (str, float, int, Decimal):
        return None
    try:
        return rubles_to_cents(str(value))
    except (ValueError, InvalidOperation):
        return None


def _timestamp(raw: dict, name: str) -> str | None:
    value = raw.get(name)
    return value if isinstance(value, str) and len(value) <= 64 else None


def project_transaction(transaction) -> dict:
    """Allowlist only public bookkeeping fields, retaining unknown monetary amounts as null."""
    raw = transaction.raw if isinstance(getattr(transaction, "raw", None), dict) else {}
    identifier = getattr(transaction, "id", "")
    if not isinstance(identifier, str) or not 1 <= len(identifier) <= 128:
        raise ValueError("Playerok вернул транзакцию без корректного ID.")
    return {
        "id": identifier,
        "operation": _field(getattr(transaction, "operation", None)),
        "direction": _field(getattr(transaction, "direction", None)),
        "status": _field(getattr(transaction, "status", None)),
        "value_cents": _amount(raw, "value"),
        "fee_cents": _amount(raw, "fee"),
        "created_at": _timestamp(raw, "createdAt"),
        "completed_at": _timestamp(raw, "completedAt"),
        "item_id": (
            raw["itemId"]
            if isinstance(raw.get("itemId"), str) and 1 <= len(raw["itemId"]) <= 128
            else None
        ),
        # This projection has not been matched to a deal or a bank/Playerok settlement.
        "settlement_verified": False,
    }
