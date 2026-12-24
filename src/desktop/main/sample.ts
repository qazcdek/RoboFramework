// 엔진 없이 화면을 보이는 예시 자료다. EngineApi.md 2절의 예시를 바탕으로 했다. 파일을 쓰지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#44-예시-자료

import type {
  AccountResponse,
  DashboardData,
  DashboardResult,
  DashboardSource,
  HistoryDay,
  HistoryResponse,
  OrdersResponse,
  SafetyResponse,
  StopResult,
  TargetsResponse,
} from "./contract.js";

const AS_OF = "2026-12-28T00:05:12+00:00";

// 예시의 종목 이름. 엔진이 name을 주기 전의 모양도 보이려고 하나(069500)는 이름을 비운다.
const NAMES: Record<string, string> = {
  "005930": "삼성전자",
  "000660": "SK하이닉스",
  "035420": "NAVER",
  "051910": "LG화학",
};

const POSITIONS: Array<[string, number, number, number]> = [
  // 종목, 수량, 평균가, 현재가
  ["005930", 10, 70000, 71000],
  ["000660", 4, 180000, 176500],
  ["035420", 3, 210000, 214000],
  ["051910", 1, 395000, 401000],
  ["069500", 12, 36500, 36800],
];
const CASH = 6998950;
const HOLIDAYS = new Set(["2026-12-25"]);
const BASELINE = 10000000;

function account(): AccountResponse {
  const positions = POSITIONS.map(([symbol, quantity, average, price]) => {
    const profit = (price - average) * quantity;
    return {
      symbol,
      name: NAMES[symbol] ?? null,
      asset_class: symbol === "069500" ? "etf" : "stock",
      quantity: String(quantity),
      average_price: String(average),
      price: String(price),
      value: String(price * quantity),
      profit: String(profit),
      profit_rate: (profit / (average * quantity)).toFixed(7).replace(/0+$/, "").replace(/\.$/, ""),
    };
  });
  const holdings = positions.reduce((sum, row) => sum + Number(row.value), 0);
  return {
    status: "ok",
    as_of: AS_OF,
    problem: null,
    mode: "paper",
    equity: String(CASH + holdings),
    cash: String(CASH),
    available_cash: String(CASH),
    holdings_value: String(holdings),
    // 12월 25일은 휴장, 26·27일은 주말이라 마지막 거래일은 24일이다.
    prices_as_of: "2026-12-24",
    positions,
  };
}

function targets(): TargetsResponse {
  return {
    status: "ok",
    as_of: "2026-12-27T22:31:04+00:00",
    problem: null,
    day: "2026-12-28",
    close_day: "2026-12-24",
    attempt: 33,
    weights: [
      { symbol: "000660", name: NAMES["000660"] ?? null, asset_class: "stock", weight: "0.08" },
      { symbol: "005930", name: NAMES["005930"] ?? null, asset_class: "stock", weight: "0.07" },
      { symbol: "035420", name: NAMES["035420"] ?? null, asset_class: "stock", weight: "0.06" },
      { symbol: "051910", name: NAMES["051910"] ?? null, asset_class: "stock", weight: "0.05" },
      { symbol: "069500", name: NAMES["069500"] ?? null, asset_class: "etf", weight: "0.04" },
    ],
    cash: "0.7",
    portfolios: [
      { name: "momentum", weight: "0.17" },
      { name: "value", weight: "0.13" },
    ],
    portfolio_cash: "0.7",
    allocation_trial: 3,
  };
}

