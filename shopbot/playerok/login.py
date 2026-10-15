import logging
import math
import time

from PlayerokAPI import Account
from PlayerokAPI.common.endpoints import Service
from PlayerokAPI.common.utils import unwrap_envelope
from PlayerokAPI.exceptions import PlayerokError, RateLimitError, TokenError

from ..contracts import LoginResult as LoginResult
from ..contracts import validate_code, validate_email
from .http import install_playerok_trace

log = logging.getLogger(__name__)
AUTH_TRANSPORTS = {"graphql", "bff", "auth-http"}
SEND_EMAIL_QUERY = """
mutation getEmailAuthCode($email: String!) {
  getEmailAuthCode(input: {email: $email})
}
"""
CONFIRM_EMAIL_QUERY = """
mutation checkEmailAuthCode($input: CheckEmailAuthCodeInput!) {
  checkEmailAuthCode(input: $input) { id }
}
"""


class PlayerokLogin:
    """Email login without keeping OTPs or live HTTP clients between Telegram updates."""

    def __init__(self):
        self._next_send: dict[int, float] = {}

    validate_email = staticmethod(validate_email)
    validate_code = staticmethod(validate_code)

    @staticmethod
    def _account(user_agent: str, proxy: str) -> Account:
        options = {"user_agent": user_agent} if user_agent else {}
        try:
            account = Account(proxy=proxy or None, retries=0, rate_limit=(5, 1.0), **options)
            install_playerok_trace(account.http.client, context="login")
            return account
        except (ValueError, TypeError) as exc:
            raise ValueError("Проверьте настройки подключения к Playerok") from exc

    @staticmethod
    def _validate_transport(transport: str) -> str:
        if transport not in AUTH_TRANSPORTS:
            raise ValueError("Начните подключение Playerok заново в панели.")
        return transport

    async def _select_transport(self, account: Account) -> str:
        # These are the same flags and selection order used by Playerok's login form.
        try:
            payload = await account.http.request(
                "POST",
                "https://playerok.com/rest-api/feature-flags",
                json={
                    "entityContext": {},
                    "flagKeys": [
                        "public-auth-http-migration",
                        "public-viewer-rest-migration",
                    ],
                },
            )
        except PlayerokError as exc:
            if isinstance(exc, RateLimitError):
                raise
            log.warning(
                "Playerok auth configuration: %s HTTP=%s",
                type(exc).__name__,
                getattr(exc, "status_code", "-"),
            )
            return "bff"
        flags = payload.get("evaluationResults", {}) if isinstance(payload, dict) else {}
        if not isinstance(flags, dict):
            return "bff"
        auth = flags.get("public-auth-http-migration", {})
        viewer = flags.get("public-viewer-rest-migration", {})
        if not isinstance(auth, dict) or not isinstance(viewer, dict):
            return "bff"
        if auth.get("variantKey") == "on":
            return "auth-http"
        if viewer.get("variantKey") == "on":
            return "bff"
        if auth.get("variantKey") == "off" and viewer.get("variantKey") == "off":
            return "graphql"
        return "bff"

    async def select_transport(self, user_agent="", proxy="") -> str:
        async with self._account(user_agent, proxy) as account:
            return await self._select_transport(account)

    @staticmethod
    async def _post_auth(account: Account, action: str, body: dict, transport: str):
        if transport == "auth-http":
            url = account.rest.url(Service.AUTH, f"/auth/v1/auth/{action}")
        else:
            url = account.rest.url(Service.BFF, f"/auth/{action}")
        response = await account.http.raw_request("POST", url, json=body)
        try:
            return unwrap_envelope(response.json())
        except ValueError as exc:
            raise PlayerokError("Неожиданный ответ авторизации Playerok") from exc

    @staticmethod
    def _login_result(account: Account, payload) -> LoginResult:
        if isinstance(payload, dict) and payload.get("requiresTwoFactor"):
            session = payload.get("secondFactorSession")
            if isinstance(session, dict):
                session = next(
                    (
                        session.get(key)
                        for key in ("token", "sessionToken", "secondFactorSession", "id")
                        if session.get(key)
                    ),
                    None,
                )
            if not isinstance(session, str) or not session:
                raise PlayerokError("Playerok не вернул сессию второго фактора")
            return LoginResult(second_factor_session=session)
        token = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            tokens = {
                cookie.value
                for cookie in account.http.client.cookies.jar
                if cookie.name == "token"
                and (
                    cookie.domain.lstrip(".") == "playerok.com"
                    or cookie.domain.endswith(".playerok.com")
                )
            }
            token = next(iter(tokens)) if len(tokens) == 1 else None
        if not token:
            raise TokenError("Playerok не вернул сессию входа")
        return LoginResult(token=token)

    async def send_code(
        self, owner_id: int, email: str, user_agent="", proxy="", transport: str | None = None
    ) -> str:
        email = self.validate_email(email)
        now = time.monotonic()
        self._next_send = {
            owner: deadline for owner, deadline in self._next_send.items() if deadline > now
        }
        remaining = self._next_send.get(owner_id, 0) - now
        if remaining > 0:
            raise ValueError(f"Новый код можно запросить через {math.ceil(remaining)} сек.")
        # A timeout may still have sent the email, so limit requests before making it.
        self._next_send[owner_id] = now + 60
        try:
            async with self._account(user_agent, proxy) as account:
                transport = (
                    self._validate_transport(transport)
                    if transport is not None
                    else await self._select_transport(account)
                )
                log.info("Playerok email login transport: %s", transport)
                if transport == "graphql":
                    result = await account.graphql.execute(
                        SEND_EMAIL_QUERY,
                        {"email": email},
                        operation_name="getEmailAuthCode",
                        auth=False,
                    )
                    # The site's form treats a successful mutation as sent, including a null result.
                    if "getEmailAuthCode" not in result:
                        raise PlayerokError("Playerok не подтвердил отправку кода")
                else:
                    await self._post_auth(account, "send-otp", {"email": email}, transport)
                return transport
        except RateLimitError as exc:
            self._next_send[owner_id] = time.monotonic() + max(60, exc.retry_after or 60)
            if transport in AUTH_TRANSPORTS:
                exc.login_transport = transport
            raise
        except PlayerokError as exc:
            # Preserve the selected route if the request may have sent the email.
            if transport in AUTH_TRANSPORTS:
                exc.login_transport = transport
            raise

    async def confirm_code(
        self, email: str, code: str, user_agent="", proxy="", transport="bff"
    ) -> LoginResult:
        email, code = self.validate_email(email), self.validate_code(code)
        transport = self._validate_transport(transport)
        async with self._account(user_agent, proxy) as account:
            if transport == "graphql":
                result = await account.graphql.execute(
                    CONFIRM_EMAIL_QUERY,
                    {"input": {"email": email, "code": code}},
                    operation_name="checkEmailAuthCode",
                    auth=False,
                )
                payload = result.get("checkEmailAuthCode")
                if not isinstance(payload, dict) or not payload.get("id"):
                    raise PlayerokError("Playerok не подтвердил вход")
            else:
                payload = await self._post_auth(
                    account, "confirm-otp", {"email": email, "otpCode": code}, transport
                )
            return self._login_result(account, payload)

    async def confirm_second_factor(
        self, session: str, code: str, user_agent="", proxy="", transport="bff"
    ) -> LoginResult:
        code = self.validate_code(code)
        transport = self._validate_transport(transport)
        if transport == "graphql":
            raise ValueError("Начните подключение Playerok заново в панели.")
        async with self._account(user_agent, proxy) as account:
            payload = await self._post_auth(
                account, "confirm-second-factor", {"token": session, "totpCode": code}, transport
            )
            return self._login_result(account, payload)
