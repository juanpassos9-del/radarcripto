from __future__ import annotations

import asyncio
import base64
import bisect
import hashlib
import gzip
import json
import logging
import math
import os
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import jwt
import websockets
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pywebpush import WebPushException, webpush

from .schemas import Candle, MarketSnapshot
from .flow_store import FlowStore
from .reversal_engine import build_reversal_signals
from .breakout_engine import build_breakout_signals
from .trend_engine import build_trend_signals
from .vwap_deviation_engine import INTERVAL_MS as VWAP_INTERVAL_MS, build_vwap_deviation_signals
from .volatility import calculate_zones
from .macro_engine import CORRELATION_HISTORY_KEYS, MACRO_ASSETS, build_macro_snapshot


def load_local_backend_settings() -> None:
    """Use the web app's ignored local env file when starting the API by hand."""
    if len(os.getenv("NEXUS_MARKET_TOKEN_SECRET", "")) >= 32 and os.getenv("CORS_ORIGINS"):
        return
    env_file = Path(__file__).resolve().parents[2] / ".env.local"
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            key = key.strip()
            if separator and key in {"NEXUS_MARKET_TOKEN_SECRET", "CORS_ORIGINS"} and not os.getenv(key):
                secret = value.strip().strip("\"'")
                if key == "NEXUS_MARKET_TOKEN_SECRET" and len(secret) < 32:
                    continue
                os.environ[key] = secret
    except OSError:
        return


load_local_backend_settings()

MACRO_CORRELATION_HISTORY_SYMBOLS = tuple(
    symbol for symbol, metadata in MACRO_ASSETS.items()
    if metadata.get("key") in CORRELATION_HISTORY_KEYS
)

