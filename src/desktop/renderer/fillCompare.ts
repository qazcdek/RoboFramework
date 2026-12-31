// 체결 견줌 화면의 글과 셈이다. 표시만 FillComparePanel.vue에 두고 값은 여기서 만든다.
// 자료의 모양은 EngineTrading.md 9.11 그대로이고, 영어 이름은 자세히 보기에만 보인다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면

import type { FillCompareDay, FillCompareMonth, FillCompareRow, FillCompareSummary, FillEstimate } from "../main/contract";
import { formatPercent, formatWon, reasonLabel } from "./dashboard";

const UNKNOWN = "—";
// 한 달의 판단에서 차이가 오차의 몇 배를 넘어야 쪽을 말하는지(EngineTrading.md 9.11의 Z_TO_RECOMMEND).
const Z = 2;

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export const FILL_INTRO =
  "백테스트는 주문이 그날 시가 근처(저가와 고가 사이)에서 체결된다고 가정한다. 모의 매매의 실제 체결이 이 가정과 얼마나 다른지 본다.";

// 늘 보이는 한 줄. 자료를 읽지 못해도 보인다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export const MOCK_SERVER_NOTE =
  "모의투자 서버의 체결은 실제 시장과 다를 수 있다. 우리 주문이 실제 호가를 먹지 않아 시장 충격과 줄 서기가 없고, 체결되지 않는 비율도 실제와 다를 수 있다.";

const ABSENT_CODES = new Set(["not_found", "http_404", "method_not_allowed"]);

const FAILURES: Record<string, string> = {
  bad_request: "날짜나 달의 모양이 틀렸다.",
  fill_compare_unreadable: "주문 기록을 읽지 못해 견줄 수 없다.",
  daily_bars_unreadable: "저장된 일봉을 읽지 못해 견줄 수 없다.",
  fill_compare_timeout: "엔진이 30초 안에 견줌을 마치지 못했다.",
  fill_compare_failed: "엔진이 견줌을 마치지 못했다.",
  shutting_down: "엔진이 꺼지는 중이다.",
  not_configured: "엔진의 데이터 폴더 설정이 없어 견줄 수 없다.",
  unreachable: "엔진에 닿지 못했다.",
  timeout: "엔진이 제때 답하지 않았다.",
  unauthorized: "엔진이 토큰을 받지 않았다.",
  bad_response: "엔진의 답을 읽을 수 없다.",
};

// 진짜 엔진이 이 경로를 모르는지(아직 없는 기능). 고장이 아니므로 화면은 회색으로 보인다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function isAbsentFeature(code: string): boolean {
  return ABSENT_CODES.has(code);
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function fillFailureText(code: string): string {
  if (isAbsentFeature(code)) {
    return "아직 없는 기능이다. 엔진이 체결 견줌을 아직 주지 않는다.";
  }
  return FAILURES[code] ?? `체결 견줌을 읽지 못했다(${code}).`;
}

// "삼성전자(005930)", 이름이 없으면 코드만.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function fillStockLabel(symbol: string, name?: string | null): string {
  const trimmed = name?.trim();
  return trimmed ? `${trimmed}(${symbol})` : symbol;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export const FILL_STATUS_LABELS: Readonly<Record<string, string>> = {
  filled: "체결",
  partial: "일부 체결",
  unfilled: "체결 안 됨",
  rejected: "위험 관리가 막음",
  not_placed: "내지 않음",
  place_failed: "주문 실패",
};

function statusName(status: string | null | undefined): string {
  return FILL_STATUS_LABELS[status ?? ""] ?? "알 수 없는 상태";
}

function count(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : "?";
}

function toNumber(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

// "2026-12-28" → "2026년 12월 28일". 모양이 틀리면 그대로.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function longDay(day: string | null | undefined): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day ?? "");
  return match === null ? (day ?? UNKNOWN) : `${match[1]}년 ${Number(match[2])}월 ${Number(match[3])}일`;
}

function shortDay(day: string): string {
  const match = /^\d{4}-(\d{2})-(\d{2})$/.exec(day);
  return match === null ? day : `${Number(match[1])}월 ${Number(match[2])}일`;
}

