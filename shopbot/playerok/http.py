"""Log request metadata only: never headers, query parameters, bodies or exceptions."""

import asyncio
import json
import logging
import re
import time
from itertools import count

import httpx

log = logging.getLogger(__name__)
REQUEST_IDS = count(1)
GRAPHQL_OPERATIONS = {
    "Deals",
    "Testimonials",
    "Deal",
    "Item",
    "Items",
    "ItemPriorityStatuses",
    "ItemPromotionDiagnostics",
    "ItemPromotionDiagnosticsPosition",
    "ItemPromotionDiagnosticsFallback",
    "ChatMessages",
    "Chats",
    "Chat",
    "CreateChatMessage",
    "UpdateDeal",
    "PublishItem",
    "IncreaseItemPriorityStatus",
    "DiscontinueItem",
    "getEmailAuthCode",
    "checkEmailAuthCode",
    "viewerBalance",
    "VendoraSellerWallet",
    "BonusReview",
    "FinanceDealTransaction",
    "FinanceTransactions",
    "FinanceTransaction",
}
REST_PATHS = {
    "/rest-api/public/viewer",
    "/rest-api/public/viewer/balance",
    "/rest-api/feature-flags",
    "/rest-api/public/auth/send-otp",
    "/rest-api/public/auth/confirm-otp",
    "/rest-api/public/auth/confirm-second-factor",
    "/auth/v1/auth/send-otp",
    "/auth/v1/auth/confirm-otp",
    "/auth/v1/auth/confirm-second-factor",
}
HOSTS = {"playerok.com", "bff.playerok.com", "sapi.playerok.com", "api.playerok.com"}
# Only predefined GraphQL codes may be logged. Arbitrary error messages/extension
# data often contain identifiers or private details and must not be surfaced.
GRAPHQL_ERROR_CODES = {
    "FORBIDDEN",
    "UNAUTHENTICATED",
    "UNAUTHORIZED",
    "BAD_USER_INPUT",
    "INTERNAL_SERVER_ERROR",
    "NOT_FOUND",
    "RATE_LIMITED",
    "TOO_MANY_REQUESTS",
    "GRAPHQL_VALIDATION_FAILED",
    "SERVICE_UNAVAILABLE",
}



def request_description(request: httpx.Request) -> tuple[str, str]:
    host = request.url.host if request.url.host in HOSTS else "[hidden-host]"
    path = request.url.path
    operation = "REST"
    if path == "/graphql":
        operation = "GraphQL"
        try:
            payload = json.loads(request.content)
            name = payload.get("operationName") if isinstance(payload, dict) else None
            if isinstance(name, str) and name in GRAPHQL_OPERATIONS:
                operation = name
        except (ValueError, UnicodeDecodeError, httpx.RequestNotRead):
            pass
    elif path not in REST_PATHS:
        if re.fullmatch(r"/rest-api/public/item/[^/]+/discontinue", path):
            path, operation = "/rest-api/public/item/{id}/discontinue", "DiscontinueItem"
        elif re.fullmatch(r"/rest-api/public/item/[^/]+/republish", path):
            path, operation = "/rest-api/public/item/{id}/republish", "RepublishItem"
        else:
            path = "/[hidden-path]"
    # Build from allowlisted components; exclude username, password, query and fragment.
    return operation, f"https://{host}{path}"


def install_playerok_trace(client: httpx.AsyncClient, *, context: str, store_id: int | None = None):
    """Observe send/response/errors without changing retries or streaming behavior."""
    original_send = client.send

    async def send(request: httpx.Request, *args, **kwargs):
        operation, endpoint = request_description(request)
        request_id = next(REQUEST_IDS)
        read_timeout = request.extensions.get("timeout", {}).get("read")
        timeout = read_timeout if isinstance(read_timeout, (int, float)) else "-"
        method = (
            request.method
            if request.method in {"GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS", "PATCH"}
            else "HTTP"
        )
        info = (
            request_id,
            store_id if store_id is not None else "-",
            context,
            operation,
            method,
            endpoint,
        )
        log.debug(
            "Playerok request start request=%s shop_id=%s context=%s "
            "operation=%s method=%s endpoint=%s timeout=%s",
            *info,
            timeout,
        )
        started = time.perf_counter()
        try:
            response = await original_send(request, *args, **kwargs)
        except asyncio.CancelledError:
            log.debug(
                "Playerok request cancelled request=%s shop_id=%s context=%s "
                "operation=%s method=%s endpoint=%s duration_ms=%s",
                *info,
                round((time.perf_counter() - started) * 1000),
            )
            raise
        except Exception as exc:
            duration = round((time.perf_counter() - started) * 1000)
            log.warning(
                "Playerok request failed request=%s shop_id=%s context=%s "
                "operation=%s method=%s endpoint=%s duration_ms=%s error=%s",
                *info,
                duration,
                type(exc).__name__,
            )
            log.warning(
                "vendora_http_error source=playerok request=%s shop_id=%s "
                "operation=%s method=%s endpoint=%s status=0 "
                "error_type=%s graphql_errors=0 graphql_code=none duration_ms=%s",
                request_id,
                store_id if store_id is not None else "-",
                operation,
                method,
                endpoint,
                type(exc).__name__,
                duration,
            )
            raise
        duration = round((time.perf_counter() - started) * 1000)
        errors = 0
        graphql_code = "none"
        if request.url.path == "/graphql" and response.is_stream_consumed:
            try:
                payload = response.json()
                if isinstance(payload, dict) and isinstance(payload.get("errors"), list):
                    entries = payload["errors"]
                    errors = len(entries)
                    for error in entries[:20]:
                        extension = error.get("extensions") if isinstance(error, dict) else None
                        code = extension.get("code") if isinstance(extension, dict) else None
                        if isinstance(code, str) and code in GRAPHQL_ERROR_CODES:
                            graphql_code = code
                            break
                    if errors and graphql_code == "none":
                        graphql_code = "unknown"
            except (ValueError, UnicodeDecodeError, httpx.ResponseNotRead):
                pass
        level = logging.WARNING if response.status_code >= 400 or errors else logging.DEBUG
        log.log(
            level,
            "Playerok request finished request=%s shop_id=%s context=%s "
            "operation=%s method=%s endpoint=%s duration_ms=%s HTTP=%s graphql_errors=%s",
            *info,
            duration,
            response.status_code,
            errors,
        )
        if response.status_code >= 400 or errors:
            log.warning(
                "vendora_http_error source=playerok request=%s shop_id=%s "
                "operation=%s method=%s endpoint=%s status=%s "
                "error_type=%s graphql_errors=%s graphql_code=%s duration_ms=%s",
                request_id,
                store_id if store_id is not None else "-",
                operation,
                method,
                endpoint,
                response.status_code,
                "GraphQLResponseError" if errors else "HTTPStatusError",
                errors,
                graphql_code,
                duration,
            )
        return response

    client.send = send
