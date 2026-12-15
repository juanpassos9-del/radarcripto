"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { getJson } from "@/lib/market";

type CatalogSignal = {
  market: string; symbol: string; interval: string; strategy: string; time: number;
  session: string; direction: "BUY" | "SELL"; price: number; details: Record<string, unknown>;
};
type CatalogResponse = { signals: CatalogSignal[]; session: string | null; interval?: string; scope?: string; historyBars?: number | null; backfilled?: boolean; storage: string; receivedAt: number };
type BacktestResult = { market: string; symbol: string; interval: string; strategy: string; time: number; direction: string; entry: number; status: "target" | "stop" | "timeout" | "pending" | "unavailable"; atr?: number | null; stop?: number | null; target?: number | null; exit?: number | null; exitTime?: number | null; bars?: number; r?: number | null; note?: string };
type BacktestResponse = { session: string | null; interval: string; scope?: string; historyBars?: number | null; results: BacktestResult[]; summary: { total: number; closed: number; wins: number; losses: number; winRate: number | null; netR: number }; maxBars: number };
type AssetOption = { market: string; symbol: string; category: string; name: string };
const strategyNames: Record<string, string> = { reversal: "Reversão", breakout: "Rompimento", trend: "TREND", dv: "DV" };
const marketNames: Record<string, string> = { perpetual: "Perpétuo", tradfi: "Índices & Forex", spot: "Spot" };
const classNames: Record<string, string> = { crypto: "Cripto", indices: "Índices", forex: "Moedas", commodities: "Commodities", stocks: "Stocks", rates: "Juros", tradfi: "Outros TradFi" };
const classOrder = ["crypto", "indices", "forex", "commodities", "stocks", "rates", "tradfi"];
const priceFormat = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 8 });
const saoPauloSession = () => new Intl.DateTimeFormat("en-CA", { timeZone: "America/Sao_Paulo", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());

export default function SignalsPage() {
  const [session, setSession] = useState("");
  const [market, setMarket] = useState("");
  const [selectedAsset, setSelectedAsset] = useState("");
  const [interval, setInterval] = useState("5m");
  const [strategy, setStrategy] = useState("");
  const [assetClass, setAssetClass] = useState("");
  const [categories, setCategories] = useState<Record<string, string>>({});
  const [assetOptions, setAssetOptions] = useState<AssetOption[]>([]);
  const [assetsLoading, setAssetsLoading] = useState(true);
  const [data, setData] = useState<CatalogResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [backtest, setBacktest] = useState<BacktestResponse | null>(null);
  const [backtesting, setBacktesting] = useState(false);
  const [backtestError, setBacktestError] = useState("");
  const [maxBars, setMaxBars] = useState(100);
  const effectiveSession = session || saoPauloSession();

  const selectedOption = assetOptions.find(item => `${item.market}:${item.symbol}` === selectedAsset);
  const filteredAssets = assetOptions.filter(item => (!market || item.market === market) && (!assetClass || item.category === assetClass));

  const load = useCallback(async () => {
    if (!selectedOption) { setData(null); setError(""); setBacktest(null); return; }
    setLoading(true);
    setData(null);
    setBacktest(null);
    setBacktestError("");
    const params = new URLSearchParams({ limit: "1000", market: selectedOption.market, symbol: selectedOption.symbol, interval, session: effectiveSession });
    if (strategy) params.set("strategy", strategy);
    try {
      setData(await getJson<CatalogResponse>(`/api/strategy-signals?${params}`));
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Falha ao carregar o catálogo.");
    } finally { setLoading(false); }
  }, [effectiveSession, selectedOption, strategy, interval]);

  useEffect(() => {
    let active = true;
    const loadAssets = async () => {
      setAssetsLoading(true);
      const [markets, contracts] = await Promise.allSettled([
        getJson<{ markets: Array<{ symbol: string }> }>("/api/markets?market=perpetual"),
        getJson<{ instruments: Array<{ symbol: string; name?: string; category: string }> }>("/api/tradfi/contracts"),
      ]);
      if (!active) return;
      const crypto = markets.status === "fulfilled" ? markets.value.markets.flatMap(item => [
        { market: "perpetual", symbol: item.symbol, category: "crypto", name: `${item.symbol} · Perpétuo` },
        { market: "spot", symbol: item.symbol, category: "crypto", name: `${item.symbol} · Spot` },
      ]) : [];
      const tradfi = contracts.status === "fulfilled" ? contracts.value.instruments.map(item => ({ market: "tradfi", symbol: item.symbol, category: item.category, name: `${item.name ?? item.symbol} · ${item.symbol}` })) : [];
      const categoryMap = Object.fromEntries(tradfi.map(item => [item.symbol.toUpperCase(), item.category]));
      setCategories(categoryMap);
      setAssetOptions([...crypto, ...tradfi].sort((a, b) => classOrder.indexOf(a.category) - classOrder.indexOf(b.category) || a.name.localeCompare(b.name)));
      setAssetsLoading(false);
    };
    void loadAssets();
    return () => { active = false; };
  }, []);
  useEffect(() => { void load(); }, [load]);

  const visibleSignals = (data?.signals ?? []).filter(signal => {
    const group = signal.market === "tradfi" ? categories[signal.symbol.toUpperCase()] ?? "tradfi" : "crypto";
    return !assetClass || group === assetClass;
  });
  const groupedSignals = classOrder
    .map(group => [group, visibleSignals.filter(signal => (signal.market === "tradfi" ? categories[signal.symbol.toUpperCase()] ?? "tradfi" : "crypto") === group)] as const)
    .filter(([, signals]) => signals.length > 0);

  const runBacktest = async () => {
    if (!selectedOption || !visibleSignals.length) return;
    setBacktesting(true); setBacktestError(""); setBacktest(null);
    const params = new URLSearchParams({ max_bars: String(maxBars), market: selectedOption.market, symbol: selectedOption.symbol, interval, session: effectiveSession });
    if (strategy) params.set("strategy", strategy);
    try { setBacktest(await getJson<BacktestResponse>(`/api/strategy-backtest?${params}`)); }
    catch (reason) { setBacktestError(reason instanceof Error ? reason.message : "Falha ao executar o backtest."); }
    finally { setBacktesting(false); }
  };
  const backtestByKey = new Map((backtest?.results ?? []).map(item => [`${item.market}-${item.symbol}-${item.interval}-${item.strategy}-${item.time}`, item]));

  const renderTable = (signals: CatalogSignal[]) => <div className="signals-table-scroll"><table className="signals-table"><thead><tr><th>Horário</th><th>Mercado</th><th>Ativo</th><th>Tempo</th><th>Estratégia</th><th>Direção</th><th>Preço</th><th>Leitura</th>{backtest && <><th>Resultado</th><th>Stop</th><th>Alvo</th><th>R</th></>}</tr></thead><tbody>
    {signals.map((signal, index) => {
      const details = signal.details ?? {};
      const description = String(details.pattern ?? details.modelLabels ?? details.models ?? details.strength ?? "Sinal confirmado");
      const result = backtestByKey.get(`${signal.market}-${signal.symbol}-${signal.interval}-${signal.strategy}-${signal.time}`);
      return <tr key={`${signal.market}-${signal.symbol}-${signal.strategy}-${signal.time}-${index}`}>
        <td className="mono">{new Intl.DateTimeFormat("pt-BR", { timeZone: "America/Sao_Paulo", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(signal.time)}</td>
        <td>{marketNames[signal.market] ?? signal.market}</td><td className="signals-symbol">{signal.symbol}</td><td>{signal.interval}</td><td>{strategyNames[signal.strategy] ?? signal.strategy}</td>
        <td><span className={`signals-direction ${signal.direction === "BUY" ? "buy" : "sell"}`}>{signal.direction === "BUY" ? "COMPRA" : "VENDA"}</span></td>
        <td className="mono">{priceFormat.format(signal.price)}</td><td className="signals-description" title={description}>{description}</td>
        {backtest && <><td className={`signals-backtest-status ${result?.status ?? "unavailable"}`}>{result?.status === "target" ? "ALVO" : result?.status === "stop" ? "STOP" : result?.status === "timeout" ? "TEMPO" : result?.status === "pending" ? "ABERTA" : "INDISP."}</td><td className="mono">{result?.stop != null ? priceFormat.format(result.stop) : "—"}</td><td className="mono">{result?.target != null ? priceFormat.format(result.target) : "—"}</td><td className="mono">{result?.r == null ? "—" : `${result.r > 0 ? "+" : ""}${result.r.toFixed(2)}R`}</td></>}
      </tr>;
    })}
  </tbody></table></div>;

  return <main className="shell signals-shell">
    <header className="topbar">
      <Link className="brand signals-brand" href="/" aria-label="Nexus Terminal"><span className="logo">N</span><span><strong>NEXUS</strong><small>MARKET FLOW TERMINAL</small></span></Link>
      <nav className="nav"><Link href="/">Terminal</Link><Link href="/tradfi">Índices &amp; Forex</Link><Link href="/macro">Macro Quant</Link><Link className="active" href="/signals">Painel de sinais</Link></nav>
    </header>
    <div className="wrap signals-wrap">
      <div className="heading"><div><span className="eyebrow">NEXUS · ESTRATÉGIAS</span><h1>Painel de sinais</h1></div><div className="headmeta"><span className="badge">{visibleSignals.length} eventos</span><button className="tinybtn" onClick={() => void load()} disabled={loading || !selectedOption}>{loading ? "Atualizando…" : "Atualizar"}</button></div></div>
      <section className="panel signals-panel">
        <div className="signals-filters">
          <label>Sessão<input type="date" value={session} onChange={event => setSession(event.target.value)} aria-label="Filtrar por data da sessão" /></label>
          <label>Classe<select value={assetClass} onChange={event => { setAssetClass(event.target.value); setSelectedAsset(""); }}><option value="">Todas</option>{classOrder.slice(0, -1).map(value => <option key={value} value={value}>{classNames[value]}</option>)}</select></label>
          <label>Mercado<select value={market} onChange={event => { setMarket(event.target.value); setSelectedAsset(""); }}><option value="">Todos</option><option value="perpetual">Perpétuo</option><option value="tradfi">Índices &amp; Forex</option><option value="spot">Spot</option></select></label>
          <label>Ativo<select value={selectedAsset} onChange={event => setSelectedAsset(event.target.value)} disabled={assetsLoading}><option value="">{assetsLoading ? "Carregando ativos…" : "Selecione um ativo"}</option>{classOrder.map(group => { const options = filteredAssets.filter(item => item.category === group); return options.length ? <optgroup key={group} label={classNames[group]}>{options.map(item => <option key={`${item.market}:${item.symbol}`} value={`${item.market}:${item.symbol}`}>{item.name}</option>)}</optgroup> : null; })}</select></label>
          <label>Intervalo<select value={interval} onChange={event => setInterval(event.target.value)}><option value="1m">1m</option><option value="5m">5m</option><option value="15m">15m</option><option value="1h">1h</option><option value="4h">4h</option><option value="1d">1D</option></select></label>
          <label>Estratégia<select value={strategy} onChange={event => setStrategy(event.target.value)}><option value="">Todas</option><option value="reversal">Reversão</option><option value="breakout">Rompimento</option><option value="dv">DV</option><option value="trend">TREND</option></select></label>
          <button className="tinybtn signals-clear" onClick={() => { setSession(""); setAssetClass(""); setMarket(""); setSelectedAsset(""); setStrategy(""); }}>Limpar filtros</button>
        </div>
        {error ? <div className="signals-state signals-error">Não foi possível carregar os sinais: {error}</div> : !selectedOption ? <div className="signals-state"><strong>Selecione um ativo para analisar.</strong><span>O painel recalcula e mostra todos os sinais confirmados na sessão escolhida para o ativo e intervalo selecionados.</span></div> : loading && !data ? <div className="signals-state">Carregando e sincronizando o histórico da sessão de {selectedOption.name}…</div> : visibleSignals.length ? <>
          <div className="signals-summary"><span>Sessão: <strong>{data?.session ?? effectiveSession}</strong> · Horário de São Paulo (UTC−3) · {interval}</span><span>{data?.backfilled ? "Histórico completo recalculado para o ativo selecionado" : "Sinais sincronizados com os motores do gráfico"}</span></div>
          <div className="signals-backtest-controls"><div><strong>Backtest · {selectedOption.name} · {interval}</strong><span>Todos os sinais deste ativo e intervalo na janela exibida · ATR(14) Wilder · sem taxas ou slippage</span></div><label>Máx. candles<input type="number" min={1} max={500} value={maxBars} onChange={event => setMaxBars(Math.max(1, Math.min(500, Number(event.target.value) || 1)))} /></label><button className="tinybtn" onClick={() => void runBacktest()} disabled={backtesting || !visibleSignals.length}>{backtesting ? "Calculando…" : "Executar backtest"}</button></div>
          {backtestError && <div className="signals-state signals-error">Backtest indisponível: {backtestError}</div>}
          {backtest && <div className="signals-backtest-summary"><span><strong>{backtest.summary.total}</strong> sinais</span><span><strong>{backtest.summary.closed}</strong> encerrados</span><span>Acerto <strong>{backtest.summary.winRate == null ? "—" : `${backtest.summary.winRate.toFixed(1)}%`}</strong></span><span>Resultado <strong className={(backtest.summary.netR ?? 0) >= 0 ? "positive" : "negative"}>{(backtest.summary.netR ?? 0) > 0 ? "+" : ""}{(backtest.summary.netR ?? 0).toFixed(2)}R</strong></span><small>Stop = 2 ATR; alvo = 3 ATR (1,5R). Se stop e alvo forem tocados no mesmo candle, conta o stop. Operações sem desfecho após {backtest.maxBars} candles saem no fechamento; operações com histórico incompleto ficam abertas.</small></div>}
          <div className="signals-groups">{groupedSignals.map(([group, signals]) => <section className="signals-class-group" key={group}><header><strong>{classNames[group]}</strong><span>{signals.length} sinais</span></header>{renderTable(signals)}</section>)}</div>
        </> : <div className="signals-state"><strong>{data?.signals.length ? "Nenhum sinal corresponde aos filtros." : `Nenhum sinal encontrado na sessão ${data?.session ?? effectiveSession} · ${interval}.`}</strong><span>{data?.signals.length ? "Ajuste a estratégia ou escolha outra sessão." : data?.backfilled ? "Os motores recalcularam o histórico disponível da sessão selecionada e não encontraram sinais qualificados." : "Selecione outra data ou atualize o painel para reconstruir o histórico desta sessão."}</span></div>}
      </section>
      <p className="signals-footnote">Sem data específica, o painel reconstrói todos os sinais confirmados na sessão atual de São Paulo para o ativo e intervalo escolhidos. O backtest usa essa mesma sessão, não envia ordens e não consulta ativos em segundo plano.</p>
    </div>
  </main>;
}