// "2026-12" → "2026년 12월".
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function longMonth(month: string | null | undefined): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month ?? "");
  return match === null ? (month ?? UNKNOWN) : `${match[1]}년 ${Number(match[2])}월`;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export interface PriceGap {
  text: string;
  // bad: 시가보다 나쁘게 체결(사는데 비쌈, 파는데 쌈), good: 그 반대, same: 같음, null: 셀 수 없음.
  tone: "bad" | "good" | "same" | null;
  word: string | null;
}

// 체결가 − 시가를 원과 %로. 쪽은 9.11의 slippage와 같다(양수가 나쁨).
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function priceGap(row: FillCompareRow): PriceGap {
  const price = (row.filled_quantity ?? 0) > 0 ? toNumber(row.average_price) : null;
  const open = toNumber(row.open);
  if (price === null) {
    return { text: UNKNOWN, tone: null, word: "체결 없음" };
  }
  if (open === null || open <= 0) {
    return { text: UNKNOWN, tone: null, word: row.missing === "no_bar" || row.open == null ? "일봉 없음" : "시가를 모름" };
  }
  const diff = Math.round((price - open) * 100) / 100;
  const won = formatWon(Math.abs(diff).toFixed(2));
  const pct = formatPercent(Math.abs(diff) / open, 2);
  if (diff === 0) {
    return { text: `시가와 같음(${won}, ${pct})`, tone: "same", word: "같음" };
  }
  const higher = diff > 0;
  if (row.side === "buy" || row.side === "sell") {
    const buy = row.side === "buy";
    const verb = buy ? "삼" : "팖";
    const bad = buy ? higher : !higher;
    return {
      text: `시가보다 ${won}(${pct}) ${higher ? "비싸게" : "싸게"} ${verb}`,
      tone: bad ? "bad" : "good",
      word: bad ? "나쁨" : "좋음",
    };
  }
  return { text: `시가보다 ${won}(${pct}) ${higher ? "높음" : "낮음"}`, tone: null, word: null };
}

const LOCK_AND_FILL_REASONS: Record<string, string> = {
  partial_fill: "주문한 수량의 일부만 체결됐다.",
  locked_up: "상한가로 잠겨 사지 못했다. 백테스트도 이날은 사지 않는다.",
  locked_down: "하한가로 잠겨 팔지 못했다. 백테스트도 이날은 팔지 않는다.",
  no_fill_record: "주문은 냈지만 체결 기록이 없다. 모의 서버가 체결하지 않았거나 아직 체결을 확인하지 않았다.",
  unknown_result: "주문을 냈는데 결과를 모른다(증권사의 답을 받지 못했다).",
};

const NOT_SUBMITTED: Record<string, string> = {
  halted: "긴급 정지 중이라 내지 않았다.",
  auto_off: "자동 투자가 꺼져 있어 내지 않았다.",
  place_failed: "앞 주문이 실패해 남은 주문을 내지 않았다.",
  interrupted: "회차가 도중에 멈춰 내지 않았다.",
  crashed: "회차가 도중에 멈춰 내지 않았다.",
  broker_error: "증권사 연결 오류로 회차가 멈춰 내지 않았다.",
};

// 체결되지 않았거나 내지 않은 줄의 까닭을 쉬운 말로. 다 체결된 줄은 null.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function reasonText(row: FillCompareRow, live = false): string | null {
  const reason = row.reason ?? null;
  if (row.status === "filled") {
    return null;
  }
  if (row.status === "place_failed") {
    return "증권사에 주문을 내지 못했다.";
  }
  if (row.status === "rejected") {
    const names = (reason ?? "").split(",").map((item) => item.trim()).filter((item) => item !== "");
    return names.length === 0 ? "위험 관리가 막았다." : `위험 관리가 막았다: ${names.map(reasonLabel).join(" · ")}`;
  }
  if (reason === null || reason === "") {
    return null;
  }
  if (live && reason === "no_fill_record") return "주문은 냈지만 체결 기록이 없다. 증권사의 체결 결과는 아직 확인되지 않았다.";
  if (reason in LOCK_AND_FILL_REASONS) {
    return LOCK_AND_FILL_REASONS[reason];
  }
  if (reason === "not_submitted" || reason.startsWith("not_submitted:")) {
    const end = reason.slice("not_submitted:".length);
    return NOT_SUBMITTED[end] ?? "회차가 이 주문 앞에서 끝나 내지 않았다.";
  }
  return `까닭: ${reason}`;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export interface FillRowView {
  key: string;
  stock: string;
  order: string;
  status: string;
  open: string;
  price: string;
  gap: PriceGap;
  backtest: string;
  reason: string | null;
  details: Array<[string, string]>;
}

