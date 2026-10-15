import argparse
import asyncio
import secrets
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import dotenv_values, set_key

from .config import Settings, load_database
from .runtime import run


def launch_module(role: str):
    """Safe entry for direct module/installed console scripts; never print SDK bodies."""
    try:
        if role == "playerok":
            from .playerok.runtime import run as run_module
        elif role == "miniapp":
            from .miniapp.runtime import run as run_module
        else:
            from .telegram.runtime import run as run_module
        asyncio.run(run_module(Settings.load(role)))
    except KeyboardInterrupt:
        print(f"Модуль {role} остановлен.")
    except Exception as exc:
        raise SystemExit(f"Запуск {role} не удался: {type(exc).__name__}") from None


def initialize():
    env_path = Path(".env")
    if not env_path.exists():
        example = Path(".env.example")
        env_path.write_text(
            example.read_text(encoding="utf-8")
            if example.exists()
            else "TELEGRAM_BOT_TOKEN=\nTELEGRAM_ADMIN_IDS=\nPLAYEROK_TOKEN=\nINVENTORY_KEY=\n",
            encoding="utf-8",
        )
    if not dotenv_values(env_path).get("INVENTORY_KEY"):
        set_key(str(env_path), "INVENTORY_KEY", Fernet.generate_key().decode())
    for name in ("POSTGRES_PASSWORD", "POSTGRES_APP_PASSWORD"):
        if not dotenv_values(env_path).get(name):
            set_key(str(env_path), name, secrets.token_hex(24))
    values = dotenv_values(env_path)
    if not values.get("DATABASE_URL"):
        set_key(
            str(env_path),
            "DATABASE_URL",
            f"postgresql://shopbot:{values['POSTGRES_APP_PASSWORD']}@127.0.0.1:"
            f"{values.get('POSTGRES_PORT') or '5432'}/playerok",
        )
    for name, value in {"REGISTRATION_OPEN": "false", "MAX_SHOPS_PER_USER": "5"}.items():
        if not dotenv_values(env_path).get(name):
            set_key(str(env_path), name, value)
    print(
        ".env готов. Ключ склада сохранён без вывода в консоль.\n"
        "Заполните TELEGRAM_BOT_TOKEN и TELEGRAM_ADMIN_IDS.\n"
        "База: docker compose up -d postgres\n"
        "Подключение магазинов: /start в Telegram → Открыть панель.\n"
        "Запуск: python -m shopbot run"
    )


def main():
    parser = argparse.ArgumentParser(description="Playerok + Telegram seller bot")
    parser.add_argument(
        "command",
        choices=[
            "init",
            "run",
            "run-telegram",
            "run-playerok",
            "run-miniapp",
            "migrate-db",
            "import-sqlite",
        ],
        nargs="?",
        default="run",
    )
    parser.add_argument("--source", type=Path)
    parser.add_argument("--owner-id", type=int)
    parser.add_argument("--mode", choices=["live"], default="live")
    args = parser.parse_args()
    try:
        if args.command == "init":
            initialize()
        elif args.command == "migrate-db":
            from .postgres import PostgresDatabase

            url, _ = load_database()
            database = PostgresDatabase(url)
            try:
                database.migrate()
                print("Миграции PostgreSQL применены.")
            finally:
                database.close()
        elif args.command == "import-sqlite":
            if not args.source or not args.owner_id:
                raise ValueError("Нужны --source и --owner-id")
            from .migration import import_command

            asyncio.run(import_command(args))
        elif args.command == "run-telegram":
            from .telegram.runtime import run as run_telegram

            asyncio.run(run_telegram(Settings.load("telegram")))
        elif args.command == "run-miniapp":
            from .miniapp.runtime import run as run_miniapp

            asyncio.run(run_miniapp(Settings.load("miniapp")))
        elif args.command == "run-playerok":
            from .playerok.runtime import run as run_playerok

            asyncio.run(run_playerok(Settings.load("playerok")))
        else:
            asyncio.run(run(Settings.load()))
    except KeyboardInterrupt:
        print("Бот остановлен.")
    except Exception as exc:
        # Do not expose exception bodies from SDKs: they may include credentials.
        if isinstance(exc, ValueError):
            parser.exit(1, f"Ошибка конфигурации: {exc}\n")
        parser.exit(1, f"Запуск не удался: {type(exc).__name__}. Проверьте конфигурацию и сеть.\n")


if __name__ == "__main__":
    main()
