// 모델 관리 화면의 글과 셈. 좋아 보이는 숫자 하나만 보이지 않는다(Experiments.md 5.7).
// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면

import type { AttemptDetail, AttemptItem, CurrentModels, HoldoutInfo, Num, ReturnFigure, UtilityFigure } from "../main/contract";
import { formatKst } from "./dashboard";

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export const SELECTION_WARNING = "여러 번 시도한 뒤 고른 성적이라 실제보다 좋게 나올 수 있다.";

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export const HOW_TO_CHANGE = [
  "이 화면에서는 모델을 바꾸지 않는다.",
  "예측 모델은 그 분기 순위 1위가 자동으로 쓰이거나, 목표를 만들 때 --attempt로 고른 시도가 쓰인다(python -m roboframework.experiments).",
  "운용 모델은 새 운용 시도를 돌려 성공시킨 뒤 그 번호를 매매 서비스 설정의 ROBOFRAMEWORK_ALLOCATION_TRIAL에 적고 매매 서비스를 다시 띄운다. 다음 목표 파일부터 새 번호와 지문이 적힌다.",
  "그날의 목표 파일이 이미 있으면 다른 번호로 다시 만들 수 없다. 사람이 그 파일을 치운 뒤 다시 만든다.",
];

function toNumber(value: Num | undefined): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const number = typeof value === "number" ? value : Number(value);
  return Number.isFinite(number) ? number : null;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function formatRate(value: Num | undefined, digits = 1): string {
  const number = toNumber(value);
  if (number === null) {
    return "—";
  }
  const text = `${(Math.abs(number) * 100).toFixed(digits)}%`;
  return number > 0 ? `+${text}` : number < 0 ? `−${text}` : text;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function formatNumber(value: Num | undefined, digits = 2): string {
  // 음수는 수익률과 같은 빼기 글자(−)로 쓴다.
  const number = toNumber(value);
  if (number === null) {
    return "—";
  }
  const text = Math.abs(number).toFixed(digits);
  return number < 0 && Number(text) !== 0 ? `−${text}` : text;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function formatShare(value: Num | undefined, digits = 1): string {
  // 비중, 회전율, 비용처럼 방향이 없는 비율. +를 붙이지 않는다.
  const number = toNumber(value);
  return number === null ? "—" : `${(number * 100).toFixed(digits)}%`.replace(/^-/, "−");
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function formatDrawdown(value: Num | undefined, digits = 1): string {
  // 최대 낙폭은 엔진이 양수(크기)로 주든 음수로 주든 늘 빼기로 쓴다. 좋은 값처럼 보이지 않게 하기 위해서다.
  const number = toNumber(value);
  if (number === null) {
    return "—";
  }
  return number === 0 ? "0.0%" : `−${(Math.abs(number) * 100).toFixed(digits)}%`;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function returnLine(figure: ReturnFigure | null | undefined, costsText?: string): string {
  // 수익률은 늘 기간, 비용을 뺐는지, 같은 기간의 견준 값과 한 줄로. 기간이나 견준 값을 모르면 숫자를 보이지 않는다.
  if (figure === null || figure === undefined) {
    return "—";
  }
  const own = figure.value !== undefined ? figure.value : figure.mean;
  if (toNumber(own) === null) {
    return "—";
  }
  if (!figure.start || !figure.end || figure.benchmark === null || figure.benchmark === undefined) {
    return "수익률을 보이지 않음(기간이나 견준 지수를 모름)";
  }
  const daily = figure.value === undefined || figure.per === "day";
  const error = toNumber(figure.error) === null ? "" : ` ± ${formatRate(figure.error, 3).replace("+", "")}`;
  if (figure.benchmark.already_subtracted === true) {
    // 운용 시도의 net_return: 비용과 무위험 수익률을 이미 뺀 날마다의 평균이다(견줄 값을 따로 두지 않는다).
    const costs = figure.after_costs === false ? "무위험 수익률을 뺀" : "비용과 무위험 수익률을 뺀";
    return `${costs} 하루 평균 ${formatRate(own, 3)}${error} (${figure.start}~${figure.end})`;
  }
  const costs = costsText ?? costsLabel(figure.after_costs);
  const head = daily ? `하루 평균 ${formatRate(own, 3)}${error}` : formatRate(own);
  const name = benchmarkName(figure.benchmark.name);
  const against =
    toNumber(figure.benchmark.value) === null
      ? `같은 기간 ${name} 모름${figure.benchmark.why ? `(${benchmarkWhy(figure.benchmark.why)})` : ""}`
      : `같은 기간 ${name} ${formatRate(figure.benchmark.value)}`;
  return `${head} (${figure.start}~${figure.end}, ${costs}) · ${against}`;
}

// 엔진이 영어로 주는 까닭을 우리말로 바꾼다. 모르는 글은 그대로 둔다.
function benchmarkWhy(why: unknown): string {
  // 글이 아니면 견딘다. 처음 보는 영어 글은 엔진의 것임을 밝힌다.
  if (typeof why !== "string") {
    return "까닭 모름";
  }
  if (why.startsWith("the ledger does not keep the KOSPI return")) {
    return "장부에 그 기간의 KOSPI 수익률이 없다. 정보 비율이 KOSPI와 견준 값이다";
  }
  return engineText(why);
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function engineText(text: string): string {
  // 처음 보는 엔진의 글(영어)은 그대로 두되 앞에 "엔진의 글:"을 붙여 화면의 글과 나눈다. 한글이 있으면 그대로 둔다.
  return /[가-힣]/.test(text) ? text : `엔진의 글: ${text}`;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function readableItems<T>(value: unknown): { items: T[]; skipped: number } {
  // 배열이 아니면 통째로 읽지 못함(항목 수를 모르니 1개로 센다), 항목이 객체가 아니면 건너뛰고 센다.
  if (value === null || value === undefined) {
    return { items: [], skipped: 0 };
  }
  if (!Array.isArray(value)) {
    return { items: [], skipped: 1 };
  }
  const items = value.filter((item): item is T => item !== null && typeof item === "object" && !Array.isArray(item));
  return { items, skipped: value.length - items.length };
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function unreadNote(skipped: number): string | null {
  return skipped > 0 ? `읽지 못한 항목 ${skipped}개(건너뜀)` : null;
}

function costsLabel(afterCosts: boolean | null | undefined): string {
  return afterCosts === true ? "비용 뺌" : afterCosts === false ? "비용 빼기 전" : "비용 모름";
}

function benchmarkName(name: string | null | undefined): string {
  if (name === "risk_free") {
    return "무위험 수익률";
  }
  return name ?? "견준 지수";
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function utilityLine(figure: UtilityFigure | null | undefined): string {
  // 운용 시도의 reward는 효용(보상)이다. 수익률이 아니므로 %로 보이지 않고 수익률 칸에 넣지 않는다.
  if (figure === null || figure === undefined || toNumber(figure.mean) === null) {
    return "—";
  }
  const error = toNumber(figure.error) === null ? "" : ` ± ${formatNumber(figure.error, 5)}`;
  const deflated = toNumber(figure.deflated) === null ? "" : `, 시도 수로 깎으면 ${formatNumber(figure.deflated, 5)}`;
  const period = figure.start && figure.end ? ` (${figure.start}~${figure.end})` : " (기간 모름)";
  return `보상(효용, 수익률 아님) 하루 평균 ${formatNumber(figure.mean, 5)}${error}${deflated}${period}`;
}

// 수익률 모양이면 returnLine, 효용 모양이면 utilityLine, {reward, net_return} 묶음이면 둘 다.
function figureLines(value: unknown): string[] {
  if (value === null || typeof value !== "object") {
    return [typeof value === "number" ? formatNumber(value, 5) : "—"];
  }
  const record = value as Record<string, unknown>;
  if (record.unit === "utility") {
    return [utilityLine(record as UtilityFigure)];
  }
  if ("benchmark" in record || record.unit === "return") {
    return [returnLine(record as ReturnFigure)];
  }
  const lines: string[] = [];
  if (record.net_return !== undefined) {
    lines.push(returnLine(record.net_return as ReturnFigure));
  }
  if (record.reward !== undefined) {
    lines.push(utilityLine(record.reward as UtilityFigure));
  }
  return lines.length > 0 ? lines : ["—"];
}

const RULES: Record<string, string> = {
  grpo: "GRPO 정책",
  equal_weight: "같은 비중",
  inverse_volatility: "변동성 역수 비중",
  initial_policy: "학습 전 정책",
  mean_variance: "평균-분산",
};

const STRATEGIES: Record<string, string> = {
  market_wide: "시장 전체",
  low_volatility: "낮은 변동성",
  cost_aware_top_equal: "비용을 따진 상위 같은 비중",
  forecast_size: "예측 크기 비중",
};

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function strategyLabel(name: string): string {
  // 전략 이름. 모르는 이름은 그대로 둔다.
  return STRATEGIES[name] ?? name;
}

const PORTFOLIO_QUALIFICATIONS = new Map([
  ["initial", "초기 전략"], ["not_measured", "미측정"], ["choosing_passed", "선택 통과"],
  ["confirmed", "확인 통과"], ["accepted", "합격"], ["provisional", "잠정"],
  ["failed", "실패"], ["needs_review", "재검토 필요"], ["rules_changed", "규칙 바뀜"],
]);

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function portfolioQualification(value: string | null | undefined, rulesChanged?: boolean | null): { text: string; warning: boolean } {
  const label = typeof value === "string" ? PORTFOLIO_QUALIFICATIONS.get(value) ?? value : "모름";
  return {
    text: rulesChanged && value !== "rules_changed" ? `${label} · 규칙 바뀜` : label,
    warning: rulesChanged === true || value === "provisional" || value === "needs_review" || value === "rules_changed",
  };
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function ruleLabel(name: string): string {
  // 운용 규칙의 이름. 모르는 이름은 그대로 둔다.
  return RULES[name] ?? name;
}

type MetricKind = "return" | "drawdown" | "share" | "number" | "count";

const METRICS: Record<string, { label: string; kind: MetricKind }> = {
  sharpe: { label: "샤프", kind: "number" },
  adjusted_sharpe: { label: "조정 샤프", kind: "number" },
  annual_return: { label: "연 수익률", kind: "return" },
  max_drawdown: { label: "최대 낙폭", kind: "drawdown" },
  average_cash_ratio: { label: "평균 현금 비중", kind: "share" },
  information_ratio: { label: "정보 비율", kind: "number" },
  cagr: { label: "연복리 수익률", kind: "return" },
  turnover: { label: "회전율", kind: "share" },
  fitness: { label: "적합도", kind: "number" },
  margin_bps: { label: "거래당 마진(bp)", kind: "number" },
  average_holdings: { label: "평균 보유 종목 수", kind: "number" },
  max_weight: { label: "최대 비중", kind: "share" },
  annual_cost: { label: "연 비용", kind: "share" },
  blocked_buy_count: { label: "상한가 등으로 사지 못한 횟수", kind: "count" },
  blocked_sell_count: { label: "하한가 등으로 팔지 못한 횟수", kind: "count" },
  excess_correlation: { label: "이 실험과의 초과수익 상관(1에 가까우면 거의 같은 전략)", kind: "number" },
};

// 먼저 보이는 지표. 나머지는 접어 둔다.
const MAIN_METRICS = ["sharpe", "adjusted_sharpe", "annual_return", "max_drawdown", "average_cash_ratio", "excess_correlation"];

function metricText(kind: MetricKind, value: Num): string {
  switch (kind) {
    case "return":
      return formatRate(value);
    case "drawdown":
      return formatDrawdown(value);
    case "share":
      return formatShare(value);
    case "count":
      return formatNumber(value, 0);
    default:
      return formatNumber(value);
  }
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export interface MetricGroups {
  main: string[];
  more: string[];
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function metricGroups(metrics: unknown): MetricGroups {
  // 샤프, 조정 샤프, 연 수익률, 최대 낙폭, 평균 현금 비중, 이 실험과의 초과수익 상관을 먼저(이 차례로), 나머지는 접는 칸에. 모르는 지표는 원래 이름으로 접는 칸에.
  const groups: MetricGroups = { main: [], more: [] };
  if (metrics === null || typeof metrics !== "object") {
    return groups;
  }
  const entries = Object.entries(metrics as Record<string, unknown>).filter(([, value]) => toNumber(value as Num) !== null);
  for (const key of MAIN_METRICS) {
    const found = entries.find(([name]) => name === key);
    if (found) {
      groups.main.push(`${METRICS[key].label} ${metricText(METRICS[key].kind, found[1] as Num)}`);
    }
  }
  for (const [key, value] of entries) {
    if (MAIN_METRICS.includes(key)) {
      continue;
    }
    const known = METRICS[key];
    groups.more.push(known === undefined ? `${key} ${formatNumber(value as Num)}` : `${known.label} ${metricText(known.kind, value as Num)}`);
  }
  return groups;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function metricLines(metrics: unknown): string[] {
  // 성과 지표 전부(먼저 보이는 것, 접는 것 차례).
  const groups = metricGroups(metrics);
  return [...groups.main, ...groups.more];
}

const STATUS: Record<string, string> = {
  succeeded: "성공",
  failed: "실패",
  unfinished: "끝나지 않음",
  broken: "깨진 기록",
};

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function statusLabel(status: string): string {
  return STATUS[status] ?? status;
}

const KINDS: Record<string, string> = {
  experiment: "실험",
  combination: "합친 것",
  strategy: "전략 시도",
  allocation: "운용 시도",
};

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function kindLabel(kind: string | undefined): string {
  return kind === undefined ? "—" : (KINDS[kind] ?? kind);
}

function predictionNumbers(model: Record<string, unknown>): number[] {
  // 운용 시도의 model은 {rule, rules_version, predictions}(예측 시도 번호들)다. 전략 시도는 번호 하나일 수 있다.
  for (const key of ["predictions", "prediction", "attempt"]) {
    const value = model[key];
    if (typeof value === "number") {
      return [value];
    }
    if (Array.isArray(value)) {
      return value.filter((item): item is number => typeof item === "number");
    }
  }
  return [];
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function modelLabel(item: AttemptItem): string {
  const model = item.model;
  if (model === null || model === undefined) {
    return "—";
  }
  const borrowed = predictionNumbers(model);
  const tail = borrowed.length === 0 ? "" : ` · 예측 ${borrowed.join("·")}번`;
  switch (item.kind) {
    case "experiment": {
      const features = Array.isArray(model.features) ? `, 특성 ${model.features.length}개` : "";
      const calibrated = model.calibrated === true ? ", 보정함" : "";
      return `${String(model.architecture ?? "?")} → ${String(model.target ?? "?")}${features}${calibrated}`;
    }
    case "combination":
      return Array.isArray(model.members) ? `합침: ${model.members.map((m) => `${String(m)}번`).join(", ")}` : "합침";
    case "strategy":
      return `${typeof model.strategy === "string" ? strategyLabel(model.strategy) : "전략"}${tail}`;
    case "allocation":
      return `${typeof model.rule === "string" ? ruleLabel(model.rule) : "규칙"}${model.rules_version === undefined || model.rules_version === null ? "" : ` 판 ${String(model.rules_version)}`}${tail}`;
    default:
      return Object.keys(model).join(", ");
  }
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function scoreLine(item: AttemptItem): string {
  // 성적은 표본 수와 오차를 함께.
  const v = item.validation;
  if (v === null || v === undefined) {
    return item.status === "succeeded" ? "매매할 수 없는 예측(성적 없음)" : "—";
  }
  if (item.kind === "allocation") {
    // net_return만 수익률이다. reward(효용)는 자세히에 따로 둔다. 기간이 없으면 validation의 start, end로 채운다.
    const raw = v.net_return as ReturnFigure | undefined;
    const net = raw === undefined ? undefined : { start: v.start as string, end: v.end as string, ...raw };
    return `${toNumber(v.day_count as Num) ?? "?"}일, ${returnLine(net)}`;
  }
  if (item.kind === "strategy") {
    const strategy = v.strategy as Record<string, unknown> | undefined;
    const policy = v.policy as Record<string, unknown> | undefined;
    return `조정 샤프: 전략 ${formatNumber(strategy?.adjusted_sharpe as Num)}, 지금 정책 ${formatNumber(policy?.adjusted_sharpe as Num)}`;
  }
  const spread = toNumber(v.spread as Num);
  return `조정 샤프 ${formatNumber(v.adjusted_sharpe as Num)} (고른 횟수 ${toNumber(v.sample_count as Num) ?? "?"}, ${spread === null ? "씨앗 하나라 퍼짐을 모름" : `씨앗 사이 퍼짐 ${formatNumber(spread)}`})`;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function strategyLines(period: Record<string, unknown> | null | undefined, title: string): string[] {
  // 전략 시도: 한 기간의 전략과 지금 정책을 각각 수익률의 한 줄로.
  if (period === null || period === undefined) {
    return [];
  }
  const lines: string[] = [];
  for (const [key, label] of [
    ["strategy", "전략"],
    ["policy", "지금 정책"],
  ] as const) {
    const side = period[key] as Record<string, unknown> | null | undefined;
    if (side === null || side === undefined) {
      lines.push(`${title} ${label}: 성적 없음`);
      continue;
    }
    lines.push(
      `${title} ${label}: ${returnLine(side.total_return as ReturnFigure)} · 조정 샤프 ${formatNumber(side.adjusted_sharpe as Num)}`,
    );
  }
  return lines;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function rewardLine(item: AttemptItem): string | null {
  // 운용 시도의 보상(효용). 수익률 칸이 아니라 자세히에 따로 보인다.
  if (item.kind !== "allocation" || item.validation === null || item.validation === undefined) {
    return null;
  }
  const v = item.validation;
  const raw = v.reward as UtilityFigure | undefined;
  return raw === undefined ? null : utilityLine({ start: v.start as string, end: v.end as string, ...raw });
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function itemReturn(item: AttemptItem): string {
  const v = item.validation;
  if (v === null || v === undefined || item.kind === "allocation") {
    return "—";
  }
  if (item.kind === "strategy") {
    return returnLine((v.strategy as Record<string, unknown> | undefined)?.total_return as ReturnFigure | undefined);
  }
  return returnLine(v.total_return as ReturnFigure | undefined);
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function holdoutLabel(seen: boolean | null | undefined, item?: AttemptItem): string {
  // 운용·전략 시도는 홀드아웃을 열지 않는다. 빌려 온 예측이 본 것인지를 적는다.
  const borrowed = (item?.kind === "allocation" || item?.kind === "strategy") && item.model ? predictionNumbers(item.model) : [];
  const who = borrowed.length > 0 ? `예측 ${borrowed.join("·")}번이 ` : "";
  if (seen === true) {
    return `${who}최종 시험 구간을 본 적 있음`;
  }
  if (seen === false) {
    return `${who}최종 시험 구간을 본 적 없음`;
  }
  return `${who}최종 시험 구간을 본 적이 있는지 모름`;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export type AttemptSortColumn = "number" | "kind" | "model" | "created_at" | "status" | "score" | "return" | "holdout";

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export interface AttemptSort<Column extends string = AttemptSortColumn> {
  column: Column;
  direction: "ascending" | "descending";
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function nextAttemptSort<Column extends string>(current: AttemptSort<Column> | null, column: Column): AttemptSort<Column> | null {
  if (current === null || current.column !== column) {
    return { column, direction: "ascending" };
  }
  return current.direction === "ascending" ? { column, direction: "descending" } : null;
}

function shownReturn(figure: ReturnFigure | null | undefined): number | null {
  // returnLine이 숫자를 보이는 때만 값을 준다. 숨긴 숫자로 차례를 정하지 않기 위해서다.
  if (figure === null || figure === undefined) {
    return null;
  }
  const own = toNumber(figure.value !== undefined ? figure.value : figure.mean);
  if (own === null || !figure.start || !figure.end || figure.benchmark === null || figure.benchmark === undefined) {
    return null;
  }
  return own;
}

function scoreKey(item: AttemptItem, v: Record<string, unknown>): number | null {
  if (item.kind === "allocation") {
    const raw = v.net_return as ReturnFigure | undefined;
    return raw === undefined ? null : shownReturn({ start: v.start as string, end: v.end as string, ...raw });
  }
  if (item.kind === "strategy") {
    return toNumber((v.strategy as Record<string, unknown> | undefined)?.adjusted_sharpe as Num);
  }
  return toNumber(v.adjusted_sharpe as Num);
}

function returnKey(item: AttemptItem, v: Record<string, unknown>): number | null {
  if (item.kind === "allocation") {
    return null;
  }
  if (item.kind === "strategy") {
    return shownReturn((v.strategy as Record<string, unknown> | undefined)?.total_return as ReturnFigure | undefined);
  }
  return shownReturn(v.total_return as ReturnFigure | undefined);
}

function textKey(text: string): string | null {
  return text === "" || text === "—" ? null : text;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function attemptSortKey(item: AttemptItem, column: AttemptSortColumn): number | string | null {
  // 값이 없으면 null. 칸에 숫자나 글이 보이지 않는 때와 같다.
  const broken = item.status === "broken";
  const v = item.validation;
  switch (column) {
    case "number":
      return Number.isFinite(item.number) ? item.number : null;
    case "created_at": {
      const time = typeof item.created_at === "string" ? Date.parse(item.created_at) : Number.NaN;
      return Number.isFinite(time) ? time : null;
    }
    case "score":
    case "return":
      if (broken || item.status === "failed" || v === null || v === undefined) {
        return null;
      }
      return column === "score" ? scoreKey(item, v) : returnKey(item, v);
    case "kind":
      return textKey(kindLabel(item.kind));
    case "model":
      return broken ? null : textKey(modelLabel(item));
    case "status":
      return textKey(statusLabel(item.status));
    case "holdout":
      return broken ? null : textKey(holdoutLabel(item.holdout_seen, item));
  }
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function sortAttempts(items: AttemptItem[], sort: AttemptSort | null): AttemptItem[] {
  // 값이 없는 시도는 방향과 상관없이 맨 아래, 같은 값끼리는 번호가 작은 것부터.
  if (sort === null) {
    return items;
  }
  const sign = sort.direction === "ascending" ? 1 : -1;
  const keyed = items.map((item) => ({ item, key: attemptSortKey(item, sort.column) }));
  keyed.sort((a, b) => {
    if (a.key === null || b.key === null) {
      if (a.key !== b.key) {
        return a.key === null ? 1 : -1;
      }
    } else {
      const order = typeof a.key === "number" && typeof b.key === "number" ? a.key - b.key : String(a.key).localeCompare(String(b.key), "ko");
      if (order !== 0) {
        return sign * order;
      }
    }
    return a.item.number - b.item.number;
  });
  return keyed.map((entry) => entry.item);
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function holdoutDetail(holdout: HoldoutInfo | null | undefined, item?: AttemptItem): string[] {
  if (holdout === null || holdout === undefined) {
    return [holdoutLabel(null, item)];
  }
  const lines = [holdoutLabel(holdout.seen, item)];
  const evaluated = readableItems<NonNullable<HoldoutInfo["evaluated"]>[number]>(holdout.evaluated);
  for (const item of evaluated.items) {
    // 평가한 홀드아웃: 기간, 비용, KOSPI 값이 없는 까닭, KOSPI와 견준 information_ratio를 함께.
    const passed = item.passed === true ? "통과" : item.passed === false ? "통과 못 함" : "결과 모름";
    const period = item.start && item.end ? `${item.start}~${item.end}` : "기간 모름";
    const ratio = toNumber(item.metrics?.information_ratio as Num);
    const kospi =
      toNumber(item.benchmark?.value) !== null
        ? `같은 기간 KOSPI ${formatRate(item.benchmark?.value)}`
        : `KOSPI 수익률 모름${item.benchmark?.why ? `(${benchmarkWhy(item.benchmark.why)})` : ""}`;
    lines.push(
      `${item.quarter ?? "?"} 분기에 평가함: ${passed} (${period}, ${costsLabel(item.after_costs)}) · ${kospi} · KOSPI와 견준 정보 비율 ${ratio === null ? "—" : formatNumber(ratio)}`,
    );
  }
  if (evaluated.skipped > 0) {
    lines.push(`읽지 못한 평가 항목 ${evaluated.skipped}개(건너뜀)`);
  }
  if ((holdout.incomplete_count ?? 0) > 0) {
    lines.push(`끝나지 않거나 실패한 평가 ${holdout.incomplete_count}번`);
  }
  if ((holdout.ledger_broken_count ?? 0) > 0) {
    lines.push(`장부에서 읽지 못한 파일 ${holdout.ledger_broken_count}개`);
  }
  return lines;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function multipleTestingLine(detail: AttemptDetail): string {
  const m = detail.multiple_testing;
  if (m === null || m === undefined) {
    return "시도 횟수를 반영한 값이 없다.";
  }
  if (m.allocation_count !== undefined) {
    const pick = (value: unknown): Num | undefined =>
      typeof value === "number" || typeof value === "string" ? value : (value as { deflated?: Num } | undefined)?.deflated;
    const reward = pick(m.reward);
    const net = pick(m.net_return);
    const count = toNumber(m.allocation_count as Num);
    const head = count === null ? "운용 시도 수(모름)를 반영해 깎은 하루 평균" : `운용 시도 ${count}번을 반영해 깎은 하루 평균`;
    const v = detail.validation;
    const start = typeof v?.start === "string" ? v.start : null;
    const end = typeof v?.end === "string" ? v.end : null;
    if (start === null || end === null) {
      // 기간을 모르면 수익률을 보이지 않는다.
      return `${head}: 기간을 몰라 보이지 않음`;
    }
    return `${head}(${start}~${end}): 비용과 무위험 수익률을 뺀 수익률 ${formatRate(net, 3)}, 보상(효용) ${formatNumber(reward, 5)}`;
  }
  const broken = toNumber(m.broken_count as Num) ?? 0;
  const tail = broken > 0 ? ` · 깨진 기록 ${broken}개는 시도 수에만 듦` : "";
  if (toNumber(m.chance_threshold as Num) === null) {
    return `시도 ${String(m.trial_count ?? "?")}번 중 고름. 우연의 기준을 잴 수 없어 넘었는지 모름${tail}`;
  }
  const passes = m.passes === true ? "넘음" : m.passes === false ? "못 넘음" : "넘었는지 모름";
  return `시도 ${String(m.trial_count ?? "?")}번 중 고름. 우연의 기준(조정 샤프) ${formatNumber(m.chance_threshold as Num)}을 ${passes}${tail}`;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export interface FoldRow {
  period: string;
  result: string;
  extra: string;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function foldRows(detail: AttemptDetail): FoldRow[] {
  // 항목이 객체가 아니면 건너뛴다(그 수는 readableItems(detail.folds).skipped로 알린다).
  return readableItems<Record<string, unknown>>(detail.folds).items.map((fold) => {
    if (fold.test !== undefined || fold.training !== undefined) {
      const span = (key: string) => {
        const period = fold[key] as { start?: string; end?: string } | undefined;
        return period ? `${period.start ?? "?"}~${period.end ?? "?"}` : "?";
      };
      const rewards = fold.rewards as Record<string, unknown> | undefined;
      return {
        period: `학습 ${span("training")} · 검증 ${span("validation")} · 시험 ${span("test")}`,
        result: rewards
          ? Object.entries(rewards)
              .map(([name, value]) => `${ruleLabel(name)}: ${figureLines(value).join(" / ")}`)
              .join(" | ")
          : "—",
        extra: `시험 기간(${span("test")})의 하루 평균`,
      };
    }
    const day = (key: string): string => (typeof fold[key] === "string" ? (fold[key] as string) : "?");
    const period = `학습 ${day("training_start")}~${day("training_end")} · 검증 ${day("validation_start")}~${day("validation_end")}`;
    return {
      period,
      result: returnLine(fold.total_return as ReturnFigure | undefined),
      extra: `순위 상관 ${formatNumber(fold.rank_correlation as Num, 3)}, 오차 비율 ${formatNumber(fold.error_ratio as Num, 3)}`,
    };
  });
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
const REFERENCE_NAMES: Record<string, string> = {
  kospi: "KOSPI 지수",
  equal_weight: "같은 비중 바구니",
  low_volatility: "낮은 변동성 바구니",
};

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export interface ReferenceRow {
  text: string;
  // 접어 둔 지표.
  more: string[];
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function referenceRows(references: unknown): ReferenceRow[] {
  // 견줄 기준의 지표(metrics 안과 겉)는 그 묶음의 기간과 비용 표시 곁에서만 보인다. 기간을 모르면 지표를 보이지 않는다.
  if (references === null || typeof references !== "object") {
    return [];
  }
  return Object.entries(references as Record<string, unknown>).map(([name, value]) => {
    if (value === null || typeof value !== "object") {
      return { text: `${REFERENCE_NAMES[name] ?? ruleLabel(name)}: —`, more: [] };
    }
    const record = value as Record<string, unknown>;
    if (record.reward !== undefined || record.net_return !== undefined || record.unit !== undefined) {
      // 운용 시도의 baselines: 이은 시험 기간 전체의 하루 평균.
      return { text: `${ruleLabel(name)}: ${figureLines(record).join(" / ")}`, more: [] };
    }
    const label = REFERENCE_NAMES[name] ?? name;
    if (typeof record.start !== "string" || typeof record.end !== "string") {
      return { text: `${label}: 기간을 몰라 지표를 보이지 않음`, more: [] };
    }
    // kospi는 지수라서 비용과 배당이 없다. 비용 표시는 한 번만 적고, 자기 자신과 견주는 "같은 기간 KOSPI"는 쓰지 않는다.
    const index = name === "kospi";
    const costs = index ? "비용 없음(지수라 비용과 배당이 없다)" : costsLabel(record.after_costs as boolean | undefined);
    let total = "";
    if (record.total_return !== undefined) {
      const figure = record.total_return as ReturnFigure;
      total = index
        ? ` 수익률 ${formatRate(figure?.value !== undefined ? figure.value : figure?.mean)}`
        : ` 수익률 ${returnLine(figure, costs).replace(` (${record.start}~${record.end}, ${costs})`, "")}`;
    }
    const outer = Object.fromEntries(
      Object.entries(record).filter(([key]) => !["start", "end", "after_costs", "total_return", "metrics", "benchmark"].includes(key)),
    );
    const own = metricGroups(outer);
    const inner = metricGroups(record.metrics);
    const main = [...own.main, ...inner.main];
    return {
      text: `${label} (${record.start}~${record.end}, ${costs}):${total}${main.length ? `${total ? " ·" : ""} ${main.join(", ")}` : ""}`,
      more: [...own.more, ...inner.more],
    };
  });
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function referenceLines(references: unknown): string[] {
  // 견줄 기준마다 먼저 보이는 한 줄.
  return referenceRows(references).map((row) => row.text);
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export type AllocationState = "used" | "unused" | "unknown" | "configured_only";

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export const EARLY_DATA_WARNING = "2020년 앞의 자료를 썼다(<start>부터). 다른 시도와 성적을 견줄 수 없고 매매에 쓰지 않는다.";

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export const SURVIVORS_WARNING = "상장폐지된 종목이 빠져 있어 성적이 실제보다 좋게 보일 수 있다.";

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export const EARLY_DATA_UNREADABLE =
  "2020년 앞의 자료를 썼다는 표시가 있지만 모양이 틀려 읽지 못했다. 다른 시도와 성적을 견줄 수 있는지 모르니 매매에 쓰는 모델로 고르지 않는다.";

const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

function isIsoDay(value: unknown): value is string {
  return typeof value === "string" && ISO_DAY.test(value) && !Number.isNaN(Date.parse(`${value}T00:00:00Z`));
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function earlyDataLines(item: AttemptItem | null | undefined): string[] {
  // 키가 없거나 null이면 표시가 없다(옛 엔진도 이렇다). 깨진 기록은 항목을 읽지 못했으므로 보이지 않는다.
  if (item === null || item === undefined || item.status === "broken") {
    return [];
  }
  const early: unknown = (item as { early_data?: unknown }).early_data;
  if (early === null || early === undefined) {
    return [];
  }
  if (typeof early !== "object" || Array.isArray(early)) {
    return [EARLY_DATA_UNREADABLE];
  }
  const mark = early as Record<string, unknown>;
  const count = mark.delisted_count;
  const readable =
    isIsoDay(mark.start) &&
    isIsoDay(mark.backfill_first_day) &&
    typeof mark.survivors_only === "boolean" &&
    typeof mark.accepted_survivors_only === "boolean" &&
    typeof count === "number" &&
    Number.isInteger(count) &&
    count >= 0;
  if (!readable) {
    return [EARLY_DATA_UNREADABLE];
  }
  const lines = [EARLY_DATA_WARNING.replace("<start>", mark.start as string)];
  if (mark.survivors_only === true) {
    lines.push(SURVIVORS_WARNING);
  }
  return lines;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export interface CurrentView {
  prediction: string;
  predictionWhy: string | null;
  allocation: string;
  allocationWhy: string | null;
  allocationDeployment: { month: string; trainingEnd: string; changedAt: string } | null;
  allocationState: AllocationState;
  // 지금 쓰는 예측·운용 시도의 옛 자료 경고(earlyDataLines). 없으면 빈 목록.
  predictionEarly: string[];
  allocationEarly: string[];
  // 설정한 운용 시도 번호를 모르면(엔진에 ROBOFRAMEWORK_ALLOCATION_TRIAL이 없음) 그 말.
  configuredNote: string | null;
  day: string | null;
  mismatch: string | null;
  note: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function chosenWhy(chosenBy: string | null | undefined, rankingQuarter: string | null | undefined): string | null {
  // 고른 까닭은 엔진의 영어 글(why)이 아니라 chosen_by와 ranking_quarter로 만든다.
  if (chosenBy === "ranking") {
    return rankingQuarter ? `${rankingQuarter} 분기 순위 1위` : "분기 순위 1위";
  }
  if (chosenBy === "user") {
    return "사용자가 고름";
  }
  if (chosenBy === "policy") {
    return "다시 배운 정책에 맞춰 고정된 예측 모델";
  }
  return chosenBy ? `고른 까닭: ${chosenBy}` : null;
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function targetsReason(reason: string | null | undefined): string | null {
  // 엔진이 영어로 주는 목표 파일의 까닭을 우리말로. 모르는 글은 그대로 둔다.
  if (!reason) {
    return null;
  }
  if (reason === "the targets folder is not known") {
    return "목표 폴더를 모른다(엔진에 목표 폴더 설정이 없다).";
  }
  const none = /^no targets file in (.+)$/.exec(reason);
  if (none) {
    return `목표 파일이 아직 없다(${none[1]}).`;
  }
  // 경로에 빈칸이 있을 수 있다. 파일 이름(.json)까지를 경로로 본다.
  const broken = /^cannot read (.+?\.json): (.+)$/.exec(reason) ?? /^cannot read (.+?): (.+)$/.exec(reason);
  if (broken) {
    return `목표 파일을 읽지 못했다(${broken[1]}): ${broken[2]}`;
  }
  return engineText(reason);
}

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function currentView(current: CurrentModels): CurrentView {
  const prediction = current.prediction;
  const allocation = current.allocation;
  const isDeployed = allocation?.source === "deployed";
  const deployment = isDeployed ? allocation.deployed : null;
  const changedAt = typeof deployment?.changed_at === "string" ? formatKst(deployment.changed_at) : "—";
  const hasFile = isDeployed || Boolean(current.targets_day) || prediction !== null && prediction !== undefined;
  const predictionText =
    prediction === null || prediction === undefined
      ? "모름"
      : `예측 ${prediction.number ?? "?"}번${prediction.attempt && prediction.attempt.status !== "broken" ? ` · ${modelLabel(prediction.attempt)}` : prediction.attempt?.status === "broken" ? " · 기록이 깨짐" : ""}`;
  const allocationNumber = allocation ? (toNumber(allocation.trial as Num) ?? allocation.attempt?.number ?? null) : null;
  const configured = toNumber(current.configured_allocation);
  let allocationState: AllocationState;
  let allocationText: string;
  if (!hasFile) {
    allocationState = "unknown";
    allocationText = "모름(목표 파일이 없다)";
  } else if (allocation !== null && allocation !== undefined) {
    allocationState = "used";
    allocationText = `운용 ${String(allocationNumber ?? "?")}번${allocation.attempt && allocation.attempt.status !== "broken" ? ` · ${modelLabel(allocation.attempt)}` : allocation.attempt?.status === "broken" ? " · 기록이 깨짐" : ""}`;
  } else if (configured !== null) {
    allocationState = "configured_only";
    allocationText = `설정에만 있음(매매 서비스 설정은 운용 ${configured}번인데 목표 파일에는 운용이 없다)`;
  } else {
    allocationState = "unused";
    allocationText = "쓰지 않음(목표 파일에 운용이 없다. 엔진이 운용 시도 기록 폴더를 모르면 있어도 읽지 않는다)";
  }
  let mismatch: string | null = null;
  if (current.allocation_mismatch === true) {
    if (isDeployed) {
      mismatch = "다시 배운 정책과 운용 시도 번호가 함께 설정됨";
    } else if (allocationState === "configured_only") {
      mismatch = `매매 서비스 설정의 운용 시도(${configured}번)가 목표 파일에 없다. 설정을 바꾼 뒤 새 목표 파일이 아직 없거나, 엔진이 운용 시도 기록 폴더를 몰라 읽지 못했다. 다음 매매는 목표 파일의 것을 쓴다.`;
    } else {
      mismatch = `매매 서비스 설정의 운용 시도(${configured ?? "없음"}번)와 목표 파일의 운용 시도(${String(allocationNumber ?? "없음")}번)가 다르다. 설정을 바꾼 뒤 새 목표 파일이 아직 없다. 다음 매매는 목표 파일의 것을 쓴다.`;
    }
  }
  const configuredNote =
    allocationState === "used" && !isDeployed && configured === null
      ? "매매 서비스에 설정한 운용 시도 번호를 모른다(엔진에 ROBOFRAMEWORK_ALLOCATION_TRIAL이 없다). 설정과 목표 파일이 같은지 견주지 못했다."
      : null;
  return {
    prediction: predictionText,
    predictionWhy: prediction ? chosenWhy(prediction.chosen_by, prediction.ranking_quarter) : null,
    allocation: allocationText,
    allocationWhy: isDeployed ? "다시 배운 정책" : allocationState === "used" ? "매매 서비스 설정의 운용 시도" : null,
    allocationDeployment: isDeployed ? {
      month: typeof deployment?.month === "string" ? deployment.month.trim() || "모름" : "모름",
      trainingEnd: typeof deployment?.training_end === "string" ? deployment.training_end.trim() || "모름" : "모름",
      changedAt: changedAt === "—" ? "모름" : changedAt,
    } : null,
    allocationState,
    predictionEarly: earlyDataLines(prediction?.attempt),
    allocationEarly: earlyDataLines(allocation?.attempt),
    configuredNote,
    day: current.targets_day ? `${current.targets_day} 목표 파일(종가 ${current.close_day ?? "?"})` : null,
    mismatch,
    note: targetsReason(current.reason),
  };
}

const FAILURES: Record<string, string> = {
  shutting_down: "엔진이 꺼지는 중이다. 엔진을 다시 띄운 뒤 다시 읽는다.",
  not_configured:
    "실험 기록 폴더 설정이 없다. 엔진에 실험 기록 폴더(ROBOFRAMEWORK_JOURNAL_DIR)를 정하면 보인다. 운용 시도 번호(ROBOFRAMEWORK_ALLOCATION_TRIAL)가 양의 정수가 아니어도 이렇다.",
  attempt_not_found: "그 번호의 시도가 없다.",
  models_unreadable: "엔진이 기록 폴더를 읽지 못했다(없는 폴더이거나 권한이 없다).",
  models_failed: "엔진이 기록을 읽는 일이 결과 없이 끝났다. 엔진의 로그를 본다.",
  models_timeout: "엔진이 60초 안에 기록을 다 읽지 못했다. 기록이 많으면 오래 걸린다. 잠시 뒤 다시 읽는다.",
  bad_request: "요청이 틀렸다.",
  unreachable: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다.",
  timeout: "답이 오지 않았다. 기록이 많으면 오래 걸린다. 잠시 뒤 다시 읽는다.",
  unauthorized: "엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 다시 한다.",
  bad_response: "엔진의 답을 읽을 수 없다.",
};

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function modelFailure(code: string): string {
  return FAILURES[code] ?? `모델 기록을 읽지 못했다(${code}).`;
}