function wonOr(value: string | null | undefined, missing: string): string {
  return value === null || value === undefined || value === "" ? missing : formatWon(value);
}

function ratioText(value: number | null | undefined, digits = 2): string {
  return typeof value === "number" && Number.isFinite(value) ? formatPercent(value, digits, true) : UNKNOWN;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function rowView(row: FillCompareRow, index = 0, live = false): FillRowView {
  const side = row.side === "buy" ? "매수" : row.side === "sell" ? "매도" : "주문";
  const status =
    row.status === "partial" ? `일부 체결(${count(row.filled_quantity)}/${count(row.ordered_quantity)}주)` : statusName(row.status);
  const filled = (row.filled_quantity ?? 0) > 0;
  const noBar = row.missing === "no_bar";
  return {
    key: `${row.client_order_id ?? ""}-${index}`,
    stock: fillStockLabel(row.symbol, row.name),
    order: `${side} ${count(row.ordered_quantity)}주`,
    status,
    open: noBar ? "일봉 없음" : wonOr(row.open, "모름"),
    price: filled ? wonOr(row.average_price, "모름") : "체결 없음",
    gap: priceGap(row),
    backtest: row.backtest_fills === true ? "체결됨" : row.backtest_fills === false ? "체결 안 됨(상·하한가로 잠김)" : UNKNOWN,
    reason: reasonText(row, live),
    details: [
      ["주문 ID", row.client_order_id ?? UNKNOWN],
      ["상태(원래 이름)", row.status ?? UNKNOWN],
      ["까닭(원래 이름)", row.reason ?? UNKNOWN],
      ["고가 · 저가", noBar ? "일봉 없음" : `${wonOr(row.high, UNKNOWN)} · ${wonOr(row.low, UNKNOWN)}`],
      ["삼각 모델이 기대한 차이", ratioText(row.model_slippage)],
      ["저가~고가 안의 자리(0 좋음 ~ 1 나쁨)", typeof row.quantile === "number" ? row.quantile.toFixed(2) : UNKNOWN],
      ["백테스트가 매길 비용", wonOr(row.backtest_cost, UNKNOWN)],
      ["체결까지 걸린 시간", typeof row.seconds_to_fill === "number" ? `${row.seconds_to_fill.toFixed(1)}초` : UNKNOWN],
    ],
  };
}

const STATUS_ORDER = ["filled", "partial", "unfilled", "rejected", "not_placed", "place_failed"];

// 상태마다의 수를 한 줄로. 0인 상태는 뺀다. 모르는 상태는 "알 수 없는 상태"로 묶는다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function statusCounts(counts: Record<string, number>): string {
  const parts: string[] = [];
  let other = 0;
  for (const [status, n] of Object.entries(counts)) {
    if (!STATUS_ORDER.includes(status) && typeof n === "number" && n > 0) {
      other += n;
    }
  }
  for (const status of STATUS_ORDER) {
    const n = counts[status];
    if (typeof n === "number" && n > 0) {
      parts.push(`${FILL_STATUS_LABELS[status]} ${n}`);
    }
  }
  if (other > 0) {
    parts.push(`알 수 없는 상태 ${other}`);
  }
  return parts.join(", ");
}

// "주문 9개: 체결 3, 일부 체결 1, …".
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function dayCounts(rows: readonly FillCompareRow[]): string {
  const counts: Record<string, number> = {};
  for (const row of rows) {
    const status = row.status ?? "unknown";
    counts[status] = (counts[status] ?? 0) + 1;
  }
  return `주문 ${rows.length}개: ${statusCounts(counts)}`;
}