function orders(): OrdersResponse {
  const base = {
    run_id: "2026-12-28-daily",
    day: "2026-12-28",
    order_type: "market",
    limit_price: null,
  };
  return {
    status: "ok",
    as_of: "2026-12-28T06:40:00+00:00",
    problem: null,
    from: "2026-11-28",
    to: "2026-12-28",
    orders: [
      {
        ...base,
        client_order_id: "20261228-daily-004",
        symbol: "051910",
        name: NAMES["051910"] ?? null,
        side: "buy",
        quantity: "1",
        order_value: "401000",
        result: "unknown",
        broker_status: null,
        submitted_at: "2026-12-28T00:01:09+00:00",
        reasons: [],
        filled_quantity: "0",
        average_price: null,
        filled_as_of: null,
      },
      {
        ...base,
        client_order_id: "20261228-daily-003",
        symbol: "000660",
        name: NAMES["000660"] ?? null,
        side: "buy",
        quantity: "30",
        order_value: "5295000",
        result: "rejected",
        broker_status: null,
        submitted_at: null,
        reasons: ["order_value"],
        filled_quantity: "0",
        average_price: null,
        filled_as_of: null,
      },
      {
        ...base,
        client_order_id: "20261228-daily-002",
        symbol: "035420",
        name: NAMES["035420"] ?? null,
        side: "buy",
        quantity: "5",
        order_value: "1070000",
        result: "placed",
        broker_status: "pending",
        submitted_at: "2026-12-28T00:01:07+00:00",
        reasons: [],
        filled_quantity: "3",
        average_price: "210000",
        filled_as_of: "2026-12-28T06:40:00+00:00",
      },
      {
        ...base,
        client_order_id: "20261228-daily-001",
        symbol: "005930",
        name: NAMES["005930"] ?? null,
        side: "buy",
        quantity: "10",
        order_value: "710000",
        result: "placed",
        broker_status: "pending",
        submitted_at: "2026-12-28T00:01:05+00:00",
        reasons: [],
        filled_quantity: "10",
        average_price: "70000",
        filled_as_of: "2026-12-28T06:40:00+00:00",
      },
    ],
  };
}

function history(equity: number): HistoryResponse {
  const days: HistoryDay[] = [];
  const start = Date.UTC(2026, 10, 16);
  let value = BASELINE;
  let index = 0;
  for (let time = start; days.length < 29; time += 86400000) {
    const date = new Date(time);
    if (date.getUTCDay() === 0 || date.getUTCDay() === 6 || HOLIDAYS.has(date.toISOString().slice(0, 10))) {
      continue;
    }
    // 정해진 흔들림이라 그림이 늘 같다.
    value = Math.round(value * (1 + Math.sin(index * 1.7) * 0.004 + 0.0004));
    index += 1;
    const day = date.toISOString().slice(0, 10);
    const cash = Math.round(value * 0.7);
    days.push({
      day,
      equity: String(value),
      cash: String(cash),
      holdings_value: String(value - cash),
      taken_at: `${day}T00:05:00+00:00`,
    });
  }
  const cash = CASH;
  days.push({
    day: "2026-12-28",
    equity: String(equity),
    cash: String(cash),
    holdings_value: String(equity - cash),
    taken_at: AS_OF,
  });
  return {
    status: "ok",
    as_of: AS_OF,
    problem: null,
    from: "2026-09-29",
    to: "2026-12-28",
    baseline_equity: String(BASELINE),
    days,
    transfers: [],
  };
}

function safety(halt: { halted_at: string; reason: string } | null): SafetyResponse {
  return {
    status: "ok",
    as_of: "2026-12-28T00:10:00+00:00",
    problem: null,
    halted: halt !== null,
    halt,
    settings_ok: true,
    today: "2026-12-28",
    limits: {
      max_daily_loss: "0.03",
      max_total_loss: "0.15",
      max_order_value: "5000000",
      max_daily_order_value: "100000000",
      max_position_weight: "0.2",
      max_daily_order_count: 100,
      max_price_deviation: "0.05",
    },
    used: {
      ordered_value_today: "2181000",
      order_count_today: 3,
      day_start_equity: "9978000",
      baseline_equity: String(BASELINE),
    },
  };
}

// @doc: knowledge/semantic/design/Desktop.md#44-예시-자료
export function sampleDashboard(halt: { halted_at: string; reason: string } | null = null): DashboardData {
  const current = account();
  return {
    account: current,
    targets: targets(),
    orders: orders(),
    history: history(Number(current.equity)),
    safety: safety(halt),
  };
}

// @doc: knowledge/semantic/design/Desktop.md#44-예시-자료
export function createSampleSource(now: () => Date = () => new Date()): DashboardSource {
  let halt: { halted_at: string; reason: string } | null = null;
  return {
    async loadDashboard(): Promise<DashboardResult> {
      return { source: "sample", fetchedAt: now().toISOString(), data: sampleDashboard(halt), failure: null };
    },
    async stopTrading(reason: string): Promise<StopResult> {
      const already = halt !== null;
      if (halt === null) {
        const trimmed = reason.trim();
        halt = { halted_at: now().toISOString(), reason: trimmed === "" ? "desktop" : `desktop: ${trimmed}` };
      }
      return { outcome: "stopped", stopped: true, alreadyHalted: already, haltedAt: halt.halted_at, message: "예시 자료라 실제로 정지하지 않았다." };
    },
  };
}
