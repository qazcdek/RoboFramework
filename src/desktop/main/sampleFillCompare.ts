// 예시 체결 견줌(Desktop.md 4.14). 메모리에서 만들고 엔진과 주문 기록을 부르지 않는다.
// 모양은 EngineTrading.md 9.11의 `compare --date`·`compare --month` 출력 그대로다.
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌

import type {
  FillCompareDay,
  FillCompareMonth,
  FillCompareResult,
  FillCompareRow,
  FillCompareSource,
  FillCompareSummary,
  FillEstimate,
} from "./contract.js";

// 주소의 `&fills=<장면>`으로 고른다. 없거나 모르는 값이면 mixed다.
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export const SAMPLE_FILL_SCENES = ["mixed", "enough", "norun", "nobars", "nofills", "noorders", "newreason", "empty", "pending", "absent", "down"] as const;

const DEFAULT_DAY = "2026-12-28";
const DEFAULT_MONTH = "2026-12";

function row(day: string, index: number, extra: Partial<FillCompareRow> & { symbol: string }): FillCompareRow {
  return {
    day,
    client_order_id: `${day}-daily-${String(index).padStart(3, "0")}`,
    name: null,
    side: "buy",
    ordered_quantity: 1,
    status: "filled",
    reason: null,
    filled_quantity: 0,
    average_price: null,
    open: null,
    high: null,
    low: null,
    slippage: null,
    model_slippage: null,
    range_position: null,
    quantile: null,
    backtest_fills: true,
    backtest_cost: null,
    estimated_cost: null,
    fee: null,
    tax: null,
    seconds_to_fill: null,
    missing: null,
    ...extra,
  };
}

// 섞인 하루: 체결, 싸게 판 매도, 시가와 같은 일부 체결, 상한가, 체결 기록 없음, 위험 관리, 내지 않음, 주문 실패, 일봉 없음.
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function sampleFillRows(day: string): FillCompareRow[] {
  return [
    row(day, 1, {
      symbol: "005930", name: "삼성전자", side: "buy", ordered_quantity: 10, status: "filled", filled_quantity: 10,
      average_price: "72300", open: "72000", high: "72800", low: "71600",
      slippage: 0.00416667, model_slippage: 0.00092593, range_position: 0.58333333, quantile: 0.71354167,
      backtest_cost: "108", estimated_cost: "108", seconds_to_fill: 4.2,
    }),
    row(day, 2, {
      symbol: "000660", name: "SK하이닉스", side: "sell", ordered_quantity: 3, status: "filled", filled_quantity: 3,
      average_price: "181000", open: "181500", high: "184000", low: "179500",
      slippage: 0.00275482, model_slippage: -0.00091827, range_position: 0.33333333, quantile: 0.69135802,
      backtest_cost: "1170", estimated_cost: "1168", seconds_to_fill: 3.1,
    }),
    row(day, 3, {
      symbol: "035420", name: "NAVER", side: "buy", ordered_quantity: 5, status: "partial", reason: "partial_fill",
      filled_quantity: 2, average_price: "210000", open: "210000", high: "213500", low: "208000",
      slippage: 0, model_slippage: 0.00238095, range_position: 0.36363636, quantile: 0.36363636,
      backtest_cost: "157", estimated_cost: "63", seconds_to_fill: 12.5,
    }),
    row(day, 4, {
      symbol: "373220", name: "LG에너지솔루션", side: "buy", ordered_quantity: 1, status: "unfilled", reason: "locked_up",
      open: "400000", high: "400000", low: "400000", slippage: null, model_slippage: 0, backtest_fills: false, backtest_cost: "60",
    }),
    row(day, 5, {
      symbol: "091990", side: "buy", ordered_quantity: 4, status: "unfilled", reason: "no_fill_record",
      open: "58200", high: "59100", low: "57800", model_slippage: 0.00057274, backtest_cost: "35",
    }),
    row(day, 6, {
      symbol: "005380", name: "현대차", side: "buy", ordered_quantity: 2, status: "rejected",
      reason: "position_weight,daily_order_value", open: "251000", high: "254000", low: "249500", backtest_cost: "75",
    }),
    row(day, 7, {
      symbol: "051910", name: "LG화학", side: "sell", ordered_quantity: 1, status: "not_placed",
      reason: "not_submitted:place_failed", open: "312000", high: "318000", low: "309500", backtest_cost: "671",
    }),
    row(day, 8, {
      symbol: "068270", name: "셀트리온", side: "buy", ordered_quantity: 3, status: "place_failed", reason: "BrokerError",
      open: "176500", high: "178000", low: "175000", backtest_cost: "79",
    }),
    row(day, 9, {
      symbol: "450080", side: "buy", ordered_quantity: 6, status: "filled", filled_quantity: 6, average_price: "5010",
      missing: "no_bar", backtest_fills: null, estimated_cost: "5", seconds_to_fill: 5.0,
    }),
  ];
}