// 비운 날의 까닭. 이것은 0이 아니라 자료 없음이다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export const DAY_MISSING: Readonly<Record<string, string>> = {
  no_run: "그날은 매매 회차가 없었다(주말, 휴장일, 자동 투자를 돌리지 않은 날). 견줄 것이 없다.",
  no_bars: "그날의 일봉이 아직 없어 견줄 수 없다. 저녁 일봉 수집이 끝난 뒤 다시 본다.",
  no_fills: "그날 낸 주문의 체결 기록이 아직 없어 견줄 수 없다. 체결 확인을 돌린 뒤 다시 본다(모두 체결되지 않은 날과는 아직 가리지 못한다).",
  // 회차는 돌았는데 주문 판단이 없던 날(휴장, 자동 투자 끔, 바꿀 것이 없음 등). 빈 줄의 날과 같은 글이고 기다릴 것이 없다.
  no_orders: "그날 회차는 돌았지만 낸 주문이 없었다.",
};

const MISSING_SHORT: Record<string, string> = {
  no_run: "회차 없음",
  no_bars: "일봉 없음",
  no_fills: "체결 기록 없음",
  no_orders: "낸 주문 없음",
};

// 이 앱이 모르는 까닭(새 엔진이 더한 것). 까닭 이름만 두지 않는다.
function unknownMissing(reason: string): string {
  return `그날은 견줄 수 없다. 이 앱이 모르는 까닭(${reason})이다. 앱을 새 판으로 바꾸면 뜻을 보인다.`;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export interface DayView {
  title: string;
  // 비운 날의 까닭. 있으면 줄이 없다.
  missing: string | null;
  // 회차는 돌았는데 주문이 없던 날.
  empty: string | null;
  counts: string | null;
  rows: FillRowView[];
  skipped: string | null;
  version: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function dayView(day: FillCompareDay, live = false): DayView {
  const missing = day.missing ? (DAY_MISSING[day.missing] ?? unknownMissing(day.missing)) : null;
  const rows = missing === null ? day.rows : [];
  const skipped = day.skipped ?? 0;
  return {
    title: longDay(day.day),
    missing,
    empty: missing === null && rows.length === 0 ? "그날 회차는 돌았지만 낸 주문이 없었다." : null,
    counts: rows.length > 0 ? dayCounts(rows) : null,
    rows: rows.map((row, index) => rowView(row, index, live)),
    skipped: skipped > 0 ? `읽을 수 없는 줄 ${skipped}개를 뺐다.` : null,
    version: versionNote(day.format_version),
  };
}

function signedPct(value: number): string {
  return formatPercent(value, 2, true);
}

// 한 달의 한 줄 결론. 엔진의 영어 verdict를 옮기지 않고 같은 규칙으로 excess_over_triangular에서 쓴다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function monthConclusion(summary: FillCompareSummary, days: readonly FillCompareDay[] = []): string {
  const excess = summary.excess_over_triangular ?? null;
  const mean = toNumber(excess?.mean ?? null);
  const error = toNumber(excess?.error ?? null);
  const tooFew = (summary.reasons ?? []).length > 0 ? " 아직 판단하기에 모자라다." : "";
  if (mean === null) {
    // 일봉이나 체결 기록이 아직 없는 것을 "체결된 주문이 없다"로 말하지 않는다(저녁 일봉 수집 전에 바로 보이는 때).
    if (pendingData(summary, days)) {
      return `일봉이나 체결 기록이 아직 없어 견줄 수 없다. 저녁 일봉 수집과 체결 확인 뒤 다시 본다.${tooFew}`;
    }
    // 모르는 까닭으로 비운 날을 "체결된 주문이 없다"로 말하지 않는다.
    return hasUnknownMissing(summary, days)
      ? `이 앱이 모르는 까닭으로 비운 날이 있어 견줄 수 없다. 앱을 새 판으로 바꾸면 뜻을 보인다.${tooFew}`
      : `이달은 체결된 주문이 없어 견줄 수 없다.${tooFew}`;
  }
  if (error === null) {
    const side = mean > 0 ? `${formatPercent(mean, 2)} 나빴다` : mean < 0 ? `${formatPercent(mean, 2).replace("−", "")} 좋았다` : "같았다";
    const than = mean === 0 ? "과" : "보다";
    return `하루치뿐이라 오차를 잴 수 없다. 그날은 실제 체결이 백테스트의 가정${than} ${side}.${tooFew}`;
  }
  const tail = `${signedPct(mean)} ± ${formatPercent(error, 2)}, ${count(excess?.days)}일, 주문 ${count(excess?.orders)}개.`;
  if (mean > Z * error) {
    return `실제 체결이 백테스트의 가정보다 나쁘다(백테스트가 후하다): ${tail}${tooFew}`;
  }
  if (mean < -Z * error) {
    return `실제 체결이 백테스트의 가정보다 좋다(백테스트가 박하다): ${tail}${tooFew}`;
  }
  return `실제 체결이 백테스트의 가정과 오차 안에서 맞는다: ${tail}${tooFew}`;
}

// 일봉이나 체결 기록이 아직 없어 못 견준 것인지: 비운 날에 no_bars·no_fills가 있거나, 체결·일부 체결된 주문이 있다.
// no_orders(낸 주문 없음)와 모르는 까닭은 기다릴 자료가 아니라 들지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function pendingData(summary: FillCompareSummary, days: readonly FillCompareDay[] = []): boolean {
  const waiting = new Set(["no_bars", "no_fills"]);
  if (Object.values(summary.missing_days ?? {}).some((reason) => waiting.has(reason))) {
    return true;
  }
  if (days.some((day) => waiting.has(day.missing ?? ""))) {
    return true;
  }
  if ((summary.no_fills_days ?? 0) > 0) {
    return true;
  }
  const statuses = summary.statuses ?? {};
  return (statuses.filled ?? 0) > 0 || (statuses.partial ?? 0) > 0;
}

