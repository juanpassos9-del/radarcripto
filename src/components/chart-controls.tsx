"use client";

import { createContext, useContext, useState, type Dispatch, type SetStateAction, type ReactNode } from "react";

export type ChartVisibility = {
  garch: boolean;
  hv: boolean;
  volume: boolean;
  profile: boolean;
  previousProfile: boolean;
  anchoredVwaps: boolean;
  vwapBands: boolean;
  previousLevels: boolean;
  monochrome: boolean;
  reversal: boolean;
  breakout: boolean;
  trend: boolean;
  dv: boolean;
};

type ChartControls = {
  interval: string;
  setInterval: Dispatch<SetStateAction<string>>;
  seriesStyle: "candles" | "line" | null;
  setSeriesStyle: Dispatch<SetStateAction<"candles" | "line" | null>>;
  visibility: ChartVisibility;
  setVisibility: Dispatch<SetStateAction<ChartVisibility>>;
  riskRewardMode: boolean;
  setRiskRewardMode: Dispatch<SetStateAction<boolean>>;
  riskRewardResetKey: number;
  setRiskRewardResetKey: Dispatch<SetStateAction<number>>;
};

const defaults: ChartVisibility = {
  garch: true,
  hv: true,
  volume: true,
  profile: false,
  previousProfile: false,
  anchoredVwaps: true,
  vwapBands: false,
  previousLevels: true,
  monochrome: false,
  reversal: true,
  breakout: true,
  trend: true,
  dv: true,
};

const Context = createContext<ChartControls | null>(null);

export function ChartControlsProvider({ children }: { children: ReactNode }) {
  const [interval, setInterval] = useState("5m");
  const [seriesStyle, setSeriesStyle] = useState<"candles" | "line" | null>(null);
  const [visibility, setVisibility] = useState(defaults);
  const [riskRewardMode, setRiskRewardMode] = useState(false);
  const [riskRewardResetKey, setRiskRewardResetKey] = useState(0);

  return <Context.Provider value={{ interval, setInterval, seriesStyle, setSeriesStyle, visibility, setVisibility, riskRewardMode, setRiskRewardMode, riskRewardResetKey, setRiskRewardResetKey }}>{children}</Context.Provider>;
}

export function useChartControls() {
  const value = useContext(Context);
  if (!value) throw new Error("useChartControls must be used within ChartControlsProvider");
  return value;
}