function estimate(mean: number | null, error: number | null, orders: number, days: number): FillEstimate {
  return { mean, error, orders, days };
}

function dayDoc(day: string, rows: FillCompareRow[], missing: string | null = null): FillCompareDay {
  return { format: "roboframework.fill-compare", format_version: 1, day, missing, rows };
}

function summary(month: string, extra: Partial<FillCompareSummary>): FillCompareSummary {
  return {
    format: "roboframework.fill-calibration",
    format_version: 1,
    first_day: `${month}-01`,
    last_day: `${month}-31`,
    slippage: estimate(null, null, 0, 0),
    excess_over_triangular: estimate(null, null, 0, 0),
    quantile: estimate(null, null, 0, 0),
    shortfall: estimate(null, null, 0, 0),
    quantile_spread: null,
    statuses: {},
    no_fills_days: 0,
    verdict: "",
    recommend: [],
    reasons: [],
    missing_days: {},
    ...extra,
  };
}

// 7일, 체결된 주문 23개라 아직 판단하기에 모자란 달. 회차 없음·일봉 없음·체결 기록 없음·낸 주문 없음의 날이 섞였다.
function mixedMonth(month: string): FillCompareMonth {
  const days = ["02", "03", "04", "07", "08", "10", "11", "25", "28"].map((d) => `${month}-${d}`);
  const gaps: Record<string, string> = { [`${month}-03`]: "no_bars", [`${month}-10`]: "no_fills", [`${month}-25`]: "no_orders" };
  const docs = days.map((day, index) =>
    gaps[day] !== undefined
      ? dayDoc(day, [], gaps[day])
      : dayDoc(day, index === days.length - 1 ? sampleFillRows(day) : sampleFillRows(day).slice(0, 3)),
  );
  return {
    month,
    days: docs,
    summary: summary(month, {
      first_day: days[0],
      last_day: days[days.length - 1],
      slippage: estimate(0.00182, 0.00071, 23, 7),
      excess_over_triangular: estimate(0.00094, 0.00068, 23, 7),
      quantile: estimate(0.58, 0.04, 23, 7),
      shortfall: estimate(0.034, 0.021, 29, 7),
      quantile_spread: 0.24,
      statuses: { filled: 21, partial: 2, unfilled: 4, rejected: 1, not_placed: 1, place_failed: 1 },
      no_fills_days: 1,
      verdict:
        "backtest fills match within error: actual minus triangular +9.4bp ± 6.8bp over 7 days, 23 orders; unfilled 3.40% where backtest fills all; not traded: rejected 1, not_placed 1, place_failed 1; days without fills 1 (too few to recommend)",
      recommend: [],
      reasons: ["filled orders 23 < 200", "days 7 < 15"],
      missing_days: { [`${month}-01`]: "no_run", [`${month}-03`]: "no_bars", [`${month}-10`]: "no_fills", [`${month}-25`]: "no_orders" },
    }),
  };
}

// 18일, 체결된 주문 260개이고 실제가 백테스트보다 나빠 바꾸기를 권하는 달.
function enoughMonth(month: string): FillCompareMonth {
  const days = Array.from({ length: 18 }, (_, index) => `${month}-${String(index + 2).padStart(2, "0")}`);
  return {
    month,
    days: days.map((day) => dayDoc(day, sampleFillRows(day).slice(0, 2))),
    summary: summary(month, {
      first_day: days[0],
      last_day: days[days.length - 1],
      slippage: estimate(0.00215, 0.00041, 260, 18),
      excess_over_triangular: estimate(0.00123, 0.00041, 260, 18),
      quantile: estimate(0.63, 0.02, 260, 18),
      shortfall: estimate(0.004, 0.002, 262, 18),
      quantile_spread: 0.27,
      statuses: { filled: 258, partial: 2, unfilled: 1 },
      verdict: "backtest fills look generous: actual minus triangular +12.3bp ± 4.1bp over 18 days, 260 orders; unfilled 0.40% where backtest fills all",
      recommend: ["add fill_offset_bp 12.3 (worse) to the triangular fill model"],
      reasons: [],
    }),
  };
}

