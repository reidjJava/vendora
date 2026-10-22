"""Attribute listing promotion to its next purchase, including unsettled purchases.

Playerok supplies a listing reference, not a promotion/deal reference. This is an
explicitly preliminary chronology rule. Reports recompute it when history arrives.
"""

from bisect import bisect_right
from collections import defaultdict
from datetime import UTC, datetime

PROMOTION_TYPES = frozenset(
    {"ITEM_DEFAULT_PRIORITY", "ITEM_PREMIUM_PRIORITY", "ITEM_CUSTOM_PRIORITY", "ITEM_VIP_PRIORITY"}
)


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo is not None else None
    except ValueError:
        return None


def promotion_allocations(wallet, orders, local_references):
    """Return transaction -> purchase evidence; never cross listings or skip pending sales."""
    purchases = {}
    timelines = defaultdict(list)
    for row in wallet:
        if row["operation"] != "SELL" or row["direction"] != "IN":
            continue
        point = timestamp(row["created_at"]) or timestamp(row.get("order_created_at"))
        listing = row["original_listing_id"] or row["item_id"]
        if point is not None and listing:
            timelines[listing].append((point, row))
            if row["deal_id"]:
                purchases[row["deal_id"]] = row
    for row in orders:
        if row["id"] in purchases:
            continue
        point = timestamp(row["created_at"])
        if point is not None and row["item_id"]:
            timelines[row["item_id"]].append((point, {"deal_id": row["id"]}))
    for entries in timelines.values():
        entries.sort(key=lambda entry: entry[0])
    points = {listing: [point for point, _ in entries] for listing, entries in timelines.items()}
    result = {}
    for row in wallet:
        if (
            row["operation"] not in PROMOTION_TYPES
            or row["direction"] != "OUT"
            or row["status"] != "CONFIRMED"
        ):
            continue
        listing = row["original_listing_id"] or local_references.get(row["transaction_id"])
        point = timestamp(row["created_at"]) or timestamp(row["completed_at"])
        match = None
        if listing and point is not None:
            times = points.get(listing, [])
            index = bisect_right(times, point)
            ambiguous = index > 0 and times[index - 1] == point
            if index < len(times):
                # Equal-time purchases do not provide an unambiguous next buyer.
                ambiguous = ambiguous or (
                    index + 1 < len(times) and times[index] == times[index + 1]
                )
                if not ambiguous:
                    match = timelines[listing][index][1]
        else:
            ambiguous = False
        result[row["transaction_id"]] = {
            "listing": listing,
            "purchase": match,
            "ambiguous": ambiguous,
        }
    return result
