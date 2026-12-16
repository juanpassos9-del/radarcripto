"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Bell, BellRing, Check, Copy, Plus, Smartphone, Trash2 } from "lucide-react";
import { fmtCompact, fmtPrice, type MarketSnapshot } from "@/lib/market";
import { getJson, getSignalAlertProfileCode, mutateJson } from "@/lib/market";

type Metric = "price" | "change24h" | "quoteVolume24h";
type Operator = "above" | "below";
type Rule = { id: string; symbol: string; metric: Metric; operator: Operator; threshold: number; enabled: boolean; createdAt: number; lastTriggeredAt: number | null };
type SignalAlertOption = { id: string; market: string; symbol: string; label: string; category: string };
type SignalAlertEvent = { id: string; title: string; body: string; time: number; symbol: string; strategy: string; direction: string; price: number };
type SignalAlertConfig = { preferences: { assets: string[]; strategies: string[]; enabled: boolean }; pushAvailable: boolean; publicKey: string | null; subscriptions: number; history: SignalAlertEvent[] };
const storageKey = "nexus-market-alert-rules-v1";
const metricNames: Record<Metric, string> = { price: "Preço", change24h: "Variação 24h", quoteVolume24h: "Volume 24h" };
const strategyLabels: Record<string, string> = { reversal: "Reversão", breakout: "Rompimento", dv: "DV", trend: "TREND" };

