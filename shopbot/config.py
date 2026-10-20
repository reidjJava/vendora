import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from dotenv import load_dotenv


def load_database() -> tuple[str, str]:
    load_dotenv(Path(".env"))
    url = os.getenv("DATABASE_URL", "").strip()
    key = os.getenv("INVENTORY_KEY", "").strip()
    if not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("DATABASE_URL: укажите подключение к PostgreSQL")
    try:
        Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise ValueError("Нужен INVENTORY_KEY; выполните python -m shopbot init") from exc
    return url, key


@dataclass(frozen=True)
class Settings:
    telegram_token: str = field(repr=False)
    admin_ids: tuple[int, ...]
    playerok_token: str = field(repr=False)
    inventory_key: str = field(repr=False)
    mode: str = "live"
    user_agent: str = ""
    proxy: str = field(default="", repr=False)
    telegram_transport: str = "direct"
    telegram_api_base_url: str = ""
    proxy_secret: str = field(default="", repr=False)
    poll_interval: int = 15
    bump_interval: int = 60
    notification_interval: int = 5
    log_level: str = "INFO"
    database_url: str = field(default="", repr=False)
    registration_open: bool = False
    max_shops_per_user: int = 5
    playerok_request_timeout: int = 30
    command_timeout: int = 240
    miniapp_url: str = ""
    miniapp_host: str = "127.0.0.1"
    miniapp_port: int = 8080

    @classmethod
    def load(cls, role: str = "all") -> "Settings":
        if role not in {"all", "telegram", "playerok", "miniapp"}:
            raise ValueError("Неизвестный модуль")
        load_dotenv(Path(".env"))
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        key = os.getenv("INVENTORY_KEY", "").strip()
        try:
            admins = tuple(
                int(x.strip()) for x in os.getenv("TELEGRAM_ADMIN_IDS", "").split(",") if x.strip()
            )
        except ValueError as exc:
            raise ValueError("TELEGRAM_ADMIN_IDS: нужны числовые Telegram ID") from exc
        registration_open = os.getenv("REGISTRATION_OPEN", "false").lower() == "true"
        if any(x <= 0 for x in admins) or (
            role != "playerok" and (not token or (not admins and not registration_open))
        ):
            raise ValueError("Заполните TELEGRAM_BOT_TOKEN и TELEGRAM_ADMIN_IDS в .env")
        try:
            Fernet(key.encode())
        except (ValueError, TypeError) as exc:
            raise ValueError("Нужен INVENTORY_KEY; выполните python -m shopbot init") from exc
        telegram_role = role in {"all", "telegram"}
        transport = os.getenv("TELEGRAM_TRANSPORT", "").strip().lower() if telegram_role else ""
        if transport not in {"", "direct", "cloudflare"}:
            raise ValueError("TELEGRAM_TRANSPORT: direct или cloudflare")
        base_url = ""
        proxy_secret = ""
        if transport == "cloudflare":
            base_url = os.getenv("TELEGRAM_API_BASE_URL", "").strip().rstrip("/")
            proxy_secret = os.getenv("PROXY_SECRET", "").strip()
            try:
                address = urlsplit(base_url)
                if (
                    address.scheme != "https"
                    or not address.hostname
                    or address.username
                    or address.password
                    or address.query
                    or address.fragment
                    or address.path
                    or address.port == 0
                ):
                    raise ValueError
            except ValueError:
                raise ValueError(
                    "TELEGRAM_API_BASE_URL: укажите HTTPS-адрес Worker без пути"
                ) from None
            if not proxy_secret or "\r" in proxy_secret or "\n" in proxy_secret:
                raise ValueError("PROXY_SECRET: укажите секрет Worker без переносов строк")
        transport = transport or "direct"
        pok_token = os.getenv("PLAYEROK_TOKEN", "").strip()
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url.startswith(("postgresql://", "postgres://")):
            raise ValueError("DATABASE_URL: укажите подключение к PostgreSQL")

        def interval(name: str, default: int, minimum: int) -> int:
            value = int(os.getenv(name, str(default)))
            if value < minimum:
                raise ValueError(f"{name} должен быть >= {minimum}")
            return value

        level = os.getenv("LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("LOG_LEVEL: DEBUG, INFO, WARNING или ERROR")
        try:
            request_timeout = int(os.getenv("PLAYEROK_REQUEST_TIMEOUT", "30"))
        except ValueError as exc:
            raise ValueError("PLAYEROK_REQUEST_TIMEOUT: от 5 до 120 секунд") from exc
        if not 5 <= request_timeout <= 120:
            raise ValueError("PLAYEROK_REQUEST_TIMEOUT: от 5 до 120 секунд")
        miniapp_url = os.getenv("MINIAPP_URL", "").strip().rstrip("/") if role != "playerok" else ""
        if miniapp_url:
            try:
                address = urlsplit(miniapp_url)
                if (
                    address.scheme != "https"
                    or not address.hostname
                    or address.username
                    or address.password
                    or address.query
                    or address.fragment
                    or address.path not in {"", "/"}
                ):
                    raise ValueError
                _ = address.port
            except ValueError as exc:
                raise ValueError(
                    "MINIAPP_URL: укажите HTTPS-адрес панели без пути и параметров"
                ) from exc
        port = interval("MINIAPP_PORT", 8080, 1) if role == "miniapp" else 8080
        if port > 65535:
            raise ValueError("MINIAPP_PORT должен быть от 1 до 65535")
        return cls(
            telegram_token=token,
            admin_ids=admins,
            playerok_token=pok_token,
            inventory_key=key,
            user_agent=os.getenv("PLAYEROK_USER_AGENT", ""),
            proxy=os.getenv("PLAYEROK_PROXY", ""),
            telegram_transport=transport,
            telegram_api_base_url=base_url,
            proxy_secret=proxy_secret,
            poll_interval=interval("POLL_INTERVAL", 15, 5),
            bump_interval=interval("BUMP_CHECK_INTERVAL", 60, 30),
            notification_interval=interval("NOTIFICATION_INTERVAL", 5, 2),
            log_level=level,
            database_url=database_url,
            registration_open=registration_open,
            max_shops_per_user=interval("MAX_SHOPS_PER_USER", 5, 1),
            playerok_request_timeout=request_timeout,
            command_timeout=interval("COMMAND_TIMEOUT", 240, 30),
            miniapp_url=miniapp_url,
            miniapp_host=os.getenv("MINIAPP_HOST", "127.0.0.1").strip() or "127.0.0.1",
            miniapp_port=port,
        )
