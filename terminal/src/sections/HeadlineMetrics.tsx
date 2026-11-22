import { useMarket } from "../context/MarketContext";
import { useOrderFlow } from "../hooks/useMarketData";
import { fmtSigned, formatKpis } from "../lib/format";

const UP = "#8ed6be";
const DOWN = "#f2a7a7";
const NEUTRAL = "#e7edf3";

function tone(positive: boolean | null): string {
  return positive === null ? NEUTRAL : positive ? UP : DOWN;
}

export default function HeadlineMetrics() {
  const { summary, windowLabel, symbolLabel, live, eventNoun, venue } = useMarket();
  const k = formatKpis(summary);
  // Binance has trade prints: the flow tile is the real aggressor-signed
  // imbalance, the same payload (and server cache entry) the order-flow card
  // reads, not the tick rule over depth-event counts.
  const { data: orderFlow } = useOrderFlow();
  const imbalance = orderFlow?.basis === "trades" ? orderFlow.imbalance : null;
  const tradeFlow = imbalance !== null;
  // On Binance never fall back to the tick rule (blank until the trades arrive).
  const flow = tradeFlow ? fmtSigned(imbalance, 2) : venue === "binance" ? "—" : k.flow;
  const flowPositive = tradeFlow ? imbalance >= 0 : venue === "binance" ? null : k.flowPositive;
  return (
    <div
      className="[word-break:break-word] content-stretch flex gap-[8px] items-stretch not-italic overflow-clip relative shrink-0 w-full"
      data-node-id="2007:7184"
      data-name="Headline metrics"
    >
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7185"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7186"
        >
          Ticks
        </p>
        <p
          className="font-mono leading-[normal] min-w-full relative shrink-0 text-[#e7edf3] text-[25px] w-[min-content]"
          data-node-id="2007:7187"
        >
          {k.ticks}
        </p>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7188"
        >
          {eventNoun} · {windowLabel}
        </p>
      </div>
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7189"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7190"
        >
          Last price
        </p>
        <p
          className="font-mono leading-[normal] min-w-full relative shrink-0 text-[#e7edf3] text-[25px] w-[min-content]"
          data-node-id="2007:7191"
        >
          {k.last}
        </p>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7192"
        >
          {symbolLabel} mid · {live ? "live" : "last session"}
        </p>
      </div>
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7193"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7194"
        >
          Change
        </p>
        <p
          className="font-mono leading-[normal] min-w-full relative shrink-0 text-[25px] w-[min-content]"
          style={{ color: tone(k.changePositive) }}
          data-node-id="2007:7195"
        >
          {k.change}
        </p>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7196"
        >
          {k.changeNote}
        </p>
      </div>
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7197"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7198"
        >
          High / low
        </p>
        {/* Two fixed lines at 14px so the tile matches the height of the single-line values. */}
        <div
          className="font-mono leading-[18px] min-w-full relative shrink-0 text-[#e7edf3] text-[20px] whitespace-nowrap"
          data-node-id="2007:7199"
        >
          <p>H {k.high}</p>
          <p>L {k.low}</p>
        </div>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7200"
        >
          mid range · {windowLabel}
        </p>
      </div>
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7201"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7202"
        >
          Realised vol
        </p>
        <p
          className="font-mono leading-[normal] min-w-full relative shrink-0 text-[#e7edf3] text-[25px] w-[min-content]"
          data-node-id="2007:7203"
        >
          {k.vol}
        </p>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7204"
        >
          Annualised · 10s returns
        </p>
      </div>
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7205"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7206"
        >
          Avg spread
        </p>
        <p
          className="font-mono leading-[normal] min-w-full relative shrink-0 text-[#e7edf3] text-[25px] w-[min-content]"
          data-node-id="2007:7207"
        >
          {k.spread}
        </p>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7208"
        >
          {k.spreadNote || "price units"}
        </p>
      </div>
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7209"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7210"
        >
          Ticks / min
        </p>
        <p
          className="font-mono leading-[normal] min-w-full relative shrink-0 text-[#e7edf3] text-[25px] w-[min-content]"
          data-node-id="2007:7211"
        >
          {k.ticksPerMin}
        </p>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7212"
        >
          {windowLabel} window average
        </p>
      </div>
      <div
        className="bg-[#11161d] border border-[#29323d] border-solid content-stretch flex flex-[1_0_0] flex-col gap-[8px] items-start justify-between min-w-px overflow-clip p-[14px] relative rounded-[4px]"
        data-node-id="2007:7213"
        data-name="KPI tile"
      >
        <p
          className="font-sans font-normal leading-[1.4] relative shrink-0 text-[#94a3b3] text-[11px] whitespace-nowrap"
          data-node-id="2007:7214"
        >
          Flow imbalance
        </p>
        <p
          className="font-mono leading-[normal] min-w-full relative shrink-0 text-[25px] w-[min-content]"
          style={{ color: tone(flowPositive) }}
          data-node-id="2007:7215"
        >
          {flow}
        </p>
        <p
          className="font-mono leading-[1.4] relative shrink-0 text-[#94a3b3] text-[9px] whitespace-nowrap"
          data-node-id="2007:7216"
        >
          {tradeFlow ? "trades (aggressor qty)" : "tick-rule proxy"} · −1 sell / +1 buy
        </p>
      </div>
    </div>
  );
}
