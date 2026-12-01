from typing import Literal

from pydantic import BaseModel


class MarketSnapshot(BaseModel):
    symbol: str
    price: float | None
    change24h: float | None
    volume24h: float | None
    quoteVolume24h: float | None = None
    high24h: float | None
    low24h: float | None
    source: str
    eventTime: int | None
    receivedAt: int
    latencyMs: int | None
    status: Literal["live", "stale", "unavailable"]


class Trade(BaseModel):
    id: int | str
    time: int
    price: float
    quantity: float
    side: Literal["buy", "sell"]
    source: str = "Binance"


class Candle(BaseModel):
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