export default function MarketAlerts({ symbols, markets }: { symbols: string[]; markets: Record<string, MarketSnapshot> }) {
  const [rules, setRules] = useState<Rule[]>([]);
  const [hydrated, setHydrated] = useState(false);
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [metric, setMetric] = useState<Metric>("price");
  const [operator, setOperator] = useState<Operator>("above");
  const [threshold, setThreshold] = useState("" );
  const [notice, setNotice] = useState("");
  const [permission, setPermission] = useState("default");
  const [signalOptions, setSignalOptions] = useState<SignalAlertOption[]>([]);
  const [selectedSignalAssets, setSelectedSignalAssets] = useState<string[]>([]);
  const [selectedStrategies, setSelectedStrategies] = useState<string[]>(["reversal", "breakout", "dv", "trend"]);
  const [signalEnabled, setSignalEnabled] = useState(false);
  const [pushAvailable, setPushAvailable] = useState(false);
  const [pushKey, setPushKey] = useState<string | null>(null);
  const [pushSubscriptions, setPushSubscriptions] = useState(0);
  const [signalHistory, setSignalHistory] = useState<SignalAlertEvent[]>([]);
  const [signalLoadError, setSignalLoadError] = useState("");
  const [signalBusy, setSignalBusy] = useState(false);
  const [signalNotice, setSignalNotice] = useState("");
  const [profileCode, setProfileCode] = useState("");
  const [pairingCode, setPairingCode] = useState("");
  const [copiedProfile, setCopiedProfile] = useState(false);
  const [signalSettingsLoaded, setSignalSettingsLoaded] = useState(false);
  const previousValues = useRef(new Map<string, number>());
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(storageKey) ?? "[]") as Rule[];
      setRules(Array.isArray(saved) ? saved.filter(rule => rule && typeof rule.id === "string" && symbols.includes(rule.symbol) && ["price", "change24h", "quoteVolume24h"].includes(rule.metric) && Number.isFinite(rule.threshold)) : []);
    } catch { setRules([]); }
    setHydrated(true);
    setPermission("Notification" in window ? Notification.permission : "unsupported");
    return () => { if (noticeTimer.current) clearTimeout(noticeTimer.current); };
  }, [symbols]);

  useEffect(() => {
    setProfileCode(getSignalAlertProfileCode());
    let active = true;
    let loadedSettings = false;
    const refresh = async () => {
      try {
        const [config, options] = await Promise.all([
          getJson<SignalAlertConfig>("/api/signal-alerts"),
          getJson<{ assets: SignalAlertOption[] }>("/api/signal-alerts/options"),
        ]);
        if (!active) return;
        setSignalOptions(options.assets);
        setSignalHistory(config.history ?? []);
        setPushAvailable(config.pushAvailable);
        setPushKey(config.publicKey);
        setPushSubscriptions(config.subscriptions);
        if (!loadedSettings) {
          setSelectedSignalAssets(config.preferences.assets ?? []);
          setSelectedStrategies(config.preferences.strategies ?? []);
          setSignalEnabled(Boolean(config.preferences.enabled));
          loadedSettings = true;
          setSignalSettingsLoaded(true);
        }
        setSignalLoadError("");
      } catch (error) {
        if (active) setSignalLoadError(error instanceof Error ? error.message : "Não foi possível carregar os alertas de sinais.");
      }
    };
    void refresh();
    const timer = window.setInterval(() => { if (loadedSettings) void refresh(); }, 60_000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);

  useEffect(() => {
    if (hydrated) window.localStorage.setItem(storageKey, JSON.stringify(rules));
  }, [hydrated, rules]);

  useEffect(() => {
    const currentValues = new Map<string, number>();
    for (const asset of symbols) {
      const market = markets[asset];
      const values: Partial<Record<Metric, number | null | undefined>> = {
        price: market?.price,
        change24h: market?.change24h,
        quoteVolume24h: market?.quoteVolume24h,
      };
      for (const [key, value] of Object.entries(values)) if (value != null && Number.isFinite(value)) currentValues.set(`${asset}:${key}`, value);
    }

    const now = Date.now();
    const fired = rules.filter(rule => {
      if (!rule.enabled || rule.lastTriggeredAt != null && now - rule.lastTriggeredAt < 15 * 60_000) return false;
      const key = `${rule.symbol}:${rule.metric}`;
      const current = currentValues.get(key);
      const previous = previousValues.current.get(key);
      if (current == null || previous == null) return false;
      return rule.operator === "above" ? previous < rule.threshold && current >= rule.threshold : previous > rule.threshold && current <= rule.threshold;
    });
    previousValues.current = currentValues;

    if (fired.length) {
      const message = fired.map(rule => `${rule.symbol.replace("USDT", "")} · ${metricNames[rule.metric]} ${rule.operator === "above" ? "cruzou acima de" : "cruzou abaixo de"} ${formatThreshold(rule.metric, rule.threshold)}`).join("; ");
      setNotice(message);
      if (noticeTimer.current) clearTimeout(noticeTimer.current);
      noticeTimer.current = setTimeout(() => setNotice(""), 10_000);
      if ("Notification" in window && Notification.permission === "granted") {
        try { new Notification("NEXUS · Alerta", { body: message }); } catch { /* in-app notice remains visible */ }
      }
      const firedAt = new Map(fired.map(rule => [rule.id, now]));
      setRules(previous => previous.map(rule => firedAt.has(rule.id) ? { ...rule, lastTriggeredAt: now } : rule));
    }
  }, [symbols, markets, rules]);

  const addRule = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const parsed = Number(threshold);
    if (!Number.isFinite(parsed) || threshold.trim() === "") return;
    const rule: Rule = { id: crypto.randomUUID(), symbol, metric, operator, threshold: parsed, enabled: true, createdAt: Date.now(), lastTriggeredAt: null };
    setRules(current => [...current, rule]);
    setThreshold("");
  };
  const saveSignalPreferences = async (enabled = signalEnabled) => {
    setSignalBusy(true);
    setSignalNotice("");
    try {
      await mutateJson("/api/signal-alerts/preferences", "PUT", { assets: selectedSignalAssets, strategies: selectedStrategies, enabled });
      setSignalEnabled(enabled);
      setSignalNotice(enabled ? "Monitoramento dos sinais ativo no servidor." : "Monitoramento dos sinais pausado.");
      setSignalLoadError("");
    } catch (error) {
      setSignalNotice("");
      setSignalLoadError(error instanceof Error ? error.message : "Não foi possível salvar as preferências.");
    } finally { setSignalBusy(false); }
  };
  const activateSignalPush = async () => {
    if (!pushAvailable || !pushKey) { setSignalLoadError("Push não está configurado no servidor neste momento."); return; }
    if (!("Notification" in window) || !("serviceWorker" in navigator) || !("PushManager" in window)) {
      setSignalLoadError("Este navegador não oferece suporte a notificações push."); return;
    }
    setSignalBusy(true); setSignalNotice("");
    try {
      const nextPermission = await Notification.requestPermission();
      setPermission(nextPermission);
      if (nextPermission !== "granted") throw new Error("Permita notificações nas configurações do navegador e tente novamente.");
      const registration = await navigator.serviceWorker.register("/service-worker.js");
      let subscription = await registration.pushManager.getSubscription();
      if (!subscription) subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: decodeVapidKey(pushKey) });
      await mutateJson("/api/signal-alerts/subscriptions", "POST", subscription.toJSON());
      await mutateJson("/api/signal-alerts/preferences", "PUT", { assets: selectedSignalAssets, strategies: selectedStrategies, enabled: true });
      setSignalEnabled(true);
      setPushSubscriptions(current => Math.max(current, 1));
      setSignalNotice("Notificações push ativadas neste navegador; o servidor acompanhará os sinais selecionados.");
      setSignalLoadError("");
    } catch (error) {
      setSignalLoadError(error instanceof Error ? error.message : "Não foi possível ativar as notificações push.");
    } finally { setSignalBusy(false); }
  };
  const removeThisDevicePush = async () => {
    setSignalBusy(true);
    try {
      const registration = await navigator.serviceWorker.getRegistration("/");
      const subscription = await registration?.pushManager.getSubscription();
      if (subscription) {
        await mutateJson("/api/signal-alerts/subscriptions", "DELETE", { endpoint: subscription.endpoint });
        await subscription.unsubscribe();
      }
      setPushSubscriptions(current => Math.max(0, current - (subscription ? 1 : 0)));
      setSignalNotice("Notificações desativadas neste navegador.");
    } catch (error) {
      setSignalLoadError(error instanceof Error ? error.message : "Não foi possível desativar o push neste navegador.");
    } finally { setSignalBusy(false); }
  };
  const copyProfile = async () => {
    try { await navigator.clipboard.writeText(profileCode); setCopiedProfile(true); window.setTimeout(() => setCopiedProfile(false), 2000); }
    catch { setSignalLoadError("Não foi possível copiar o código. Selecione e copie o texto manualmente."); }
  };
  const pairDevice = () => {
    const normalized = pairingCode.trim().toLowerCase();
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(normalized)) {
      setSignalLoadError("Código de perfil inválido. Cole o código completo de outro dispositivo."); return;
    }
    window.localStorage.setItem("nexus-signal-alert-profile-v1", normalized);
    window.location.reload();
  };
  return <section className="panel alerts-panel" id="alerts">
    <div className="panelhead"><span className="paneltitle">Alertas configuráveis</span><button className="tinybtn" onClick={async () => { if ("Notification" in window) setPermission(await Notification.requestPermission()); }}><BellRing size={11}/> {permission === "granted" ? "Notificações permitidas" : permission === "unsupported" ? "Notificação indisponível" : "Ativar notificações"}</button></div>
    <form className="alert-form" onSubmit={addRule}>
      <label>Ativo<select value={symbol} onChange={event => setSymbol(event.target.value)}>{symbols.map(asset => <option key={asset} value={asset}>{asset.replace("USDT", "")}/USDT</option>)}</select></label>
      <label>Métrica<select value={metric} onChange={event => setMetric(event.target.value as Metric)}>{Object.entries(metricNames).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>Condição<select value={operator} onChange={event => setOperator(event.target.value as Operator)}><option value="above">Cruzar acima</option><option value="below">Cruzar abaixo</option></select></label>
      <label>Limite <span className="subtle">{metric === "change24h" ? "%" : "USDT"}</span><input type="number" step="any" value={threshold} onChange={event => setThreshold(event.target.value)} placeholder={metric === "price" ? "Ex.: 65000" : metric === "change24h" ? "Ex.: 5" : "Ex.: 1000000"} required/></label>
      <button className="alert-add" type="submit"><Plus size={13}/> Criar alerta</button>
    </form>
    <div className="alert-hint">O alerta dispara quando a condição cruza o limite. Cada regra tem cooldown de 15 min e só funciona enquanto este terminal estiver aberto.</div>
    {notice && <div className="alert-notice" role="status"><Bell size={13}/>{notice}</div>}
    <div className="alert-rules">{rules.map(rule => <div className={`alert-rule ${rule.enabled ? "" : "disabled"}`} key={rule.id}>
      <button className={`signal-toggle ${rule.enabled ? "active" : ""}`} onClick={() => setRules(current => current.map(item => item.id === rule.id ? { ...item, enabled: !item.enabled } : item))} aria-label={`${rule.enabled ? "Desativar" : "Ativar"} alerta`}>{rule.enabled ? "ATIVO" : "PAUSADO"}</button>
      <span><strong>{rule.symbol.replace("USDT", "")}</strong> {metricNames[rule.metric]} {rule.operator === "above" ? "acima de" : "abaixo de"} <b className="mono">{formatThreshold(rule.metric, rule.threshold)}</b></span>
      <small>{rule.lastTriggeredAt ? `Disparou ${new Date(rule.lastTriggeredAt).toLocaleTimeString("pt-BR", { timeZone: "America/Sao_Paulo", hour12: false })}` : "Aguardando cruzamento"}</small>
      <button className="alert-delete" onClick={() => setRules(current => current.filter(item => item.id !== rule.id))} aria-label="Remover alerta"><Trash2 size={13}/></button>
    </div>)}{rules.length === 0 && <div className="alert-empty">Nenhum alerta configurado.</div>}</div>
    {permission === "denied" && <div className="dataerror">Notificações bloqueadas pelo navegador; o aviso ainda aparece aqui enquanto a página estiver aberta.</div>}
    <div className="signal-alerts-config">
      <div className="signal-alerts-heading"><div><strong><BellRing size={13}/> SINAIS DAS ESTRATÉGIAS</strong><span>{signalEnabled ? "MONITORAMENTO ATIVO NO SERVIDOR" : "MONITORAMENTO PAUSADO"}</span></div><small>Reversão · Rompimento · DV · TREND · candles de 5 min</small></div>
      <p className="signal-alerts-copy">Escolha os ativos e modelos. O Nexus acompanha os sinais confirmados sem depender de manter o gráfico aberto. Ative o push em cada navegador que deve receber avisos.</p>
      <div className="signal-alerts-grid">
        <fieldset><legend>ATIVOS</legend>{signalOptions.map(option => <label key={option.id}><input type="checkbox" checked={selectedSignalAssets.includes(option.id)} onChange={event => setSelectedSignalAssets(current => event.target.checked ? [...current, option.id] : current.filter(id => id !== option.id))}/><span>{option.label}</span><small>{option.category === "crypto" ? "Perpétuo" : option.category}</small></label>)}</fieldset>
        <fieldset><legend>ESTRATÉGIAS</legend>{Object.entries(strategyLabels).map(([key, label]) => <label key={key}><input type="checkbox" checked={selectedStrategies.includes(key)} onChange={event => setSelectedStrategies(current => event.target.checked ? [...current, key] : current.filter(item => item !== key))}/><span>{label}</span></label>)}</fieldset>
      </div>
      <div className="signal-alerts-actions"><button className="alert-add" disabled={signalBusy || !signalSettingsLoaded} onClick={() => void saveSignalPreferences(true)}>{signalBusy ? "Salvando…" : signalEnabled ? "Salvar e manter ativo" : "Ativar monitoramento"}</button><button className="tinybtn" disabled={signalBusy || !signalSettingsLoaded || !selectedSignalAssets.length || !selectedStrategies.length} onClick={() => void activateSignalPush()}><BellRing size={11}/> {pushSubscriptions ? "Ativar neste navegador" : "Ativar push neste navegador"}</button>{signalEnabled && <button className="tinybtn" disabled={signalBusy} onClick={() => void saveSignalPreferences(false)}>Pausar</button>}{pushSubscriptions > 0 && <button className="tinybtn" disabled={signalBusy} onClick={() => void removeThisDevicePush()}>Remover deste dispositivo</button>}</div>
      {signalNotice && <div className="alert-notice" role="status"><Check size={12}/>{signalNotice}</div>}
      {signalLoadError && <div className="dataerror" role="alert">{signalLoadError}</div>}
      <div className="signal-pairing"><div><strong><Smartphone size={12}/> Sincronizar dispositivos</strong><small>Use o mesmo código no tablet e no desktop. Em cada navegador, permita as notificações push.</small></div><code>{profileCode || "Carregando…"}</code><button className="tinybtn" onClick={() => void copyProfile()} disabled={!profileCode}><Copy size={11}/>{copiedProfile ? "Copiado" : "Copiar código"}</button><label>Vincular a outro dispositivo<input value={pairingCode} onChange={event => setPairingCode(event.target.value)} placeholder="Cole o código do perfil"/></label><button className="tinybtn" onClick={pairDevice} disabled={!pairingCode.trim()}>Vincular</button></div>
      <div className="signal-alert-history"><div className="signal-alert-history-head"><strong>ÚLTIMOS SINAIS NOTIFICADOS</strong><small>{signalHistory.length} registros</small></div>{signalHistory.length ? signalHistory.slice(0, 12).map(event => <article key={event.id}><span className={event.direction === "BUY" ? "buy" : "sell"}>{event.direction === "BUY" ? "COMPRA" : "VENDA"}</span><strong>{event.symbol} · {strategyLabels[event.strategy] ?? event.strategy}</strong><small>{event.body}</small><time>{event.time ? new Intl.DateTimeFormat("pt-BR", { timeZone: "America/Sao_Paulo", hour: "2-digit", minute: "2-digit" }).format(event.time) : "—"}</time></article>) : <p>Nenhum sinal novo notificado nesta sessão.</p>}</div>
      <small className="signal-alert-footnote">As preferências e o histórico ficam no servidor. O código associa seu perfil entre dispositivos sem reativar o login. Push depende de permissão, HTTPS e suporte do navegador; no iPhone/iPad, adicione o Nexus à tela inicial para receber notificações.</small>
    </div>
  </section>;
}

function decodeVapidKey(value: string) {
  const padded = value + "=".repeat((4 - value.length % 4) % 4);
  const binary = window.atob(padded.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(binary, character => character.charCodeAt(0));
}

function formatThreshold(metric: Metric, value: number) {
  if (metric === "price") return `${fmtPrice(value)} USDT`;
  if (metric === "change24h") return `${value}%`;
  return `${fmtCompact(value)} USDT`;
}
