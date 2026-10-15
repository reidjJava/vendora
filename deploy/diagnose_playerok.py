"""Read-only connection checks. Never print tokens, proxy credentials or response bodies."""

import asyncio
import json
import logging
from dataclasses import replace
from urllib.parse import urlsplit

from shopbot.config import Settings
from shopbot.playerok.marketplace import PlayerokMarketplace
from shopbot.postgres import PostgresDatabase
from shopbot.registry import ShopRegistry
from shopbot.security import Vault


async def main():
    logging.disable(logging.CRITICAL)
    settings = Settings.load()
    database = PostgresDatabase(settings.database_url)
    try:
        with database.platform() as conn:
            rows = conn.execute(
                "SELECT * FROM shops WHERE enabled=true AND mode='live' ORDER BY id"
            ).fetchall()
        registry = ShopRegistry(database, Vault(settings.inventory_key))
        for row in rows:
            creds = registry.credentials(row)
            print(
                f"shop_id={row['id']} user_agent_set={bool(creds.get('user_agent'))} "
                f"proxy_set={bool(creds.get('proxy'))}"
            )
            market = PlayerokMarketplace(
                replace(
                    settings,
                    playerok_token=creds["token"],
                    user_agent=creds.get("user_agent", ""),
                    proxy=creds.get("proxy", ""),
                )
            )

            async def response_check(response):
                await response.aread()
                operation = "REST"
                try:
                    body = json.loads(response.request.content)
                    operation = body.get("operationName", "GraphQL")
                except (ValueError, UnicodeDecodeError):
                    pass
                address = urlsplit(str(response.request.url))
                print(
                    f"operation={operation} host={address.hostname} path={address.path} "
                    f"status={response.status_code} "
                    f"json={'json' in response.headers.get('content-type', '')}"
                )
                if response.status_code >= 400:
                    text = response.text.lower()
                    markers = [
                        v
                        for v in (
                            "cloudflare",
                            "captcha",
                            "challenge",
                            "access denied",
                            "invalid token",
                            "unauthorized",
                            "forbidden",
                            "ddos-guard",
                        )
                        if v in text
                    ]
                    print("response_markers=" + ",".join(markers))

            market.account.http.client.event_hooks["response"] = [response_check]
            try:
                await market.check_connection()
                print("profile_and_deals=OK")
                sales = await market.sales()
                print(f"sales_poll=OK paid_sales_count={len(sales)}")
            except Exception as exc:
                print(f"error_type={type(exc).__name__} status={getattr(exc, 'status_code', None)}")
            finally:
                await market.close()
    finally:
        database.close()


if __name__ == "__main__":
    asyncio.run(main())
