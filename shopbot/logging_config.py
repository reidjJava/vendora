import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_logging(level: str, module: str = "shopbot") -> Path:
    if module not in {"shopbot", "telegram", "playerok", "miniapp"}:
        raise ValueError("Неизвестный журнал")
    path = Path(f"data/logs/{module}.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        # Enable detailed logging only for our safe metadata, not third-party libraries.
        level="INFO" if level == "DEBUG" else level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"),
        ],
        force=True,
    )
    logging.getLogger("shopbot").setLevel(level)
    for name in (
        "httpx",
        "httpcore",
        "aiogram",
        "aiohttp",
        "PlayerokAPI",
        "psycopg",
        "psycopg.pool",
        "asyncio",
    ):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    return path
