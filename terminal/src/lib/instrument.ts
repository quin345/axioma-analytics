import type { Instrument } from "../api/types";

// An instrument's identity. A symbol id is shared across brokers (114 is
// BTCUSD on one account and EURCHF on another), so selection is keyed on the
// account as well, never on the bare id.
export function keyOf(i: Instrument): string {
  return `${i.account ?? ""}:${i.symbolId}`;
}
