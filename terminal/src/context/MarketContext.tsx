import { createContext, useContext } from "react";
import type { AssetClassCount, Instrument, InstrumentPair, SeriesPoint } from "../api/types";
import type { Summary } from "../lib/metrics";

export interface MarketActions {
  setTab: (tab: string) => void;
  setWindow: (windowKey: string) => void;
  // Pick an instrument by its key (see lib/instrument.keyOf).
  selectSymbol: (key: string) => void;
  // Pick a canonical class, or null for "all". Keeps the selected instrument
  // when it is still in the class, else selects the first one in it.
  selectAssetClass: (assetClass: string | null) => void;
  run: () => void;
}

export interface Market {
  actions: MarketActions;
  // The standardized instrument name, from the broker/symbol mapping.
  symbolLabel: string;
  symbolId: string | null;
  // Where the selected instrument came from, when the mapping knows. The
  // account also scopes every query: a symbol id is shared across brokers.
  broker: string | null;
  account: string | null;
  // "ctrader" or "binance", and the venue's display label ("Binance USD-M").
  // Binance instruments are history-only when `historical` (no longer collected).
  venue: string;
  venueLabel: string;
  historical: boolean;
  // The instrument on the other venue the comparison panel reads, or null.
  pair: InstrumentPair | null;
  // What one "event" is on this venue: a depth update (cTrader) or a
  // book-ticker update (Binance). Captions use it.
  eventNoun: string;
  // When the feed last ticked for the selection, and whether that is recent
  // enough to call the market live (a closed market shows its last session).
  lastSeen: string | null;
  live: boolean;
  // Bumped by the Run button; every data hook re-fetches when it changes.
  refreshKey: number;
  // Display decimals for the selected instrument's prices.
  priceDecimals: number;
  // The instruments in the selected class, server-ordered, and the key of the
  // selected one. `symbolsStatus` is "loading" until the list arrives.
  instruments: Instrument[];
  selectedKey: string | null;
  symbolsStatus: "loading" | "error" | "ready";
  // The selected canonical class, or null for "all".
  assetClass: string | null;
  // Every canonical class and its collected-instrument count, server-ordered.
  assetClasses: AssetClassCount[];
  windowMinutes: number;
  series: SeriesPoint[];
  summary: Summary | null;
  ticks: number | null;
  windowLabel: string;
  status: string;
}

const noop = () => {};

const defaultMarket: Market = {
  actions: { setTab: noop, setWindow: noop, selectSymbol: noop, selectAssetClass: noop, run: noop },
  symbolLabel: "—",
  symbolId: null,
  broker: null,
  account: null,
  venue: "ctrader",
  venueLabel: "cTrader",
  historical: false,
  pair: null,
  eventNoun: "depth events",
  lastSeen: null,
  live: false,
  refreshKey: 0,
  priceDecimals: 2,
  instruments: [],
  selectedKey: null,
  symbolsStatus: "loading",
  assetClass: null,
  assetClasses: [],
  windowMinutes: 240,
  series: [],
  summary: null,
  ticks: null,
  windowLabel: "",
  status: "",
};

const MarketContext = createContext<Market>(defaultMarket);

export const MarketProvider = MarketContext.Provider;

export function useMarket(): Market {
  return useContext(MarketContext);
}