// 비운 날에 이 앱이 모르는 까닭(DAY_MISSING에 없는 missing)이 있는지.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function hasUnknownMissing(summary: FillCompareSummary, days: readonly FillCompareDay[] = []): boolean {
  const reasons = [...Object.values(summary.missing_days ?? {}), ...days.map((day) => day.missing ?? "")];
  return reasons.some((reason) => typeof reason === "string" && reason !== "" && !Object.hasOwn(DAY_MISSING, reason));
}

// 이 앱이 아는 문서의 판. 모르는 판이면 그렇다고 알린다(읽기는 한다).
const KNOWN_FORMAT_VERSION = 1;

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function versionNote(version: number | null | undefined): string | null {
  if (version === undefined || version === null || version === KNOWN_FORMAT_VERSION) {
    return null;
  }
  return `엔진의 자료가 이 앱이 모르는 판(${version})이다. 일부 칸이 틀리게 보일 수 있다. 앱을 새 판으로 바꾼다.`;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export interface EnoughView {
  enough: boolean;
  title: string;
  lines: string[];
  recommend: string | null;
}

// 아직 판단하기에 모자란지와 그 까닭(엔진의 reasons를 옮긴다).
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function enoughText(summary: FillCompareSummary): EnoughView {
  const reasons = summary.reasons ?? [];
  const lines = reasons.map((reason) => {
    const orders = /^filled orders (\d+) < (\d+)$/.exec(reason);
    if (orders !== null) {
      return `견줄 수 있는 체결 주문이 ${orders[1]}개로, ${orders[2]}개는 있어야 한다.`;
    }
    const days = /^days (\d+) < (\d+)$/.exec(reason);
    if (days !== null) {
      return `견준 날이 ${days[1]}일로, ${days[2]}일은 있어야 한다.`;
    }
    return reason;
  });
  const recommend = summary.recommend ?? [];
  return {
    enough: reasons.length === 0,
    title: reasons.length > 0 ? "아직 판단하기에 모자라다" : "판단할 만큼 모였다(체결된 주문 200개, 날 15일 이상).",
    lines,
    recommend:
      recommend.length > 0
        ? `백테스트의 체결 가정을 바꾸기를 권하는 것이 ${recommend.length}가지 있다. 자동으로 바꾸지 않고 사람이 정한다(같은 쪽의 권함이 두 달 이어진 뒤).`
        : null,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export interface EstimateRow {
  key: string;
  label: string;
  assumed: string;
  mean: string;
  error: string;
  days: string;
  orders: string;
}

const ESTIMATES: Array<{ key: keyof FillCompareSummary; label: string; assumed: string; ratio: boolean }> = [
  { key: "slippage", label: "시가와의 차이", assumed: "0.00%", ratio: true },
  { key: "excess_over_triangular", label: "삼각 모델과의 차이", assumed: "0.00%", ratio: true },
  { key: "quantile", label: "저가~고가 안의 자리(0 좋음 ~ 1 나쁨)", assumed: "0.50", ratio: false },
  { key: "shortfall", label: "체결되지 않은 몫", assumed: "0.00%", ratio: true },
];

// 값의 표: 평균이 null이면 "자료 없음", 오차가 null이면 "잴 수 없음(날이 하나)". 0은 0.00%로 쓴다.
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function estimateRows(summary: FillCompareSummary): EstimateRow[] {
  return ESTIMATES.map(({ key, label, assumed, ratio }) => {
    const value = (summary[key] ?? null) as FillEstimate | null;
    const mean = toNumber(value?.mean ?? null);
    const error = toNumber(value?.error ?? null);
    const show = (n: number, signed: boolean): string => (ratio ? formatPercent(n, 2, signed) : n.toFixed(2));
    return {
      key,
      label,
      assumed,
      mean: mean === null ? "자료 없음" : show(mean, true),
      error: mean === null ? UNKNOWN : error === null ? "잴 수 없음(날이 하나)" : `± ${show(error, false)}`,
      days: count(value?.days),
      orders: count(value?.orders),
    };
  });
}

// 비운 날을 날짜 차례로: "12월 3일: 일봉 없음".
// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function missingDays(month: FillCompareMonth): string[] {
  const found = new Map<string, string>();
  for (const [day, reason] of Object.entries(month.summary?.missing_days ?? {})) {
    found.set(day, reason);
  }
  for (const day of month.days) {
    if (day.missing) {
      found.set(day.day, day.missing);
    }
  }
  return [...found.entries()]
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([day, reason]) => `${shortDay(day)}: ${MISSING_SHORT[reason] ?? `알 수 없는 까닭(${reason})`}`);
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export interface MonthView {
  title: string;
  // 그달에 회차가 없거나 요약을 만들지 못한 때의 글. 있으면 아래 칸이 없다.
  missing: string | null;
  conclusion: string | null;
  enough: EnoughView | null;
  estimates: EstimateRow[];
  extra: string[];
  missingDays: string[];
  details: Array<[string, string]>;
  // 요약이나 하루 문서가 모르는 판이면 그 알림.
  version: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function monthView(month: FillCompareMonth): MonthView {
  const title = longMonth(month.month);
  const unknownVersion = [month.summary?.format_version, ...month.days.map((day) => day.format_version)].find(
    (version) => versionNote(version) !== null,
  );
  const version = versionNote(unknownVersion);
  const empty = { conclusion: null, enough: null, estimates: [], extra: [], details: [], version };
  if (month.missing === "no_run" || month.days.length === 0) {
    return { title, missing: "그달에는 매매 회차가 없었다. 견줄 것이 없다.", missingDays: [], ...empty };
  }
  const summary = month.summary;
  if (summary === null) {
    return { title, missing: "그달의 요약을 만들지 못했다.", missingDays: missingDays(month), ...empty };
  }
  const extra: string[] = [];
  if (typeof summary.quantile_spread === "number") {
    extra.push(`자리의 퍼짐: ${summary.quantile_spread.toFixed(2)}(백테스트가 맞아 고르게 퍼지면 약 0.29)`);
  }
  const statuses = statusCounts(summary.statuses ?? {});
  if (statuses !== "") {
    extra.push(`주문의 상태: ${statuses}`);
  }
  if ((summary.no_fills_days ?? 0) > 0) {
    extra.push(`체결 기록이 없어 뺀 날 ${summary.no_fills_days}일`);
  }
  return {
    title,
    missing: null,
    conclusion: monthConclusion(summary, month.days),
    enough: enoughText(summary),
    estimates: estimateRows(summary),
    extra,
    missingDays: missingDays(month),
    details: [
      ["엔진의 한 줄 말", summary.verdict || UNKNOWN],
      ["권함(원래 글)", (summary.recommend ?? []).join(" / ") || "없음"],
      ["첫날 · 끝날", `${summary.first_day ?? UNKNOWN} · ${summary.last_day ?? UNKNOWN}`],
    ],
    version,
  };
}
