"use client";

import { useEffect, useMemo, useState } from "react";
import MarketChart, { type RiskRewardLevels } from "@/components/market-chart";
import { fmtPrice, getJson, getMarketWsToken, type BreakoutSignalData, type Candle, type ChartOverlays, type MarketSnapshot, type ReversalSignalData, type TrendSignalData, type VolatilityZones, type VwapDeviationSignalData } from "@/lib/market";

const instruments = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT", "LTCUSDT", "BCHUSDT", "SUIUSDT", "TRXUSDT", "NEARUSDT", "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "FILUSDT", "UNIUSDT", "ETCUSDT", "ATOMUSDT", "AAVEUSDT", "WIFUSDT"];
const timeframes = ["1m", "5m", "15m", "1h", "4h", "1d"];
const emptySignals: never[] = [];
const assetName = (asset: string) => asset.replace("USDT", "");

type Visibility = { garch: boolean; hv: boolean; volume: boolean; vwaps: boolean; previous: boolean; monochrome: boolean; reversal: boolean; breakout: boolean; trend: boolean; dv: boolean };

type SignalParams = { minSigma: number; touchTolerancePct: number; minReversalScore: number; cooldownCandles: number; buyEnabled: boolean; sellEnabled: boolean; garchSignalEnabled: boolean; hvSignalEnabled: boolean; volumeFilterEnabled: boolean; breakoutPercentile: number; breakoutVolumeMultiple: number; breakoutAtrMultiple: number; breakoutBuyEnabled: boolean; breakoutSellEnabled: boolean; dvVolumeHigh: number; dvVolumeLow: number; dvSpreadWide: number; dvSpreadNarrow: number; dvCloseExtreme: number; dvAveragePeriods: number };

