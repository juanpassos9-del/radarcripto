"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { CandlestickSeries, ColorType, createChart, createSeriesMarkers, CrosshairMode, HistogramSeries, LineSeries, LineStyle, TickMarkType, type CreatePriceLineOptions, type IPriceLine, type IPaneApi, type ISeriesApi, type ISeriesMarkersPluginApi, type Time, type UTCTimestamp } from "lightweight-charts";
import type { BreakoutSignal, Candle, ChartOverlays, ReversalSignal, TrendSignal, VolatilityZones, VwapDeviationSignal } from "@/lib/market";

const CHART_TIME_ZONE = "America/Sao_Paulo";
const chartDate = (time: Time): Date => typeof time === "number"
  ? new Date(time * 1000)
  : typeof time === "string"
    ? new Date(`${time}T00:00:00Z`)
    : new Date(Date.UTC(time.year, time.month - 1, time.day));
const formatChartTick = (time: Time, tickType: TickMarkType): string => {
  const date = chartDate(time);
  if (tickType === TickMarkType.Year) return new Intl.DateTimeFormat("pt-BR", { year: "numeric", timeZone: CHART_TIME_ZONE }).format(date);
  if (tickType === TickMarkType.Month) return new Intl.DateTimeFormat("pt-BR", { month: "short", timeZone: CHART_TIME_ZONE }).format(date).replace(".", "");
  if (tickType === TickMarkType.DayOfMonth) return new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "2-digit", timeZone: CHART_TIME_ZONE }).format(date);
  const options: Intl.DateTimeFormatOptions = tickType === TickMarkType.TimeWithSeconds
    ? { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23", timeZone: CHART_TIME_ZONE }
    : { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: CHART_TIME_ZONE };
  return new Intl.DateTimeFormat("pt-BR", options).format(date);
};
const formatChartCrosshairTime = (time: Time) => new Intl.DateTimeFormat("pt-BR", {
  timeZone: CHART_TIME_ZONE, day: "2-digit", month: "2-digit", year: "numeric",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
}).format(chartDate(time));

export type RiskRewardLevels = { entry: number | null; stop: number | null };
type RiskRewardLevel = keyof RiskRewardLevels;
type RiskRewardLine = RiskRewardLevel | "target1" | "target2";
type TrendDiamond = { id: string; x: number; y: number; color: string; direction: "BUY" | "SELL" };
type SessionProfileBin = { low: number; high: number; volume: number };
type SessionVolumeProfile = { bins: SessionProfileBin[]; val: number; vah: number; hvns: number[] };

function buildSessionVolumeProfile(candles: Candle[]): SessionVolumeProfile | null {
  if (!candles.length) return null;
  const last = new Date(candles[candles.length - 1].time * 1000);
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: CHART_TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(last);
  const part = (type: string) => parts.find(item => item.type === type)?.value ?? "";
  const sessionStart = Date.parse(`${part("year")}-${part("month")}-${part("day")}T00:00:00-03:00`) / 1000;
  const sessionCandles = candles.filter(item => item.time >= sessionStart && item.high >= item.low && item.volume > 0);
  if (!sessionCandles.length) return null;
  let min = Math.min(...sessionCandles.map(item => item.low));
  let max = Math.max(...sessionCandles.map(item => item.high));
  if (!Number.isFinite(min) || !Number.isFinite(max)) return null;
  if (max <= min) { const padding = Math.max(Math.abs(max) * 0.00001, 0.0000001); min -= padding; max += padding; }
  const count = 48;
  const step = (max - min) / count;
  const volumes = Array.from({ length: count }, () => 0);
  for (const candle of sessionCandles) {
    const lowIndex = Math.max(0, Math.min(count - 1, Math.floor((candle.low - min) / step)));
    const highIndex = Math.max(lowIndex, Math.min(count - 1, Math.floor((candle.high - min) / step)));
    const slots = highIndex - lowIndex + 1;
    const share = candle.volume / slots;
    for (let index = lowIndex; index <= highIndex; index++) volumes[index] += share;
  }
  const bins = volumes.map((volume, index) => ({ low: min + index * step, high: min + (index + 1) * step, volume }));
  const total = volumes.reduce((sum, value) => sum + value, 0);
  const poc = volumes.indexOf(Math.max(...volumes));
  let lower = poc; let upper = poc; let included = volumes[poc] ?? 0;
  while (included < total * 0.7 && (lower > 0 || upper < count - 1)) {
    const below = lower > 0 ? volumes[lower - 1] : -1;
    const above = upper < count - 1 ? volumes[upper + 1] : -1;
    if (above > below) { upper++; included += volumes[upper]; }
    else { lower--; included += volumes[lower]; }
  }
  const peak = Math.max(...volumes);
  const hvns = volumes.flatMap((volume, index) => volume >= peak * 0.55 && volume >= (volumes[index - 1] ?? -1) && volume >= (volumes[index + 1] ?? -1) ? [index] : [])
    .sort((a, b) => volumes[b] - volumes[a])
    .reduce<number[]>((selected, index) => selected.some(other => Math.abs(other - index) < 3) ? selected : [...selected, index], [])
    .slice(0, 3);
  return { bins, val: bins[lower].low, vah: bins[upper].high, hvns };
}

