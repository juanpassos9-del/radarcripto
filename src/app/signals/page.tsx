"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { getJson } from "@/lib/market";

type CatalogSignal = {
  market: string; symbol: string; interval: string; strategy: string; time: number;
  session: string; direction: "BUY" | "SELL"; price: number; details: Record<string, unknown>;
};
type CatalogResponse = { signals: CatalogSignal[]; session: string; storage: string; receivedAt: number };
const strategyNames: Record<string, string> = { reversal: "Reversão", breakout: "Rompimento", trend: "TREND", dv: "DV" };
const marketNames: Record<string, string> = { perpetual: "Perpétuo", tradfi: "Índices & Forex", spot: "Spot" };
const classNames: Record<string, string> = { crypto: "Cripto", indices: "Índices", forex: "Moedas", commodities: "Commodities", stocks: "Stocks", rates: "Juros", tradfi: "Outros TradFi" };
const classOrder = ["crypto", "indices", "forex", "commodities", "stocks", "rates", "tradfi"];
const priceFormat = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 8 });

export default function SignalsPage() {
  const [session, setSession] = useState("");
  const [market, setMarket] = useState("");
  const [symbol, setSymbol] = useState("");
  const [strategy, setStrategy] = useState("");
  const [assetClass, setAssetClass] = useState("");
  const [categories, setCategories] = useState<Record<string, string>>({});
  const [data, setData] = useState<CatalogResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    const params = new URLSearchParams({ limit: "1000" });
    if (session) params.set("session", session);
    if (market) params.set("market", market);
    if (symbol.trim()) params.set("symbol", symbol.trim().toUpperCase());
    if (strategy) params.set("strategy", strategy);
    try {
      setData(await getJson<CatalogResponse>(`/api/strategy-signals?${params}`));
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Falha ao carregar o catálogo.");
    } finally { setLoading(false); }
  }, [session, market, symbol, strategy]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    getJson<{ instruments: Array<{ symbol: string; category: string }> }>("/api/tradfi/contracts")
      .then(result => setCategories(Object.fromEntries(result.instruments.map(item => [item.symbol.toUpperCase(), item.category]))))
      .catch(() => setCategories({}));
  }, []);
  useEffect(() => {
    const timer = window.setInterval(() => { void load(); }, 60_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const visibleSignals = (data?.signals ?? []).filter(signal => {
    const group = signal.market === "tradfi" ? categories[signal.symbol.toUpperCase()] ?? "tradfi" : "crypto";
    return !assetClass || group === assetClass;
  });
  const groupedSignals = classOrder
    .map(group => [group, visibleSignals.filter(signal => (signal.market === "tradfi" ? categories[signal.symbol.toUpperCase()] ?? "tradfi" : "crypto") === group)] as const)
    .filter(([, signals]) => signals.length > 0);

  const renderTable = (signals: CatalogSignal[]) => <div className="signals-table-scroll"><table className="signals-table"><thead><tr><th>Horário</th><th>Mercado</th><th>Ativo</th><th>Tempo</th><th>Estratégia</th><th>Direção</th><th>Preço</th><th>Leitura</th></tr></thead><tbody>
    {signals.map((signal, index) => {
      const details = signal.details ?? {};
      const description = String(details.pattern ?? details.modelLabels ?? details.models ?? details.strength ?? "Sinal confirmado");
      return <tr key={`${signal.market}-${signal.symbol}-${signal.strategy}-${signal.time}-${index}`}>
        <td className="mono">{new Intl.DateTimeFormat("pt-BR", { timeZone: "America/Sao_Paulo", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(signal.time)}</td>
        <td>{marketNames[signal.market] ?? signal.market}</td><td className="signals-symbol">{signal.symbol}</td><td>{signal.interval}</td><td>{strategyNames[signal.strategy] ?? signal.strategy}</td>
        <td><span className={`signals-direction ${signal.direction === "BUY" ? "buy" : "sell"}`}>{signal.direction === "BUY" ? "COMPRA" : "VENDA"}</span></td>
        <td className="mono">{priceFormat.format(signal.price)}</td><td className="signals-description" title={description}>{description}</td>
      </tr>;
    })}
  </tbody></table></div>;

  return <main className="shell signals-shell">
    <header className="topbar">
      <Link className="brand signals-brand" href="/" aria-label="Nexus Terminal"><span className="logo">N</span><span><strong>NEXUS</strong><small>MARKET FLOW TERMINAL</small></span></Link>
      <nav className="nav"><Link href="/">Terminal</Link><Link href="/tradfi">Índices &amp; Forex</Link><Link href="/macro">Macro Quant</Link><Link className="active" href="/signals">Painel de sinais</Link></nav>
    </header>
    <div className="wrap signals-wrap">
      <div className="heading"><div><span className="eyebrow">NEXUS · ESTRATÉGIAS</span><h1>Painel de sinais</h1></div><div className="headmeta"><span className="badge">{visibleSignals.length} eventos</span><button className="tinybtn" onClick={() => void load()} disabled={loading}>{loading ? "Atualizando…" : "Atualizar"}</button></div></div>
      <section className="panel signals-panel">
        <div className="signals-filters">
          <label>Sessão<input type="date" value={session} onChange={event => setSession(event.target.value)} aria-label="Filtrar por data da sessão" /></label>
          <label>Classe<select value={assetClass} onChange={event => setAssetClass(event.target.value)}><option value="">Todas</option>{classOrder.slice(0, -1).map(value => <option key={value} value={value}>{classNames[value]}</option>)}</select></label>
          <label>Mercado<select value={market} onChange={event => setMarket(event.target.value)}><option value="">Todos</option><option value="perpetual">Perpétuo</option><option value="tradfi">Índices &amp; Forex</option><option value="spot">Spot</option></select></label>
          <label>Ativo<input value={symbol} onChange={event => setSymbol(event.target.value)} placeholder="Ex.: BTCUSDT" /></label>
          <label>Estratégia<select value={strategy} onChange={event => setStrategy(event.target.value)}><option value="">Todas</option><option value="reversal">Reversão</option><option value="breakout">Rompimento</option><option value="dv">DV</option><option value="trend">TREND</option></select></label>
          <button className="tinybtn signals-clear" onClick={() => { setSession(""); setAssetClass(""); setMarket(""); setSymbol(""); setStrategy(""); }}>Limpar filtros</button>
        </div>
        {error ? <div className="signals-state signals-error">Não foi possível carregar os sinais: {error}</div> : loading && !data ? <div className="signals-state">Carregando sinais da sessão…</div> : visibleSignals.length ? <>
          <div className="signals-summary"><span>Sessão: <strong>{data?.session}</strong> · Horário de São Paulo (UTC−3)</span><span>Atualização automática a cada minuto</span></div>
          <div className="signals-groups">{groupedSignals.map(([group, signals]) => <section className="signals-class-group" key={group}><header><strong>{classNames[group]}</strong><span>{signals.length} sinais</span></header>{renderTable(signals)}</section>)}</div>
        </> : <div className="signals-state"><strong>{data?.signals.length ? "Nenhum sinal corresponde aos filtros." : "Nenhum sinal catalogado nesta sessão."}</strong><span>{data?.signals.length ? "Ajuste a classe ou limpe os filtros para ver outros ativos." : "Os sinais aparecem aqui depois que os gráficos consultarem as estratégias para os ativos acompanhados."}</span></div>}
      </section>
      <p className="signals-footnote">O painel registra sinais confirmados calculados pelos motores existentes. Ele não envia ordens e não consulta ativos em segundo plano.</p>
    </div>
  </main>;
}
