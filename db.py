import json
import logging
from typing import Any, Dict, List, Optional
import asyncpg
from config import settings

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS gifts (
    id SERIAL PRIMARY KEY,
    gift_ref TEXT NOT NULL,
    market TEXT NOT NULL,
    slug TEXT NOT NULL,
    num BIGINT,
    model TEXT,
    backdrop TEXT,
    pattern TEXT,
    last_seen_floor NUMERIC(18, 6),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(gift_ref, market)
);

CREATE TABLE IF NOT EXISTS trades (
    id SERIAL PRIMARY KEY,
    gift_ref TEXT NOT NULL,
    market TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    price_ton NUMERIC(18, 6) NOT NULL,
    target_sell_ton NUMERIC(18, 6),
    status TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'confirmed', 'failed')),
    tx_hash TEXT,
    error_msg TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_trades_active_buy
ON trades (gift_ref)
WHERE side = 'buy' AND status IN ('pending', 'sent', 'confirmed');

CREATE TABLE IF NOT EXISTS balance_snapshots (
    id SERIAL PRIMARY KEY,
    ton_balance NUMERIC(18, 6),
    see_tg_balance NUMERIC(18, 6),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS limits (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS secrets_store (
    key TEXT PRIMARY KEY,
    encrypted_value TEXT NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS blacklist_collections (
    slug TEXT PRIMARY KEY,
    reason TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS whitelist_collections (
    slug TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS audit_log (
    id SERIAL PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    payload JSONB,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
"""

DEFAULT_LIMITS = {
    "global_enabled": "false",
    "buy_enabled": "true",
    "sell_enabled": "true",
    "market_getgems_enabled": "false",
    "market_portals_enabled": "false",
    "market_mrkt_enabled": "false",
    "market_native_enabled": "false",
    "max_trade_ton": str(settings.DEFAULT_MAX_TRADE_TON),
    "daily_limit_ton": str(settings.DEFAULT_DAILY_LIMIT_TON),
    "cold_reserve_ceiling_ton": "0",
    "profit_multiplier": str(settings.DEFAULT_PROFIT_MULTIPLIER),
    "use_whitelist_only": "false",
}


class Database:
    def __init__(self):
        self.pool: Optional[asyncpg.Pool] = None

    async def connect(self):
        self.pool = await asyncpg.create_pool(settings.DATABASE_URL, min_size=2, max_size=10)
        async with self.pool.acquire() as conn:
            await conn.execute(SCHEMA_SQL)
            for k, v in DEFAULT_LIMITS.items():
                await conn.execute(
                    "INSERT INTO limits (key, value) VALUES ($1, $2) ON CONFLICT (key) DO NOTHING",
                    k,
                    v,
                )
        logger.info("PostgreSQL подключен и миграции применены.")

    async def close(self):
        if self.pool:
            await self.pool.close()

    async def get_limits(self) -> Dict[str, str]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT key, value FROM limits")
            return {r["key"]: r["value"] for r in rows}

    async def set_limit(self, key: str, value: str, actor: str):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO limits (key, value, updated_at)
                VALUES ($1, $2, NOW())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                """,
                key,
                str(value),
            )
        await self.audit(actor, "set_limit", {"key": key, "value": str(value)})

    async def set_secret(self, key: str, encrypted_value: str, actor: str):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO secrets_store (key, encrypted_value, updated_at)
                VALUES ($1, $2, NOW())
                ON CONFLICT (key) DO UPDATE SET encrypted_value = EXCLUDED.encrypted_value, updated_at = NOW()
                """,
                key,
                encrypted_value,
            )
        await self.audit(actor, "set_secret", {"key": key})

    async def get_secret(self, key: str) -> Optional[str]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT encrypted_value FROM secrets_store WHERE key = $1", key)
            return row["encrypted_value"] if row else None

    async def audit(self, actor: str, action: str, payload: Dict[str, Any]):
        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO audit_log (actor, action, payload) VALUES ($1, $2, $3::jsonb)",
                actor,
                action,
                json.dumps(payload, default=str),
            )

    async def try_lock_buy_trade(self, gift_ref: str, market: str, price_ton: float, target_sell_ton: float) -> Optional[int]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO trades (gift_ref, market, side, price_ton, target_sell_ton, status)
                VALUES ($1, $2, 'buy', $3, $4, 'pending')
                ON CONFLICT (gift_ref) WHERE side = 'buy' AND status IN ('pending', 'sent', 'confirmed')
                DO NOTHING
                RETURNING id
                """,
                gift_ref,
                market,
                price_ton,
                target_sell_ton,
            )
            return row["id"] if row else None

    async def create_sell_trade(self, gift_ref: str, market: str, price_ton: float) -> int:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO trades (gift_ref, market, side, price_ton, status)
                VALUES ($1, $2, 'sell', $3, 'pending')
                RETURNING id
                """,
                gift_ref,
                market,
                price_ton,
            )
            return row["id"]

    async def update_trade(self, trade_id: int, status: str, tx_hash: Optional[str] = None, error_msg: Optional[str] = None):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE trades
                SET status = $2,
                    tx_hash = COALESCE($3, tx_hash),
                    error_msg = COALESCE($4, error_msg),
                    updated_at = NOW()
                WHERE id = $1
                """,
                trade_id,
                status,
                tx_hash,
                error_msg,
            )

    async def get_daily_spent_ton(self) -> float:
        async with self.pool.acquire() as conn:
            val = await conn.fetchval(
                """
                SELECT COALESCE(SUM(price_ton), 0)
                FROM trades
                WHERE side = 'buy'
                  AND status IN ('pending', 'sent', 'confirmed')
                  AND created_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC')
                """
            )
            return float(val or 0.0)

    async def is_collection_allowed(self, slug: str, use_whitelist_only: bool) -> bool:
        async with self.pool.acquire() as conn:
            in_black = await conn.fetchval("SELECT 1 FROM blacklist_collections WHERE slug = $1", slug)
            if in_black:
                return False
            if use_whitelist_only:
                in_white = await conn.fetchval("SELECT 1 FROM whitelist_collections WHERE slug = $1", slug)
                return bool(in_white)
            return True

    async def get_recent_trades(self, limit: int = 15) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM trades ORDER BY created_at DESC LIMIT $1", limit
            )
            return [dict(r) for r in rows]


db = Database()
