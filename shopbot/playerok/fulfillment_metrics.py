"""Bounded fulfillment facts for Loki; never include order IDs or private content."""

import asyncio
import logging
from contextlib import asynccontextmanager
from time import monotonic

from ..domain import ORDER_STATES

log = logging.getLogger(__name__)


@asynccontextmanager
async def observe_fulfillment(store, deal_id, *, manual_retry=False):
    started = monotonic()
    state, outcome = "unknown", "failed"
    try:
        try:
            yield
        finally:
            duration = monotonic() - started
        # This read cannot change issuance. If observation fails, preserve the
        # actual operation's result and report an unknown metric outcome.
        outcome = "unknown"
        try:
            order = await store.order(deal_id)
        except Exception:
            pass
        else:
            if order and order["state"] in ORDER_STATES:
                state = order["state"]
                outcome = "success" if state in {"sent", "delivered"} else "deferred"
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        log.info(
            "vendora_fulfillment shop_id=%s mode=%s outcome=%s state=%s duration_seconds=%.6f",
            store.store_id,
            "manual" if manual_retry else "auto",
            outcome,
            state,
            duration,
        )


async def reconcile_ids(service, sale, text):
    started, outcome = monotonic(), "failed"
    try:
        matches = await service.marketplace.delivery_message_ids(sale, text)
        outcome = "found" if matches else "missing"
        return matches
    finally:
        log.info(
            "vendora_reconcile shop_id=%s outcome=%s duration_seconds=%.6f",
            service.store.store_id,
            outcome,
            monotonic() - started,
        )