// 체결된 주문이 없는 달: 값이 모두 null이다.
function emptyMonth(month: string): FillCompareMonth {
  const day = `${month}-28`;
  return {
    month,
    days: [dayDoc(day, [])],
    summary: summary(month, {
      first_day: day,
      last_day: day,
      verdict: "no filled orders to compare (too few to recommend)",
      reasons: ["filled orders 0 < 200", "days 0 < 15"],
    }),
  };
}

// 저녁 일봉 수집 전의 달(12-28 저녁): 회차는 돌았지만 그날 일봉이 없어 값이 모두 null이다.
function pendingMonth(month: string): FillCompareMonth {
  const day = `${month}-28`;
  return {
    month,
    days: [dayDoc(day, [], "no_bars")],
    summary: summary(month, {
      first_day: day,
      last_day: day,
      verdict: "nothing to compare yet; days without fills 0 (too few to recommend)",
      reasons: ["filled orders 0 < 200", "days 0 < 15"],
      missing_days: { [day]: "no_bars" },
    }),
  };
}

// 이 앱이 모르는 까닭(새 엔진의 missing)으로만 비운 달.
function unknownMonth(month: string): FillCompareMonth {
  const day = `${month}-28`;
  return {
    month,
    days: [dayDoc(day, [], UNKNOWN_REASON)],
    summary: summary(month, {
      first_day: day,
      last_day: day,
      verdict: "nothing to compare (too few to recommend)",
      reasons: ["filled orders 0 < 200", "days 0 < 15"],
      missing_days: { [day]: UNKNOWN_REASON },
    }),
  };
}

const UNKNOWN_REASON = "future_reason";

// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function sampleFillCompare(scene: string | null = null): FillCompareSource {
  const chosen = (SAMPLE_FILL_SCENES as readonly string[]).includes(scene ?? "") ? (scene as string) : "mixed";
  const refused = <T>(): FillCompareResult<T> | null => {
    if (chosen === "absent") {
      return { source: "sample", data: null, failure: { code: "not_found", message: "no such route" } };
    }
    if (chosen === "down") {
      return { source: "sample", data: null, failure: { code: "unreachable", message: "엔진에 닿지 못했다." } };
    }
    return null;
  };
  return {
    async loadFillDay(day: string | null): Promise<FillCompareResult<FillCompareDay>> {
      const failed = refused<FillCompareDay>();
      if (failed !== null) {
        return failed;
      }
      const chosenDay = day ?? DEFAULT_DAY;
      const missing = { norun: "no_run", nobars: "no_bars", nofills: "no_fills", noorders: "no_orders", newreason: UNKNOWN_REASON, pending: "no_bars" }[chosen as "norun"] ?? null;
      const rows = missing !== null || chosen === "empty" ? [] : sampleFillRows(chosenDay);
      return { source: "sample", data: { ...dayDoc(chosenDay, rows, missing), skipped: 0 }, failure: null };
    },
    async loadFillMonth(month: string | null): Promise<FillCompareResult<FillCompareMonth>> {
      const failed = refused<FillCompareMonth>();
      if (failed !== null) {
        return failed;
      }
      const chosenMonth = month ?? DEFAULT_MONTH;
      if (chosen === "norun") {
        return { source: "sample", data: { month: chosenMonth, days: [], summary: null, missing: "no_run" }, failure: null };
      }
      const data =
        chosen === "enough"
          ? enoughMonth(chosenMonth)
          : chosen === "empty"
            ? emptyMonth(chosenMonth)
            : chosen === "pending"
              ? pendingMonth(chosenMonth)
              : chosen === "newreason"
                ? unknownMonth(chosenMonth)
                : mixedMonth(chosenMonth);
      return { source: "sample", data, failure: null };
    },
  };
}