export default function MarketChart({ candles, symbol, interval, zones, showGarch, showHv, showVolumeAnomalies, overlays, showVwaps, showVwapBands = false, showPreviousLevels, showSessionVolumeProfile = false, showPreviousSessionProfile = false, monochrome = false, seriesStyle = "candles", signals, breakoutSignals, trendSignals = [], vwapDeviationSignals = [], riskRewardMode = false, riskRewardLevels, onRiskRewardPoint, onRiskRewardLevelChange }: { candles: Candle[]; symbol: string; interval: string; zones: VolatilityZones | null; showGarch: boolean; showHv: boolean; showVolumeAnomalies: boolean; overlays: ChartOverlays | null; showVwaps: boolean; showVwapBands?: boolean; showPreviousLevels: boolean; showSessionVolumeProfile?: boolean; showPreviousSessionProfile?: boolean; monochrome?: boolean; seriesStyle?: "candles" | "line"; signals: ReversalSignal[]; breakoutSignals: BreakoutSignal[]; trendSignals?: TrendSignal[]; vwapDeviationSignals?: VwapDeviationSignal[]; riskRewardMode?: boolean; riskRewardLevels?: RiskRewardLevels; onRiskRewardPoint?: (price: number) => void; onRiskRewardLevelChange?: (level: RiskRewardLevel, price: number) => void }) {
  const host = useRef<HTMLDivElement>(null);
  const hasMultipleCandles = candles.length >= 2;
  const firstCandleTime = candles[0]?.time;
  const lastCandleTime = candles[candles.length - 1]?.time;
  const chartRef = useRef<ReturnType<typeof createChart> | null>(null);
  const candleRef = useRef<ReturnType<ReturnType<typeof createChart>["addSeries"]> | null>(null);
  const volumeRef = useRef<ReturnType<ReturnType<typeof createChart>["addSeries"]> | null>(null);
  const renderedDataRef = useRef<{ chart: ReturnType<typeof createChart>; key: string; first: number; last: number; length: number; anomalies: boolean } | null>(null);
  const zoneSeriesRef = useRef<ISeriesApi<"Line">[]>([]);
  const referenceSeriesRef = useRef<ISeriesApi<"Line">[]>([]);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const [trendDiamonds, setTrendDiamonds] = useState<TrendDiamond[]>([]);
  const sessionVolumeProfile = useMemo(() => showSessionVolumeProfile ? buildSessionVolumeProfile(candles) : null, [candles, showSessionVolumeProfile]);
  const sessionVolumeProfileRef = useRef(sessionVolumeProfile);
  const drawSessionProfileRef = useRef<() => void>(() => {});
  sessionVolumeProfileRef.current = sessionVolumeProfile;
  const sessionProfileLinesRef = useRef<IPriceLine[]>([]);
  const previousSessionProfileLinesRef = useRef<IPriceLine[]>([]);
  const riskRewardLinesRef = useRef<Partial<Record<RiskRewardLine, IPriceLine>>>({});
  const riskRewardLevelsRef = useRef<RiskRewardLevels | undefined>(riskRewardLevels);
  const onRiskRewardLevelChangeRef = useRef(onRiskRewardLevelChange);
  riskRewardLevelsRef.current = riskRewardLevels;
  onRiskRewardLevelChangeRef.current = onRiskRewardLevelChange;

  useEffect(() => {
    if (!host.current) return;
    // A new chart instance has no series data, even if React preserves refs
    // across a development Strict Mode effect teardown/setup cycle.
    renderedDataRef.current = null;
    const chart = createChart(host.current, {
      width: host.current.clientWidth, height: host.current.clientHeight,
      layout: { background: { type: ColorType.Solid, color: "#0d1219" }, textColor: "#778596", fontFamily: "DM Mono, monospace", fontSize: 10 },
      localization: { locale: "pt-BR", timeFormatter: formatChartCrosshairTime },
      grid: { vertLines: { color: "#17202a" }, horzLines: { color: "#17202a" } },
      crosshair: { mode: CrosshairMode.Normal }, rightPriceScale: { borderColor: "#27313c", scaleMargins: { top: 0.08, bottom: 0.2 } }, timeScale: { borderColor: "#27313c", timeVisible: true, secondsVisible: false, rightOffset: 40, tickMarkFormatter: formatChartTick },
    });
    const candle = seriesStyle === "line"
      ? chart.addSeries(LineSeries, { color: monochrome ? "#e7edf5" : "#66c8ff", lineWidth: 2, priceLineColor: "rgba(255, 255, 255, 0.42)", priceLineStyle: LineStyle.Dashed, priceLineWidth: 1, crosshairMarkerVisible: true })
      : chart.addSeries(CandlestickSeries, { upColor: "#44d49a", downColor: "#ff667c", borderUpColor: "#44d49a", borderDownColor: "#ff667c", wickUpColor: "#44d49a", wickDownColor: "#ff667c", priceLineColor: "rgba(255, 255, 255, 0.42)", priceLineStyle: LineStyle.Dashed, priceLineWidth: 1 });
    const volume = chart.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "volume" });
    markersRef.current = createSeriesMarkers(candle, []);
    chart.priceScale("volume").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 }, visible: false });
    sessionProfileLinesRef.current = [];
    chartRef.current = chart; candleRef.current = candle; volumeRef.current = volume;
    const observer = new ResizeObserver(entries => { const rect = entries[0]?.contentRect; if (rect) chart.applyOptions({ width: rect.width, height: rect.height }); });
    observer.observe(host.current);
    return () => {
      observer.disconnect();
      markersRef.current?.detach();
      markersRef.current = null;
      if (chartRef.current === chart) {
        renderedDataRef.current = null;
        chartRef.current = null;
        candleRef.current = null;
        volumeRef.current = null;
      }
      chart.remove();
    };
  }, [seriesStyle, monochrome]);

  useEffect(() => {
    const reversalMarkers = signals.map(signal => ({
      id: `${signal.symbol}-${signal.interval}-${signal.time}-${signal.direction}`,
      time: signal.time as UTCTimestamp,
      position: signal.direction === "BUY" ? "belowBar" as const : "aboveBar" as const,
      shape: signal.direction === "BUY" ? "arrowUp" as const : "arrowDown" as const,
      color: signal.direction === "BUY" ? "#44d49a" : "#ff667c",
      text: `REV ${signal.direction === "BUY" ? "↑" : "↓"} ${signal.score}`,
      size: 1,
    }));
    const breakoutMarkers = breakoutSignals.map(signal => ({
      id: `breakout-${signal.symbol}-${signal.interval}-${signal.time}-${signal.direction}`,
      time: signal.time as UTCTimestamp,
      // Use the opposite label lane from reversal so simultaneous strategies
      // remain readable on the same candle. Arrow shape/color still show direction.
      position: signal.direction === "BUY" ? "aboveBar" as const : "belowBar" as const,
      shape: "circle" as const,
      color: signal.direction === "BUY" ? "#32c9df" : "#ffae55",
      text: "",
      size: 1,
    }));
    const vwapDeviationMarkers = vwapDeviationSignals.map(signal => ({
      id: `dv-${signal.symbol}-${signal.interval}-${signal.time}-${signal.direction}`,
      time: signal.time as UTCTimestamp,
      position: signal.direction === "BUY" ? "belowBar" as const : "aboveBar" as const,
      shape: signal.direction === "BUY" ? "arrowUp" as const : "arrowDown" as const,
      color: signal.direction === "BUY" ? "#a970ff" : "#ff3fa4",
      text: `DV ${signal.sigma}`,
      size: 1,
    }));
    markersRef.current?.setMarkers([...reversalMarkers, ...breakoutMarkers, ...vwapDeviationMarkers].sort((a, b) => Number(a.time) - Number(b.time)));
  }, [signals, breakoutSignals, vwapDeviationSignals, symbol, interval]);

  useEffect(() => {
    const series = candleRef.current as { createPriceLine: (options: CreatePriceLineOptions) => IPriceLine; removePriceLine: (line: IPriceLine) => void } | null;
    if (!series) return;
    for (const line of sessionProfileLinesRef.current) series.removePriceLine(line);
    sessionProfileLinesRef.current = [];
    if (!showSessionVolumeProfile || !sessionVolumeProfile) return;
    sessionProfileLinesRef.current = [
      series.createPriceLine({ price: sessionVolumeProfile.val, color: "#bd82ff", lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: "VP VAL" }),
      series.createPriceLine({ price: sessionVolumeProfile.vah, color: "#28d6c5", lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: "VP VAH" }),
    ];
  }, [showSessionVolumeProfile, sessionVolumeProfile, seriesStyle, monochrome]);

  useEffect(() => {
    const series = candleRef.current as { createPriceLine: (options: CreatePriceLineOptions) => IPriceLine; removePriceLine: (line: IPriceLine) => void } | null;
    if (!series) return;
    for (const line of previousSessionProfileLinesRef.current) series.removePriceLine(line);
    previousSessionProfileLinesRef.current = [];
    const profile = overlays?.symbol === symbol && overlays.interval === interval ? overlays.previousSessionProfile : null;
    if (!showPreviousSessionProfile || !profile) return;
    previousSessionProfileLinesRef.current = [
      series.createPriceLine({ price: profile.val, color: monochrome ? "rgba(200,200,200,0.82)" : "#bd82ff", lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: "VP-1 VAL" }),
      series.createPriceLine({ price: profile.poc, color: monochrome ? "rgba(255,255,255,0.94)" : "#f0bd61", lineWidth: 2, lineStyle: LineStyle.Solid, axisLabelVisible: true, title: "VP-1 POC" }),
      series.createPriceLine({ price: profile.vah, color: monochrome ? "rgba(165,165,165,0.72)" : "#28d6c5", lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: "VP-1 VAH" }),
    ];
  }, [showPreviousSessionProfile, overlays, symbol, interval, seriesStyle, monochrome]);

  useEffect(() => {
    const chart = chartRef.current;
    const series = candleRef.current as { priceToCoordinate: (price: number) => number | null } | null;
    const hostElement = host.current;
    if (!chart || !series || !hostElement) return;
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    Object.assign(canvas.style, { position: "absolute", inset: "0", width: "100%", height: "100%", pointerEvents: "none", zIndex: "1" });
    hostElement.style.position = "relative";
    hostElement.appendChild(canvas);
    let frame = 0;
    const draw = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const width = hostElement.clientWidth;
        const height = hostElement.clientHeight;
        const ratio = window.devicePixelRatio || 1;
        canvas.width = Math.max(1, Math.floor(width * ratio));
        canvas.height = Math.max(1, Math.floor(height * ratio));
        const context = canvas.getContext("2d");
        if (!context) return;
        context.setTransform(ratio, 0, 0, ratio, 0, 0);
        context.clearRect(0, 0, width, height);
        const profile = sessionVolumeProfileRef.current;
        if (!showSessionVolumeProfile || !profile) return;
        const plotWidth = Math.min(chart.timeScale().width(), width - 48);
        const profileWidth = Math.min(92, Math.max(48, plotWidth * 0.28));
        const right = plotWidth - 3;
        const peak = Math.max(...profile.bins.map(bin => bin.volume), 1);
        const hvnSet = new Set(profile.hvns);
        profile.bins.forEach((bin, index) => {
          const highY = series.priceToCoordinate(bin.high);
          const lowY = series.priceToCoordinate(bin.low);
          if (highY == null || lowY == null || lowY < 0 || highY > height * 0.82) return;
          const barWidth = Math.max(1, profileWidth * bin.volume / peak);
          const inValueArea = bin.low < profile.vah && bin.high > profile.val;
          const isHvn = hvnSet.has(index);
          context.fillStyle = isHvn ? "rgba(240,189,97,0.86)" : inValueArea ? "rgba(40,214,197,0.66)" : "rgba(77,155,255,0.38)";
          context.fillRect(right - barWidth, highY, barWidth, Math.max(1, lowY - highY));
        });
        const levels = [
          { price: profile.vah, label: "VAH", color: "#28d6c5" },
          { price: profile.val, label: "VAL", color: "#bd82ff" },
        ];
        for (const level of levels) {
          const y = series.priceToCoordinate(level.price);
          if (y == null || y < 0 || y > height * 0.82) continue;
          context.beginPath(); context.setLineDash([4, 4]); context.strokeStyle = `${level.color}bb`; context.lineWidth = 1;
          context.moveTo(0, y); context.lineTo(Math.max(0, right - profileWidth - 8), y); context.stroke(); context.setLineDash([]);
          context.font = "9px DM Mono, monospace"; context.fillStyle = level.color; context.fillText(level.label, 7, y - 3);
        }
      });
    };
    drawSessionProfileRef.current = draw;
    draw();
    chart.timeScale().subscribeVisibleLogicalRangeChange(draw);
    hostElement.addEventListener("pointermove", draw);
    hostElement.addEventListener("wheel", draw, { passive: true });
    const resizeObserver = new ResizeObserver(draw);
    resizeObserver.observe(hostElement);
    return () => {
      cancelAnimationFrame(frame);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(draw);
      hostElement.removeEventListener("pointermove", draw);
      hostElement.removeEventListener("wheel", draw);
      resizeObserver.disconnect();
      drawSessionProfileRef.current = () => {};
      canvas.remove();
    };
  }, [showSessionVolumeProfile, seriesStyle, monochrome]);

  useEffect(() => { drawSessionProfileRef.current(); }, [sessionVolumeProfile]);

  useEffect(() => {
    const chart = chartRef.current;
    const candle = candleRef.current as { priceToCoordinate: (price: number) => number | null } | null;
    const hostElement = host.current;
    if (!chart || !candle || !hostElement) return;
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const height = hostElement.clientHeight;
        const candleByTime = new Map(candles.map(item => [item.time, item]));
        const next = trendSignals.flatMap(signal => {
          const item = candleByTime.get(signal.time);
          const x = chart.timeScale().timeToCoordinate(signal.time as UTCTimestamp);
          const reference = item ? signal.direction === "BUY" ? item.low : item.high : signal.price;
          const priceY = candle.priceToCoordinate(reference);
          if (x == null || priceY == null) return [];
          const y = priceY + (signal.direction === "BUY" ? 10 : -10);
          if (x < 0 || x > hostElement.clientWidth || y < 0 || y > height * 0.8) return [];
          return [{
            id: `trend-${signal.symbol}-${signal.interval}-${signal.time}-${signal.direction}`,
            x, y, direction: signal.direction,
            color: signal.direction === "BUY" ? "#4169e1" : "#ff3fa4",
          }];
        });
        setTrendDiamonds(next);
      });
    };
    update();
    chart.timeScale().subscribeVisibleLogicalRangeChange(update);
    window.addEventListener("resize", update);
    const resizeObserver = new ResizeObserver(update);
    resizeObserver.observe(hostElement);
    return () => {
      cancelAnimationFrame(frame);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(update);
      window.removeEventListener("resize", update);
      resizeObserver.disconnect();
    };
  }, [candles, trendSignals]);

  useEffect(() => {
    const chart = chartRef.current;
    const candle = candleRef.current;
    if (!chart || !candle || !riskRewardMode || !onRiskRewardPoint) return;
    const handler = (param: { point?: { x: number; y: number } | null }) => {
      const point = param.point;
      const hostHeight = host.current?.clientHeight ?? 0;
      if (!point || point.y < 0 || point.y > hostHeight * 0.78) return;
      const price = (candle as { coordinateToPrice: (coordinate: number) => number | null }).coordinateToPrice(point.y);
      if (price != null && Number.isFinite(price) && price > 0) onRiskRewardPoint(price);
    };
    chart.subscribeClick(handler);
    return () => chart.unsubscribeClick(handler);
  }, [riskRewardMode, onRiskRewardPoint]);

  useEffect(() => {
    const hostElement = host.current;
    const candle = candleRef.current as { coordinateToPrice: (coordinate: number) => number | null; priceToCoordinate: (price: number) => number | null } | null;
    if (!hostElement || !candle) return;
    let dragging: RiskRewardLevel | null = null;
    const onPointerDown = (event: PointerEvent) => {
      if (riskRewardMode) return;
      const levels = riskRewardLevelsRef.current;
      if (!levels) return;
      const rect = hostElement.getBoundingClientRect();
      const y = event.clientY - rect.top;
      if (y < 0 || y > hostElement.clientHeight * 0.78) return;
      const candidates = (Object.entries(levels) as [RiskRewardLevel, number | null][])
        .filter((entry): entry is [RiskRewardLevel, number] => entry[1] != null)
        .map(([level, price]) => ({ level, distance: Math.abs((candle.priceToCoordinate(price) ?? Number.POSITIVE_INFINITY) - y) }))
        .sort((a, b) => a.distance - b.distance);
      const nearest = candidates[0];
      if (!nearest || nearest.distance > 9) return;
      dragging = nearest.level;
      event.preventDefault();
      event.stopPropagation();
      hostElement.setPointerCapture(event.pointerId);
    };
    const onPointerMove = (event: PointerEvent) => {
      if (!dragging) return;
      const rect = hostElement.getBoundingClientRect();
      const y = Math.max(0, Math.min(hostElement.clientHeight * 0.78, event.clientY - rect.top));
      const price = candle.coordinateToPrice(y);
      if (price != null && Number.isFinite(price) && price > 0) onRiskRewardLevelChangeRef.current?.(dragging, price);
    };
    const onPointerUp = () => { dragging = null; };
    hostElement.addEventListener("pointerdown", onPointerDown, true);
    hostElement.addEventListener("pointermove", onPointerMove);
    hostElement.addEventListener("pointerup", onPointerUp);
    hostElement.addEventListener("pointercancel", onPointerUp);
    return () => {
      hostElement.removeEventListener("pointerdown", onPointerDown, true);
      hostElement.removeEventListener("pointermove", onPointerMove);
      hostElement.removeEventListener("pointerup", onPointerUp);
      hostElement.removeEventListener("pointercancel", onPointerUp);
    };
  }, [riskRewardMode]);

  useEffect(() => {
    const candle = candleRef.current as { createPriceLine: (options: CreatePriceLineOptions) => IPriceLine; removePriceLine: (line: IPriceLine) => void } | null;
    if (!candle) return;
    const levels = riskRewardLevels ?? { entry: null, stop: null };
    const risk = levels.entry != null && levels.stop != null ? Math.abs(levels.entry - levels.stop) : null;
    const direction = levels.entry != null && levels.stop != null && levels.stop < levels.entry ? 1 : -1;
    const target1 = risk != null && risk > 0 && levels.entry != null ? levels.entry + direction * risk : null;
    const target2 = risk != null && risk > 0 && levels.entry != null ? levels.entry + direction * risk * 2 : null;
    const options: Record<RiskRewardLine, { price: number | null; color: string; title: string; lineStyle: LineStyle }> = {
      entry: { price: levels.entry, color: "#f0bd61", title: "ENTRADA", lineStyle: LineStyle.Solid },
      stop: { price: levels.stop, color: "#ff667c", title: "STOP", lineStyle: LineStyle.Dashed },
      target1: { price: target1, color: "#44d49a", title: "ALVO · 1R", lineStyle: LineStyle.Dashed },
      target2: { price: target2, color: "#28a879", title: "ALVO · 2R", lineStyle: LineStyle.Dashed },
    };
    for (const level of Object.keys(options) as RiskRewardLine[]) {
      const option = options[level];
      const current = riskRewardLinesRef.current[level];
      if (option.price == null) {
        if (current) candle.removePriceLine(current);
        delete riskRewardLinesRef.current[level];
      } else if (current) {
        current.applyOptions({ price: option.price, title: option.title });
      } else {
        riskRewardLinesRef.current[level] = candle.createPriceLine({ price: option.price, color: option.color, lineWidth: 2, lineStyle: option.lineStyle, axisLabelVisible: true, title: option.title });
      }
    }
  }, [riskRewardLevels]);

  useEffect(() => {
    const chart = chartRef.current;
    const candleSeries = candleRef.current as { setData: (data: unknown[]) => void; update: (data: unknown) => void } | null;
    const volumeSeries = volumeRef.current as { setData: (data: unknown[]) => void; update: (data: unknown) => void } | null;
    if (!chart || !candleSeries || !volumeSeries || candles.length === 0) return;
    const mapCandle = (c: Candle, index: number) => {
      const previous = candles.slice(Math.max(0, index - 20), index);
      const averageVolume = previous.length === 20 ? previous.reduce((sum, item) => sum + item.volume, 0) / 20 : null;
      const ratio = averageVolume && averageVolume > 0 ? c.volume / averageVolume : null;
      const anomaly = showVolumeAnomalies && ratio != null && ratio >= 1.5;
      const bullish = c.close >= c.open;
      const color = bullish ? (anomaly ? "#7affc4" : "#44d49a") : (anomaly ? "#ff9a58" : "#ff667c");
      return {
        candle: seriesStyle === "line"
          ? { time: c.time as UTCTimestamp, value: c.close, color: monochrome ? "#e7edf5" : "#66c8ff" }
          : { time: c.time as UTCTimestamp, open: c.open, high: c.high, low: c.low, close: c.close, color, borderColor: color, wickColor: color },
        volume: { time: c.time as UTCTimestamp, value: c.volume, color: bullish ? (anomaly ? "#44d49a" : "#44d49a35") : (anomaly ? "#ff667c" : "#ff667c35") },
      };
    };
    const key = `${symbol}:${interval}:${seriesStyle}`;
    const first = candles[0].time;
    const last = candles[candles.length - 1].time;
    const previous = renderedDataRef.current;
    const reset = !previous || previous.chart !== chart || previous.key !== key || previous.first !== first || previous.anomalies !== showVolumeAnomalies || candles.length < previous.length || candles.length > previous.length + 1;
    if (reset) {
      const mapped = candles.map(mapCandle);
      candleSeries.setData(mapped.map(item => item.candle));
      volumeSeries.setData(mapped.map(item => item.volume));
      chartRef.current?.timeScale().fitContent();
    } else if (last === previous.last || candles.length === previous.length + 1) {
      const mapped = mapCandle(candles[candles.length - 1], candles.length - 1);
      candleSeries.update(mapped.candle);
      volumeSeries.update(mapped.volume);
    } else {
      const mapped = candles.map(mapCandle);
      candleSeries.setData(mapped.map(item => item.candle));
      volumeSeries.setData(mapped.map(item => item.volume));
    }
    renderedDataRef.current = { chart, key, first, last, length: candles.length, anomalies: showVolumeAnomalies };
  }, [candles, symbol, interval, showVolumeAnomalies, seriesStyle, monochrome]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || firstCandleTime == null || lastCandleTime == null || !hasMultipleCandles) return;
    for (const series of zoneSeriesRef.current) chart.removeSeries(series);
    zoneSeriesRef.current = [];
    if (!zones || zones.status !== "ready" || zones.reference == null) return;
    const first = firstCandleTime as UTCTimestamp;
    const last = lastCandleTime as UTCTimestamp;
    const levels: { title: string; value: number | null | undefined; color: string; model: "reference" | "garch" | "hv"; width?: 1 | 2 | 3 | 4; style?: LineStyle }[] = [];
    levels.push({ title: "0σ", value: zones.reference, color: "#f0bd61", model: "reference", width: 2 });
    if (showGarch && zones.garch) {
      const upperPalette: Record<string, string> = { "0.5": "#f47a8c", "1": "#ff667c", "1.5": "#fa8494", "2": "#ff415e", "2.5": "#e53955", "3": "#bd334a", "3.5": "#a62843", "4": "#90233c", "4.5": "#7c1f36", "5": "#681a30", "5.5": "#71243b", "6": "#7b2e46", "6.5": "#853851", "7": "#90425c", "7.5": "#9a4c67", "8": "#a45672", "8.5": "#af607d", "9": "#b96a88", "9.5": "#c37493", "10": "#ce7e9e" };
      const lowerPalette: Record<string, string> = { "0.5": "#9ad7bb", "1": "#80ceaa", "1.5": "#68c59b", "2": "#53b98b", "2.5": "#43a77d", "3": "#368f6b", "3.5": "#307f61", "4": "#296f56", "4.5": "#245f4c", "5": "#1e4f41", "5.5": "#285b4d", "6": "#326755", "6.5": "#3c735d", "7": "#468065", "7.5": "#508c6d", "8": "#5a9875", "8.5": "#64a57d", "9": "#6eb185", "9.5": "#78bd8d", "10": "#82ca95" };
      for (const [multiple, band] of Object.entries(zones.garch.bands)) {
        const width = Number.isInteger(Number(multiple)) && Number(multiple) >= 2 ? 2 : 1;
        const style = multiple.endsWith(".5") ? LineStyle.Dashed : LineStyle.Solid;
        levels.push({ title: `+${multiple}σ`, value: band.upper, color: upperPalette[multiple] ?? "#ff667c", model: "garch", width, style });
        levels.push({ title: `−${multiple}σ`, value: band.lower, color: lowerPalette[multiple] ?? "#49bd91", model: "garch", width, style });
      }
    }
    if (showHv && zones.hv252) {
      const upperPalette: Record<string, string> = { "0.5": "#8bbcff", "1": "#65a9ff", "1.5": "#579fff", "2": "#4d9bff", "2.5": "#468be9", "3": "#397fe0", "3.5": "#3472d1", "4": "#2c66c4", "4.5": "#285bb3", "5": "#2453a3", "5.5": "#304f9d", "6": "#3c4b97", "6.5": "#494891", "7": "#56448b", "7.5": "#634185", "8": "#703e7f", "8.5": "#7d3a79", "9": "#8a3773", "9.5": "#97336d", "10": "#a43067" };
      const lowerPalette: Record<string, string> = { "0.5": "#88deed", "1": "#68d4e8", "1.5": "#5ac9df", "2": "#51bfd5", "2.5": "#44aec9", "3": "#399fba", "3.5": "#358eaa", "4": "#307f9b", "4.5": "#2b728b", "5": "#28677f", "5.5": "#2b6e80", "6": "#2e7581", "6.5": "#327c82", "7": "#358383", "7.5": "#398a84", "8": "#3c9285", "8.5": "#409986", "9": "#43a087", "9.5": "#47a788", "10": "#4aae89" };
      for (const [multiple, band] of Object.entries(zones.hv252.bands)) {
        const width = Number.isInteger(Number(multiple)) && Number(multiple) >= 2 ? 2 : 1;
        levels.push({ title: `+${multiple}σ`, value: band.upper, color: upperPalette[multiple] ?? "#4d9bff", model: "hv", width, style: LineStyle.Dashed });
        levels.push({ title: `−${multiple}σ`, value: band.lower, color: lowerPalette[multiple] ?? "#51bfd5", model: "hv", width, style: LineStyle.Dashed });
      }
    }
    for (const level of levels) {
      if (level.value == null || !Number.isFinite(level.value)) continue;
      const monoColor = level.model === "reference" ? "rgba(255,255,255,0.88)" : level.model === "garch" ? (level.title.startsWith("+") ? "rgba(245,245,245,0.62)" : "rgba(205,205,205,0.5)") : (level.title.startsWith("+") ? "rgba(170,170,170,0.56)" : "rgba(135,135,135,0.48)");
      const series = chart.addSeries(LineSeries, { color: monochrome ? monoColor : level.color, lineWidth: level.width ?? 1, lineStyle: level.style ?? LineStyle.Solid, title: level.title, priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false, pointMarkersVisible: false, crosshairMarkerRadius: 0, autoscaleInfoProvider: () => null });
      series.setData([{ time: first, value: level.value }, { time: last, value: level.value }]);
      zoneSeriesRef.current.push(series);
    }
    return () => {
      const currentChart = chartRef.current;
      if (currentChart) for (const series of zoneSeriesRef.current) currentChart.removeSeries(series);
      zoneSeriesRef.current = [];
    };
  }, [firstCandleTime, lastCandleTime, hasMultipleCandles, zones, showGarch, showHv, monochrome]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || firstCandleTime == null || lastCandleTime == null || !hasMultipleCandles) return;
    for (const series of referenceSeriesRef.current) chart.removeSeries(series);
    referenceSeriesRef.current = [];
    const addLine = (title: string, color: string, points: { time: number; value: number }[], dashed = false) => {
      if (points.length < 2) return;
      const monoColors: Record<string, string> = {
        "VWAP D": "rgba(255,255,255,0.92)", "VWAP S": "rgba(205,205,205,0.78)", "VWAP M": "rgba(155,155,155,0.68)",
        "D−1 Máx": "rgba(255,255,255,0.76)", "D−1 Mín": "rgba(220,220,220,0.68)",
        "S−1 Máx": "rgba(185,185,185,0.66)", "S−1 Mín": "rgba(160,160,160,0.6)",
        "M−1 Máx": "rgba(130,130,130,0.58)", "M−1 Mín": "rgba(110,110,110,0.52)",
      };
      const series = chart.addSeries(LineSeries, {
        color: monochrome ? monoColors[title] ?? "rgba(220,220,220,0.7)" : color, lineWidth: 2, lineStyle: dashed ? LineStyle.Dashed : LineStyle.Solid,
        title, priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false, pointMarkersVisible: false, crosshairMarkerRadius: 0,
        autoscaleInfoProvider: () => null,
      });
      series.setData(points.map(point => ({ time: point.time as UTCTimestamp, value: point.value })));
      referenceSeriesRef.current.push(series);
    };
    const first = firstCandleTime as UTCTimestamp;
    const last = lastCandleTime as UTCTimestamp;
    const matchingOverlays = overlays?.symbol === symbol && overlays.interval === interval ? overlays : null;
    if (matchingOverlays && showVwaps) {
      addLine("VWAP D", "#f0bd61", matchingOverlays.vwap.daily);
      addLine("VWAP S", "#4d9bff", matchingOverlays.vwap.weekly);
      addLine("VWAP M", "#bd82ff", matchingOverlays.vwap.monthly);
    }
    if (matchingOverlays && showVwapBands) {
      const deviations = new Map((matchingOverlays.vwapBands?.dailyDeviation ?? []).map(point => [point.time, point.value]));
      const daily = matchingOverlays.vwap.daily.filter(point => deviations.has(point.time));
      if (!showVwaps) addLine("VWAP D", monochrome ? "rgba(255,255,255,0.92)" : "#f0bd61", daily);
      const colors = monochrome
        ? ["rgba(225,225,225,0.78)", "rgba(195,195,195,0.68)", "rgba(165,165,165,0.58)"]
        : ["#48d6c8", "#37a8dc", "#9876ff"];
      for (let sigma = 1; sigma <= 3; sigma++) {
        const upper = daily.map(point => ({ time: point.time, value: point.value + sigma * deviations.get(point.time)! }));
        const lower = daily.map(point => ({ time: point.time, value: point.value - sigma * deviations.get(point.time)! }));
        addLine(`VWAP +${sigma}σ`, colors[sigma - 1], upper, true);
        addLine(`VWAP −${sigma}σ`, colors[sigma - 1], lower, true);
      }
    }
    if (matchingOverlays && showPreviousLevels) {
      const levels = [
        { title: "D−1 Máx", value: matchingOverlays.previous.day.high, color: "#e5ef4a" },
        { title: "D−1 Mín", value: matchingOverlays.previous.day.low, color: "#55c9f0" },
        { title: "S−1 Máx", value: matchingOverlays.previous.week.high, color: "#ff9238" },
        { title: "S−1 Mín", value: matchingOverlays.previous.week.low, color: "#1de0c6" },
        { title: "M−1 Máx", value: matchingOverlays.previous.month.high, color: "#f05ccc" },
        { title: "M−1 Mín", value: matchingOverlays.previous.month.low, color: "#b9e64f" },
      ];
      for (const level of levels) {
        if (level.value == null || !Number.isFinite(level.value)) continue;
        addLine(level.title, level.color, [{ time: first, value: level.value }, { time: last, value: level.value }], true);
      }
    }
    return () => {
      const currentChart = chartRef.current;
      if (currentChart) for (const series of referenceSeriesRef.current) currentChart.removeSeries(series);
      referenceSeriesRef.current = [];
    };
  }, [firstCandleTime, lastCandleTime, hasMultipleCandles, overlays, showVwaps, showVwapBands, showPreviousLevels, symbol, interval, monochrome]);

  return <div className="market-chart-container">
    <div ref={host} aria-label={`Gráfico de candles de ${symbol}`} />
    <svg className="market-chart-trend-layer" aria-hidden="true">
      {trendDiamonds.map(marker => <g key={marker.id}>
        <title>TREND {marker.direction === "BUY" ? "COMPRA" : "VENDA"}</title>
        <polygon points={`${marker.x},${marker.y - 5.5} ${marker.x + 5.5},${marker.y} ${marker.x},${marker.y + 5.5} ${marker.x - 5.5},${marker.y}`} fill={marker.color} stroke="#0d1219" strokeWidth="1.5" />
      </g>)}
    </svg>
  </div>;
}