export default function PerpetualMiniChart({ symbol, onSymbolChange, snapshot, visibility, signalParams, seriesStyle }: { symbol: string; onSymbolChange: (symbol: string) => void; snapshot?: MarketSnapshot; visibility: Visibility; signalParams: SignalParams; seriesStyle: "candles" | "line" }) {
  const [interval, setInterval] = useState("5m");
  const [candles, setCandles] = useState<Candle[]>([]);
  const [zones, setZones] = useState<VolatilityZones | null>(null);
  const [overlays, setOverlays] = useState<ChartOverlays | null>(null);
  const [reversal, setReversal] = useState<ReversalSignalData | null>(null);
  const [breakout, setBreakout] = useState<BreakoutSignalData | null>(null);
  const [trend, setTrend] = useState<TrendSignalData | null>(null);
  const [dv, setDv] = useState<VwapDeviationSignalData | null>(null);
  const [loading, setLoading] = useState(true);
  const [riskRewardMode, setRiskRewardMode] = useState(false);
  const [riskRewardLevels, setRiskRewardLevels] = useState<RiskRewardLevels>({ entry: null, stop: null });
  const price = snapshot?.price;

  useEffect(() => {
    let active = true;
    let socket: WebSocket | null = null;
    let reconnectTimer = 0;
    let pollTimer = 0;
    let retryDelay = 1_000;
    let refreshToken = false;
    let polling = false;
    const refreshCandles = async () => {
      if (polling || !active) return;
      polling = true;
      try {
        const data = await getJson<{ candles: Candle[] }>(`/api/candles?symbol=${symbol}&interval=${interval}&market=perpetual&limit=240`);
        if (active && data.candles.length) { setCandles(data.candles); setLoading(false); }
      } catch { if (active) setLoading(false); }
      finally { polling = false; }
    };
    const startFallback = () => { if (!pollTimer) { void refreshCandles(); pollTimer = window.setInterval(refreshCandles, 15_000); } };
    const connect = async () => {
      try {
        const token = await getMarketWsToken(refreshToken);
        refreshToken = false;
        if (!active) return;
        const apiOrigin = process.env.NEXT_PUBLIC_MARKET_API_URL?.replace(/\/+$/, "");
        const wsOrigin = apiOrigin ? apiOrigin.replace(/^http/, "ws") : process.env.NEXT_PUBLIC_MARKET_WS_URL || "ws://127.0.0.1:8001";
        const params = new URLSearchParams({ symbol, interval, market: "perpetual" });
        socket = new WebSocket(`${wsOrigin}/ws/market?${params}`, ["nexus-market-v1", token]);
        socket.onopen = () => { retryDelay = 1_000; if (pollTimer) window.clearInterval(pollTimer); pollTimer = 0; void refreshCandles(); };
        socket.onmessage = event => {
          try {
            const message = JSON.parse(event.data) as { type?: string; data?: Candle | [number, number, number, number, number, number] };
            if (message.type !== "candle" || !message.data || !active) return;
            const candle = Array.isArray(message.data)
              ? { time: message.data[0], open: message.data[1], high: message.data[2], low: message.data[3], close: message.data[4], volume: message.data[5] }
              : message.data;
            setCandles(current => {
              const next = current.slice();
              const index = next.findIndex(item => item.time === candle.time);
              if (index >= 0) next[index] = candle;
              else next.push(candle);
              return next.slice(-260);
            });
            setLoading(false);
          } catch { /* Ignore malformed stream messages. */ }
        };
        socket.onclose = event => {
          if (!active) return;
          refreshToken = event.code === 4401;
          startFallback();
          reconnectTimer = window.setTimeout(connect, retryDelay);
          retryDelay = Math.min(retryDelay * 2, 30_000);
        };
        socket.onerror = () => socket?.close();
      } catch {
        if (!active) return;
        startFallback();
        reconnectTimer = window.setTimeout(connect, retryDelay);
        retryDelay = Math.min(retryDelay * 2, 30_000);
      }
    };
    setCandles([]); setLoading(true);
    void refreshCandles(); void connect();
    return () => { active = false; window.clearTimeout(reconnectTimer); window.clearInterval(pollTimer); socket?.close(); };
  }, [symbol, interval]);

  useEffect(() => {
    let active = true;
    const params = `symbol=${symbol}&interval=${interval}&market=perpetual`;
    const refresh = async () => {
      const [zoneResult, overlayResult, reversalResult, breakoutResult, trendResult, dvResult] = await Promise.allSettled([
        getJson<VolatilityZones>(`/api/volatility?symbol=${symbol}&market=perpetual`),
        getJson<ChartOverlays>(`/api/chart-overlays?${params}`),
        getJson<ReversalSignalData>(`/api/reversal-signals?${params}&min_sigma=${signalParams.minSigma}&touch_tolerance=${signalParams.touchTolerancePct / 100}&min_score=${signalParams.minReversalScore}&cooldown=${signalParams.cooldownCandles}&buy_enabled=${signalParams.buyEnabled}&sell_enabled=${signalParams.sellEnabled}&garch_enabled=${signalParams.garchSignalEnabled}&hv_enabled=${signalParams.hvSignalEnabled}&volume_enabled=${signalParams.volumeFilterEnabled}`),
        getJson<BreakoutSignalData>(`/api/breakout-signals?${params}&compression_percentile=${signalParams.breakoutPercentile}&volume_multiple=${signalParams.breakoutVolumeMultiple}&breakout_atr_multiple=${signalParams.breakoutAtrMultiple}&buy_enabled=${signalParams.breakoutBuyEnabled}&sell_enabled=${signalParams.breakoutSellEnabled}`),
        getJson<TrendSignalData>(`/api/trend-signals?${params}`),
        getJson<VwapDeviationSignalData>(`/api/vwap-deviation-signals?${params}&volume_high=${signalParams.dvVolumeHigh}&volume_low=${signalParams.dvVolumeLow}&spread_wide=${signalParams.dvSpreadWide}&spread_narrow=${signalParams.dvSpreadNarrow}&close_extreme=${signalParams.dvCloseExtreme}&average_periods=${signalParams.dvAveragePeriods}`),
      ]);
      if (!active) return;
      if (zoneResult.status === "fulfilled") setZones(zoneResult.value);
      if (overlayResult.status === "fulfilled") setOverlays(overlayResult.value);
      if (reversalResult.status === "fulfilled") setReversal(reversalResult.value);
      if (breakoutResult.status === "fulfilled") setBreakout(breakoutResult.value);
      if (trendResult.status === "fulfilled") setTrend(trendResult.value);
      if (dvResult.status === "fulfilled") setDv(dvResult.value);
    };
    void refresh();
    const timer = window.setInterval(() => { if (document.visibilityState === "visible") void refresh(); }, 60_000);
    return () => { active = false; window.clearInterval(timer); };
  }, [symbol, interval, signalParams]);

  const candleTimes = useMemo(() => new Set(candles.map(item => item.time)), [candles]);
  const reversalSignals = useMemo(() => visibility.reversal ? (reversal?.signals ?? []).filter(item => item.qualified && candleTimes.has(item.time)) : emptySignals, [candleTimes, reversal, visibility.reversal]);
  const breakoutSignals = useMemo(() => visibility.breakout ? (breakout?.signals ?? []).filter(item => candleTimes.has(item.time)) : emptySignals, [breakout, candleTimes, visibility.breakout]);
  const trendSignals = useMemo(() => visibility.trend && interval === "5m" ? (trend?.signals ?? []).filter(item => candleTimes.has(item.time)) : emptySignals, [candleTimes, interval, trend, visibility.trend]);
  const dvSignals = useMemo(() => visibility.dv ? (dv?.signals ?? []).filter(item => candleTimes.has(item.time)) : emptySignals, [candleTimes, dv, visibility.dv]);
  const setRiskPoint = (value: number) => {
    if (riskRewardLevels.entry == null) setRiskRewardLevels({ entry: value, stop: null });
    else if (riskRewardLevels.stop == null) { setRiskRewardLevels(current => ({ ...current, stop: value })); setRiskRewardMode(false); }
  };
  const setRiskLevel = (level: keyof RiskRewardLevels, value: number) => setRiskRewardLevels(current => ({ ...current, [level]: value }));

  return <section className="panel perpetual-mini-panel">
    <header className="perpetual-mini-head">
      <select value={symbol} onChange={event => onSymbolChange(event.target.value)} aria-label="Ativo do gráfico auxiliar">
        {instruments.map(asset => <option key={asset} value={asset}>{assetName(asset)} / USD</option>)}
      </select>
      <div className="perpetual-mini-price"><strong>{fmtPrice(price, price != null && price < 10 ? 4 : 2)}</strong><span className={snapshot?.change24h == null ? "" : snapshot.change24h >= 0 ? "pos" : "neg"}>{snapshot?.change24h == null ? "—" : `${snapshot.change24h >= 0 ? "+" : ""}${snapshot.change24h.toFixed(2)}%`}</span></div>
    </header>
    <div className="perpetual-mini-tools"><span className="subtle">TF</span>{timeframes.map(value => <button key={value} className={interval === value ? "active" : ""} onClick={() => setInterval(value)}>{value.toUpperCase()}</button>)}<button className={`volume-toggle ${riskRewardMode ? "active" : ""}`} onClick={() => { setRiskRewardLevels({ entry: null, stop: null }); setRiskRewardMode(value => !value); }}>R:R</button>{Object.values(riskRewardLevels).some(value => value != null) && <button onClick={() => { setRiskRewardLevels({ entry: null, stop: null }); setRiskRewardMode(false); }}>LIMPAR</button>}</div>
    <div className="perpetual-mini-chartarea">
      <span className="perpetual-mini-label">{assetName(symbol)} · {interval} · HYPERLIQUID PERP · Indicadores e sinais do terminal</span>
      {loading && !candles.length ? <div className="loading">Carregando histórico…</div> : candles.length ? <MarketChart key={`${symbol}:${interval}:${seriesStyle}`} candles={candles} symbol={symbol} interval={interval} seriesStyle={seriesStyle} zones={zones} showGarch={visibility.garch} showHv={visibility.hv} showVolumeAnomalies={visibility.volume} overlays={overlays} showVwaps={visibility.vwaps} showPreviousLevels={visibility.previous} monochrome={visibility.monochrome} signals={reversalSignals} breakoutSignals={breakoutSignals} trendSignals={trendSignals} vwapDeviationSignals={dvSignals} riskRewardMode={riskRewardMode} riskRewardLevels={riskRewardLevels} onRiskRewardPoint={setRiskPoint} onRiskRewardLevelChange={setRiskLevel}/> : <div className="chartfallback">Candles indisponíveis para este ativo.</div>}
    </div>
  </section>;
}