HYPERLIQUID_ASSETS: dict[str, dict[str, str]] = {
    "HL:para:2Y": {"coin": "para:2Y", "dex": "para", "category": "rates"},
    "HL:para:10Y": {"coin": "para:10Y", "dex": "para", "category": "rates"},
    "HL:para:30Y": {"coin": "para:30Y", "dex": "para", "category": "rates"},
    "HL:PARA:10Y": {"coin": "para:10Y", "dex": "para", "category": "rates", "name": "Treasury 10Y"},
    "HL:PARA:30Y": {"coin": "para:30Y", "dex": "para", "category": "rates", "name": "Treasury 30Y"},
    "HL:xyz:DRAM": {"coin": "xyz:DRAM", "dex": "xyz", "category": "equity"},
    "HL:xyz:EWZ": {"coin": "xyz:EWZ", "dex": "xyz", "category": "equity"},
    "HL:xyz:SOXL": {"coin": "xyz:SOXL", "dex": "xyz", "category": "equity"},
    "HL:xyz:TLT": {"coin": "xyz:TLT", "dex": "xyz", "category": "bond"},
    "HL:XYZ:AAPL": {"coin": "xyz:AAPL", "dex": "xyz", "category": "stocks"},
    "HL:XYZ:MSFT": {"coin": "xyz:MSFT", "dex": "xyz", "category": "stocks"},
    "HL:XYZ:GOOGL": {"coin": "xyz:GOOGL", "dex": "xyz", "category": "stocks"},
    "HL:XYZ:AMZN": {"coin": "xyz:AMZN", "dex": "xyz", "category": "stocks"},
    "HL:XYZ:META": {"coin": "xyz:META", "dex": "xyz", "category": "stocks"},
    "HL:XYZ:NVDA": {"coin": "xyz:NVDA", "dex": "xyz", "category": "stocks"},
    "HL:XYZ:TSLA": {"coin": "xyz:TSLA", "dex": "xyz", "category": "stocks"},
    "HL:spot:WBRL-USDC": {"coin": "", "dex": "", "category": "fx", "market": "spot"},
}

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("nexus.market")
SPOT_DATA = (os.getenv("BINANCE_SPOT_REST_URL") or "https://data-api.binance.vision").strip().rstrip("/")
SPOT_DATA_FALLBACKS = tuple(dict.fromkeys(
    [SPOT_DATA, *[
        value.strip().rstrip("/")
        for value in os.getenv(
            "BINANCE_SPOT_REST_FALLBACKS",
            "https://api.binance.com,https://api-gcp.binance.com,https://api1.binance.com",
        ).split(",")
        if value.strip()
    ]]
))
SPOT_WS = os.getenv("BINANCE_SPOT_WS_URL", "wss://data-stream.binance.vision/stream")
BINGX_PERP_API = "https://open-api.bingx.com"
HYPERLIQUID_INFO_API = "https://api.hyperliquid.xyz"
HYPERLIQUID_WS_URL = "wss://api.hyperliquid.xyz/ws"
MAX_EXTERNAL_SYMBOLS = 5
SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "ADAUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT",
    "LTCUSDT", "BCHUSDT", "SUIUSDT", "TRXUSDT", "NEARUSDT",
    "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "FILUSDT",
    "UNIUSDT", "ETCUSDT", "ATOMUSDT", "AAVEUSDT", "WIFUSDT",
]
TRADFI_INDEX_SYMBOLS = {
    "NCSIDOWJONES2USD-USDT": "Dow Jones",
    "NCSIDXY2USD-USDT": "DXY · Índice do dólar",
    "NCSIGER2USD-USDT": "GER40 · Alemanha",
    "NCSIKOSPI12USD-USDT": "KOSPI · Coreia do Sul",
    "NCSIKOSPI2USD-USDT": "KR200 · Coreia do Sul",
    "NCSINASDAQ1002USD-USDT": "NASDAQ 100",
    "NCSINIKKEI2252USD-USDT": "Nikkei 225 · Japão",
    "NCSIRUSSELL20002USD-USDT": "Russell 2000",
    "NCSISP5002USD-USDT": "S&P 500",
    "NCSKASX2USD-USDT": "ASX · Austrália",
}
TRADFI_COMMODITY_SYMBOLS = {
    "NCCOALUMINIUM2USD-USDT": "Alumínio",
    "NCCO724COPPER2USD-USDT": "Cobre",
    "NCCOGOLD2USD-USDT": "Ouro",
    "NCCOHEATINGOIL2USD-USDT": "Óleo de aquecimento",
    "NCCOLEAD2USD-USDT": "Chumbo",
    "NCCO7241NATGAS2USD-USDT": "Gás natural",
    "NCCONICKEL2USD-USDT": "Níquel",
    "NCCO1OILBRENT2USD-USDT": "Petróleo Brent",
    "NCCO1OILWTI2USD-USDT": "Petróleo WTI",
    "NCCOPALLADIUM2USD-USDT": "Paládio",
    "NCCOXPT2USD-USDT": "Platina",
    "NCCOXAG2USD-USDT": "Prata",
    "NCCOZINC2USD-USDT": "Zinco",
}
SIGNAL_ALERT_CORE_ASSETS = (
    {"id": "perpetual|BTCUSDT", "market": "perpetual", "symbol": "BTCUSDT", "label": "Bitcoin · BTC", "category": "crypto"},
    {"id": "perpetual|ETHUSDT", "market": "perpetual", "symbol": "ETHUSDT", "label": "Ethereum · ETH", "category": "crypto"},
    {"id": "tradfi|NCCOGOLD2USD-USDT", "market": "tradfi", "symbol": "NCCOGOLD2USD-USDT", "label": "Ouro · Gold", "category": "commodities"},
    {"id": "tradfi|NCSISP5002USD-USDT", "market": "tradfi", "symbol": "NCSISP5002USD-USDT", "label": "S&P 500", "category": "indices"},
    {"id": "tradfi|NCSINASDAQ1002USD-USDT", "market": "tradfi", "symbol": "NCSINASDAQ1002USD-USDT", "label": "NASDAQ 100", "category": "indices"},
)
SIGNAL_ALERT_STRATEGIES = {"reversal", "breakout", "dv", "trend"}
# HIP-3's xyz DEX mixes equities, ETFs, FX and commodities. Keep the Stocks tab
# restricted to listed company/share instruments instead of exposing the full DEX.
HYPERLIQUID_STOCK_TICKERS = set("""TSLA NVDA HOOD INTC PLTR COIN META AAPL MSFT ORCL GOOGL AMZN AMD MU SNDK MSTR CRCL NFLX COST LLY SKHX TSM RIVN BABA SMSN USAR CRWV GME SOFTBANK HYUNDAI KIOXIA HIMS DKNG LITE BX PURRDAT MRVL RKLB BIRD CBRS ZM EBAY ARM ASML MINIMAX BB QNT DELL IBM AVGO NOW NBIS WDC NOK BE ZHIPU QCOM STRC BOT AMAT GIGADEV SHAZ SKHY KSTR CXMT GEV UNITREE LYTE NCLD IREN NET CRWD RDDT AAOI MRNA BMNR OURA LRCX UMC CAMBRICON TWST GLW RELIANCE JIO TTWO ANT ICE CVX DRAM""".split())
TRADFI_DAILY_CLOSES: dict[str, dict[str, Any]] = {}
TRADFI_DAILY_CLOSES_TASK: asyncio.Task[Any] | None = None
TRADFI_DAILY_CLOSES_PENDING: dict[str, dict[str, Any]] = {}
INTERVALS = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "1w", "1M"}
HYPERLIQUID_INTERVALS = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "8h", "12h", "1d", "3d", "1w", "1M"}
HYPERLIQUID_INTERVAL_MS = {"1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000, "3d": 259_200_000, "1w": 604_800_000, "1M": 2_592_000_000}

def market_supports_interval(market: str, interval: str) -> bool:
    return interval in (HYPERLIQUID_INTERVALS if market == "perpetual" else INTERVALS)

def hyperliquid_coin(symbol: str) -> str:
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        raise HTTPException(400, f"MVP supports only: {', '.join(SYMBOLS)}")
    return symbol.removesuffix("USDT")

def positive_int_setting(name: str, default: int, maximum: int) -> int:
    try:
        return max(1, min(maximum, int(os.getenv(name, str(default)))))
    except ValueError:
        return default

api_request_windows: dict[str, deque[float]] = {}

class MarketService:
    def __init__(self) -> None:
        self.client = httpx.AsyncClient(headers={"User-Agent": "NexusCryptoTerminal/0.1"}, timeout=12)
        self.request_slots = asyncio.Semaphore(5)
        self.response_cache: dict[str, tuple[float, Any]] = {}
        self.response_inflight: dict[str, asyncio.Task[Any]] = {}
        self.exchange_headers = {
            "Origin": "https://www.binance.com",
            "Referer": "https://www.binance.com/",
        }
        self.market_subscribers: dict[tuple[str, str, str], set[asyncio.Queue[dict[str, Any]]]] = {}
        self.market_stream_tasks: dict[tuple[str, str, str], asyncio.Task[Any]] = {}
        self.tradfi_ticker_task: asyncio.Task[Any] | None = None
        self.hyperliquid_task: asyncio.Task[Any] | None = None
        self.tradfi_sample_task: asyncio.Task[Any] | None = None
        self.tradfi_seed_task: asyncio.Task[Any] | None = None
        self.crypto_macro_task: asyncio.Task[Any] | None = None
        self.crypto_macro_seed_task: asyncio.Task[Any] | None = None
        self.tradfi_seed_complete = False
        self.macro_regime_state: dict[str, Any] = {"confirmed": "AQUECENDO", "candidate": None, "count": 0, "lastBucket": None}
        self.macro_divergence_states: dict[str, dict[str, Any]] = {}
        self.tradfi_prices: dict[str, dict[str, Any]] = {}
        self.hyperliquid_stock_assets: dict[str, dict[str, Any]] = {}
        self.hyperliquid_stock_catalog_expires = 0.0
        self.tradfi_samples: dict[str, deque[dict[str, Any]]] = {}
        self.tradfi_correlation_history_cache: dict[str, list[dict[str, Any]]] = {}
        self.tradfi_correlation_history_cache_expires = 0.0
        self.tradfi_correlation_history_lock = asyncio.Lock()
        self.tradfi_symbol_categories: dict[str, str] = {symbol: descriptor["category"] for symbol, descriptor in HYPERLIQUID_ASSETS.items()}
        self.tradfi_watchlist_subscribers: dict[str, set[WebSocket]] = {"indices": set(), "forex": set(), "commodities": set(), "stocks": set(), "rates": set()}
        self.tradfi_macro_subscribers: set[WebSocket] = set()
        self.tradfi_candle_subscribers: dict[tuple[str, str], set[WebSocket]] = {}
        self.tradfi_candle_tasks: dict[tuple[str, str], asyncio.Task[Any]] = {}
        self.flow_store: FlowStore | None = None
        self.signal_alert_task: asyncio.Task[Any] | None = None
        self.active_market_sessions = 0
        self.market_sessions_lock = asyncio.Lock()

    def apply_macro_persistence(self, snapshot: dict[str, Any], now_ms: int) -> dict[str, Any]:
        bucket = now_ms // 60_000
        regime = snapshot["regime"]
        state = self.macro_regime_state
        score = regime.get("score")
        qualified = bool(regime.get("qualified")) and score is not None
        current = state["confirmed"]
        if not qualified:
            candidate = "AQUECENDO"
            state.update({"confirmed": candidate, "candidate": None, "count": 0, "lastBucket": bucket})
        else:
            if current == "RISK-ON":
                candidate = "RISK-ON" if score > 10 else "RISK-OFF" if score <= -25 else "MISTO"
            elif current == "RISK-OFF":
                candidate = "RISK-OFF" if score < -10 else "RISK-ON" if score >= 25 else "MISTO"
            else:
                candidate = "RISK-ON" if score >= 25 else "RISK-OFF" if score <= -25 else "MISTO"
            last_bucket = state.get("lastBucket")
            if last_bucket is None or bucket > last_bucket:
                consecutive = last_bucket is not None and bucket == last_bucket + 1
                if state.get("candidate") == candidate and consecutive:
                    state["count"] += 1
                else:
                    state["candidate"], state["count"] = candidate, 1
                state["lastBucket"] = bucket
                if candidate == current:
                    state["candidate"], state["count"] = None, 0
                elif state["count"] >= 3:
                    state["confirmed"] = candidate
                    state["candidate"], state["count"] = None, 0
        regime.update({
            "label": state["confirmed"], "candidate": candidate,
            "pendingSamples": state["count"], "requiredSamples": 3,
            "transitionPending": candidate != state["confirmed"],
        })

        divergences = {item["id"]: item for item in snapshot.get("divergences", [])}
        for key in list(self.macro_divergence_states):
            if key not in divergences:
                state_for_key = self.macro_divergence_states[key]
                if state_for_key["lastBucket"] < bucket:
                    self.macro_divergence_states.pop(key, None)
        for key, item in divergences.items():
            previous = self.macro_divergence_states.get(key)
            if previous is None:
                previous = {"count": 1, "lastBucket": bucket}
            elif bucket > previous["lastBucket"]:
                previous = {
                    "count": previous["count"] + 1 if bucket == previous["lastBucket"] + 1 else 1,
                    "lastBucket": bucket,
                }
            self.macro_divergence_states[key] = previous
            item["persistenceMinutes"] = previous["count"]
            item["confirmed"] = previous["count"] >= 2
        return snapshot

    async def close(self) -> None:
        if self.signal_alert_task:
            self.signal_alert_task.cancel()
            await asyncio.gather(self.signal_alert_task, return_exceptions=True)
        candle_tasks = list(self.tradfi_candle_tasks.values())
        for task in candle_tasks:
            task.cancel()
        if candle_tasks:
            await asyncio.gather(*candle_tasks, return_exceptions=True)
        if self.tradfi_ticker_task:
            self.tradfi_ticker_task.cancel()
            await asyncio.gather(self.tradfi_ticker_task, return_exceptions=True)
        if self.hyperliquid_task:
            self.hyperliquid_task.cancel()
            await asyncio.gather(self.hyperliquid_task, return_exceptions=True)
        if self.tradfi_sample_task:
            self.tradfi_sample_task.cancel()
            await asyncio.gather(self.tradfi_sample_task, return_exceptions=True)
        if self.tradfi_seed_task:
            self.tradfi_seed_task.cancel()
            await asyncio.gather(self.tradfi_seed_task, return_exceptions=True)
        for task in (self.crypto_macro_task, self.crypto_macro_seed_task):
            if task:
                task.cancel()
        await asyncio.gather(*(task for task in (self.crypto_macro_task, self.crypto_macro_seed_task) if task), return_exceptions=True)
        await self.client.aclose()

    async def publish_tradfi_candle(self, key: tuple[str, str], candle: dict[str, Any], source: str) -> None:
        message = {"type": "candle", "symbol": key[0], "interval": key[1], "data": candle, "source": source, "receivedAt": int(time.time() * 1000)}
        subscribers = tuple(self.tradfi_candle_subscribers.get(key, ()))
        if not subscribers:
            return
        sends = [asyncio.create_task(subscriber.send_json(message)) for subscriber in subscribers]
        done, pending = await asyncio.wait(sends, timeout=1)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for subscriber, task in zip(subscribers, sends):
            if task not in done or task.cancelled() or task.exception() is not None:
                self.tradfi_candle_subscribers[key].discard(subscriber)

    async def collect_tradfi_candles(self, key: tuple[str, str]) -> None:
        symbol, interval = key
        reconnect_delay = 1.0
        stock = self.hyperliquid_stock_assets.get(symbol)
        hyperliquid_asset = HYPERLIQUID_ASSETS.get(symbol)
        hyperliquid_candle_asset = stock or (hyperliquid_asset if hyperliquid_asset and hyperliquid_asset.get("category") == "rates" else None)
        while self.tradfi_candle_subscribers.get(key):
            try:
                if hyperliquid_candle_asset:
                    async with websockets.connect(HYPERLIQUID_WS_URL, ping_interval=20, ping_timeout=20, open_timeout=12, close_timeout=5, max_size=2**20) as upstream:
                        await upstream.send(json.dumps({"method": "subscribe", "subscription": {"type": "candle", "coin": hyperliquid_candle_asset["coin"], "interval": interval}}))
                        connected_since = time.monotonic()
                        async for raw in upstream:
                            message = json.loads(raw)
                            if message.get("channel") != "candle":
                                continue
                            row = message.get("data") or {}
                            if not isinstance(row, dict):
                                continue
                            candle = {"time": int(row["t"] // 1000), "open": float(row["o"]), "high": float(row["h"]), "low": float(row["l"]), "close": float(row["c"]), "volume": float(row["v"])}
                            dex = "xyz" if stock else "para"
                            await self.publish_tradfi_candle(key, candle, f"Hyperliquid HIP-3 · DEX {dex} · candle stream")
                        reconnect_delay = 1.0 if time.monotonic() - connected_since >= 20 else min(reconnect_delay * 2, 30.0)
                else:
                    await validate_bingx_tradfi_symbol(symbol)
                    channel = f"{symbol}@kline_{interval}"
                    async with websockets.connect("wss://open-api-swap.bingx.com/swap-market", ping_interval=20, ping_timeout=20, open_timeout=12, close_timeout=5, max_size=2**20, max_queue=2048) as upstream:
                        await upstream.send(json.dumps({"id": channel, "reqType": "sub", "dataType": channel}))
                        connected_since = time.monotonic()
                        async for raw in upstream:
                            try:
                                text = gzip.decompress(raw).decode("utf-8") if isinstance(raw, bytes) else raw
                            except (OSError, EOFError):
                                text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
                            if text.strip().lower() == "ping":
                                await upstream.send("Pong")
                                continue
                            message = json.loads(text)
                            if message.get("dataType") != channel or message.get("code") not in (None, 0, "0"):
                                continue
                            row = message.get("data") or {}
                            row = row.get("K", row) if isinstance(row, dict) else {}
                            candle = {"time": int(row.get("t", row.get("T", 0)) // 1000), "open": float(row["o"]), "high": float(row["h"]), "low": float(row["l"]), "close": float(row["c"]), "volume": float(row.get("v", 0))}
                            if candle["time"] > 0:
                                await self.publish_tradfi_candle(key, candle, "BingX USDT-M Perpetual · candle stream")
                        reconnect_delay = 1.0 if time.monotonic() - connected_since >= 20 else min(reconnect_delay * 2, 30.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("TradFi candle stream disconnected", extra={"symbol": symbol, "interval": interval, "source": "Hyperliquid" if hyperliquid_candle_asset else "BingX"})
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 30.0)

    def subscribe_tradfi_candles(self, symbol: str, interval: str, socket: WebSocket) -> tuple[str, str]:
        key = (symbol, interval)
        self.tradfi_candle_subscribers.setdefault(key, set()).add(socket)
        task = self.tradfi_candle_tasks.get(key)
        if task is None or task.done():
            self.tradfi_candle_tasks[key] = asyncio.create_task(self.collect_tradfi_candles(key))
        return key

    async def unsubscribe_tradfi_candles(self, key: tuple[str, str], socket: WebSocket) -> None:
        subscribers = self.tradfi_candle_subscribers.get(key)
        if subscribers is not None:
            subscribers.discard(socket)
            if not subscribers:
                self.tradfi_candle_subscribers.pop(key, None)
                task = self.tradfi_candle_tasks.pop(key, None)
                if task:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    def ensure_tradfi_ticker_stream(self) -> None:
        if self.tradfi_ticker_task is None or self.tradfi_ticker_task.done():
            self.tradfi_ticker_task = asyncio.create_task(self.collect_tradfi_tickers())
        if self.tradfi_sample_task is None or self.tradfi_sample_task.done():
            self.tradfi_sample_task = asyncio.create_task(self.sample_tradfi_prices())
        if self.tradfi_seed_task is None or (self.tradfi_seed_task.done() and not self.tradfi_seed_complete):
            self.tradfi_seed_task = asyncio.create_task(self.seed_tradfi_history())
        if self.hyperliquid_task is None or self.hyperliquid_task.done():
            self.hyperliquid_task = asyncio.create_task(self.collect_hyperliquid_macro())
        if self.crypto_macro_task is None or self.crypto_macro_task.done():
            self.tradfi_symbol_categories.update({symbol: "crypto" for symbol, metadata in MACRO_ASSETS.items() if metadata.get("source") == "Binance Spot"})
            self.crypto_macro_task = asyncio.create_task(self.collect_crypto_macro_quotes())
        if self.crypto_macro_seed_task is None or (self.crypto_macro_seed_task.done() and not getattr(self, "crypto_macro_seed_complete", False)):
            self.crypto_macro_seed_task = asyncio.create_task(self.seed_crypto_macro_history())

    async def seed_crypto_macro_history(self) -> None:
        """Warm the crypto price maps with enough Binance Spot history to anchor 24h charts."""
        symbols = [symbol for symbol, metadata in MACRO_ASSETS.items() if metadata.get("source") == "Binance Spot"]
        rows: list[tuple[str, int, float, str]] = []
        now_bucket = int(time.time() // 60) * 60_000
        for index, symbol in enumerate(symbols):
            pair = symbol.removeprefix("BINANCE:")
            try:
                # Binance caps Spot klines at 1,000 rows. Asking for 1,440 returns
                # only the latest ~16h40m, which cannot provide a point before the
                # 24h chart baseline. 301 five-minute candles cover just over 25h.
                candles = await self.request(SPOT_DATA, "/api/v3/klines", {"symbol": pair, "interval": "5m", "limit": 301})
                samples = []
                for candle in candles or []:
                    sample_time = (int(candle[0]) // 60_000) * 60_000
                    price = float(candle[4])
                    if sample_time + 5 * 60_000 <= now_bucket and price > 0:
                        samples.append((symbol, sample_time, price, "crypto"))
                rows.extend(samples)
                if samples:
                    by_time = {point["time"]: point for point in self.tradfi_samples.get(symbol, ())}
                    by_time.update({sample_time: {"time": sample_time, "price": price, "category": "crypto"} for _, sample_time, price, _ in samples})
                    self.tradfi_samples[symbol] = deque(sorted(by_time.values(), key=lambda point: point["time"])[-(7 * 24 * 60):], maxlen=7 * 24 * 60)
            except (httpx.HTTPError, HTTPException, ValueError, IndexError, TypeError) as error:
                log.info("Binance crypto macro history seed unavailable", extra={"symbol": pair, "error": str(error)})
            if index + 1 < len(symbols):
                await asyncio.sleep(0.15)
        if rows and self.flow_store:
            await asyncio.to_thread(self.flow_store.save_tradfi_price_samples, rows)
        self.crypto_macro_seed_complete = True

    async def collect_crypto_macro_quotes(self) -> None:
        """Collect one shared Binance Spot mini-ticker stream for the Macro Quant crypto set."""
        symbols = [symbol.removeprefix("BINANCE:").lower() for symbol, metadata in MACRO_ASSETS.items() if metadata.get("source") == "Binance Spot"]
        symbol_by_pair = {symbol.removeprefix("BINANCE:"): symbol for symbol, metadata in MACRO_ASSETS.items() if metadata.get("source") == "Binance Spot"}
        streams = "/".join(f"{symbol}@miniTicker" for symbol in symbols)
        reconnect_delay = 1.0
        while True:
            try:
                async with websockets.connect(f"{SPOT_WS}?streams={streams}", ping_interval=20, ping_timeout=20, open_timeout=12, close_timeout=5, max_size=2**20, max_queue=4096) as upstream:
                    async for raw in upstream:
                        message = json.loads(raw)
                        data = message.get("data", message)
                        pair = str(data.get("s", "")).upper()
                        symbol = symbol_by_pair.get(pair)
                        if not symbol:
                            continue
                        try:
                            price = float(data["c"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        if price > 0:
                            await self.publish_tradfi_quote(symbol, price, int(data.get("E", time.time() * 1000)), source="Binance Spot")
                    reconnect_delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Binance crypto Macro Quant stream disconnected")
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 30.0)

    async def seed_tradfi_history(self) -> None:
        try:
            catalog = await bingx_tradfi_catalog()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("BingX macro history seed could not load contract catalogue")
            return
        instruments = [item for item in catalog if item["symbol"] in MACRO_ASSETS]
        # Make DXY available in the price maps immediately after a cold start;
        # the remaining contracts continue warming in the normal rate-limited order.
        instruments.sort(key=lambda item: (item["symbol"] != "NCSIDXY2USD-USDT", item["category"], item["name"]))
        now_bucket = int(time.time() // 60) * 60_000

        async def load_symbol(instrument: dict[str, Any]):
            try:
                rows = await bingx_tradfi_request(
                    "/openApi/swap/v2/quote/klines",
                    {"symbol": instrument["symbol"], "interval": "1m", "limit": 1440},
                    300,
                )
                samples = []
                for row in rows or []:
                    sample_time = (int(row["time"]) // 60_000) * 60_000
                    if sample_time >= now_bucket:
                        continue
                    samples.append((instrument["symbol"], sample_time, float(row["close"]), instrument["category"]))
                return samples
            except (httpx.HTTPError, HTTPException, ValueError, KeyError, TypeError) as error:
                log.info("BingX macro history seed unavailable", extra={"symbol": instrument["symbol"], "error": str(error)})
                return []

        # Kline requests share a conservative per-IP limit; serialize the one-time seed.
        rows = []
        for index, instrument in enumerate(instruments):
            samples = await load_symbol(instrument)
            rows.extend(samples)
            if samples:
                symbol = instrument["symbol"]
                by_time = {point["time"]: point for point in self.tradfi_samples.get(symbol, ())}
                by_time.update({sample_time: {"time": sample_time, "price": price, "category": category} for _, sample_time, price, category in samples})
                self.tradfi_samples[symbol] = deque(sorted(by_time.values(), key=lambda point: point["time"])[-(7 * 24 * 60):], maxlen=7 * 24 * 60)
            if index + 1 < len(instruments):
                await asyncio.sleep(1)
        if rows and self.flow_store:
            await asyncio.to_thread(self.flow_store.save_tradfi_price_samples, rows)
        self.tradfi_seed_complete = True

    async def sample_tradfi_prices(self) -> None:
        # Align one-minute samples across contracts so cross-asset returns and correlations are comparable.
        delay = 60 - (time.time() % 60)
        await asyncio.sleep(delay)
        while True:
            sample_time = int(time.time() // 60) * 60_000
            samples: list[tuple[str, int, float, str]] = []
            for symbol, latest in tuple(self.tradfi_prices.items()):
                if sample_time - int(latest.get("receivedAt", 0)) > 90_000:
                    continue
                category = self.tradfi_symbol_categories.get(symbol)
                if not category:
                    continue
                point = {"time": sample_time, "price": float(latest["price"]), "category": category}
                self.tradfi_samples.setdefault(symbol, deque(maxlen=7 * 24 * 60)).append(point)
                samples.append((symbol, sample_time, point["price"], category))
            if samples and self.flow_store:
                try:
                    await asyncio.to_thread(self.flow_store.save_tradfi_price_samples, samples)
                except Exception:
                    log.exception("TradFi macro samples could not be persisted", extra={"count": len(samples)})
            if sample_time // (15 * 60_000) != (sample_time - 60_000) // (15 * 60_000) and self.flow_store:
                try:
                    await asyncio.to_thread(self.flow_store.prune)
                except Exception:
                    log.exception("TradFi macro sample retention cleanup failed")
            await asyncio.sleep(max(1, 60 - (time.time() % 60)))

    async def publish_tradfi_quote(self, symbol: str, price: float, event_time: int | None = None, source: str = "BingX", quote_volume_24h: float | None = None) -> None:
        received_at = int(time.time() * 1000)
        quote = {"price": price, "eventTime": event_time or received_at, "receivedAt": received_at, "source": source}
        previous_quote = self.tradfi_prices.get(symbol, {})
        volume = quote_volume_24h if quote_volume_24h is not None else previous_quote.get("quoteVolume24h")
        if volume is not None:
            quote["quoteVolume24h"] = volume
        self.tradfi_prices[symbol] = quote
        category = self.tradfi_symbol_categories.get(symbol)
        if not category:
            return
        reference = TRADFI_DAILY_CLOSES.get(symbol)
        today = datetime.now(timezone.utc).date().isoformat()
        previous_close = reference.get("close") if reference and reference.get("referenceDate") == today else None
        change = ((price - previous_close) / previous_close * 100) if previous_close else None
        message = {"type": "quote", "data": {
            "symbol": symbol, "price": price, "previousClose": previous_close,
            "changePercent": round(change, 4) if change is not None else None,
            "referenceTime": reference.get("candleTime") if previous_close is not None else None, "source": source,
            "eventTime": event_time, "receivedAt": received_at, "quoteVolume24h": volume,
        }}
        subscribers = tuple(self.tradfi_watchlist_subscribers.get(category, ()))
        if subscribers:
            sends = [asyncio.create_task(subscriber.send_json(message)) for subscriber in subscribers]
            done, pending = await asyncio.wait(sends, timeout=1)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for subscriber, task in zip(subscribers, sends):
                if task not in done or task.cancelled() or task.exception() is not None:
                    self.tradfi_watchlist_subscribers[category].discard(subscriber)
        macro_subscribers = tuple(self.tradfi_macro_subscribers)
        if macro_subscribers:
            sends = [asyncio.create_task(subscriber.send_json(message)) for subscriber in macro_subscribers]
            done, pending = await asyncio.wait(sends, timeout=1)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for subscriber, task in zip(macro_subscribers, sends):
                if task not in done or task.cancelled() or task.exception() is not None:
                    self.tradfi_macro_subscribers.discard(subscriber)

    async def collect_tradfi_tickers(self) -> None:
        reconnect_delay = 1.0
        while True:
            try:
                instruments = await bingx_tradfi_catalog()
                self.tradfi_symbol_categories.update({item["symbol"]: item["category"] for item in instruments})
                async with websockets.connect(
                    "wss://open-api-swap.bingx.com/swap-market", ping_interval=20, ping_timeout=20,
                    open_timeout=12, close_timeout=5, max_size=2**20, max_queue=4096,
                ) as upstream:
                    connected_since = time.monotonic()
                    for instrument in instruments:
                        channel = f"{instrument['symbol']}@ticker"
                        await upstream.send(json.dumps({"id": channel, "reqType": "sub", "dataType": channel}))
                        await asyncio.sleep(0.11)
                    async for raw in upstream:
                        try:
                            text = gzip.decompress(raw).decode("utf-8") if isinstance(raw, bytes) else raw
                        except (OSError, EOFError):
                            text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
                        if text.strip().lower() == "ping":
                            await upstream.send("Pong")
                            continue
                        message = json.loads(text)
                        if message.get("code") not in (None, 0, "0"):
                            log.info("BingX TradFi ticker subscription response", extra={"dataType": message.get("dataType"), "code": message.get("code"), "message": message.get("msg")})
                            continue
                        data_type = str(message.get("dataType", ""))
                        if not data_type.endswith("@ticker"):
                            continue
                        data = message.get("data") or {}
                        symbol = str(data.get("s") or data_type[:-7]).upper()
                        if symbol not in self.tradfi_symbol_categories:
                            continue
                        try:
                            price = float(data["c"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        await self.publish_tradfi_quote(symbol, price, int(data.get("E", message.get("ts", time.time() * 1000))))
                    reconnect_delay = 1.0 if time.monotonic() - connected_since >= 20 else min(reconnect_delay * 2, 30.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("BingX TradFi ticker stream disconnected")
                reconnect_delay = min(reconnect_delay * 2, 30.0)
            await asyncio.sleep(reconnect_delay)

    async def hyperliquid_info(self, payload: dict[str, Any]) -> Any:
        async with self.request_slots:
            response = await self.client.post("https://api.hyperliquid.xyz/info", json=payload, timeout=12)
        response.raise_for_status()
        return response.json()

    async def refresh_hyperliquid_wbrl_quote(self) -> None:
        response = await self.hyperliquid_info({"type": "spotMetaAndAssetCtxs"})
        metadata = response[0] if response else {}
        contexts = response[1] if len(response) > 1 else []
        token_names = {int(token["index"]): str(token["name"]) for token in metadata.get("tokens", [])}
        for pair_position, pair in enumerate(metadata.get("universe", [])):
            pair_tokens = {token_names.get(int(token_id)) for token_id in pair.get("tokens", [])}
            if pair_tokens != {"WBRL", "USDC"} or pair.get("isDelisted"):
                continue
            context = contexts[pair_position] if pair_position < len(contexts) else {}
            raw_price = context.get("midPx") or context.get("markPx")
            if raw_price is None:
                raise ValueError("Hyperliquid spot WBRL/USDC has no current mid or mark price")
            symbol = "HL:spot:WBRL-USDC"
            descriptor = HYPERLIQUID_ASSETS[symbol]
            descriptor["coin"] = str(pair.get("name") or f"@{pair.get('index', pair_position)}")
            self.tradfi_symbol_categories[symbol] = descriptor["category"]
            volume = context.get("dayNtlVlm")
            await self.publish_tradfi_quote(
                symbol, float(raw_price), source="Hyperliquid Spot · WBRL/USDC",
                quote_volume_24h=float(volume) if volume is not None else None,
            )
            return
        self.tradfi_symbol_categories.pop("HL:spot:WBRL-USDC", None)
        raise LookupError("Hyperliquid spot pair WBRL/USDC is not listed")

    async def refresh_hyperliquid_wbrl_loop(self) -> None:
        while True:
            try:
                await self.refresh_hyperliquid_wbrl_quote()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Hyperliquid WBRL/USDC spot refresh failed")
            await asyncio.sleep(60)

    async def collect_hyperliquid_macro(self) -> None:
        reconnect_delay = 1.0
        while True:
            try:
                # Bootstrap active HIP-3 markets and seed prices before the shared websocket starts.
                for dex in ("para", "xyz"):
                    response = await self.hyperliquid_info({"type": "metaAndAssetCtxs", "dex": dex})
                    universe = (response[0] or {}).get("universe", [])
                    contexts = response[1] if len(response) > 1 else []
                    indices = {str(row.get("name", "")): index for index, row in enumerate(universe)}
                    if dex == "xyz":
                        await hyperliquid_stock_catalog(refresh=True, response=response)
                    for symbol, descriptor in HYPERLIQUID_ASSETS.items():
                        if descriptor["dex"] != dex:
                            continue
                        index = indices.get(descriptor["coin"])
                        if index is None or universe[index].get("isDelisted"):
                            self.tradfi_symbol_categories.pop(symbol, None)
                            continue
                        context = contexts[index] if index < len(contexts) else {}
                        raw_price = context.get("midPx") or context.get("markPx") or context.get("oraclePx")
                        if raw_price is None:
                            continue
                        self.tradfi_symbol_categories[symbol] = descriptor["category"]
                        await self.publish_tradfi_quote(symbol, float(raw_price), source="Hyperliquid HIP-3")

                try:
                    await self.refresh_hyperliquid_wbrl_quote()
                except Exception:
                    log.exception("Hyperliquid WBRL/USDC spot bootstrap failed")

                async with websockets.connect(
                    "wss://api.hyperliquid.xyz/ws", ping_interval=20, ping_timeout=20,
                    open_timeout=12, close_timeout=5, max_size=2**20, max_queue=2048,
                ) as upstream:
                    connected_since = time.monotonic()
                    for dex in ("para", "xyz"):
                        await upstream.send(json.dumps({"method": "subscribe", "subscription": {"type": "allMids", "dex": dex}}))
                    await upstream.send(json.dumps({"method": "subscribe", "subscription": {"type": "allMids"}}))
                    spot_refresh_task = asyncio.create_task(self.refresh_hyperliquid_wbrl_loop())
                    try:
                        async for raw in upstream:
                            message = json.loads(raw)
                            if message.get("channel") != "allMids":
                                continue
                            data = message.get("data") or {}
                            mids = data.get("mids") or {}
                            dex = str(data.get("dex") or "")
                            for symbol, descriptor in HYPERLIQUID_ASSETS.items():
                                is_spot = descriptor.get("market") == "spot"
                                if is_spot and dex:
                                    continue
                                if not is_spot and dex and descriptor["dex"] != dex:
                                    continue
                                coin = descriptor["coin"]
                                if not coin:
                                    continue
                                mid = mids.get(coin) or mids.get(coin.split(":", 1)[-1])
                                if mid is None:
                                    continue
                                self.tradfi_symbol_categories[symbol] = descriptor["category"]
                                source = "Hyperliquid Spot · WBRL/USDC" if is_spot else "Hyperliquid HIP-3"
                                await self.publish_tradfi_quote(symbol, float(mid), source=source)
                            if dex == "xyz":
                                for symbol, instrument in self.hyperliquid_stock_assets.items():
                                    if symbol in HYPERLIQUID_ASSETS:
                                        continue
                                    mid = mids.get(instrument["coin"])
                                    if mid is not None:
                                        await self.publish_tradfi_quote(symbol, float(mid), source="Hyperliquid HIP-3 · ações")
                    finally:
                        spot_refresh_task.cancel()
                        await asyncio.gather(spot_refresh_task, return_exceptions=True)
                    reconnect_delay = 1.0 if time.monotonic() - connected_since >= 20 else min(reconnect_delay * 2, 30.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Hyperliquid macro stream disconnected")
                reconnect_delay = min(reconnect_delay * 2, 30.0)
            await asyncio.sleep(reconnect_delay)

    async def try_open_market_session(self) -> tuple[bool, int]:
        async with self.market_sessions_lock:
            limit = positive_int_setting("BETA_MAX_CONCURRENT_SESSIONS", 10, 100)
            if self.active_market_sessions >= limit:
                return False, self.active_market_sessions
            self.active_market_sessions += 1
            return True, self.active_market_sessions

    async def close_market_session(self) -> int:
        async with self.market_sessions_lock:
            self.active_market_sessions = max(0, self.active_market_sessions - 1)
            return self.active_market_sessions

    async def request(self, base: str, path: str, params: dict[str, Any] | None = None) -> Any:
        ttl = self._request_cache_ttl(base, path, params or {})
        if ttl <= 0:
            return await self._request_uncached(base, path, params)
        key = f"{base}{path}?{json.dumps(params or {}, sort_keys=True, separators=(',', ':'))}"
        return await self.cache_value(key, ttl, lambda: self._request_uncached(base, path, params))

    async def cache_value(self, key: str, ttl: float, factory: Any) -> Any:
        now = time.monotonic()
        cached = self.response_cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
        task = self.response_inflight.get(key)
        if task is None:
            task = asyncio.create_task(factory())
            self.response_inflight[key] = task
            task.add_done_callback(lambda completed: self._cache_completed(key, ttl, completed))
        try:
            value = await asyncio.shield(task)
        except BaseException:
            if task.done() and self.response_inflight.get(key) is task:
                self.response_inflight.pop(key, None)
            raise
        self.response_cache[key] = (time.monotonic() + ttl, value)
        if self.response_inflight.get(key) is task:
            self.response_inflight.pop(key, None)
        if len(self.response_cache) > 1024:
            expired = [cache_key for cache_key, (expires, _) in self.response_cache.items() if expires <= time.monotonic()]
            for cache_key in expired:
                self.response_cache.pop(cache_key, None)
            if len(self.response_cache) > 1024:
                oldest = sorted(self.response_cache, key=lambda cache_key: self.response_cache[cache_key][0])
                for cache_key in oldest[:len(self.response_cache) - 768]:
                    self.response_cache.pop(cache_key, None)
        return value

    async def correlation_history(self, start_ms: int) -> dict[str, list[dict[str, Any]]]:
        """Read the compact correlation basket at most once per minute."""
        if not self.flow_store:
            return {}
        now = time.monotonic()
        if self.tradfi_correlation_history_cache_expires > now:
            return self.tradfi_correlation_history_cache
        async with self.tradfi_correlation_history_lock:
            now = time.monotonic()
            if self.tradfi_correlation_history_cache_expires > now:
                return self.tradfi_correlation_history_cache
            history = await asyncio.to_thread(
                self.flow_store.tradfi_price_history,
                list(MACRO_CORRELATION_HISTORY_SYMBOLS), start_ms,
            )
            self.tradfi_correlation_history_cache = history
            self.tradfi_correlation_history_cache_expires = time.monotonic() + 60
            return history

    def _cache_completed(self, key: str, ttl: float, task: asyncio.Task[Any]) -> None:
        if self.response_inflight.get(key) is task:
            self.response_inflight.pop(key, None)
        if task.cancelled():
            return
        try:
            value = task.result()
        except BaseException:
            return
        self.response_cache[key] = (time.monotonic() + ttl, value)

    @staticmethod
    def _request_cache_ttl(base: str, path: str, params: dict[str, Any]) -> float:
        if base == HYPERLIQUID_INFO_API:
            if path == "ticker":
                return 8
            if path == "klines":
                if "startTime" in params and "endTime" in params:
                    return 300
                return {"1m": 5, "3m": 5, "5m": 5, "15m": 8, "30m": 10, "1h": 12, "2h": 15, "4h": 20, "8h": 30, "12h": 30, "1d": 60, "3d": 60, "1w": 120, "1M": 180}.get(str(params.get("interval", "")), 0)
            if path == "trades":
                return 2
        if base == BINGX_PERP_API:
            if path.endswith("/ticker"):
                return 8
            if path.endswith("/klines"):
                return {"1m": 3, "5m": 5, "15m": 8, "30m": 10, "1h": 15, "4h": 20, "1d": 30}.get(str(params.get("interval", "")), 0)
            if path.endswith("/trades"):
                return 2
            return 0
        if base != SPOT_DATA:
            return 0
        if path == "/api/v3/ticker/24hr":
            return 20
        if path == "/api/v3/ticker/price":
            return 5
        if path == "/api/v3/klines":
            if "startTime" in params:
                return 30 if "endTime" not in params else 300
            return {
                "1m": 3, "3m": 4, "5m": 5, "15m": 8, "30m": 10,
                "1h": 15, "2h": 20, "4h": 30, "6h": 30,
                "12h": 45, "1d": 60, "1w": 120, "1M": 120,
            }.get(str(params.get("interval", "")), 0)
        return 0

    async def _request_uncached(self, base: str, path: str, params: dict[str, Any] | None = None) -> Any:
        if base == HYPERLIQUID_INFO_API:
            request_params = dict(params or {})
            coin = str(request_params["coin"]) if request_params.get("coin") else hyperliquid_coin(str(request_params["symbol"])) if request_params.get("symbol") else None
            if path == "ticker":
                body = {"type": "metaAndAssetCtxs"}
            elif path == "trades":
                body = {"type": "recentTrades", "coin": coin}
            elif path == "klines":
                interval = str(request_params.get("interval", "5m"))
                interval_ms = HYPERLIQUID_INTERVAL_MS.get(interval)
                if interval_ms is None:
                    raise HTTPException(400, "Unsupported Hyperliquid candle interval")
                now_ms = int(time.time() * 1000)
                limit = max(1, min(5000, int(request_params.get("limit", 240))))
                end_time = int(request_params.get("endTime", now_ms))
                start_time = int(request_params.get("startTime", end_time - limit * interval_ms))
                body = {"type": "candleSnapshot", "req": {"coin": coin, "interval": interval, "startTime": start_time, "endTime": end_time}}
            else:
                raise HTTPException(400, "Unsupported Hyperliquid market resource")

            try:
                async with self.request_slots:
                    response = await self.client.post(f"{base}/info", json=body, timeout=12)
                if response.status_code == 429:
                    retry_after = min(max(float(response.headers.get("Retry-After", 1)), 0.25), 5)
                    await asyncio.sleep(retry_after)
                    async with self.request_slots:
                        response = await self.client.post(f"{base}/info", json=body, timeout=12)
                response.raise_for_status()
                data = response.json()
                if isinstance(data, str):
                    data = json.loads(data)
            except (httpx.HTTPError, ValueError, TypeError) as error:
                raise HTTPException(502, f"Hyperliquid market data unavailable: {str(error)[:180]}") from error

            if path == "ticker":
                if not isinstance(data, list) or len(data) < 2:
                    raise HTTPException(502, "Hyperliquid returned invalid perpetual market metadata")
                meta, contexts = data[0], data[1]
                rows = []
                for instrument, context in zip(meta.get("universe", []), contexts):
                    name = str(instrument.get("name", "")).upper()
                    if name not in {value.removesuffix("USDT") for value in SYMBOLS}:
                        continue
                    price = float(context.get("midPx", context.get("markPx", context.get("oraclePx", 0))) or 0)
                    previous = float(context.get("prevDayPx", 0) or 0)
                    base_volume = float(context.get("dayBaseVlm", 0) or 0)
                    quote_volume = float(context.get("dayNtlVlm", price * base_volume) or 0)
                    rows.append({
                        "symbol": name, "lastPrice": price,
                        "priceChangePercent": ((price / previous) - 1) * 100 if price > 0 and previous > 0 else None,
                        "volume": base_volume, "quoteVolume": quote_volume,
                        "highPrice": None, "lowPrice": None,
                    })
                if request_params.get("symbol"):
                    return next((row for row in rows if row["symbol"] == coin), None)
                return rows

            if path == "trades":
                rows = data if isinstance(data, list) else []
                normalized = [{
                    "a": str(row.get("tid", f"{row.get('time', 0)}:{row.get('px', '')}")),
                    "T": int(row.get("time", 0)), "p": row.get("px"), "q": row.get("sz"),
                    "m": str(row.get("side", "")).upper() != "B",
                } for row in rows]
                normalized.sort(key=lambda row: int(row["T"]), reverse=True)
                return normalized[:int(request_params.get("limit", 60))]

            rows = data if isinstance(data, list) else []
            interval_ms = HYPERLIQUID_INTERVAL_MS[str(request_params.get("interval", "5m"))]
            normalized = []
            for row in rows:
                opened = int(row["t"])
                base_volume = float(row.get("v", 0) or 0)
                typical_price = (float(row["h"]) + float(row["l"]) + float(row["c"])) / 3
                normalized.append([
                    opened, float(row["o"]), float(row["h"]), float(row["l"]), float(row["c"]),
                    base_volume, int(row.get("T", opened + interval_ms - 1)), typical_price * base_volume,
                ])
            normalized.sort(key=lambda row: int(row[0]))
            limit = int(request_params.get("limit", 240))
            return normalized[-limit:]
        if base == BINGX_PERP_API:
            request_params = dict(params or {})
            symbol = request_params.get("symbol")
            if symbol:
                request_params["symbol"] = str(symbol).replace("/", "-") if "-" in str(symbol) else f"{str(symbol).removesuffix('USDT')}-USDT"
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    async with self.request_slots:
                        response = await self.client.get(base + path, params=request_params, timeout=12)
                    if response.status_code == 429 and attempt == 0:
                        await asyncio.sleep(min(max(float(response.headers.get("Retry-After", 1)), 0.25), 3))
                        continue
                    response.raise_for_status()
                    payload = response.json()
                    if str(payload.get("code", "0")) != "0":
                        raise HTTPException(502, f"BingX perpetual market data error: {payload.get('msg', payload.get('code'))}")
                    data = payload.get("data")
                    if path.endswith("/klines"):
                        interval_ms = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000, "1w": 604_800_000, "1M": 2_592_000_000}.get(str(request_params.get("interval", "")), 60_000)
                        normalized = []
                        for row in data or []:
                            opened = int(row["time"])
                            if opened < 10_000_000_000:
                                opened *= 1000
                            closed = int(row.get("closeTime", opened + interval_ms - 1))
                            normalized.append([opened, float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]), float(row.get("volume", 0)), closed, float(row.get("quoteVolume", 0))])
                        return normalized
                    if path.endswith("/trades"):
                        rows = data if isinstance(data, list) else (data or {}).get("trades", [])
                        normalized = []
                        for row in rows or []:
                            trade_time = int(row.get("time", row.get("T", row.get("ts", time.time() * 1000))))
                            if trade_time < 10_000_000_000:
                                trade_time *= 1000
                            maker = row.get("isBuyerMaker", row.get("buyerMaker", False))
                            maker = maker is True or str(maker).lower() in {"1", "true", "yes"}
                            normalized.append({"a": row.get("fillId", row.get("id", row.get("tradeId", f"{trade_time}:{row.get('price')}:{row.get('qty')}"))), "T": trade_time, "p": row.get("price"), "q": row.get("qty", row.get("quantity")), "m": maker})
                        normalized.sort(key=lambda row: int(row["T"]), reverse=True)
                        return normalized[:int(params.get("limit", 60) if params else 60)]
                    if path.endswith("/ticker"):
                        return data[0] if isinstance(data, list) and data else data
                    return data
                except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPStatusError) as error:
                    last_error = error
                    if attempt == 0 and (not isinstance(error, httpx.HTTPStatusError) or error.response.status_code >= 500):
                        await asyncio.sleep(0.35)
                        continue
                    break
            raise HTTPException(502, f"BingX Perp REST indisponível: {str(last_error)[:180]}") from last_error
        bases = SPOT_DATA_FALLBACKS if base == SPOT_DATA else (base,)
        last_error: Exception | None = None
        for endpoint in bases:
            for attempt in range(2):
                try:
                    # Bound concurrent exchange requests on the free Render instance.
                    async with self.request_slots:
                        response = await self.client.get(endpoint + path, params=params, headers=self.exchange_headers)
                    if response.status_code == 429:
                        if attempt == 0:
                            wait = min(max(float(response.headers.get("Retry-After", 1)), 0.25), 5)
                            await asyncio.sleep(wait)
                            continue
                        last_error = httpx.HTTPStatusError("Binance rate limit exceeded", request=response.request, response=response)
                        break
                    # A host can be blocked independently (for example, a
                    # regional 451 or an IP-specific 418 ban). Try the next
                    # official public Spot endpoint instead of aborting the
                    # whole request on the first host.
                    if response.status_code in {403, 418, 451} or response.status_code >= 500:
                        last_error = httpx.HTTPStatusError(
                            f"Binance Spot endpoint returned HTTP {response.status_code}",
                            request=response.request,
                            response=response,
                        )
                        break
                    response.raise_for_status()
                    return response.json()
                except (httpx.TimeoutException, httpx.NetworkError) as error:
                    last_error = error
                    if attempt == 0:
                        await asyncio.sleep(0.4)
                        continue
                    break
                except httpx.HTTPStatusError as error:
                    last_error = error
                    if error.response.status_code not in {403, 418, 429, 451} and error.response.status_code < 500:
                        raise
                    break
            log.warning(
                "Binance Spot REST endpoint failed; trying fallback",
                extra={"endpoint": endpoint, "path": path, "error": str(last_error)},
            )
        cause = str(last_error) if last_error else "sem resposta dos endpoints"
        raise HTTPException(502, f"Binance Spot REST indisponível após {len(bases)} endpoints: {cause[:180]}") from last_error

    async def ticker(self, symbol: str, market: str) -> MarketSnapshot:
        base, path = self.base_and_path(market, "ticker")
        received = int(time.time() * 1000)
        row = await self.request(base, path, {"symbol": symbol})
        if not row:
            raise HTTPException(404, "Perpetual contract is not listed on Hyperliquid")
        event_value = row.get("closeTime", row.get("time", row.get("timestamp")))
        event = int(event_value) if event_value is not None else None
        if event is not None and event < 10_000_000_000:
            event *= 1000
        price = float(row["lastPrice"])
        change_value = row.get("priceChangePercent", row.get("priceChangePercent24h"))
        change = float(change_value) if change_value is not None else None
        volume = float(row.get("volume", row.get("volume24h", 0)))
        quote_volume = float(row.get("quoteVolume", row.get("quoteVolume24h", price * volume)))
        high_value, low_value = row.get("highPrice", row.get("high")), row.get("lowPrice", row.get("low"))
        high = float(high_value) if high_value is not None else None
        low = float(low_value) if low_value is not None else None
        return MarketSnapshot(symbol=symbol, price=price, change24h=change, volume24h=volume, quoteVolume24h=quote_volume, high24h=high, low24h=low, source=self.market_source(market), eventTime=event, receivedAt=received, latencyMs=max(0, received - event) if event is not None else None, status="live" if event is None or received - event < 60_000 else "stale")

    @staticmethod
    def market_source(market: str) -> str:
        return "Hyperliquid Perpetual" if market == "perpetual" else "Binance Spot"

    @staticmethod
    def base_and_path(market: str, resource: str) -> tuple[str, str]:
        """Return the REST base and endpoint for a supported public market feed."""
        if market == "perpetual":
            if resource not in {"ticker", "klines", "trades"}:
                raise HTTPException(400, "Unsupported Hyperliquid market resource")
            return HYPERLIQUID_INFO_API, resource
        paths = {
            "ticker": "/api/v3/ticker/24hr",
            "klines": "/api/v3/klines",
            "trades": "/api/v3/aggTrades",
        }
        return SPOT_DATA, paths[resource]

    async def subscribe_market(self, market: str, symbol: str, interval: str) -> tuple[tuple[str, str, str], asyncio.Queue[dict[str, Any]]]:
        key = (market, symbol, interval)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        subscribers = self.market_subscribers.setdefault(key, set())
        subscribers.add(queue)
        task = self.market_stream_tasks.get(key)
        if task is None or task.done():
            self.market_stream_tasks[key] = asyncio.create_task(self._broadcast_market(key))
        return key, queue

    async def unsubscribe_market(self, key: tuple[str, str, str], queue: asyncio.Queue[dict[str, Any]]) -> None:
        subscribers = self.market_subscribers.get(key)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if subscribers:
            return
        self.market_subscribers.pop(key, None)
        task = self.market_stream_tasks.pop(key, None)
        if task and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _broadcast_market(self, key: tuple[str, str, str]) -> None:
        market, symbol, interval = key
        current_task = asyncio.current_task()
        try:
            async for event in self.event_stream(market, symbol, interval):
                for queue in tuple(self.market_subscribers.get(key, ())):
                    if queue.full():
                        try:
                            queue.get_nowait()
                            queue.task_done()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        queue.put_nowait(event)
                    except asyncio.QueueFull:
                        continue
        except asyncio.CancelledError:
            raise
        finally:
            if self.market_stream_tasks.get(key) is current_task:
                self.market_stream_tasks.pop(key, None)

    async def event_stream(self, market: str, symbol: str, interval: str):
        if market == "perpetual":
            coin = hyperliquid_coin(symbol)
            subscriptions = [
                {"type": "candle", "coin": coin, "interval": interval},
                {"type": "allMids"},
            ]
            while True:
                try:
                    async with websockets.connect(HYPERLIQUID_WS_URL, ping_interval=20, ping_timeout=20, max_size=2**20) as socket:
                        for subscription in subscriptions:
                            await socket.send(json.dumps({"method": "subscribe", "subscription": subscription}))
                        async for raw in socket:
                            message = json.loads(raw)
                            channel, data = message.get("channel"), message.get("data", {})
                            received = int(time.time() * 1000)
                            if channel == "candle" and isinstance(data, dict) and data.get("s") == coin:
                                opened, closed = int(data["t"]), int(data.get("T", data["t"]))
                                candle = Candle(
                                    time=opened // 1000, open=float(data["o"]), high=float(data["h"]),
                                    low=float(data["l"]), close=float(data["c"]), volume=float(data.get("v", 0)),
                                )
                                yield {"type": "candle", "data": [candle.time, candle.open, candle.high, candle.low, candle.close, candle.volume], "closed": closed < received}
                            elif channel == "allMids" and isinstance(data, dict):
                                price_value = data.get("mids", {}).get(coin)
                                if price_value:
                                    snapshot = MarketSnapshot(
                                        symbol=symbol, price=float(price_value), change24h=None, volume24h=None,
                                        quoteVolume24h=None, high24h=None, low24h=None, source="Hyperliquid Perpetual",
                                        eventTime=received, receivedAt=received, latencyMs=0, status="live",
                                    )
                                    yield {"type": "market", "data": [snapshot.symbol, snapshot.price, snapshot.eventTime, snapshot.receivedAt]}
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Hyperliquid market websocket disconnected", extra={"symbol": symbol, "interval": interval})
                    await asyncio.sleep(1)
            return
        endpoint = SPOT_WS
        streams = [f"{symbol.lower()}@kline_{interval}", f"{symbol.lower()}@ticker"]
        url = f"{endpoint}?streams={'/'.join(streams)}"
        while True:
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20, max_size=2**20) as socket:
                    async for raw in socket:
                        msg = json.loads(raw)
                        data = msg.get("data", msg)
                        stream = msg.get("stream", "")
                        received = int(time.time() * 1000)
                        if "kline" in stream or "kline" in data:
                            row = data["k"]
                            candle = Candle(time=int(row["t"] // 1000), open=float(row["o"]), high=float(row["h"]), low=float(row["l"]), close=float(row["c"]), volume=float(row["v"]))
                            yield {"type": "candle", "data": candle.model_dump(), "closed": bool(row.get("x", False))}
                        elif "ticker" in stream:
                            event = int(data.get("E", received))
                            snapshot = MarketSnapshot(symbol=symbol, price=float(data["c"]), change24h=float(data["P"]), volume24h=float(data["v"]), high24h=float(data["h"]), low24h=float(data["l"]), source=self.market_source(market), eventTime=event, receivedAt=received, latencyMs=max(0, received-event), status="live")
                            yield {"type": "market", "data": snapshot.model_dump()}
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("market websocket disconnected", extra={"symbol": symbol, "market": market})
                await asyncio.sleep(1)

service: MarketService

@asynccontextmanager
async def lifespan(_: FastAPI):
    global service
    service = MarketService()
    service.flow_store = FlowStore()
    try:
        await asyncio.to_thread(service.flow_store.initialize)
    except Exception as error:
        # Flow persistence is auxiliary; a stale/unavailable Postgres URL must
        # not prevent the market API and chart feeds from starting.
        log.warning(
            "Flow Postgres initialization failed; falling back to SQLite",
            extra={"error_type": type(error).__name__},
        )
        service.flow_store.use_sqlite_fallback()
        await asyncio.to_thread(service.flow_store.initialize)
    service.signal_alert_task = asyncio.create_task(signal_alert_monitor_loop())
    yield
    market_tasks = list(service.market_stream_tasks.values())
    for task in market_tasks:
        task.cancel()
    await asyncio.gather(*market_tasks, return_exceptions=True)
    if service.flow_store:
        await asyncio.to_thread(service.flow_store.close)
    await service.close()

app = FastAPI(title="NEXUS Market API", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

def decode_market_token(token: str, expected_use: str) -> dict[str, Any] | None:
    secret = os.getenv("NEXUS_MARKET_TOKEN_SECRET", "")
    if len(secret) < 32:
        return None
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"], issuer="nexus-terminal-web", audience="nexus-market-api")
        return claims if claims.get("token_use") == expected_use and isinstance(claims.get("email"), str) else None
    except jwt.PyJWTError:
        return None

def verify_market_token(token: str, expected_use: str) -> bool:
    return decode_market_token(token, expected_use) is not None

def allow_api_request(email: str, now: float | None = None) -> tuple[bool, int]:
    current = time.monotonic() if now is None else now
    window = api_request_windows.setdefault(email, deque())
    while window and current - window[0] >= 60:
        window.popleft()
    # Keep the full beta allowance even when Render still has an older
    # Blueprint value configured; the supported cap remains 600/min per account.
    request_limit = max(600, positive_int_setting("BETA_API_REQUESTS_PER_MINUTE", 600, 600))
    if len(window) >= request_limit:
        retry_after = max(1, math.ceil(60 - (current - window[0])))
        return False, retry_after
    window.append(current)
    return True, 0

@app.middleware("http")
async def require_market_auth(request: Request, call_next):
    if not request.url.path.startswith("/api/") or request.method == "OPTIONS":
        return await call_next(request)
    if len(os.getenv("NEXUS_MARKET_TOKEN_SECRET", "")) < 32:
        return JSONResponse(status_code=503, content={"detail": "Market API authentication is not configured"})
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    claims = decode_market_token(token, "api") if scheme.lower() == "bearer" and token else None
    if claims is None:
        return JSONResponse(status_code=401, content={"detail": "Valid market API token required"})
    allowed, retry_after = allow_api_request(str(claims["email"]))
    if not allowed:
        log.warning("Market API request rate-limited", extra={"path": request.url.path, "retry_after": retry_after})
        return JSONResponse(status_code=429, content={"detail": "Limite temporário da API atingido; aguarde antes de tentar novamente."}, headers={"Retry-After": str(retry_after)})
    return await call_next(request)

ALLOWED_ORIGINS = {origin.strip() for origin in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if origin.strip()}
app.add_middleware(CORSMiddleware, allow_origins=list(ALLOWED_ORIGINS), allow_credentials=False, allow_methods=["GET"], allow_headers=["*"])

def validate_symbol(symbol: str) -> str:
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        raise HTTPException(400, f"MVP supports only: {', '.join(SYMBOLS)}")
    return symbol

def validate_market(market: str) -> str:
    if market not in {"spot", "perpetual"}:
        raise HTTPException(400, "Mercado inválido; use spot ou perpetual.")
    return market

@app.get("/health")
async def health():
    running_service = globals().get("service")
    store = running_service.flow_store if running_service else None
    return {
        "status": "ok", "service": "nexus-market-api", "symbols": SYMBOLS,
        "storage": store.storage if store else "unavailable",
        "storageDurable": store.durable if store else False,
        "time": int(time.time() * 1000),
    }

@app.get("/api/markets")
async def markets(market: str = Query("spot")):
    market = validate_market(market)
    if market == "perpetual":
        base, path = service.base_and_path(market, "ticker")
        try:
            rows = await service.request(base, path, {})
            tickers = rows if isinstance(rows, list) else [rows] if rows else []
            by_symbol = {str(row.get("symbol", "")).upper(): row for row in tickers}
            received = int(time.time() * 1000)
            snapshots, unavailable = [], []
            for symbol in SYMBOLS:
                row = by_symbol.get(hyperliquid_coin(symbol))
                if not row:
                    unavailable.append({"symbol": symbol, "reason": "Perpétuo não listado na Hyperliquid"})
                    continue
                try:
                    price = float(row["lastPrice"])
                    event_value = None
                    event = None
                    volume = float(row.get("volume", row.get("volume24h", 0)))
                    snapshots.append(MarketSnapshot(
                        symbol=symbol, price=price,
                        change24h=float(row["priceChangePercent"]) if row.get("priceChangePercent") is not None else None,
                        volume24h=volume, quoteVolume24h=float(row.get("quoteVolume", row.get("quoteVolume24h", price * volume))),
                        high24h=None, low24h=None,
                        source="Hyperliquid Perpetual", eventTime=event, receivedAt=received,
                        latencyMs=None,
                        status="live",
                    ).model_dump())
                except (KeyError, TypeError, ValueError) as error:
                    unavailable.append({"symbol": symbol, "reason": str(error)})
            return {"markets": snapshots, "unavailable": unavailable}
        except (httpx.HTTPError, HTTPException, ValueError, TypeError) as error:
            log.warning("Hyperliquid perpetual tickers unavailable: %s", error)
            raise HTTPException(502, "Não foi possível carregar os perpétuos da Hyperliquid.") from error
    results = await asyncio.gather(*(service.ticker(symbol, market) for symbol in SYMBOLS), return_exceptions=True)
    unavailable = []
    for index, item in enumerate(results):
        if isinstance(item, Exception):
            log.warning("market ticker unavailable", extra={"symbol": SYMBOLS[index], "market": market, "error": str(item)})
            unavailable.append({"symbol": SYMBOLS[index], "reason": str(item) or type(item).__name__})
    return {"markets": [item.model_dump() for item in results if isinstance(item, MarketSnapshot)], "unavailable": unavailable}

async def bingx_tradfi_request(path: str, params: dict[str, Any], ttl: float) -> Any:
    # Share the canonical cache key with service.request so candle history
    # fetched for the chart can also seed the indicator calculation.
    key = f"{BINGX_PERP_API}{path}?{json.dumps(params, sort_keys=True, separators=(',', ':'))}"
    async def load() -> Any:
        for attempt in range(3):
            async with service.request_slots:
                response = await service.client.get(f"https://open-api.bingx.com{path}", params=params, timeout=10)
            if response.status_code == 429 and attempt < 2:
                try:
                    retry_after = float(response.headers.get("Retry-After", "0"))
                except ValueError:
                    retry_after = 0
                await asyncio.sleep(min(max(retry_after, 0.5 * (attempt + 1)), 3.0))
                continue
            response.raise_for_status()
            payload = response.json()
            if str(payload.get("code", "0")) != "0":
                raise HTTPException(502, f"BingX market data error: {payload.get('msg', payload.get('code'))}")
            return payload.get("data")
        raise HTTPException(429, "BingX rate limit: tente novamente em instantes.")
    return await service.cache_value(key, ttl, load)

async def bingx_tradfi_catalog() -> list[dict[str, Any]]:
    rows = await bingx_tradfi_request("/openApi/swap/v2/quote/contracts", {}, 900)
    instruments: list[dict[str, Any]] = []
    for row in rows or []:
        symbol = str(row.get("symbol", "")).upper()
        asset = str(row.get("asset", "")).upper()
        if row.get("status") != 1 or str(row.get("apiStateOpen", "")).lower() != "true" or row.get("currency") != "USDT":
            continue
        if asset.startswith("NCFX"):
            category, label = "forex", str(row.get("displayName", symbol)).removesuffix("-USDT")
            if label.endswith("-USDT"):
                label = label[:-5]
            if len(label) == 6 and label.isalpha():
                label = f"{label[:3]}/{label[3:]}"
        elif symbol in TRADFI_INDEX_SYMBOLS:
            category, label = "indices", TRADFI_INDEX_SYMBOLS[symbol]
        elif symbol in TRADFI_COMMODITY_SYMBOLS:
            category, label = "commodities", TRADFI_COMMODITY_SYMBOLS[symbol]
        else:
            continue
        instruments.append({"symbol": symbol, "name": label, "category": category, "asset": asset, "minimumNotional": row.get("tradeMinUSDT"), "pricePrecision": row.get("pricePrecision"), "quantityPrecision": row.get("quantityPrecision")})
    return sorted(instruments, key=lambda item: (item["category"], item["name"]))

async def hyperliquid_stock_catalog(refresh: bool = False, response: Any = None) -> list[dict[str, Any]]:
    """Return active company instruments from HIP-3 xyz, excluding ETFs and non-equities."""
    if not refresh and service.hyperliquid_stock_assets and service.hyperliquid_stock_catalog_expires > time.monotonic():
        return list(service.hyperliquid_stock_assets.values())
    data = response or await service.hyperliquid_info({"type": "metaAndAssetCtxs", "dex": "xyz"})
    metadata = data[0] if isinstance(data, list) and data else {}
    contexts = data[1] if isinstance(data, list) and len(data) > 1 else []
    instruments: dict[str, dict[str, Any]] = {}
    today = datetime.now(timezone.utc).date().isoformat()
    for index, row in enumerate(metadata.get("universe", [])):
        coin = str(row.get("name", ""))
        ticker = coin.split(":", 1)[-1].upper()
        if not coin.startswith("xyz:") or ticker not in HYPERLIQUID_STOCK_TICKERS or row.get("isDelisted"):
            continue
        symbol = f"HL:{coin.upper()}"
        context = contexts[index] if index < len(contexts) else {}
        price = context.get("midPx") or context.get("markPx") or context.get("oraclePx")
        previous = context.get("prevDayPx")
        quote_volume = context.get("dayNtlVlm")
        instrument = {
            "symbol": symbol, "name": ticker, "category": "stocks", "asset": ticker,
            "coin": coin, "dex": "xyz", "pricePrecision": 2,
            "price": float(price) if price not in (None, "") else None,
            "previousClose": float(previous) if previous not in (None, "", "0") else None,
            "quoteVolume24h": float(quote_volume) if quote_volume not in (None, "") else 0.0,
        }
        instruments[symbol] = instrument
        service.tradfi_symbol_categories[symbol] = "stocks"
        if instrument["previousClose"]:
            TRADFI_DAILY_CLOSES[symbol] = {
                "close": instrument["previousClose"], "candleTime": int(time.time()) - 86_400,
                "referenceDate": today, "source": "Hyperliquid variação 24h · prevDayPx",
            }
        if instrument["price"]:
            await service.publish_tradfi_quote(
                symbol, instrument["price"], source="Hyperliquid HIP-3 · ações",
                quote_volume_24h=instrument["quoteVolume24h"],
            )
    service.hyperliquid_stock_assets = instruments
    service.hyperliquid_stock_catalog_expires = time.monotonic() + 120
    return list(instruments.values())

async def validate_bingx_tradfi_symbol(symbol: str) -> str:
    symbol = symbol.upper()
    catalog = await bingx_tradfi_catalog()
    if not any(item["symbol"] == symbol for item in catalog):
        raise HTTPException(404, "Índice ou par Forex indisponível na BingX.")
    return symbol

@app.get("/api/tradfi/contracts")
async def tradfi_contracts():
    try:
        stocks = await hyperliquid_stock_catalog()
        rates = []
        rate_universe: list[dict[str, Any]] = []
        rate_contexts: list[dict[str, Any]] = []
        try:
            rate_response = await service.hyperliquid_info({"type": "metaAndAssetCtxs", "dex": "para"})
            rate_universe = (rate_response[0] or {}).get("universe", []) if isinstance(rate_response, list) and rate_response else []
            rate_contexts = rate_response[1] if isinstance(rate_response, list) and len(rate_response) > 1 else []
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            log.warning("Hyperliquid Paragon catalogue unavailable; exposing configured Treasury contracts: %s", error)
        rate_rows = {
            str(row.get("name", "")).upper(): (index, row)
            for index, row in enumerate(rate_universe)
            if not row.get("isDelisted")
        }
        for symbol, descriptor in HYPERLIQUID_ASSETS.items():
            if descriptor.get("category") != "rates" or descriptor.get("name") is None:
                continue
            active_rate = rate_rows.get(descriptor["coin"].upper())
            rate_index = active_rate[0] if active_rate else -1
            context = rate_contexts[rate_index] if 0 <= rate_index < len(rate_contexts) else {}
            rates.append({"symbol": symbol, "name": descriptor["name"], "category": "rates", "asset": descriptor["coin"].split(":", 1)[-1], "coin": descriptor["coin"], "dex": "para", "pricePrecision": 3, "price": float(context.get("midPx") or context.get("markPx") or context.get("oraclePx") or 0) or None, "previousClose": float(context.get("prevDayPx") or 0) or None, "quoteVolume24h": float(context.get("dayNtlVlm") or 0)})
        try:
            instruments = await bingx_tradfi_catalog()
        except (httpx.HTTPError, ValueError, KeyError) as error:
            log.warning("BingX TradFi catalogue unavailable; returning available Hyperliquid assets: %s", error)
            if stocks or rates:
                return {"source": "Hyperliquid HIP-3 · ações e Treasuries", "receivedAt": int(time.time() * 1000), "instruments": [*stocks, *rates]}
            raise
        return {"source": "BingX TradFi + Hyperliquid HIP-3 · ações e Treasuries", "receivedAt": int(time.time() * 1000), "instruments": [*instruments, *stocks, *rates]}
    except (httpx.HTTPError, ValueError, KeyError) as error:
        log.warning("BingX TradFi contract list unavailable: %s", error)
        raise HTTPException(502, "Não foi possível carregar os contratos TradFi da BingX.") from error

async def refresh_tradfi_daily_closes() -> None:
    """Warm requested contracts' last completed daily close once per UTC day."""
    while TRADFI_DAILY_CLOSES_PENDING:
        _, instrument = TRADFI_DAILY_CLOSES_PENDING.popitem()
        symbol = instrument["symbol"]
        now = datetime.now(timezone.utc)
        reference_date = now.date().isoformat()
        day_start_ms = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        cached = TRADFI_DAILY_CLOSES.get(symbol)
        if cached and cached.get("referenceDate") == reference_date:
            continue
        try:
            rows = await bingx_tradfi_request(
                "/openApi/swap/v2/quote/klines",
                {"symbol": symbol, "interval": "1d", "limit": 3, "endTime": int(time.time() * 1000)},
                3600,
            )
            completed = [row for row in rows or [] if int(row["time"]) < day_start_ms]
            if completed:
                previous = max(completed, key=lambda row: int(row["time"]))
                TRADFI_DAILY_CLOSES[symbol] = {
                    "close": float(previous["close"]),
                    "candleTime": int(previous["time"] // 1000),
                    "referenceDate": reference_date,
                    "source": "BingX último candle diário fechado · UTC",
                }
                # Refresh the live row as soon as its daily reference becomes available.
                latest = service.tradfi_prices.get(symbol)
                if latest:
                    await service.publish_tradfi_quote(symbol, latest["price"], latest["eventTime"])
        except (httpx.HTTPError, HTTPException, ValueError, KeyError, TypeError) as error:
            log.info("BingX TradFi daily reference unavailable", extra={"symbol": symbol, "error": str(error)})
        # The public Kline endpoint is rate limited. Spread the warm-up across
        # contracts rather than bursting one historical request per watchlist row.
        await asyncio.sleep(1.05)

@app.get("/api/tradfi/watchlist")
async def tradfi_watchlist(category: str = Query("indices")):
    if category not in {"indices", "forex", "commodities", "stocks", "rates"}:
        raise HTTPException(400, "Categoria TradFi inválida.")
    if category == "stocks":
        try:
            selected = await hyperliquid_stock_catalog()
            quotes = []
            for item in selected:
                current = service.tradfi_prices.get(item["symbol"], {})
                price = current.get("price", item.get("price"))
                previous = item.get("previousClose")
                change = ((price / previous) - 1) * 100 if price is not None and previous else None
                quotes.append({
                    "symbol": item["symbol"], "price": price, "previousClose": previous,
                    "changePercent": round(change, 4) if change is not None else None,
                    "referenceTime": int(time.time()) - 86_400 if previous else None,
                    "quoteVolume24h": current.get("quoteVolume24h", item.get("quoteVolume24h", 0)),
                    "source": "Hyperliquid HIP-3 · variação 24h",
                })
            return {"category": category, "quotes": quotes, "receivedAt": int(time.time() * 1000),
                    "reference": "Variação 24h conforme prevDayPx da Hyperliquid.", "referenceStatus": "ready"}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            log.warning("Hyperliquid stock watchlist unavailable: %s", error)
            raise HTTPException(502, "Não foi possível atualizar ações da Hyperliquid HIP-3.") from error
    if category == "rates":
        try:
            contracts = await tradfi_contracts()
            selected = [item for item in contracts["instruments"] if item["category"] == "rates"]
            quotes = []
            for item in selected:
                current = service.tradfi_prices.get(item["symbol"], {})
                price = current.get("price", item.get("price"))
                previous = item.get("previousClose")
                change = ((price / previous) - 1) * 100 if price is not None and previous else None
                quotes.append({"symbol": item["symbol"], "price": price, "previousClose": previous, "changePercent": round(change, 4) if change is not None else None, "referenceTime": int(time.time()) - 86_400 if previous else None, "quoteVolume24h": current.get("quoteVolume24h", item.get("quoteVolume24h", 0)), "source": "Hyperliquid HIP-3 · Paragon"})
            return {"category": category, "quotes": quotes, "receivedAt": int(time.time() * 1000), "reference": "Variação de 24h conforme prevDayPx da Hyperliquid.", "referenceStatus": "ready"}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise HTTPException(502, "Não foi possível atualizar os Treasuries da Hyperliquid HIP-3.") from error
    catalog = await bingx_tradfi_catalog()
    selected = [item for item in catalog if item["category"] == category]
    service.ensure_tradfi_ticker_stream()
    service.tradfi_symbol_categories.update({item["symbol"]: item["category"] for item in selected})
    reference_date = datetime.now(timezone.utc).date().isoformat()
    global TRADFI_DAILY_CLOSES_TASK
    stale = [item for item in selected if TRADFI_DAILY_CLOSES.get(item["symbol"], {}).get("referenceDate") != reference_date]
    TRADFI_DAILY_CLOSES_PENDING.update({item["symbol"]: item for item in stale})
    if stale:
        if TRADFI_DAILY_CLOSES_TASK is None or TRADFI_DAILY_CLOSES_TASK.done():
            TRADFI_DAILY_CLOSES_TASK = asyncio.create_task(refresh_tradfi_daily_closes())
    try:
        rows = await bingx_tradfi_request("/openApi/swap/v2/quote/ticker", {}, 5)
        tickers = rows if isinstance(rows, list) else [rows] if rows else []
        by_symbol = {str(row.get("symbol", "")).upper(): row for row in tickers}
        quotes = []
        for item in selected:
            symbol = item["symbol"]
            ticker = by_symbol.get(symbol, {})
            try:
                price = float(ticker["lastPrice"])
            except (KeyError, TypeError, ValueError):
                price = None
            reference = TRADFI_DAILY_CLOSES.get(symbol)
            previous_close = reference.get("close") if reference and reference.get("referenceDate") == reference_date else None
            change_percent = ((price - previous_close) / previous_close * 100) if price is not None and previous_close else None
            quotes.append({
                "symbol": symbol, "price": price, "previousClose": previous_close,
                "changePercent": round(change_percent, 4) if change_percent is not None else None,
                "referenceTime": reference.get("candleTime") if previous_close is not None else None,
                "source": "BingX ticker + fechamento diário anterior UTC",
            })
        return {"category": category, "quotes": quotes, "receivedAt": int(time.time() * 1000),
                "reference": "Último candle diário fechado (UTC); cotação em lote BingX.",
                "referenceStatus": "ready" if all(row["previousClose"] is not None for row in quotes) else "loading"}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        log.warning("BingX TradFi watchlist quotes unavailable", extra={"category": category, "error": str(error)})
        raise HTTPException(502, "Não foi possível atualizar as cotações da watchlist BingX.") from error

@app.get("/api/tradfi/macro")
async def tradfi_macro():
    service.ensure_tradfi_ticker_stream()
    global TRADFI_DAILY_CLOSES_TASK
    async def build_snapshot() -> dict[str, Any]:
        global TRADFI_DAILY_CLOSES_TASK
        # Coalesce the dashboard's frequent refreshes so daily history queries and chart
        # series are shared across users instead of repeated for each browser poll.
        catalog = [{"symbol": symbol, "category": metadata["category"]} for symbol, metadata in MACRO_ASSETS.items()]
        now_ms = int(time.time() * 1000)
        symbols = [item["symbol"] for item in catalog]
        reference_date = datetime.now(timezone.utc).date().isoformat()
        bingx_symbols = [symbol for symbol in symbols if not symbol.startswith("HL:") and MACRO_ASSETS[symbol].get("source") != "Binance Spot"]
        stale_closes = [symbol for symbol in bingx_symbols if TRADFI_DAILY_CLOSES.get(symbol, {}).get("referenceDate") != reference_date]
        TRADFI_DAILY_CLOSES_PENDING.update({symbol: {"symbol": symbol} for symbol in stale_closes})
        if stale_closes and (TRADFI_DAILY_CLOSES_TASK is None or TRADFI_DAILY_CLOSES_TASK.done()):
            TRADFI_DAILY_CLOSES_TASK = asyncio.create_task(refresh_tradfi_daily_closes())
        daily_closes = {
            symbol: reference for symbol, reference in TRADFI_DAILY_CLOSES.items()
            if reference.get("referenceDate") == reference_date
        }
        history: dict[str, list[dict[str, Any]]] = {}
        if service.flow_store:
            try:
                # Keep one hour of headroom so the 24h chart can select a true pre-window baseline.
                history = await asyncio.to_thread(service.flow_store.tradfi_price_history, symbols, now_ms - 25 * 60 * 60_000)
            except Exception:
                log.exception("TradFi macro history query failed")
            try:
                # Correlation maps need a full common session even when one venue
                # stopped updating during a market closure. Fetch only their compact
                # basket at the retained-history horizon; the API snapshot sends
                # windowed/downsampled maps rather than these raw rows.
                deep_history = await service.correlation_history(now_ms - 7 * 24 * 60 * 60_000)
                for symbol, points in deep_history.items():
                    by_time = {int(item["time"]): item for item in history.get(symbol, [])}
                    by_time.update({int(item["time"]): item for item in points})
                    history[symbol] = [by_time[stamp] for stamp in sorted(by_time)]
            except Exception:
                log.exception("TradFi correlation history query failed")
        correlation_symbols = set(MACRO_CORRELATION_HISTORY_SYMBOLS)
        cutoff_ms = now_ms - 25 * 60 * 60_000
        deep_cutoff_ms = now_ms - 7 * 24 * 60 * 60_000
        for symbol, points in service.tradfi_samples.items():
            if symbol in MACRO_ASSETS:
                history_cutoff = deep_cutoff_ms if symbol in correlation_symbols else cutoff_ms
                by_time: dict[int, dict[str, Any]] = {}
                for item in [*history.get(symbol, []), *points]:
                    if not isinstance(item, dict):
                        continue
                    try:
                        sample_time = int(item.get("time", 0))
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if sample_time >= history_cutoff:
                        by_time[sample_time] = {**item, "time": sample_time}
                history[symbol] = sorted(by_time.values(), key=lambda item: item["time"])
        storage = service.flow_store.storage if service.flow_store else "unavailable"
        durable = service.flow_store.durable if service.flow_store else False
        try:
            snapshot = build_macro_snapshot(catalog, history, service.tradfi_prices, now_ms, storage, durable, daily_closes)
        except Exception:
            log.exception("TradFi macro snapshot failed; returning a live-only degraded snapshot")
            snapshot = build_macro_snapshot(catalog, {}, service.tradfi_prices, now_ms, storage, durable, {})
            snapshot["status"] = "degraded"
        return service.apply_macro_persistence(snapshot, now_ms)

    return await service.cache_value("tradfi-macro-snapshot", 15, build_snapshot)

@app.get("/api/tradfi/candles")
async def tradfi_candles(symbol: str = Query(...), interval: str = Query("5m"), limit: int = Query(240, ge=20, le=500)):
    symbol = symbol.upper()
    if interval not in {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}:
        raise HTTPException(400, "Intervalo TradFi inválido.")
    stock = service.hyperliquid_stock_assets.get(symbol)
    hyperliquid_asset = HYPERLIQUID_ASSETS.get(symbol)
    if stock is None and not (hyperliquid_asset and hyperliquid_asset.get("category") == "rates"):
        symbol = await validate_bingx_tradfi_symbol(symbol)
    try:
        if stock or hyperliquid_asset and hyperliquid_asset.get("category") == "rates":
            coin = stock["coin"] if stock else hyperliquid_asset["coin"]
            rows = await service.request(HYPERLIQUID_INFO_API, "klines", {"coin": coin, "interval": interval, "limit": limit})
            candles = [{"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])} for row in rows or []]
            dex = "xyz" if stock else "para"
            return {"symbol": symbol, "interval": interval, "candles": candles, "source": f"Hyperliquid HIP-3 · DEX {dex}", "receivedAt": int(time.time() * 1000)}
        rows = await bingx_tradfi_request("/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": interval, "limit": limit}, 45)
        candles = [{"time": int(row["time"] // 1000), "open": float(row["open"]), "high": float(row["high"]), "low": float(row["low"]), "close": float(row["close"]), "volume": float(row.get("volume", 0))} for row in rows or []]
        return {"symbol": symbol, "interval": interval, "candles": candles, "source": "BingX USDT-M Perpetual", "receivedAt": int(time.time() * 1000)}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        log.warning("TradFi candles unavailable", extra={"symbol": symbol, "interval": interval, "error": str(error)})
        raise HTTPException(502, "Candles indisponíveis para este ativo ou sessão.") from error

@app.get("/api/tradfi/indicators")
async def tradfi_indicators(
    symbol: str = Query(...), interval: str = Query("5m"),
    history_limit: int = Query(300, ge=20, le=1000),
    include_profiles: bool = Query(False),
    dv_volume_high: float = Query(1.8, ge=1, le=10),
    dv_volume_low: float = Query(0.7, ge=0, le=2),
    dv_spread_wide: float = Query(1.5, ge=0.1, le=10),
    dv_spread_narrow: float = Query(0.7, ge=0, le=2),
    dv_close_extreme: float = Query(0.7, ge=0.5, le=1),
    dv_average_periods: int = Query(20, ge=5, le=100),
):
    """Volatility, anchored levels and deterministic signals from public TradFi OHLCV."""
    symbol = symbol.upper()
    instrument = service.hyperliquid_stock_assets.get(symbol)
    if instrument is None and HYPERLIQUID_ASSETS.get(symbol, {}).get("category") == "rates":
        instrument = {**HYPERLIQUID_ASSETS[symbol], "symbol": symbol, "name": HYPERLIQUID_ASSETS[symbol]["name"]}
    if instrument is None:
        catalog = await bingx_tradfi_catalog()
        instrument = next((item for item in catalog if item["symbol"] == symbol), None)
    if instrument is None:
        raise HTTPException(404, "Índice ou par Forex indisponível na BingX.")
    if interval not in {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}:
        raise HTTPException(400, "Intervalo TradFi inválido.")
    profile_start_ms, profile_end_ms = _previous_sao_paulo_session(int(time.time() * 1000))
    try:
        if instrument.get("category") in {"stocks", "rates"}:
            coin = instrument["coin"]
            requests = [
                service.request(HYPERLIQUID_INFO_API, "klines", {"coin": coin, "interval": interval, "limit": history_limit}),
                service.request(HYPERLIQUID_INFO_API, "klines", {"coin": coin, "interval": "1d", "limit": 400}),
                service.request(HYPERLIQUID_INFO_API, "klines", {"coin": coin, "interval": "1h", "limit": 500}),
                service.request(HYPERLIQUID_INFO_API, "klines", {"coin": coin, "interval": "5m", "limit": 301}),
            ]
            if include_profiles:
                requests.append(_optional_profile_rows(service.request(HYPERLIQUID_INFO_API, "klines", {"coin": coin, "interval": "5m", "startTime": profile_start_ms, "endTime": profile_end_ms - 1, "limit": 500})))
            results = await asyncio.gather(*requests)
            rows, daily_rows, hourly_rows, vwap_source_rows = results[:4]
            profile_rows = results[4] if include_profiles else []
        else:
            requests = [
                bingx_tradfi_request("/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": interval, "limit": history_limit}, 45),
                bingx_tradfi_request("/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": "1d", "limit": 400}, 300),
                bingx_tradfi_request("/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": "1h", "limit": 500}, 60),
            ]
            if interval != "5m":
                requests.append(bingx_tradfi_request("/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": "5m", "limit": 301}, 45))
            if include_profiles:
                requests.append(_optional_profile_rows(bingx_tradfi_request("/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": "5m", "startTime": profile_start_ms, "endTime": profile_end_ms - 1, "limit": 500}, 300)))
            results = await asyncio.gather(*requests)
            if interval == "5m":
                rows, daily_rows, hourly_rows = results[:3]
                vwap_source_rows = rows
            else:
                rows, daily_rows, hourly_rows = results[:3]
                vwap_source_rows = results[3] if interval != "5m" else rows
            profile_rows = results[-1] if include_profiles else []

        def normalize(row: Any) -> dict[str, Any]:
            if isinstance(row, (list, tuple)):
                return {"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5] or 0)}
            return {"time": int(row["time"] // 1000), "open": float(row["open"]), "high": float(row["high"]), "low": float(row["low"]), "close": float(row["close"]), "volume": float(row.get("volume", 0))}

        candles = [normalize(row) for row in rows or []]
        daily = [normalize(row) for row in daily_rows or []]
        hourly = [normalize(row) for row in hourly_rows or []]
        vwap_candles = [candle for candle in (normalize(row) for row in vwap_source_rows or []) if candle["time"] * 1000 + 300_000 <= int(time.time() * 1000)]
        zones = calculate_zones(symbol, daily)
        source_label = f"Hyperliquid HIP-3 DEX {instrument.get('dex', 'xyz' if instrument.get('category') == 'stocks' else 'para')}" if instrument.get("category") in {"stocks", "rates"} else "BingX USDT-M TradFi"
        zones["source"] = f"{source_label} daily klines"

        # Keep levels aligned with the information that was available at each
        # closed intraday candle. The newest daily bar is the still-forming bar.
        closed_candles = candles[:-1]
        zones_by_candle: list[dict[str, Any] | None] = []
        zones_cache: dict[int, dict[str, Any]] = {}
        for candle in closed_candles:
            day_index = -1
            for index, daily_candle in enumerate(daily):
                if daily_candle["time"] + 86_400 <= candle["time"]:
                    day_index = index
                else:
                    break
            if day_index < 0 or day_index + 1 >= len(daily):
                zones_by_candle.append(None)
                continue
            if day_index not in zones_cache:
                history = daily[:day_index + 2]
                zones_cache[day_index] = calculate_zones(symbol, history)
                zones_cache[day_index]["source"] = f"{source_label} daily klines"
            zones_by_candle.append(zones_cache[day_index])

        reversal = build_reversal_signals(
            symbol, interval, closed_candles, zones_by_candle,
            min_sigma=1.0, min_score=50, cooldown=10, volume_enabled=True,
        )
        breakout = build_breakout_signals(symbol, interval, closed_candles)
        breakout["source"] = f"{source_label} OHLCV; candles fechados; compressão sem dados futuros"
        if instrument["category"] in {"indices", "forex", "stocks"}:
            trend = build_trend_signals(symbol, interval, closed_candles, source=f"{source_label} OHLCV")
        else:
            trend = {"symbol": symbol, "interval": interval, "status": "unsupported_category", "signals": [], "latest": None}
        utc_day_start_ms = int(datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        vwap_deviation = build_vwap_deviation_signals(
            symbol, interval, closed_candles, vwap_candles, signal_start_ms=utc_day_start_ms,
            source=f"{source_label} OHLCV · VWAP aproximada por candles de 5 min",
            volume_high=dv_volume_high, volume_low=dv_volume_low,
            spread_wide=dv_spread_wide, spread_narrow=dv_spread_narrow,
            close_extreme=dv_close_extreme, average_periods=dv_average_periods,
            vwap_interval_ms=300_000,
        )
        await _catalog_signal_result("tradfi", symbol, interval, "reversal", reversal)
        await _catalog_signal_result("tradfi", symbol, interval, "breakout", breakout)
        await _catalog_signal_result("tradfi", symbol, interval, "trend", trend)
        await _catalog_signal_result("tradfi", symbol, interval, "dv", vwap_deviation)

        # Candle VWAP is an OHLCV estimate, not trade-by-trade VWAP. Seed the
        # visible curves with prior daily candles from the active UTC period.
        vwap_totals = {name: [0.0, 0.0] for name in ("daily", "weekly", "monthly")}
        series: dict[str, list[dict[str, float | int]]] = {name: [] for name in vwap_totals}
        daily_moments = [0.0, 0.0, 0.0]
        daily_deviation: list[dict[str, float | int]] = []
        if candles:
            first_ms = candles[0]["time"] * 1000
            first_keys = _period_starts(first_ms)
            starts = dict(zip(vwap_totals, first_keys))
            first_day_start = starts["daily"]
            for daily_candle in daily[:-1]:
                stamp_ms = daily_candle["time"] * 1000
                if stamp_ms >= first_day_start:
                    continue
                day_key, week_key, month_key = _period_starts(stamp_ms)
                keys = {"daily": day_key, "weekly": week_key, "monthly": month_key}
                typical = (daily_candle["high"] + daily_candle["low"] + daily_candle["close"]) / 3
                volume = daily_candle["volume"]
                for name in ("weekly", "monthly"):
                    if keys[name] == starts[name] and volume > 0:
                        vwap_totals[name][0] += typical * volume
                        vwap_totals[name][1] += volume
            for hourly_candle in hourly[:-1]:
                stamp_ms = hourly_candle["time"] * 1000
                if stamp_ms < first_day_start or stamp_ms + 3_600_000 > first_ms:
                    continue
                hour_day, hour_week, hour_month = _period_starts(stamp_ms)
                keys = {"daily": hour_day, "weekly": hour_week, "monthly": hour_month}
                typical = (hourly_candle["high"] + hourly_candle["low"] + hourly_candle["close"]) / 3
                volume = hourly_candle["volume"]
                for name in vwap_totals:
                    if keys[name] == starts[name] and volume > 0:
                        vwap_totals[name][0] += typical * volume
                        vwap_totals[name][1] += volume
                if hour_day == starts["daily"] and volume > 0:
                    daily_moments[0] += typical * typical * volume
                    daily_moments[1] += typical * volume
                    daily_moments[2] += volume
            last_keys = starts.copy()
            for candle in candles:
                keys = dict(zip(vwap_totals, _period_starts(candle["time"] * 1000)))
                for name in vwap_totals:
                    if keys[name] != last_keys[name]:
                        vwap_totals[name] = [0.0, 0.0]
                        last_keys[name] = keys[name]
                        if name == "daily":
                            daily_moments = [0.0, 0.0, 0.0]
                    typical = (candle["high"] + candle["low"] + candle["close"]) / 3
                    volume = candle["volume"]
                    if volume > 0:
                        vwap_totals[name][0] += typical * volume
                        vwap_totals[name][1] += volume
                        if name == "daily":
                            daily_moments[0] += typical * typical * volume
                            daily_moments[1] += typical * volume
                            daily_moments[2] += volume
                    if vwap_totals[name][1] > 0:
                        series[name].append({"time": candle["time"], "value": vwap_totals[name][0] / vwap_totals[name][1]})
                        if name == "daily" and daily_moments[2] > 0:
                            daily_vwap = vwap_totals[name][0] / vwap_totals[name][1]
                            variance = daily_moments[0] / daily_moments[2] - 2 * daily_vwap * daily_moments[1] / daily_moments[2] + daily_vwap * daily_vwap
                            daily_deviation.append({"time": candle["time"], "value": math.sqrt(max(0.0, variance))})

        now_ms = int(time.time() * 1000)
        today_start, week_start, month_start = _period_starts(now_ms)
        previous_month_dt = datetime.fromtimestamp(month_start / 1000, timezone.utc)
        previous_month_dt = (previous_month_dt.replace(day=1) - timedelta(days=1)).replace(day=1)
        previous_month_start = int(previous_month_dt.timestamp() * 1000)
        completed_daily = daily[:-1]
        def extreme(start_ms: int, end_ms: int, field: str, mode: str) -> float | None:
            values = [float(item[field]) for item in completed_daily if start_ms <= item["time"] * 1000 < end_ms]
            return (max(values) if mode == "high" else min(values)) if values else None
        previous = {
            "day": {"high": extreme(today_start - 86_400_000, today_start, "high", "high"), "low": extreme(today_start - 86_400_000, today_start, "low", "low")},
            "week": {"high": extreme(week_start - 7 * 86_400_000, week_start, "high", "high"), "low": extreme(week_start - 7 * 86_400_000, week_start, "low", "low")},
            "month": {"high": extreme(previous_month_start, month_start, "high", "high"), "low": extreme(previous_month_start, month_start, "low", "low")},
        }
        previous_profile = _volume_profile_levels(profile_rows)
        overlays = {"symbol": symbol, "interval": interval, "timezone": "UTC", "vwap": series, "vwapBands": {"dailyDeviation": daily_deviation}, "previousSessionProfile": {"sessionStart": profile_start_ms // 1000, **previous_profile} if previous_profile else None, "previous": previous,
                    "source": f"{source_label} OHLCV · VWAP aproximada por preço típico e volume dos candles", "receivedAt": now_ms}
        return {"symbol": symbol, "interval": interval, "zones": zones, "overlays": overlays,
                "reversal": reversal, "breakout": breakout, "trend": trend, "vwapDeviation": vwap_deviation, "receivedAt": now_ms,
                "limitations": ["VWAPs e desvios são estimados com OHLCV, não com cada negócio individual.", "VWAP diária reinicia em 00:00 UTC; contratos TradFi podem ter pausas e sessões próprias.", "Sinais são calculados somente em candles fechados e não enviam ordens."]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as error:
        log.warning("TradFi indicators unavailable", extra={"symbol": symbol, "interval": interval, "error": str(error)})
        raise HTTPException(502, "Não foi possível calcular os indicadores TradFi com o histórico disponível.") from error

@app.get("/api/tradfi/market")
async def tradfi_market(symbol: str = Query(...)):
    symbol = symbol.upper()
    stock = service.hyperliquid_stock_assets.get(symbol)
    hyperliquid_rate = HYPERLIQUID_ASSETS.get(symbol)
    if stock is None and not (hyperliquid_rate and hyperliquid_rate.get("category") == "rates"):
        symbol = await validate_bingx_tradfi_symbol(symbol)
    try:
        if stock or hyperliquid_rate and hyperliquid_rate.get("category") == "rates":
            asset = stock or hyperliquid_rate
            live_quote = service.tradfi_prices.get(symbol, {})
            price = float(live_quote.get("price") or (stock or {}).get("price") or 0)
            reference = TRADFI_DAILY_CLOSES.get(symbol, {})
            previous = float(reference.get("close") or (stock or {}).get("previousClose") or 0)
            change = ((price / previous) - 1) * 100 if price > 0 and previous > 0 else 0
            dex = "xyz" if stock else "para"
            return {"symbol": symbol, "source": f"Hyperliquid HIP-3 · DEX {dex}", "receivedAt": int(time.time() * 1000),
                "ticker": {"price": price, "change24h": change, "high24h": None, "low24h": None,
                           "quoteVolume24h": float(live_quote.get("quoteVolume24h", (stock or {}).get("quoteVolume24h", 0)) or 0), "eventTime": int(live_quote.get("eventTime", time.time() * 1000))}}
        ticker = await bingx_tradfi_request("/openApi/swap/v2/quote/ticker", {"symbol": symbol}, 3)
        return {"symbol": symbol, "source": "BingX USDT-M Perpetual", "receivedAt": int(time.time() * 1000), "ticker": {"price": float(ticker["lastPrice"]), "change24h": float(ticker.get("priceChangePercent", 0)), "high24h": float(ticker.get("highPrice", 0)), "low24h": float(ticker.get("lowPrice", 0)), "quoteVolume24h": float(ticker.get("quoteVolume", 0)), "eventTime": int(ticker.get("closeTime", 0))}}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        log.warning("TradFi market data unavailable", extra={"symbol": symbol, "error": str(error)})
        raise HTTPException(502, "Dados ao vivo indisponíveis. O contrato pode estar fora da sessão.") from error

@app.get("/api/candles")
async def candles(symbol: str = Query("BTCUSDT"), interval: str = Query("5m"), market: str = Query("spot"), limit: int = Query(240, ge=10, le=500)):
    symbol, market = validate_symbol(symbol), validate_market(market)
    if not market_supports_interval(market, interval):
        raise HTTPException(400, "Unsupported candle interval")
    base, path = service.base_and_path(market, "klines")
    try:
        rows = await service.request(base, path, {"symbol": symbol, "interval": interval, "limit": limit})
    except (httpx.HTTPError, HTTPException) as error:
        log.exception("candle request failed", extra={"symbol": symbol, "market": market, "interval": interval})
        raise HTTPException(502, f"Unable to load {service.market_source(market)} candles: {error}") from error
    return {"candles": [Candle(time=int(r[0] // 1000), open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5])).model_dump() for r in rows], "source": service.market_source(market), "receivedAt": int(time.time() * 1000), "coverage": "exchange historical OHLCV"}

def _period_starts(timestamp_ms: int) -> tuple[int, int, int]:
    moment = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc)
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    week = day - timedelta(days=day.weekday())
    month = day.replace(day=1)
    return int(day.timestamp() * 1000), int(week.timestamp() * 1000), int(month.timestamp() * 1000)

def _previous_sao_paulo_session(timestamp_ms: int) -> tuple[int, int]:
    zone = ZoneInfo("America/Sao_Paulo")
    local_day = datetime.fromtimestamp(timestamp_ms / 1000, zone).date()
    current_start = datetime.combine(local_day, datetime.min.time(), zone)
    previous_start = current_start - timedelta(days=1)
    return int(previous_start.timestamp() * 1000), int(current_start.timestamp() * 1000)

async def _catalog_signal_result(market: str, symbol: str, interval: str, strategy: str, result: dict[str, Any]) -> None:
    if not service.flow_store:
        return
    zone = ZoneInfo("America/Sao_Paulo")
    rows = []
    for signal in result.get("signals", []):
        if signal.get("qualified") is False:
            continue
        signal_time = int(signal.get("time", 0))
        price = signal.get("price")
        if signal_time <= 0 or price is None:
            continue
        time_ms = signal_time * 1000
        session_key = datetime.fromtimestamp(time_ms / 1000, zone).date().isoformat()
        rows.append((market, symbol.upper(), interval, strategy, time_ms, session_key, str(signal.get("direction", "")), float(price), json.dumps(signal, separators=(",", ":"))))
    if rows:
        try:
            await asyncio.to_thread(service.flow_store.save_strategy_signals, rows)
        except Exception:
            log.exception("Unable to persist %s signals for %s (%s)", strategy, symbol, market)

def _market_request_owner(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    claims = decode_market_token(token, "api") if scheme.lower() == "bearer" else None
    if not claims:
        raise HTTPException(401, "Sessão de API inválida.")
    owner = str(claims.get("email", ""))
    if owner.startswith("guest-"):
        profile = request.headers.get("x-nexus-alert-profile", "")
        if profile:
            import uuid
            try:
                owner = f"guest-profile:{uuid.UUID(profile)}"
            except ValueError as error:
                raise HTTPException(400, "Código de perfil de alertas inválido.") from error
    return owner

def _signal_push_keys() -> tuple[str, str] | None:
    seed = os.getenv("NEXUS_PUSH_VAPID_SEED", "").strip()
    if not seed:
        return None
    order = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
    scalar = int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest(), "big") % (order - 1) + 1
    private_bytes = scalar.to_bytes(32, "big")
    private_b64 = base64.urlsafe_b64encode(private_bytes).decode("ascii").rstrip("=")
    private_key = ec.derive_private_key(scalar, ec.SECP256R1())
    public_bytes = private_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    public_b64 = base64.urlsafe_b64encode(public_bytes).decode("ascii").rstrip("=")
    return private_b64, public_b64

async def _signal_alert_assets() -> list[dict[str, str]]:
    assets = [dict(item) for item in SIGNAL_ALERT_CORE_ASSETS]
    try:
        forex = await bingx_tradfi_catalog()
        eurusd = next((item for item in forex if item.get("category") == "forex" and ("EURUSD" in str(item.get("asset", "")).upper() or "EUR/USD" in str(item.get("name", "")).upper())), None)
        if eurusd:
            assets.append({"id": f"tradfi|{eurusd['symbol']}", "market": "tradfi", "symbol": str(eurusd["symbol"]), "label": "EUR/USD", "category": "forex"})
    except (httpx.HTTPError, HTTPException, ValueError, KeyError) as error:
        log.warning("Unable to resolve EUR/USD for signal alerts: %s", error)
    return assets

async def _refresh_strategy_results(market: str, symbol: str, interval: str, strategies: list[str], history_limit: int = 1000) -> dict[str, dict[str, Any]]:
    selected = [name for name in dict.fromkeys(strategies) if name in SIGNAL_ALERT_STRATEGIES]
    if not selected:
        return {}
    if market == "tradfi":
        result = await tradfi_indicators(
            symbol, interval, history_limit=history_limit,
            dv_volume_high=1.8, dv_volume_low=0.7, dv_spread_wide=1.5,
            dv_spread_narrow=0.7, dv_close_extreme=0.7, dv_average_periods=20,
        )
        return {name: result.get(key, {}) for name, key in (("reversal", "reversal"), ("breakout", "breakout"), ("trend", "trend"), ("dv", "vwapDeviation")) if name in selected}

    calls: dict[str, Any] = {}
    if "reversal" in selected:
        calls["reversal"] = reversal_signals(
            symbol=symbol, interval=interval, market=market, history_limit=history_limit,
            min_sigma=1.0, touch_tolerance=0.001, min_score=50, cooldown=10,
            buy_enabled=True, sell_enabled=True, garch_enabled=True, hv_enabled=True, volume_enabled=True,
        )
    if "breakout" in selected:
        calls["breakout"] = breakout_signals(
            symbol=symbol, interval=interval, market=market, history_limit=history_limit,
            compression_percentile=10, volume_multiple=2.0, breakout_atr_multiple=0.15,
            range_lookback=20, volume_lookback=20, cooldown=10, buy_enabled=True, sell_enabled=True,
        )
    if "trend" in selected and interval == "5m":
        calls["trend"] = trend_signals(symbol=symbol, interval=interval, market=market, history_limit=history_limit)
    if "dv" in selected:
        calls["dv"] = vwap_deviation_signals(
            symbol=symbol, interval=interval, market=market, history_limit=3000,
            volume_high=1.8, volume_low=0.7, spread_wide=1.5, spread_narrow=0.7,
            close_extreme=0.7, average_periods=20,
        )
    names = list(calls)
    outcomes = await asyncio.gather(*calls.values(), return_exceptions=True)
    results: dict[str, dict[str, Any]] = {}
    for name, outcome in zip(names, outcomes):
        if isinstance(outcome, Exception):
            log.warning("Signal refresh failed for alert monitor", extra={"symbol": symbol, "market": market, "strategy": name, "error": str(outcome)})
            continue
        results[name] = outcome
    return results

async def _send_signal_push(owner: str, subscription: dict[str, Any], payload: dict[str, Any]) -> bool:
    keys = _signal_push_keys()
    if not keys:
        return False
    private_key, _ = keys
    def send() -> None:
        webpush(
            subscription_info=subscription,
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=private_key,
            vapid_claims={"sub": os.getenv("NEXUS_PUSH_VAPID_SUBJECT", "mailto:postmaster@nexus-terminal-web.onrender.com")},
            ttl=86_400,
        )
    try:
        await asyncio.to_thread(send)
        return True
    except WebPushException as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        log.warning("Web push delivery failed", extra={"status": status, "endpoint_host": str(subscription.get("endpoint", "")).split("/")[2] if subscription.get("endpoint") else ""})
        if status in {404, 410} and service.flow_store:
            await asyncio.to_thread(service.flow_store.delete_signal_push_subscription, owner, str(subscription.get("endpoint", "")))
        return False
    except Exception as error:
        log.warning("Web push delivery failed: %s", type(error).__name__)
        return False

async def signal_alert_monitor_loop() -> None:
    await asyncio.sleep(8)
    while True:
        try:
            store = service.flow_store
            if not store:
                await asyncio.sleep(30)
                continue
            preferences = await asyncio.to_thread(store.signal_alert_preferences)
            active = [item for item in preferences if item.get("enabled") and item.get("assets") and item.get("strategies")]
            if not active:
                await asyncio.sleep(30)
                continue
            options = {item["id"]: item for item in await _signal_alert_assets()}
            owners_by_asset: dict[str, list[dict[str, Any]]] = {}
            for preference in active:
                for asset_id in preference["assets"]:
                    if asset_id in options:
                        owners_by_asset.setdefault(asset_id, []).append(preference)
            now_ms = int(time.time() * 1000)
            for asset_id, owners in owners_by_asset.items():
                asset = options[asset_id]
                strategies = sorted({strategy for owner in owners for strategy in owner["strategies"] if strategy in SIGNAL_ALERT_STRATEGIES})
                try:
                    results = await _refresh_strategy_results(asset["market"], asset["symbol"], "5m", strategies, 1000)
                except Exception as error:
                    log.warning("Signal alert asset refresh failed", extra={"asset": asset_id, "error": str(error)})
                    continue
                for strategy, result in results.items():
                    for signal in result.get("signals", []):
                        signal_time = int(signal.get("time", 0))
                        signal_time_ms = signal_time * 1000
                        if signal_time_ms <= now_ms - 10 * 60_000:
                            continue
                        for preference in owners:
                            if strategy not in preference["strategies"]:
                                continue
                            signal_key = f"{asset['market']}|{asset['symbol']}|5m|{strategy}|{signal_time}"
                            direction = str(signal.get("direction", ""))
                            strategy_label = {"reversal": "Reversão", "breakout": "Rompimento", "dv": "DV", "trend": "TREND"}.get(strategy, strategy)
                            payload = {
                                "id": signal_key, "title": f"NEXUS · {strategy_label} {direction}",
                                "body": f"{asset['label']} · {fmt_price_for_alert(signal.get('price'))} · sinal confirmado no gráfico de 5 min.",
                                "url": f"/signals?market={asset['market']}&symbol={asset['symbol']}&strategy={strategy}",
                                "market": asset["market"], "symbol": asset["symbol"], "interval": "5m",
                                "strategy": strategy, "direction": direction,
                                "price": signal.get("price"), "time": signal_time_ms,
                            }
                            inserted = await asyncio.to_thread(store.save_signal_alert_event, preference["owner"], signal_key, signal_time_ms, payload)
                            if not inserted:
                                continue
                            subscriptions = await asyncio.to_thread(store.signal_push_subscriptions, preference["owner"])
                            await asyncio.gather(*(_send_signal_push(preference["owner"], item["subscription"], payload) for item in subscriptions), return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Signal alert monitor loop failed")
        await asyncio.sleep(30)

def fmt_price_for_alert(value: Any) -> str:
    try:
        return f"{float(value):,.8g}"
    except (TypeError, ValueError, OverflowError):
        return "preço indisponível"

@app.get("/api/signal-alerts/options")
async def signal_alert_options():
    return {"assets": await _signal_alert_assets(), "strategies": sorted(SIGNAL_ALERT_STRATEGIES)}

@app.get("/api/signal-alerts")
async def get_signal_alert_settings(request: Request):
    owner = _market_request_owner(request)
    store = service.flow_store
    if not store:
        raise HTTPException(503, "Armazenamento de alertas indisponível.")
    saved = await asyncio.to_thread(store.signal_alert_preferences, owner)
    subscriptions = await asyncio.to_thread(store.signal_push_subscriptions, owner)
    history = await asyncio.to_thread(store.signal_alert_history, owner, 50)
    vapid = _signal_push_keys()
    assets = await _signal_alert_assets()
    return {"preferences": saved[0] if saved else {"assets": [item["id"] for item in assets], "strategies": sorted(SIGNAL_ALERT_STRATEGIES), "enabled": False}, "pushAvailable": vapid is not None, "publicKey": vapid[1] if vapid else None, "subscriptions": len(subscriptions), "history": history, "receivedAt": int(time.time() * 1000)}

@app.put("/api/signal-alerts/preferences")
async def put_signal_alert_preferences(request: Request):
    owner = _market_request_owner(request)
    try:
        body = await request.json()
    except ValueError as error:
        raise HTTPException(400, "Preferências inválidas.") from error
    assets = body.get("assets", [])
    strategies = body.get("strategies", [])
    enabled = body.get("enabled", False)
    if not isinstance(assets, list) or not isinstance(strategies, list) or not isinstance(enabled, bool):
        raise HTTPException(400, "Preferências inválidas.")
    available = {item["id"] for item in await _signal_alert_assets()}
    assets = sorted({str(value) for value in assets if isinstance(value, str) and value in available})
    strategies = sorted({str(value) for value in strategies if isinstance(value, str) and value in SIGNAL_ALERT_STRATEGIES})
    if enabled and (not assets or not strategies):
        raise HTTPException(400, "Escolha ao menos um ativo e uma estratégia.")
    if not service.flow_store:
        raise HTTPException(503, "Armazenamento de alertas indisponível.")
    await asyncio.to_thread(service.flow_store.save_signal_alert_preferences, owner, assets, strategies, enabled)
    return {"assets": assets, "strategies": strategies, "enabled": enabled, "updatedAt": int(time.time() * 1000)}

@app.post("/api/signal-alerts/subscriptions")
async def register_signal_push_subscription(request: Request):
    owner = _market_request_owner(request)
    try:
        subscription = await request.json()
        endpoint = str(subscription.get("endpoint", ""))
        keys = subscription.get("keys", {})
    except (ValueError, AttributeError) as error:
        raise HTTPException(400, "Inscrição push inválida.") from error
    if not _signal_push_keys():
        raise HTTPException(503, "Push não configurado no servidor.")
    if not endpoint.startswith("https://") or not isinstance(keys, dict) or not keys.get("p256dh") or not keys.get("auth"):
        raise HTTPException(400, "Inscrição push inválida.")
    if not service.flow_store:
        raise HTTPException(503, "Armazenamento de alertas indisponível.")
    await asyncio.to_thread(service.flow_store.save_signal_push_subscription, owner, subscription)
    return {"registered": True}

@app.delete("/api/signal-alerts/subscriptions")
async def remove_signal_push_subscription(request: Request):
    owner = _market_request_owner(request)
    try:
        endpoint = str((await request.json()).get("endpoint", ""))
    except (ValueError, AttributeError) as error:
        raise HTTPException(400, "Inscrição push inválida.") from error
    if service.flow_store:
        await asyncio.to_thread(service.flow_store.delete_signal_push_subscription, owner, endpoint)
    return {"removed": True}

@app.get("/api/strategy-signals")
async def strategy_signal_catalog(
    session: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    market: str | None = Query(None, pattern="^(spot|perpetual|tradfi)$"),
    symbol: str | None = Query(None, min_length=2, max_length=40),
    interval: str | None = Query(None, min_length=2, max_length=3),
    strategy: str | None = Query(None, pattern="^(reversal|breakout|trend|dv)$"),
    limit: int = Query(500, ge=1, le=1000),
):
    if not service.flow_store:
        return {"signals": [], "session": session, "storage": "unavailable", "receivedAt": int(time.time() * 1000)}
    if interval and market and not market_supports_interval(market, interval):
        raise HTTPException(400, "Intervalo inválido para o mercado selecionado.")
    normalized_symbol = symbol.upper() if symbol else None
    zone = ZoneInfo("America/Sao_Paulo")
    current_session = datetime.now(zone).date().isoformat()
    effective_session = session or current_session
    session_start = datetime.combine(datetime.fromisoformat(effective_session).date(), datetime.min.time(), zone)
    start_time_ms = int(session_start.timestamp() * 1000)

    async def read_history() -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            service.flow_store.strategy_signal_history, effective_session, market, normalized_symbol, strategy, limit,
            interval if market and normalized_symbol else None, start_time_ms,
        )

    signals = await read_history()
    backfilled = False
    if market and normalized_symbol and interval and effective_session == current_session:
        # Rebuild on every selection/refresh. The persistent catalog is only a
        # cache: it may contain signals from an old chart window and cannot be
        # the source of truth for the entire current session.
        strategies = (strategy,) if strategy else ("reversal", "breakout", "trend", "dv")
        if market == "tradfi":
            try:
                await tradfi_indicators(
                    normalized_symbol, interval, history_limit=1000,
                    dv_volume_high=1.8, dv_volume_low=0.7, dv_spread_wide=1.5,
                    dv_spread_narrow=0.7, dv_close_extreme=0.7, dv_average_periods=20,
                )
                backfilled = True
            except Exception as error:
                log.warning("On-demand TradFi signal history refresh failed", extra={"symbol": normalized_symbol, "interval": interval, "error": str(error)})
        else:
            calls = []
            for name in strategies:
                if name == "reversal":
                    calls.append(reversal_signals(
                        symbol=normalized_symbol, interval=interval, market=market, history_limit=1000,
                        min_sigma=1.0, touch_tolerance=0.001, min_score=50, cooldown=10,
                        buy_enabled=True, sell_enabled=True, garch_enabled=True, hv_enabled=True, volume_enabled=True,
                    ))
                elif name == "breakout":
                    calls.append(breakout_signals(
                        symbol=normalized_symbol, interval=interval, market=market, history_limit=1000,
                        compression_percentile=10, volume_multiple=2.0, breakout_atr_multiple=0.15,
                        range_lookback=20, volume_lookback=20, cooldown=10, buy_enabled=True, sell_enabled=True,
                    ))
                elif name == "trend" and interval == "5m":
                    calls.append(trend_signals(symbol=normalized_symbol, interval=interval, market=market, history_limit=1000))
                elif name == "dv":
                    calls.append(vwap_deviation_signals(
                        symbol=normalized_symbol, interval=interval, market=market, history_limit=3000,
                        volume_high=1.8, volume_low=0.7, spread_wide=1.5, spread_narrow=0.7,
                        close_extreme=0.7, average_periods=20,
                    ))
            outcomes = await asyncio.gather(*calls, return_exceptions=True)
            backfilled = any(not isinstance(result, Exception) for result in outcomes)
            for result in outcomes:
                if isinstance(result, Exception):
                    log.warning("On-demand signal history refresh failed", extra={"symbol": normalized_symbol, "interval": interval, "error": str(result)})
        if backfilled:
            signals = await read_history()
    return {
        "signals": signals, "session": effective_session, "interval": interval,
        "scope": "session",
        "historyBars": None,
        "backfilled": backfilled, "storage": service.flow_store.storage,
        "receivedAt": int(time.time() * 1000),
    }

def _backtest_atr(candles: list[dict[str, Any]], index: int, period: int = 14) -> float | None:
    """Wilder ATR through the signal candle, requiring a full initial period."""
    if index < period - 1:
        return None
    true_ranges: list[float] = []
    previous_close: float | None = None
    for candle in candles[:index + 1]:
        high, low, close = float(candle["high"]), float(candle["low"]), float(candle["close"])
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)) if previous_close is not None else high - low)
        previous_close = close
    atr = sum(true_ranges[:period]) / period
    for value in true_ranges[period:]:
        atr = (atr * (period - 1) + value) / period
    return atr if math.isfinite(atr) and atr > 0 else None

async def _backtest_candle_rows(market: str, symbol: str, interval: str, start_ms: int, end_ms: int, limit: int) -> list[dict[str, Any]]:
    params = {"symbol": symbol, "interval": interval, "startTime": start_ms, "endTime": end_ms, "limit": limit}
    if market == "tradfi":
        stock = service.hyperliquid_stock_assets.get(symbol.upper())
        asset = HYPERLIQUID_ASSETS.get(symbol.upper())
        if stock or asset and asset.get("category") == "rates":
            coin = stock["coin"] if stock else asset["coin"]
            rows = await service.request(HYPERLIQUID_INFO_API, "klines", {**params, "coin": coin})
        else:
            rows = await bingx_tradfi_request("/openApi/swap/v2/quote/klines", params, 30)
            return [{"time": int(row["time"] // 1000), "open": float(row["open"]), "high": float(row["high"]), "low": float(row["low"]), "close": float(row["close"]), "volume": float(row.get("volume", 0))} for row in rows or []]
    else:
        base, path = service.base_and_path(market, "klines")
        rows = await service.request(base, path, params)
    result = []
    for row in rows or []:
        if isinstance(row, dict):
            result.append({"time": int(row.get("time", row.get("t", 0)) // (1000 if int(row.get("time", row.get("t", 0))) > 10_000_000_000 else 1)), "open": float(row.get("open", row.get("o"))), "high": float(row.get("high", row.get("h"))), "low": float(row.get("low", row.get("l"))), "close": float(row.get("close", row.get("c"))), "volume": float(row.get("volume", row.get("v", 0)))})
        else:
            result.append({"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])})
    return result

@app.get("/api/strategy-backtest")
async def strategy_backtest(
    session: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    market: str = Query(..., pattern="^(spot|perpetual|tradfi)$"),
    symbol: str = Query(..., min_length=2, max_length=40),
    interval: str = Query("5m", min_length=2, max_length=3),
    strategy: str | None = Query(None, pattern="^(reversal|breakout|trend|dv)$"),
    max_bars: int = Query(100, ge=1, le=500),
):
    """Replay all catalogued signals for one selected asset; never sends orders."""
    if not service.flow_store:
        raise HTTPException(503, "Catálogo de sinais indisponível.")
    if not market_supports_interval(market, interval):
        raise HTTPException(400, "Intervalo inválido para o mercado selecionado.")
    symbol = symbol.upper()
    interval_ms = (HYPERLIQUID_INTERVAL_MS if market == "perpetual" else {**HYPERLIQUID_INTERVAL_MS, "6h": 21_600_000}).get(interval)
    start_time_ms = None
    if session is None and interval_ms:
        start_time_ms = max(int(time.time() * 1000) - 90 * 86_400_000, int(time.time() * 1000) - 500 * interval_ms)
    signals = await asyncio.to_thread(service.flow_store.strategy_signal_history, session, market, symbol, strategy, 1000, interval, start_time_ms)
    if not signals:
        return {"session": session, "interval": interval, "scope": "session" if session else "recent_chart_history", "historyBars": 500 if start_time_ms is not None else None, "results": [], "summary": {"total": 0, "closed": 0, "wins": 0, "losses": 0, "winRate": None, "netR": 0}, "maxBars": max_bars, "receivedAt": int(time.time() * 1000)}

    interval_ms = {**HYPERLIQUID_INTERVAL_MS, "6h": 21_600_000, "12h": 43_200_000, "1M": 2_592_000_000}
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in signals:
        groups.setdefault((item["market"], item["symbol"], item["interval"]), []).append(item)

    backtest_slots = asyncio.Semaphore(5)
    async def load_group(key: tuple[str, str, str], items: list[dict[str, Any]]) -> tuple[tuple[str, str, str], list[dict[str, Any]]]:
        market_value, symbol_value, timeframe = key
        bar_ms = interval_ms.get(timeframe)
        if not bar_ms:
            return key, []
        earliest = min(int(item["time"]) for item in items)
        latest = max(int(item["time"]) for item in items)
        start_ms = max(0, earliest - 30 * bar_ms)
        end_ms = latest + (max_bars + 2) * bar_ms
        async with backtest_slots:
            rows = await _backtest_candle_rows(market_value, symbol_value, timeframe, start_ms, end_ms, min(5000, max_bars + 580))
        return key, sorted(rows, key=lambda candle: candle["time"])

    loaded = await asyncio.gather(*(load_group(key, items) for key, items in groups.items()), return_exceptions=True)
    candle_map: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for entry in loaded:
        if isinstance(entry, Exception):
            continue
        key, rows = entry
        candle_map[key] = rows

    results = []
    for item in signals:
        key = (item["market"], item["symbol"], item["interval"])
        rows = candle_map.get(key, [])
        times = [int(candle["time"]) for candle in rows]
        signal_time = int(item["time"] // 1000)
        candle_index = bisect.bisect_right(times, signal_time) - 1
        base = {"market": item["market"], "symbol": item["symbol"], "interval": item["interval"], "strategy": item["strategy"], "time": item["time"], "direction": item["direction"], "entry": item["price"]}
        if candle_index < 0:
            results.append({**base, "status": "unavailable", "note": "Histórico do candle do sinal indisponível."})
            continue
        atr = _backtest_atr(rows, candle_index)
        if atr is None:
            results.append({**base, "status": "unavailable", "note": "Histórico insuficiente para calcular ATR(14)."})
            continue
        entry_price = float(item["price"])
        risk = 2 * atr
        is_buy = item["direction"].upper() == "BUY"
        stop = entry_price - risk if is_buy else entry_price + risk
        target = entry_price + 1.5 * risk if is_buy else entry_price - 1.5 * risk
        exit_price = None
        exit_time = None
        outcome = "pending"
        bars_checked = 0
        for candle in rows[candle_index + 1:candle_index + max_bars + 1]:
            bars_checked += 1
            stop_hit = float(candle["low"]) <= stop if is_buy else float(candle["high"]) >= stop
            target_hit = float(candle["high"]) >= target if is_buy else float(candle["low"]) <= target
            if stop_hit:
                outcome, exit_price, exit_time = "stop", stop, int(candle["time"] * 1000)
                break
            if target_hit:
                outcome, exit_price, exit_time = "target", target, int(candle["time"] * 1000)
                break
        if outcome == "pending" and bars_checked >= max_bars:
            candle = rows[candle_index + max_bars]
            outcome, exit_price, exit_time = "timeout", float(candle["close"]), int(candle["time"] * 1000)
        realized_r = None
        if exit_price is not None:
            realized_r = ((exit_price - entry_price) / risk) * (1 if is_buy else -1)
        results.append({**base, "status": outcome, "atr": atr, "stop": stop, "target": target, "exit": exit_price, "exitTime": exit_time, "bars": bars_checked, "r": realized_r})

    closed = [item for item in results if item.get("r") is not None]
    wins = sum(1 for item in closed if item["r"] > 0)
    losses = sum(1 for item in closed if item["r"] <= 0)
    return {"session": session, "interval": interval, "scope": "session" if session else "recent_chart_history", "historyBars": 500 if start_time_ms is not None else None, "results": results, "summary": {"total": len(results), "closed": len(closed), "wins": wins, "losses": losses, "winRate": (wins / len(closed) * 100) if closed else None, "netR": sum(float(item["r"]) for item in closed)}, "maxBars": max_bars, "receivedAt": int(time.time() * 1000)}

def _volume_profile_levels(rows: list[Any]) -> dict[str, float] | None:
    candles: list[tuple[float, float, float]] = []
    for row in rows:
        try:
            if isinstance(row, dict):
                high, low, volume = float(row["high"]), float(row["low"]), float(row.get("volume", 0))
            else:
                high, low, volume = float(row[2]), float(row[3]), float(row[5])
            if high >= low and volume > 0:
                candles.append((low, high, volume))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    if not candles:
        return None
    minimum = min(item[0] for item in candles)
    maximum = max(item[1] for item in candles)
    if maximum <= minimum:
        padding = max(abs(maximum) * 0.00001, 0.0000001)
        minimum -= padding
        maximum += padding
    count = 48
    step = (maximum - minimum) / count
    volumes = [0.0] * count
    for low, high, volume in candles:
        low_index = max(0, min(count - 1, int((low - minimum) / step)))
        high_index = max(low_index, min(count - 1, int((high - minimum) / step)))
        share = volume / (high_index - low_index + 1)
        for index in range(low_index, high_index + 1):
            volumes[index] += share
    poc_index = max(range(count), key=volumes.__getitem__)
    lower = upper = poc_index
    included = volumes[poc_index]
    total = sum(volumes)
    while included < total * 0.7 and (lower > 0 or upper < count - 1):
        below = volumes[lower - 1] if lower > 0 else -1
        above = volumes[upper + 1] if upper < count - 1 else -1
        if above > below:
            upper += 1
            included += volumes[upper]
        else:
            lower -= 1
            included += volumes[lower]
    return {"val": minimum + lower * step, "poc": minimum + (poc_index + 0.5) * step, "vah": minimum + (upper + 1) * step}

async def _optional_profile_rows(request_task: Any) -> list[Any]:
    try:
        return await request_task or []
    except Exception as error:
        log.warning("Previous session volume profile unavailable", extra={"error": str(error)})
        return []

def _vwap_add(totals: list[float], row: list[Any]) -> None:
    base_volume = float(row[5])
    quote_volume = float(row[7])
    if base_volume > 0 and quote_volume >= 0:
        totals[0] += quote_volume
        totals[1] += base_volume

def _vwap_variance_add(totals: list[float], row: list[Any]) -> None:
    """Accumulate volume-weighted typical-price moments for session bands."""
    volume = float(row[5])
    if volume <= 0:
        return
    typical = (float(row[2]) + float(row[3]) + float(row[4])) / 3
    totals[0] += typical * typical * volume
    totals[1] += typical * volume
    totals[2] += volume

def _vwap_variance_value(totals: list[float], vwap: float) -> float | None:
    if totals[2] <= 0:
        return None
    variance = totals[0] / totals[2] - 2 * vwap * totals[1] / totals[2] + vwap * vwap
    return math.sqrt(max(0.0, variance))

def _period_extreme(rows: list[list[Any]], start_ms: int, end_ms: int, field: int, mode: str) -> float | None:
    values = [float(row[field]) for row in rows if start_ms <= int(row[0]) < end_ms and int(row[6]) + 1 <= end_ms]
    if not values:
        return None
    return max(values) if mode == "high" else min(values)

@app.get("/api/chart-overlays")
async def chart_overlays(symbol: str = Query("BTCUSDT"), interval: str = Query("5m"), market: str = Query("spot")):
    symbol, market = validate_symbol(symbol), validate_market(market)
    if interval not in {"1m", "5m", "15m", "1h", "4h", "1d"} or not market_supports_interval(market, interval):
        raise HTTPException(400, "Unsupported chart overlay interval")
    base, path = service.base_and_path(market, "klines")
    try:
        now_ms = int(time.time() * 1000)
        previous_session_start, current_session_start = _previous_sao_paulo_session(now_ms)
        profile_task = _optional_profile_rows(service.request(base, path, {"symbol": symbol, "interval": "5m", "startTime": previous_session_start, "endTime": current_session_start - 1, "limit": 500}))
        intraday_moments_by_day: dict[int, list[float]] = {}
        if interval == "1d":
            daily_rows, hourly_rows, profile_rows = await asyncio.gather(
                service.request(base, path, {"symbol": symbol, "interval": "1d", "limit": 500}),
                service.request(base, path, {"symbol": symbol, "interval": "1h", "limit": 1500}),
                profile_task,
            )
            target_rows = daily_rows
            source_rows = daily_rows
            minute_rows: list[list[Any]] = []
            for row in hourly_rows:
                if int(row[6]) + 1 > now_ms:
                    continue
                day_key = _period_starts(int(row[0]))[0]
                _vwap_variance_add(intraday_moments_by_day.setdefault(day_key, [0.0, 0.0, 0.0]), row)
        else:
            history_start = ((now_ms - 1470 * 3_600_000) // 86_400_000) * 86_400_000
            target_rows, hourly_rows, daily_rows, profile_rows = await asyncio.gather(
                service.request(base, path, {"symbol": symbol, "interval": interval, "limit": 240}),
                service.request(base, path, {"symbol": symbol, "interval": "1h", "startTime": history_start, "limit": 1500}),
                service.request(base, path, {"symbol": symbol, "interval": "1d", "limit": 500}),
                profile_task,
            )
            source_rows = hourly_rows
            first_time_ms = int(target_rows[0][0]) if target_rows else now_ms
            hour_start = (first_time_ms // 3_600_000) * 3_600_000
            minute_rows = []
            if first_time_ms > hour_start:
                minute_rows = await service.request(base, path, {
                    "symbol": symbol, "interval": "1m", "startTime": hour_start,
                    "endTime": first_time_ms - 1, "limit": 60,
                })

        # Seed the anchored curves before the first displayed candle. Daily bars
        # fill the older history; hourly bars provide detail through the chart range.
        first_time_ms = int(target_rows[0][0]) if target_rows else now_ms
        day_key, week_key, month_key = _period_starts(first_time_ms)
        anchor_keys = {"daily": day_key, "weekly": week_key, "monthly": month_key}
        totals = {name: [0.0, 0.0] for name in anchor_keys}
        daily_moments = [0.0, 0.0, 0.0]
        if interval != "1d":
            history_start = int(source_rows[0][0]) if source_rows else first_time_ms
            earliest_anchor = min(anchor_keys.values())
            seed_rows = [row for row in daily_rows if int(row[0]) >= earliest_anchor and int(row[6]) + 1 <= history_start]
            seed_rows += [row for row in source_rows if int(row[0]) >= earliest_anchor and int(row[6]) + 1 <= first_time_ms]
            seed_rows += [row for row in minute_rows if int(row[0]) >= (first_time_ms // 3_600_000) * 3_600_000 and int(row[6]) + 1 <= first_time_ms]
            seed_rows.sort(key=lambda row: int(row[0]))
            for row in seed_rows:
                row_day, row_week, row_month = _period_starts(int(row[0]))
                for name, key in (("daily", row_day), ("weekly", row_week), ("monthly", row_month)):
                    if key == anchor_keys[name]:
                        _vwap_add(totals[name], row)
                if row_day == anchor_keys["daily"]:
                    _vwap_variance_add(daily_moments, row)

        last_keys = anchor_keys.copy()
        series: dict[str, list[dict[str, float | int]]] = {"daily": [], "weekly": [], "monthly": []}
        daily_deviation: list[dict[str, float | int]] = []
        for row in target_rows:
            time_ms = int(row[0])
            keys = dict(zip(("daily", "weekly", "monthly"), _period_starts(time_ms)))
            for name in totals:
                if keys[name] != last_keys[name]:
                    totals[name] = [0.0, 0.0]
                    last_keys[name] = keys[name]
                    if name == "daily":
                        daily_moments = [0.0, 0.0, 0.0]
                _vwap_add(totals[name], row)
                if name == "daily":
                    _vwap_variance_add(daily_moments, row)
                if totals[name][1] > 0:
                    series[name].append({"time": time_ms // 1000, "value": totals[name][0] / totals[name][1]})
                    if name == "daily":
                        moment_totals = intraday_moments_by_day.get(keys[name], daily_moments) if interval == "1d" else daily_moments
                        deviation = _vwap_variance_value(moment_totals, totals[name][0] / totals[name][1])
                        if deviation is not None:
                            daily_deviation.append({"time": time_ms // 1000, "value": deviation})

        if interval == "1d" and len(target_rows) > 240:
            visible_start = int(target_rows[-240][0]) // 1000
            series = {name: [point for point in points if point["time"] >= visible_start] for name, points in series.items()}

        today_start, week_start, month_start = _period_starts(now_ms)
        previous_day_start = today_start - 86_400_000
        previous_week_start = week_start - 7 * 86_400_000
        previous_month_dt = datetime.fromtimestamp(month_start / 1000, timezone.utc)
        previous_month_dt = (previous_month_dt.replace(day=1) - timedelta(days=1)).replace(day=1)
        previous_month_start = int(previous_month_dt.timestamp() * 1000)
        previous = {
            "day": {
                "high": _period_extreme(daily_rows, previous_day_start, today_start, 2, "high"),
                "low": _period_extreme(daily_rows, previous_day_start, today_start, 3, "low"),
            },
            "week": {
                "high": _period_extreme(daily_rows, previous_week_start, week_start, 2, "high"),
                "low": _period_extreme(daily_rows, previous_week_start, week_start, 3, "low"),
            },
            "month": {
                "high": _period_extreme(daily_rows, previous_month_start, month_start, 2, "high"),
                "low": _period_extreme(daily_rows, previous_month_start, month_start, 3, "low"),
            },
        }
        overlay_source = f"{service.market_source(market)} OHLCV · VWAP estimada por preço típico × volume base" if market == "perpetual" else f"{service.market_source(market)} klines quote volume / base volume"
        return {"symbol": symbol, "interval": interval, "timezone": "UTC", "vwap": series, "vwapBands": {"dailyDeviation": daily_deviation}, "previousSessionProfile": {"sessionStart": previous_session_start // 1000, **profile} if (profile := _volume_profile_levels(profile_rows)) else None, "previous": previous, "source": overlay_source, "receivedAt": int(time.time() * 1000)}
    except httpx.HTTPError as error:
        raise HTTPException(502, f"Unable to load anchored VWAP and previous period levels: {error}") from error

@app.get("/api/reversal-signals")
async def reversal_signals(
    symbol: str = Query("BTCUSDT"),
    interval: str = Query("5m"),
    market: str = Query("spot"),
    history_limit: int = Query(240, ge=20, le=1000),
    min_sigma: float = Query(1.0, ge=1.0, le=5),
    touch_tolerance: float = Query(0.001, ge=0, le=0.02),
    min_score: int = Query(50, ge=0, le=100),
    cooldown: int = Query(10, ge=0, le=500),
    buy_enabled: bool = Query(True),
    sell_enabled: bool = Query(True),
    garch_enabled: bool = Query(True),
    hv_enabled: bool = Query(True),
    volume_enabled: bool = Query(True),
):
    symbol, market = validate_symbol(symbol), validate_market(market)
    if not market_supports_interval(market, interval):
        raise HTTPException(400, "Unsupported candle interval")
    base, path = service.base_and_path(market, "klines")
    try:
        candles_limit = 400 if interval == "1d" else history_limit
        rows, daily_rows = await asyncio.gather(
            service.request(base, path, {"symbol": symbol, "interval": interval, "limit": candles_limit}),
            service.request(base, path, {"symbol": symbol, "interval": "1d", "limit": 400}),
        )
        # Binance's final REST kline is still open. It cannot confirm a signal.
        candles = [
            {"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])}
            for row in rows[:-1]
        ]
        daily_times = [int(row[0] // 1000) for row in daily_rows]
        zones_cache: dict[int, dict[str, Any]] = {}
        zones_by_candle: list[dict[str, Any] | None] = []
        for candle in candles:
            day_index = -1
            for index, day_start in enumerate(daily_times):
                if day_start + 86_400 <= candle["time"]:
                    day_index = index
                else:
                    break
            if day_index < 0 or day_index + 1 >= len(daily_rows):
                zones_by_candle.append(None)
                continue
            if day_index not in zones_cache:
                # Include the next (unfinished) daily bar so calculate_zones
                # excludes it and anchors to the last close available then.
                history = [{"time": int(row[0] // 1000), "close": float(row[4])} for row in daily_rows[:day_index + 2]]
                zones_cache[day_index] = calculate_zones(symbol, history)
            zones_by_candle.append(zones_cache[day_index])
        result = build_reversal_signals(
            symbol, interval, candles, zones_by_candle,
            min_sigma=min_sigma, touch_tolerance=touch_tolerance, min_score=min_score, cooldown=cooldown,
            buy_enabled=buy_enabled, sell_enabled=sell_enabled,
            garch_enabled=garch_enabled, hv_enabled=hv_enabled, volume_enabled=volume_enabled,
        )
        await _catalog_signal_result(market, symbol, interval, "reversal", result)
        return result
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as error:
        raise HTTPException(502, f"Unable to calculate reversal signals: {error}") from error

@app.get("/api/reversal-evaluation")
async def reversal_evaluation(
    symbol: str = Query("BTCUSDT"),
    interval: str = Query("5m"),
    market: str = Query("spot"),
    lookahead: int = Query(12, ge=1, le=100),
    fee_bps: float = Query(10, ge=0, le=100),
    slippage_bps: float = Query(5, ge=0, le=100),
):
    """Evaluate closed-candle reversal signals against later OHLCV, with explicit costs."""
    symbol, market = validate_symbol(symbol), validate_market(market)
    if not market_supports_interval(market, interval):
        raise HTTPException(400, "Unsupported candle interval")
    base, path = service.base_and_path(market, "klines")
    try:
        candles_limit = 1000
        rows, daily_rows = await asyncio.gather(
            service.request(base, path, {"symbol": symbol, "interval": interval, "limit": candles_limit}),
            service.request(base, path, {"symbol": symbol, "interval": "1d", "limit": 400}),
        )
        candles = [
            {"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])}
            for row in rows[:-1]
        ]
        daily_times = [int(row[0] // 1000) for row in daily_rows]
        zones_cache: dict[int, dict[str, Any]] = {}
        zones_by_candle: list[dict[str, Any] | None] = []
        for candle in candles:
            day_index = -1
            for index, day_start in enumerate(daily_times):
                if day_start + 86_400 <= candle["time"]:
                    day_index = index
                else:
                    break
            if day_index < 0 or day_index + 1 >= len(daily_rows):
                zones_by_candle.append(None)
                continue
            if day_index not in zones_cache:
                history = [{"time": int(row[0] // 1000), "close": float(row[4])} for row in daily_rows[:day_index + 2]]
                zones_cache[day_index] = calculate_zones(symbol, history)
            zones_by_candle.append(zones_cache[day_index])

        generated = build_reversal_signals(
            symbol, interval, candles, zones_by_candle,
            min_sigma=1.0, min_score=50, cooldown=10, volume_enabled=True,
        )
        fee_and_slippage_bps = 2 * (fee_bps + slippage_bps)
        outcomes: list[dict[str, Any]] = []
        expired = 0
        index_by_time = {candle["time"]: index for index, candle in enumerate(candles)}
        for signal in generated["signals"]:
            signal_index = index_by_time.get(signal["time"])
            if signal_index is None or signal_index + lookahead >= len(candles):
                expired += 1
                continue
            entry = candles[signal_index + 1]["open"]
            exit_price = candles[signal_index + lookahead]["close"]
            if entry <= 0 or exit_price <= 0:
                continue
            gross_bps = ((exit_price / entry) - 1) * 10_000
            if signal["direction"] == "SELL":
                gross_bps = -gross_bps
            net_bps = gross_bps - fee_and_slippage_bps
            outcomes.append({
                "time": signal["time"], "direction": signal["direction"], "signalPrice": signal["price"],
                "entryPrice": entry, "exitPrice": exit_price, "grossBps": round(gross_bps, 2),
                "estimatedRoundTripCostsBps": round(fee_and_slippage_bps, 2), "netBps": round(net_bps, 2),
                "win": net_bps > 0,
            })
        net_returns = sorted(item["netBps"] for item in outcomes)
        count = len(net_returns)
        median = (net_returns[(count - 1) // 2] + net_returns[count // 2]) / 2 if count else None
        summary = {
            "generatedSignals": len(generated["signals"]), "evaluatedSignals": count, "notMaturedSignals": expired,
            "wins": sum(1 for value in net_returns if value > 0),
            "winRatePercent": round(sum(1 for value in net_returns if value > 0) / count * 100, 2) if count else None,
            "averageNetBps": round(sum(net_returns) / count, 2) if count else None,
            "medianNetBps": round(median, 2) if median is not None else None,
        }
        return {
            "symbol": symbol, "market": market, "interval": interval,
            "settings": {"minSigma": 1.0, "minScore": 50, "cooldown": 10, "volumeEnabled": True, "lookaheadCandles": lookahead, "feeBpsPerSide": fee_bps, "slippageBpsPerSide": slippage_bps},
            "summary": summary, "outcomes": outcomes,
            "source": f"{service.market_source(market)} OHLCV; entry is next candle open and exit is close after the lookahead horizon",
            "limitations": ["Only the most recent 40 qualified signals are evaluated.", "Overlapping signals are counted independently.", "Fees and slippage are user-supplied estimates; funding, spread, market impact and execution failures are excluded.", "This is a retrospective estimate, not a live signal or a promise of future results."],
            "receivedAt": int(time.time() * 1000),
        }
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as error:
        raise HTTPException(502, f"Unable to evaluate reversal signals: {error}") from error

@app.get("/api/breakout-signals")
async def breakout_signals(
    symbol: str = Query("BTCUSDT"), interval: str = Query("5m"), market: str = Query("spot"),
    history_limit: int = Query(500, ge=20, le=1000),
    compression_percentile: float = Query(10, ge=1, le=50), volume_multiple: float = Query(2.0, ge=1, le=10),
    breakout_atr_multiple: float = Query(0.15, ge=0, le=2),
    range_lookback: int = Query(20, ge=5, le=100), volume_lookback: int = Query(20, ge=5, le=100),
    cooldown: int = Query(10, ge=0, le=500), buy_enabled: bool = Query(True), sell_enabled: bool = Query(True),
):
    """Independent closed-candle squeeze breakout signals for Spot OHLCV."""
    symbol, market = validate_symbol(symbol), validate_market(market)
    if not market_supports_interval(market, interval):
        raise HTTPException(400, "Unsupported candle interval")
    base, path = service.base_and_path(market, "klines")
    try:
        rows = await service.request(base, path, {"symbol": symbol, "interval": interval, "limit": history_limit})
        candles = [
            {"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])}
            for row in rows[:-1]
        ]
        result = build_breakout_signals(
            symbol, interval, candles, compression_percentile=compression_percentile,
            range_lookback=range_lookback, volume_lookback=volume_lookback,
            volume_multiple=volume_multiple, breakout_atr_multiple=breakout_atr_multiple, cooldown=cooldown,
            buy_enabled=buy_enabled, sell_enabled=sell_enabled,
        )
        await _catalog_signal_result(market, symbol, interval, "breakout", result)
        return result
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as error:
        raise HTTPException(502, f"Unable to calculate breakout signals: {error}") from error

@app.get("/api/trend-signals")
async def trend_signals(
    symbol: str = Query("BTCUSDT"), interval: str = Query("5m"), market: str = Query("spot"),
    history_limit: int = Query(500, ge=20, le=1000),
):
    """Independent trend-following signals for closed BingX perpetual candles."""
    symbol, market = validate_symbol(symbol), validate_market(market)
    if not market_supports_interval(market, interval):
        raise HTTPException(400, "Unsupported candle interval")
    if interval != "5m":
        return build_trend_signals(symbol, interval, [])
    try:
        base, path = service.base_and_path(market, "klines")
        rows = await service.request(base, path, {"symbol": symbol, "interval": "5m", "limit": history_limit})
        now_ms = int(time.time() * 1000)
        candles = [
            {"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])}
            for row in rows or [] if int(row[6]) + 1 <= now_ms
        ]
        result = build_trend_signals(symbol, interval, candles)
        await _catalog_signal_result(market, symbol, interval, "trend", result)
        return result
    except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError) as error:
        raise HTTPException(502, f"Unable to calculate TREND signals: {error}") from error

@app.get("/api/vwap-deviation-signals")
async def vwap_deviation_signals(
    symbol: str = Query("BTCUSDT"), interval: str = Query("5m"), market: str = Query("spot"),
    history_limit: int = Query(1000, ge=20, le=3000),
    volume_high: float = Query(1.8, ge=1, le=10), volume_low: float = Query(0.7, ge=0, le=2),
    spread_wide: float = Query(1.5, ge=0.1, le=10), spread_narrow: float = Query(0.7, ge=0, le=2),
    close_extreme: float = Query(0.7, ge=0.5, le=1), average_periods: int = Query(20, ge=5, le=100),
):
    """Closed-candle daily VWAP deviation rejections for the chart's current UTC session."""
    symbol, market = validate_symbol(symbol), validate_market(market)
    if not market_supports_interval(market, interval):
        raise HTTPException(400, "Unsupported candle interval")
    if interval not in VWAP_INTERVAL_MS:
        return build_vwap_deviation_signals(symbol, interval, [], [], source=f"{service.market_source(market)} OHLCV")
    base, path = service.base_and_path(market, "klines")
    now_ms = int(time.time() * 1000)
    day_start_ms = int(datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    interval_ms = VWAP_INTERVAL_MS[interval]
    cursor = day_start_ms - average_periods * interval_ms
    rows: list[list[Any]] = []
    try:
        # Binance Spot limits kline pages. Page the current UTC session so 1m
        # charts still have a complete VWAP anchor late in the day.
        for _ in range(max(1, math.ceil(history_limit / 1000))):
            page = await service.request(base, path, {"symbol": symbol, "interval": interval, "startTime": cursor, "limit": min(1000, history_limit)})
            if not page:
                break
            rows.extend(page)
            next_cursor = int(page[-1][0]) + interval_ms
            if len(page) < 1000 or next_cursor <= cursor or next_cursor >= now_ms:
                break
            cursor = next_cursor
        closed_rows = [row for row in rows if int(row[6]) + 1 <= now_ms]
        candles = [
            {"time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])}
            for row in closed_rows
        ]
        vwap_candles = []
        for row in closed_rows:
            volume = float(row[5])
            quote_volume = float(row[7]) if len(row) > 7 else 0.0
            vwap_candles.append({
                "time": int(row[0] // 1000), "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]), "volume": volume,
                "vwapPrice": quote_volume / volume if volume > 0 and quote_volume > 0 else None,
            })
        result = build_vwap_deviation_signals(
            symbol, interval, candles, vwap_candles, volume_high=volume_high,
            volume_low=volume_low, spread_wide=spread_wide, spread_narrow=spread_narrow,
            close_extreme=close_extreme, average_periods=average_periods,
            signal_start_ms=day_start_ms,
            source=f"{service.market_source(market)} OHLCV · volume cotado/base",
        )
        await _catalog_signal_result(market, symbol, interval, "dv", result)
        return result
    except (httpx.HTTPError, HTTPException, KeyError, ValueError, IndexError, TypeError) as error:
        raise HTTPException(502, f"Não foi possível calcular o DV com os candles disponíveis: {error}") from error

@app.get("/api/volatility")
async def volatility(symbol: str = Query("BTCUSDT"), market: str = Query("spot")):
    symbol, market = validate_symbol(symbol), validate_market(market)
    base, path = service.base_and_path(market, "klines")
    try:
        rows = await service.request(base, path, {"symbol": symbol, "interval": "1d", "limit": 400})
        daily = [{"time": int(row[0] // 1000), "close": float(row[4])} for row in rows]
        zones = calculate_zones(symbol, daily)
        if market == "perpetual":
            zones["source"] = "Hyperliquid Perpetual daily OHLCV · último candle diário fechado"
        return zones
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as error:
        raise HTTPException(502, f"Daily volatility data unavailable: {error}") from error

@app.get("/api/market-info")
async def market_info(symbol: str = Query("BTCUSDT"), market: str = Query("spot")):
    symbol, market = validate_symbol(symbol), validate_market(market)
    try:
        price = await service.request(SPOT_DATA, "/api/v3/ticker/price", {"symbol": symbol})
        return {
            "market": "spot", "source": "Binance Spot", "price": float(price["price"]),
            "markPrice": None, "indexPrice": None, "fundingRate": None,
            "openInterest": None, "nextFundingTime": None,
            "receivedAt": int(time.time() * 1000), "status": "live",
        }
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise HTTPException(502, f"Spot data unavailable: {error}") from error

@app.get("/api/sentiment")
async def sentiment():
    try:
        response = await service.client.get("https://api.alternative.me/fng/?limit=1", timeout=8)
        response.raise_for_status()
        item = response.json()["data"][0]
        return {"value": int(item["value"]), "label": item["value_classification"], "timestamp": int(item["timestamp"]) * 1000, "receivedAt": int(time.time() * 1000), "source": "Alternative.me", "status": "live"}
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as error:
        log.warning("sentiment unavailable: %s", error)
        return {"value": None, "label": "Indisponível", "source": "Alternative.me", "status": "unavailable"}

@app.websocket("/ws/market")
async def market_ws(socket: WebSocket):
    allowed_origins = ALLOWED_ORIGINS
    origin = socket.headers.get("origin")
    protocols = [value.strip() for value in socket.headers.get("sec-websocket-protocol", "").split(",") if value.strip()]
    market_token = protocols[1] if len(protocols) == 2 and protocols[0] == "nexus-market-v1" else ""
    if (origin and origin not in allowed_origins) or not verify_market_token(market_token, "ws"):
        await socket.close(code=4401, reason="Authentication required")
        return
    symbol = socket.query_params.get("symbol", "BTCUSDT").upper()
    requested_market = socket.query_params.get("market", "spot")
    if requested_market not in {"spot", "perpetual"}:
        await socket.close(code=1008, reason="Unsupported market")
        return
    market = requested_market
    interval = socket.query_params.get("interval", "5m")
    if symbol not in SYMBOLS or not market_supports_interval(market, interval):
        await socket.close(code=1008, reason="Unsupported symbol, market or interval")
        return
    admitted, active_sessions = await service.try_open_market_session()
    if not admitted:
        await socket.close(code=1013, reason="Beta live session limit reached")
        return
    log.info("beta market session opened", extra={"active_sessions": active_sessions, "symbol": symbol})
    consumer = None
    subscription_key: tuple[str, str, str] | None = None
    market_queue: asyncio.Queue[dict[str, Any]] | None = None
    try:
        await socket.accept(subprotocol="nexus-market-v1")
        subscription_key, market_queue = await service.subscribe_market(market, symbol, interval)
        consumer = asyncio.create_task(_consume_market(socket, market_queue))
        while True:
            try:
                await asyncio.wait_for(socket.receive_text(), timeout=30)
            except asyncio.TimeoutError:
                await socket.send_json({"type": "heartbeat", "data": {"time": int(time.time() * 1000)}})
    except WebSocketDisconnect:
        pass
    finally:
        tasks = [task for task in (consumer,) if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if subscription_key is not None and market_queue is not None:
            await service.unsubscribe_market(subscription_key, market_queue)
        active_sessions = await service.close_market_session()
        log.info("beta market session closed", extra={"active_sessions": active_sessions, "symbol": symbol})

@app.websocket("/ws/tradfi/watchlist")
async def tradfi_watchlist_ws(socket: WebSocket):
    allowed_origins = ALLOWED_ORIGINS
    origin = socket.headers.get("origin")
    protocols = [value.strip() for value in socket.headers.get("sec-websocket-protocol", "").split(",") if value.strip()]
    market_token = protocols[1] if len(protocols) == 2 and protocols[0] == "nexus-market-v1" else ""
    if (origin and origin not in allowed_origins) or not verify_market_token(market_token, "ws"):
        await socket.close(code=4401, reason="Authentication required")
        return
    category = socket.query_params.get("category", "indices")
    if category not in service.tradfi_watchlist_subscribers:
        await socket.close(code=1008, reason="Unsupported TradFi category")
        return
    admitted, active_sessions = await service.try_open_market_session()
    if not admitted:
        await socket.close(code=1013, reason="Beta live session limit reached")
        return
    try:
        await socket.accept(subprotocol="nexus-market-v1")
        service.tradfi_watchlist_subscribers[category].add(socket)
        service.ensure_tradfi_ticker_stream()
        while True:
            try:
                await asyncio.wait_for(socket.receive_text(), timeout=30)
            except asyncio.TimeoutError:
                await socket.send_json({"type": "heartbeat", "data": {"time": int(time.time() * 1000)}})
    except WebSocketDisconnect:
        pass
    finally:
        service.tradfi_watchlist_subscribers[category].discard(socket)
        active_sessions = await service.close_market_session()
        log.info("beta TradFi watchlist session closed", extra={"active_sessions": active_sessions, "category": category})

@app.websocket("/ws/tradfi/candles")
async def tradfi_candles_ws(socket: WebSocket):
    allowed_origins = ALLOWED_ORIGINS
    origin = socket.headers.get("origin")
    protocols = [value.strip() for value in socket.headers.get("sec-websocket-protocol", "").split(",") if value.strip()]
    market_token = protocols[1] if len(protocols) == 2 and protocols[0] == "nexus-market-v1" else ""
    if (origin and origin not in allowed_origins) or not verify_market_token(market_token, "ws"):
        await socket.close(code=4401, reason="Authentication required")
        return
    symbol = socket.query_params.get("symbol", "").upper()
    interval = socket.query_params.get("interval", "5m")
    if interval not in {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}:
        await socket.close(code=1008, reason="Unsupported interval")
        return
    service.ensure_tradfi_ticker_stream()
    if symbol not in service.hyperliquid_stock_assets and HYPERLIQUID_ASSETS.get(symbol, {}).get("category") != "rates":
        try:
            await validate_bingx_tradfi_symbol(symbol)
        except HTTPException:
            await socket.close(code=1008, reason="Unsupported symbol")
            return
    admitted, active_sessions = await service.try_open_market_session()
    if not admitted:
        await socket.close(code=1013, reason="Beta live session limit reached")
        return
    key = (symbol, interval)
    try:
        await socket.accept(subprotocol="nexus-market-v1")
        service.subscribe_tradfi_candles(symbol, interval, socket)
        while True:
            try:
                await asyncio.wait_for(socket.receive_text(), timeout=30)
            except asyncio.TimeoutError:
                await socket.send_json({"type": "heartbeat", "data": {"time": int(time.time() * 1000)}})
    except WebSocketDisconnect:
        pass
    finally:
        await service.unsubscribe_tradfi_candles(key, socket)
        active_sessions = await service.close_market_session()
        log.info("TradFi candle session closed", extra={"active_sessions": active_sessions, "symbol": symbol, "interval": interval})

@app.websocket("/ws/tradfi/macro")
async def tradfi_macro_ws(socket: WebSocket):
    allowed_origins = ALLOWED_ORIGINS
    origin = socket.headers.get("origin")
    protocols = [value.strip() for value in socket.headers.get("sec-websocket-protocol", "").split(",") if value.strip()]
    market_token = protocols[1] if len(protocols) == 2 and protocols[0] == "nexus-market-v1" else ""
    if (origin and origin not in allowed_origins) or not verify_market_token(market_token, "ws"):
        await socket.close(code=4401, reason="Authentication required")
        return
    admitted, active_sessions = await service.try_open_market_session()
    if not admitted:
        await socket.close(code=1013, reason="Beta live session limit reached")
        return
    try:
        await socket.accept(subprotocol="nexus-market-v1")
        service.tradfi_macro_subscribers.add(socket)
        service.ensure_tradfi_ticker_stream()
        for symbol, quote in tuple(service.tradfi_prices.items()):
            if symbol in MACRO_ASSETS:
                await socket.send_json({"type": "quote", "data": {"symbol": symbol, **quote}})
        while True:
            try:
                await asyncio.wait_for(socket.receive_text(), timeout=30)
            except asyncio.TimeoutError:
                await socket.send_json({"type": "heartbeat", "data": {"time": int(time.time() * 1000)}})
    except WebSocketDisconnect:
        pass
    finally:
        service.tradfi_macro_subscribers.discard(socket)
        active_sessions = await service.close_market_session()
        log.info("beta TradFi macro session closed", extra={"active_sessions": active_sessions})

async def _consume_market(socket: WebSocket, queue: asyncio.Queue[dict[str, Any]]):
    while True:
        event = await queue.get()
        try:
            await socket.send_json(event)
        finally:
            queue.task_done()
