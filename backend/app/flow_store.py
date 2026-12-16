from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .schemas import Trade


class FlowStore:
    """Store observed Binance aggregate trades in Postgres or local SQLite."""

    def __init__(self) -> None:
        self.database_url = os.getenv("DATABASE_URL", "").strip() or None
        self.storage = "postgres" if self.database_url else "sqlite"
        default_path = Path(__file__).resolve().parents[1] / "data" / "flow.sqlite3"
        self.path = Path(os.getenv("FLOW_DB_PATH", str(default_path))).expanduser()
        self.retention_hours = max(1, int(os.getenv("FLOW_RETENTION_HOURS", "1")))
        self.aggregate_retention_days = max(7, int(os.getenv("FLOW_AGG_RETENTION_DAYS", "30")))
        configured_durable = os.getenv("FLOW_STORAGE_DURABLE", "false").lower() in {"1", "true", "yes"}
        self.sqlite_durable = configured_durable
        self.durable = self.storage == "postgres" or configured_durable
        self.pg_connection: Any = None
        self.db_lock = threading.Lock()
        self.queue: asyncio.Queue[tuple[str, Trade, int]] = asyncio.Queue(maxsize=20_000)
        self.dropped = 0
        self.saved = 0
        self.last_prune = time.monotonic()

    def use_sqlite_fallback(self) -> None:
        """Keep market feeds available when the optional Postgres store is down."""
        if self.pg_connection is not None:
            try:
                self.pg_connection.close()
            except Exception:
                pass
        self.pg_connection = None
        self.storage = "sqlite"
        self.durable = self.sqlite_durable

    def initialize(self) -> None:
        if self.storage == "postgres":
            import psycopg

            self.pg_connection = psycopg.connect(
                self.database_url,
                connect_timeout=10,
                sslmode="require",
                autocommit=True,
                prepare_threshold=None,
            )
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS flow_trades (
                        symbol TEXT NOT NULL,
                        trade_id BIGINT NOT NULL,
                        event_time_ms BIGINT NOT NULL,
                        price DOUBLE PRECISION NOT NULL,
                        quantity DOUBLE PRECISION NOT NULL,
                        side TEXT NOT NULL CHECK(side IN ('buy', 'sell')),
                        received_time_ms BIGINT NOT NULL,
                        PRIMARY KEY (symbol, trade_id)
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_flow_trades_symbol_time ON flow_trades(symbol, event_time_ms DESC)")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS flow_minute_bars (
                        symbol TEXT NOT NULL,
                        bucket_time_ms BIGINT NOT NULL,
                        trade_count BIGINT NOT NULL,
                        buy_quantity DOUBLE PRECISION NOT NULL,
                        sell_quantity DOUBLE PRECISION NOT NULL,
                        buy_notional DOUBLE PRECISION NOT NULL,
                        sell_notional DOUBLE PRECISION NOT NULL,
                        open_price DOUBLE PRECISION NOT NULL,
                        open_time_ms BIGINT NOT NULL,
                        open_trade_id BIGINT NOT NULL,
                        high_price DOUBLE PRECISION NOT NULL,
                        low_price DOUBLE PRECISION NOT NULL,
                        close_price DOUBLE PRECISION NOT NULL,
                        close_time_ms BIGINT NOT NULL,
                        close_trade_id BIGINT NOT NULL,
                        PRIMARY KEY (symbol, bucket_time_ms)
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_flow_minute_bars_symbol_time ON flow_minute_bars(symbol, bucket_time_ms DESC)")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS tradfi_price_samples (
                        symbol TEXT NOT NULL,
                        sample_time_ms BIGINT NOT NULL,
                        price DOUBLE PRECISION NOT NULL,
                        category TEXT NOT NULL,
                        PRIMARY KEY (symbol, sample_time_ms)
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_tradfi_price_samples_time ON tradfi_price_samples(sample_time_ms DESC)")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS strategy_signals (
                        market TEXT NOT NULL, symbol TEXT NOT NULL, interval TEXT NOT NULL,
                        strategy TEXT NOT NULL, signal_time_ms BIGINT NOT NULL, session_key TEXT NOT NULL,
                        direction TEXT NOT NULL, price DOUBLE PRECISION NOT NULL, payload JSONB NOT NULL,
                        PRIMARY KEY (market, symbol, interval, strategy, signal_time_ms)
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_strategy_signals_session ON strategy_signals(session_key, signal_time_ms DESC)")
                cursor.execute("CREATE TABLE IF NOT EXISTS signal_alert_preferences (owner TEXT PRIMARY KEY, assets JSONB NOT NULL, strategies JSONB NOT NULL, enabled BOOLEAN NOT NULL, updated_ms BIGINT NOT NULL)")
                cursor.execute("CREATE TABLE IF NOT EXISTS signal_push_subscriptions (owner TEXT NOT NULL, endpoint TEXT NOT NULL, subscription JSONB NOT NULL, updated_ms BIGINT NOT NULL, PRIMARY KEY(owner, endpoint))")
                cursor.execute("CREATE TABLE IF NOT EXISTS signal_alert_events (owner TEXT NOT NULL, signal_key TEXT NOT NULL, signal_time_ms BIGINT NOT NULL, payload JSONB NOT NULL, PRIMARY KEY(owner, signal_key))")
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_signal_alert_events_owner_time ON signal_alert_events(owner, signal_time_ms DESC)")
                cursor.execute("""
                    CREATE OR REPLACE FUNCTION nexus_update_flow_minute_bar() RETURNS trigger AS $$
                    BEGIN
                        INSERT INTO flow_minute_bars (
                            symbol, bucket_time_ms, trade_count, buy_quantity, sell_quantity,
                            buy_notional, sell_notional, open_price, open_time_ms, open_trade_id,
                            high_price, low_price, close_price, close_time_ms, close_trade_id
                        ) VALUES (
                            NEW.symbol, (NEW.event_time_ms / 60000) * 60000, 1,
                            CASE WHEN NEW.side = 'buy' THEN NEW.quantity ELSE 0 END,
                            CASE WHEN NEW.side = 'sell' THEN NEW.quantity ELSE 0 END,
                            CASE WHEN NEW.side = 'buy' THEN NEW.price * NEW.quantity ELSE 0 END,
                            CASE WHEN NEW.side = 'sell' THEN NEW.price * NEW.quantity ELSE 0 END,
                            NEW.price, NEW.event_time_ms, NEW.trade_id, NEW.price, NEW.price,
                            NEW.price, NEW.event_time_ms, NEW.trade_id
                        ) ON CONFLICT (symbol, bucket_time_ms) DO UPDATE SET
                            trade_count = flow_minute_bars.trade_count + 1,
                            buy_quantity = flow_minute_bars.buy_quantity + EXCLUDED.buy_quantity,
                            sell_quantity = flow_minute_bars.sell_quantity + EXCLUDED.sell_quantity,
                            buy_notional = flow_minute_bars.buy_notional + EXCLUDED.buy_notional,
                            sell_notional = flow_minute_bars.sell_notional + EXCLUDED.sell_notional,
                            open_price = CASE WHEN (EXCLUDED.open_time_ms, EXCLUDED.open_trade_id) < (flow_minute_bars.open_time_ms, flow_minute_bars.open_trade_id) THEN EXCLUDED.open_price ELSE flow_minute_bars.open_price END,
                            open_time_ms = LEAST(flow_minute_bars.open_time_ms, EXCLUDED.open_time_ms),
                            open_trade_id = CASE WHEN (EXCLUDED.open_time_ms, EXCLUDED.open_trade_id) < (flow_minute_bars.open_time_ms, flow_minute_bars.open_trade_id) THEN EXCLUDED.open_trade_id ELSE flow_minute_bars.open_trade_id END,
                            high_price = GREATEST(flow_minute_bars.high_price, EXCLUDED.high_price),
                            low_price = LEAST(flow_minute_bars.low_price, EXCLUDED.low_price),
                            close_price = CASE WHEN (EXCLUDED.close_time_ms, EXCLUDED.close_trade_id) > (flow_minute_bars.close_time_ms, flow_minute_bars.close_trade_id) THEN EXCLUDED.close_price ELSE flow_minute_bars.close_price END,
                            close_time_ms = GREATEST(flow_minute_bars.close_time_ms, EXCLUDED.close_time_ms),
                            close_trade_id = CASE WHEN (EXCLUDED.close_time_ms, EXCLUDED.close_trade_id) > (flow_minute_bars.close_time_ms, flow_minute_bars.close_trade_id) THEN EXCLUDED.close_trade_id ELSE flow_minute_bars.close_trade_id END;
                        RETURN NEW;
                    END;
                    $$ LANGUAGE plpgsql
                """)
                cursor.execute("DROP TRIGGER IF EXISTS trg_flow_trade_minute_bar ON flow_trades")
                cursor.execute("CREATE TRIGGER trg_flow_trade_minute_bar AFTER INSERT ON flow_trades FOR EACH ROW EXECUTE FUNCTION nexus_update_flow_minute_bar()")
            self.prune()
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=10) as connection:
            connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS flow_trades (
                    symbol TEXT NOT NULL,
                    trade_id INTEGER NOT NULL,
                    event_time_ms INTEGER NOT NULL,
                    price REAL NOT NULL,
                    quantity REAL NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('buy', 'sell')),
                    received_time_ms INTEGER NOT NULL,
                    PRIMARY KEY (symbol, trade_id)
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS idx_flow_trades_symbol_time ON flow_trades(symbol, event_time_ms DESC)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS flow_minute_bars (
                    symbol TEXT NOT NULL,
                    bucket_time_ms INTEGER NOT NULL,
                    trade_count INTEGER NOT NULL,
                    buy_quantity REAL NOT NULL,
                    sell_quantity REAL NOT NULL,
                    buy_notional REAL NOT NULL,
                    sell_notional REAL NOT NULL,
                    open_price REAL NOT NULL,
                    open_time_ms INTEGER NOT NULL,
                    open_trade_id INTEGER NOT NULL,
                    high_price REAL NOT NULL,
                    low_price REAL NOT NULL,
                    close_price REAL NOT NULL,
                    close_time_ms INTEGER NOT NULL,
                    close_trade_id INTEGER NOT NULL,
                    PRIMARY KEY (symbol, bucket_time_ms)
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS idx_flow_minute_bars_symbol_time ON flow_minute_bars(symbol, bucket_time_ms DESC)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS tradfi_price_samples (
                    symbol TEXT NOT NULL,
                    sample_time_ms INTEGER NOT NULL,
                    price REAL NOT NULL,
                    category TEXT NOT NULL,
                    PRIMARY KEY (symbol, sample_time_ms)
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS idx_tradfi_price_samples_time ON tradfi_price_samples(sample_time_ms DESC)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS strategy_signals (
                    market TEXT NOT NULL, symbol TEXT NOT NULL, interval TEXT NOT NULL,
                    strategy TEXT NOT NULL, signal_time_ms INTEGER NOT NULL, session_key TEXT NOT NULL,
                    direction TEXT NOT NULL, price REAL NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY (market, symbol, interval, strategy, signal_time_ms)
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS idx_strategy_signals_session ON strategy_signals(session_key, signal_time_ms DESC)")
            connection.execute("CREATE TABLE IF NOT EXISTS signal_alert_preferences (owner TEXT PRIMARY KEY, assets TEXT NOT NULL, strategies TEXT NOT NULL, enabled INTEGER NOT NULL, updated_ms INTEGER NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS signal_push_subscriptions (owner TEXT NOT NULL, endpoint TEXT NOT NULL, subscription TEXT NOT NULL, updated_ms INTEGER NOT NULL, PRIMARY KEY(owner, endpoint))")
            connection.execute("CREATE TABLE IF NOT EXISTS signal_alert_events (owner TEXT NOT NULL, signal_key TEXT NOT NULL, signal_time_ms INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(owner, signal_key))")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_signal_alert_events_owner_time ON signal_alert_events(owner, signal_time_ms DESC)")
            connection.execute("DROP TRIGGER IF EXISTS trg_flow_trade_minute_bar")
            connection.execute("""
                CREATE TRIGGER trg_flow_trade_minute_bar AFTER INSERT ON flow_trades BEGIN
                    INSERT INTO flow_minute_bars (
                        symbol, bucket_time_ms, trade_count, buy_quantity, sell_quantity,
                        buy_notional, sell_notional, open_price, open_time_ms, open_trade_id,
                        high_price, low_price, close_price, close_time_ms, close_trade_id
                    ) VALUES (
                        NEW.symbol, (NEW.event_time_ms / 60000) * 60000, 1,
                        CASE WHEN NEW.side = 'buy' THEN NEW.quantity ELSE 0 END,
                        CASE WHEN NEW.side = 'sell' THEN NEW.quantity ELSE 0 END,
                        CASE WHEN NEW.side = 'buy' THEN NEW.price * NEW.quantity ELSE 0 END,
                        CASE WHEN NEW.side = 'sell' THEN NEW.price * NEW.quantity ELSE 0 END,
                        NEW.price, NEW.event_time_ms, NEW.trade_id, NEW.price, NEW.price,
                        NEW.price, NEW.event_time_ms, NEW.trade_id
                    ) ON CONFLICT(symbol, bucket_time_ms) DO UPDATE SET
                        trade_count = trade_count + 1,
                        buy_quantity = buy_quantity + excluded.buy_quantity,
                        sell_quantity = sell_quantity + excluded.sell_quantity,
                        buy_notional = buy_notional + excluded.buy_notional,
                        sell_notional = sell_notional + excluded.sell_notional,
                        open_price = CASE WHEN (excluded.open_time_ms, excluded.open_trade_id) < (open_time_ms, open_trade_id) THEN excluded.open_price ELSE open_price END,
                        open_time_ms = min(open_time_ms, excluded.open_time_ms),
                        open_trade_id = CASE WHEN (excluded.open_time_ms, excluded.open_trade_id) < (open_time_ms, open_trade_id) THEN excluded.open_trade_id ELSE open_trade_id END,
                        high_price = max(high_price, excluded.high_price),
                        low_price = min(low_price, excluded.low_price),
                        close_price = CASE WHEN (excluded.close_time_ms, excluded.close_trade_id) > (close_time_ms, close_trade_id) THEN excluded.close_price ELSE close_price END,
                        close_time_ms = max(close_time_ms, excluded.close_time_ms),
                        close_trade_id = CASE WHEN (excluded.close_time_ms, excluded.close_trade_id) > (close_time_ms, close_trade_id) THEN excluded.close_trade_id ELSE close_trade_id END;
                END
            """)
            cutoff = int(time.time() * 1000) - self.retention_hours * 3_600_000
            connection.execute("DELETE FROM flow_trades WHERE event_time_ms < ?", (cutoff,))
            aggregate_cutoff = int(time.time() * 1000) - self.aggregate_retention_days * 86_400_000
            connection.execute("DELETE FROM flow_minute_bars WHERE bucket_time_ms < ?", (aggregate_cutoff,))
            connection.execute("DELETE FROM tradfi_price_samples WHERE sample_time_ms < ?", (int(time.time() * 1000) - 7 * 86_400_000,))
            connection.execute("DELETE FROM strategy_signals WHERE signal_time_ms < ?", (int(time.time() * 1000) - 90 * 86_400_000,))
            connection.execute("PRAGMA incremental_vacuum(10000)")
            connection.commit()

    def prune(self) -> None:
        cutoff = int(time.time() * 1000) - self.retention_hours * 3_600_000
        aggregate_cutoff = int(time.time() * 1000) - self.aggregate_retention_days * 86_400_000
        tradfi_cutoff = int(time.time() * 1000) - 7 * 86_400_000
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("DELETE FROM flow_trades WHERE event_time_ms < %s", (cutoff,))
                cursor.execute("DELETE FROM flow_minute_bars WHERE bucket_time_ms < %s", (aggregate_cutoff,))
                cursor.execute("DELETE FROM tradfi_price_samples WHERE sample_time_ms < %s", (tradfi_cutoff,))
                cursor.execute("DELETE FROM strategy_signals WHERE signal_time_ms < %s", (int(time.time() * 1000) - 90 * 86_400_000,))
            return
        with sqlite3.connect(self.path, timeout=10) as connection:
            connection.execute("DELETE FROM flow_trades WHERE event_time_ms < ?", (cutoff,))
            connection.execute("DELETE FROM flow_minute_bars WHERE bucket_time_ms < ?", (aggregate_cutoff,))
            connection.execute("DELETE FROM tradfi_price_samples WHERE sample_time_ms < ?", (tradfi_cutoff,))
            connection.execute("PRAGMA incremental_vacuum(10000)")
            connection.commit()

    def save_tradfi_price_samples(self, samples: list[tuple[str, int, float, str]]) -> None:
        if not samples:
            return
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO tradfi_price_samples(symbol, sample_time_ms, price, category) VALUES (%s, %s, %s, %s) ON CONFLICT (symbol, sample_time_ms) DO UPDATE SET price = EXCLUDED.price, category = EXCLUDED.category",
                    samples,
                )
            return
        with sqlite3.connect(self.path, timeout=10) as connection:
            connection.executemany(
                "INSERT INTO tradfi_price_samples(symbol, sample_time_ms, price, category) VALUES (?, ?, ?, ?) ON CONFLICT(symbol, sample_time_ms) DO UPDATE SET price = excluded.price, category = excluded.category",
                samples,
            )
            connection.commit()

    def save_strategy_signals(self, rows: list[tuple[str, str, str, str, int, str, str, float, str]]) -> None:
        if not rows:
            return
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO strategy_signals(market, symbol, interval, strategy, signal_time_ms, session_key, direction, price, payload) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb) ON CONFLICT DO NOTHING",
                    rows,
                )
            return
        with sqlite3.connect(self.path, timeout=10) as connection:
            connection.executemany(
                "INSERT OR IGNORE INTO strategy_signals(market, symbol, interval, strategy, signal_time_ms, session_key, direction, price, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            connection.commit()

    def strategy_signal_history(self, session_key: str | None = None, market: str | None = None, symbol: str | None = None, strategy: str | None = None, limit: int = 500, interval: str | None = None, start_time_ms: int | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (("session_key", session_key), ("market", market), ("symbol", symbol), ("strategy", strategy), ("interval", interval)):
            if value:
                clauses.append(f"{column} = {'%s' if self.storage == 'postgres' else '?'}")
                params.append(value)
        if start_time_ms is not None:
            clauses.append(f"signal_time_ms >= {'%s' if self.storage == 'postgres' else '?'}")
            params.append(start_time_ms)
        query = "SELECT market, symbol, interval, strategy, signal_time_ms, session_key, direction, price, payload FROM strategy_signals"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += f" ORDER BY signal_time_ms DESC LIMIT {'%s' if self.storage == 'postgres' else '?'}"
        params.append(limit)
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute(query, tuple(params))
                rows = cursor.fetchall()
        else:
            if not self.path.exists():
                return []
            with sqlite3.connect(self.path, timeout=5) as connection:
                rows = connection.execute(query, tuple(params)).fetchall()
        result = []
        for market_value, symbol_value, interval_value, strategy_value, time_ms, session, direction, price, payload in rows:
            details = json.loads(payload) if isinstance(payload, str) else payload
            result.append({"market": market_value, "symbol": symbol_value, "interval": interval_value, "strategy": strategy_value, "time": int(time_ms), "session": session, "direction": direction, "price": float(price), "details": details})
        return result

    def save_signal_alert_preferences(self, owner: str, assets: list[str], strategies: list[str], enabled: bool) -> None:
        now_ms = int(time.time() * 1000)
        assets_json, strategies_json = json.dumps(assets), json.dumps(strategies)
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("INSERT INTO signal_alert_preferences(owner, assets, strategies, enabled, updated_ms) VALUES (%s, %s::jsonb, %s::jsonb, %s, %s) ON CONFLICT(owner) DO UPDATE SET assets=EXCLUDED.assets, strategies=EXCLUDED.strategies, enabled=EXCLUDED.enabled, updated_ms=EXCLUDED.updated_ms", (owner, assets_json, strategies_json, enabled, now_ms))
            return
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute("INSERT INTO signal_alert_preferences(owner, assets, strategies, enabled, updated_ms) VALUES (?, ?, ?, ?, ?) ON CONFLICT(owner) DO UPDATE SET assets=excluded.assets, strategies=excluded.strategies, enabled=excluded.enabled, updated_ms=excluded.updated_ms", (owner, assets_json, strategies_json, int(enabled), now_ms))
            connection.commit()

    def signal_alert_preferences(self, owner: str | None = None) -> list[dict[str, Any]]:
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                if owner:
                    cursor.execute("SELECT owner, assets, strategies, enabled, updated_ms FROM signal_alert_preferences WHERE owner=%s", (owner,))
                else:
                    cursor.execute("SELECT owner, assets, strategies, enabled, updated_ms FROM signal_alert_preferences WHERE enabled=TRUE")
                rows = cursor.fetchall()
        else:
            if not self.path.exists():
                return []
            with sqlite3.connect(self.path, timeout=5) as connection:
                if owner:
                    rows = connection.execute("SELECT owner, assets, strategies, enabled, updated_ms FROM signal_alert_preferences WHERE owner=?", (owner,)).fetchall()
                else:
                    rows = connection.execute("SELECT owner, assets, strategies, enabled, updated_ms FROM signal_alert_preferences WHERE enabled=1").fetchall()
        return [{"owner": row[0], "assets": json.loads(row[1]) if isinstance(row[1], str) else row[1], "strategies": json.loads(row[2]) if isinstance(row[2], str) else row[2], "enabled": bool(row[3]), "updatedAt": int(row[4])} for row in rows]

    def save_signal_push_subscription(self, owner: str, subscription: dict[str, Any]) -> None:
        endpoint = str(subscription["endpoint"])
        payload, now_ms = json.dumps(subscription, separators=(",", ":")), int(time.time() * 1000)
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("INSERT INTO signal_push_subscriptions(owner, endpoint, subscription, updated_ms) VALUES (%s, %s, %s::jsonb, %s) ON CONFLICT(owner, endpoint) DO UPDATE SET subscription=EXCLUDED.subscription, updated_ms=EXCLUDED.updated_ms", (owner, endpoint, payload, now_ms))
            return
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute("INSERT INTO signal_push_subscriptions(owner, endpoint, subscription, updated_ms) VALUES (?, ?, ?, ?) ON CONFLICT(owner, endpoint) DO UPDATE SET subscription=excluded.subscription, updated_ms=excluded.updated_ms", (owner, endpoint, payload, now_ms))
            connection.commit()

    def signal_push_subscriptions(self, owner: str | None = None) -> list[dict[str, Any]]:
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("SELECT owner, endpoint, subscription FROM signal_push_subscriptions WHERE owner=%s" if owner else "SELECT owner, endpoint, subscription FROM signal_push_subscriptions", (owner,) if owner else ())
                rows = cursor.fetchall()
        else:
            if not self.path.exists():
                return []
            with sqlite3.connect(self.path, timeout=5) as connection:
                rows = connection.execute("SELECT owner, endpoint, subscription FROM signal_push_subscriptions WHERE owner=?" if owner else "SELECT owner, endpoint, subscription FROM signal_push_subscriptions", (owner,) if owner else ()).fetchall()
        return [{"owner": row[0], "endpoint": row[1], "subscription": json.loads(row[2]) if isinstance(row[2], str) else row[2]} for row in rows]

    def delete_signal_push_subscription(self, owner: str, endpoint: str) -> None:
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("DELETE FROM signal_push_subscriptions WHERE owner=%s AND endpoint=%s", (owner, endpoint))
            return
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute("DELETE FROM signal_push_subscriptions WHERE owner=? AND endpoint=?", (owner, endpoint))
            connection.commit()

    def save_signal_alert_event(self, owner: str, signal_key: str, signal_time_ms: int, payload: dict[str, Any]) -> bool:
        encoded = json.dumps(payload, separators=(",", ":"))
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("INSERT INTO signal_alert_events(owner, signal_key, signal_time_ms, payload) VALUES (%s, %s, %s, %s::jsonb) ON CONFLICT DO NOTHING RETURNING signal_key", (owner, signal_key, signal_time_ms, encoded))
                return cursor.fetchone() is not None
        with sqlite3.connect(self.path, timeout=5) as connection:
            cursor = connection.execute("INSERT OR IGNORE INTO signal_alert_events(owner, signal_key, signal_time_ms, payload) VALUES (?, ?, ?, ?)", (owner, signal_key, signal_time_ms, encoded))
            connection.commit()
            return cursor.rowcount > 0

    def signal_alert_history(self, owner: str, limit: int = 50) -> list[dict[str, Any]]:
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("SELECT payload FROM signal_alert_events WHERE owner=%s ORDER BY signal_time_ms DESC LIMIT %s", (owner, limit))
                rows = cursor.fetchall()
        else:
            if not self.path.exists():
                return []
            with sqlite3.connect(self.path, timeout=5) as connection:
                rows = connection.execute("SELECT payload FROM signal_alert_events WHERE owner=? ORDER BY signal_time_ms DESC LIMIT ?", (owner, limit)).fetchall()
        return [json.loads(row[0]) if isinstance(row[0], str) else row[0] for row in rows]

    def tradfi_price_history(self, symbols: list[str], start_ms: int) -> dict[str, list[dict[str, Any]]]:
        if not symbols:
            return {}
        placeholders = ",".join(["%s"] * len(symbols)) if self.storage == "postgres" else ",".join(["?"] * len(symbols))
        query = f"SELECT symbol, sample_time_ms, price, category FROM tradfi_price_samples WHERE symbol IN ({placeholders}) AND sample_time_ms >= %s ORDER BY sample_time_ms ASC" if self.storage == "postgres" else f"SELECT symbol, sample_time_ms, price, category FROM tradfi_price_samples WHERE symbol IN ({placeholders}) AND sample_time_ms >= ? ORDER BY sample_time_ms ASC"
        params = (*symbols, start_ms)
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute(query, params)
                rows = cursor.fetchall()
        else:
            if not self.path.exists():
                return {}
            with sqlite3.connect(self.path, timeout=5) as connection:
                rows = connection.execute(query, params).fetchall()
        history: dict[str, list[dict[str, Any]]] = {}
        for symbol, sample_time_ms, price, category in rows:
            history.setdefault(str(symbol), []).append({"time": int(sample_time_ms), "price": float(price), "category": str(category)})
        return history

    def enqueue(self, symbol: str, trade: Trade, received_time_ms: int) -> bool:
        try:
            self.queue.put_nowait((symbol, trade, received_time_ms))
            return True
        except asyncio.QueueFull:
            self.dropped += 1
            return False

    def _insert_batch(self, batch: list[tuple[str, Trade, int]]) -> int:
        values = [(symbol, trade.id, trade.time, trade.price, trade.quantity, trade.side, received) for symbol, trade, received in batch]
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO flow_trades(symbol, trade_id, event_time_ms, price, quantity, side, received_time_ms) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (symbol, trade_id) DO NOTHING",
                    values,
                )
                return cursor.rowcount
        with sqlite3.connect(self.path, timeout=10) as connection:
            before = connection.total_changes
            connection.executemany(
                "INSERT OR IGNORE INTO flow_trades(symbol, trade_id, event_time_ms, price, quantity, side, received_time_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            connection.commit()
            return connection.total_changes - before

    async def writer(self) -> None:
        while True:
            first = await self.queue.get()
            batch = [first]
            deadline = asyncio.get_running_loop().time() + 0.25
            while len(batch) < 1000:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(self.queue.get(), timeout=remaining))
                except asyncio.TimeoutError:
                    break
            try:
                self.saved += await asyncio.to_thread(self._insert_batch, batch)
                if time.monotonic() - self.last_prune >= 15 * 60:
                    await asyncio.to_thread(self.prune)
                    self.last_prune = time.monotonic()
            except Exception:
                self.dropped += len(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()

    def recent(self, symbol: str, limit: int) -> list[Trade]:
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT trade_id, event_time_ms, price, quantity, side FROM flow_trades WHERE symbol = %s ORDER BY event_time_ms DESC, trade_id DESC LIMIT %s",
                    (symbol, limit),
                )
                rows = cursor.fetchall()
            return [Trade(id=row[0], time=row[1], price=row[2], quantity=row[3], side=row[4]) for row in rows]
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as connection:
            rows = connection.execute(
                "SELECT trade_id, event_time_ms, price, quantity, side FROM flow_trades WHERE symbol = ? ORDER BY event_time_ms DESC, trade_id DESC LIMIT ?",
                (symbol, limit),
            ).fetchall()
        return [Trade(id=row[0], time=row[1], price=row[2], quantity=row[3], side=row[4]) for row in rows]

    def summary(self, symbol: str) -> dict[str, Any]:
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*), MIN(event_time_ms), MAX(event_time_ms) FROM flow_trades WHERE symbol = %s", (symbol,))
                row = cursor.fetchone()
                cursor.execute("SELECT pg_database_size(current_database())")
                storage_bytes = cursor.fetchone()[0]
                cursor.execute("SELECT COUNT(*), MIN(bucket_time_ms), MAX(bucket_time_ms) FROM flow_minute_bars WHERE symbol = %s", (symbol,))
                bars = cursor.fetchone()
            return {"storedTrades": int(row[0]), "oldestTradeTime": row[1], "newestTradeTime": row[2], "storedFlowBars": int(bars[0]), "oldestFlowBarTime": bars[1], "newestFlowBarTime": bars[2], "storageBytes": storage_bytes}
        if not self.path.exists():
            return {"storedTrades": 0, "oldestTradeTime": None, "newestTradeTime": None, "storageBytes": 0}
        with sqlite3.connect(self.path, timeout=5) as connection:
            row = connection.execute(
                "SELECT COUNT(*), MIN(event_time_ms), MAX(event_time_ms) FROM flow_trades WHERE symbol = ?",
                (symbol,),
            ).fetchone()
            bars = connection.execute("SELECT COUNT(*), MIN(bucket_time_ms), MAX(bucket_time_ms) FROM flow_minute_bars WHERE symbol = ?", (symbol,)).fetchone()
        storage_bytes = sum(candidate.stat().st_size for candidate in (self.path, Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")) if candidate.exists())
        return {"storedTrades": int(row[0]), "oldestTradeTime": row[1], "newestTradeTime": row[2], "storedFlowBars": int(bars[0]), "oldestFlowBarTime": bars[1], "newestFlowBarTime": bars[2], "storageBytes": storage_bytes}

    def flow_history(self, symbol: str, start_ms: int, end_ms: int, interval_minutes: int) -> list[dict[str, Any]]:
        bucket_ms = interval_minutes * 60_000
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT bucket_time_ms, trade_count, buy_quantity, sell_quantity, buy_notional, sell_notional, open_price, high_price, low_price, close_price FROM flow_minute_bars WHERE symbol = %s AND bucket_time_ms >= %s AND bucket_time_ms < %s ORDER BY bucket_time_ms ASC",
                    (symbol, start_ms, end_ms),
                )
                rows = cursor.fetchall()
        else:
            if not self.path.exists():
                return []
            with sqlite3.connect(self.path, timeout=5) as connection:
                rows = connection.execute(
                    "SELECT bucket_time_ms, trade_count, buy_quantity, sell_quantity, buy_notional, sell_notional, open_price, high_price, low_price, close_price FROM flow_minute_bars WHERE symbol = ? AND bucket_time_ms >= ? AND bucket_time_ms < ? ORDER BY bucket_time_ms ASC",
                    (symbol, start_ms, end_ms),
                ).fetchall()
        grouped: dict[int, dict[str, Any]] = {}
        for row in rows:
            bucket = (int(row[0]) // bucket_ms) * bucket_ms
            current = grouped.get(bucket)
            if current is None:
                grouped[bucket] = {
                    "time": bucket // 1000, "tradeCount": int(row[1]),
                    "buyQuantity": float(row[2]), "sellQuantity": float(row[3]),
                    "buyNotional": float(row[4]), "sellNotional": float(row[5]),
                    "open": float(row[6]), "high": float(row[7]),
                    "low": float(row[8]), "close": float(row[9]),
                }
            else:
                current["tradeCount"] += int(row[1])
                current["buyQuantity"] += float(row[2])
                current["sellQuantity"] += float(row[3])
                current["buyNotional"] += float(row[4])
                current["sellNotional"] += float(row[5])
                current["high"] = max(current["high"], float(row[7]))
                current["low"] = min(current["low"], float(row[8]))
                current["close"] = float(row[9])
        return list(grouped.values())

    def scanner_flow(self, start_ms: int, end_ms: int) -> dict[str, list[dict[str, Any]]]:
        """Return observed Binance flow grouped into 15-minute buckets for all assets."""
        bucket_ms = 15 * 60_000
        if self.storage == "postgres":
            with self.db_lock, self.pg_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT symbol, (bucket_time_ms / %s) * %s AS bucket_time_ms, "
                    "SUM(trade_count), SUM(buy_notional), SUM(sell_notional) "
                    "FROM flow_minute_bars WHERE bucket_time_ms >= %s AND bucket_time_ms < %s "
                    "GROUP BY 1, 2 ORDER BY 1, 2",
                    (bucket_ms, bucket_ms, start_ms, end_ms),
                )
                rows = cursor.fetchall()
        else:
            if not self.path.exists():
                return {}
            with sqlite3.connect(self.path, timeout=5) as connection:
                rows = connection.execute(
                    "SELECT symbol, (bucket_time_ms / ?) * ? AS bucket_time_ms, "
                    "SUM(trade_count), SUM(buy_notional), SUM(sell_notional) "
                    "FROM flow_minute_bars WHERE bucket_time_ms >= ? AND bucket_time_ms < ? "
                    "GROUP BY 1, 2 ORDER BY 1, 2",
                    (bucket_ms, bucket_ms, start_ms, end_ms),
                ).fetchall()
        result: dict[str, list[dict[str, Any]]] = {}
        for symbol, bucket, count, buy, sell in rows:
            result.setdefault(str(symbol), []).append({
                "time": int(bucket), "tradeCount": int(count),
                "buyNotional": float(buy), "sellNotional": float(sell),
            })
        return result

    def close(self) -> None:
        if self.pg_connection is not None:
            with self.db_lock:
                self.pg_connection.close()

