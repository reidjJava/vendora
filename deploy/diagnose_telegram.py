"""Read-only Telegram diagnostics. No messages, tokens or notification bodies are printed."""

import asyncio
import logging

from aiogram import Bot

from shopbot.config import Settings
from shopbot.postgres import PostgresDatabase
from shopbot.telegram.transport import create_session


def error_types(exc):
    types = []
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        types.append(type(exc).__name__)
        exc = exc.__cause__ or exc.__context__
    return ">".join(types)


async def main():
    logging.disable(logging.CRITICAL)
    settings = Settings.load()
    database = PostgresDatabase(settings.database_url)
    bot = Bot(settings.telegram_token, session=create_session(settings))
    try:
        targets = []
        with database.platform() as conn:
            shops = conn.execute("SELECT id,owner_id FROM shops WHERE enabled=true").fetchall()
            for shop in shops:
                conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(shop["id"]),))
                rows = conn.execute(
                    "SELECT id,admin_id,attempts,next_attempt_at,sent FROM outbox "
                    "WHERE sent=0 ORDER BY id LIMIT 3"
                ).fetchall()
                for row in rows:
                    print(
                        f"notification={row['id']} attempts={row['attempts']} "
                        f"next_attempt_utc={row['next_attempt_at']} "
                        f"recipient_matches_owner={row['admin_id'] == shop['owner_id']}"
                    )
                    targets.append(row["admin_id"])
        try:
            await bot.get_me(request_timeout=10)
            print("getMe=OK")
        except Exception as exc:
            print("getMe_error=" + error_types(exc))
        for target in set(targets):
            try:
                await bot.get_chat(target, request_timeout=10)
                print("recipient_chat=OK")
            except Exception as exc:
                print("recipient_chat_error=" + error_types(exc))
    except Exception as exc:
        print("diagnostic_error=" + error_types(exc))
    finally:
        await bot.session.close()
        database.close()


if __name__ == "__main__":
    asyncio.run(main())
