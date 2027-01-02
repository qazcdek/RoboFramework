// 엔진 없이 모델 관리 화면을 보이는 예시 자료다. Experiments.md 5.7의 모양을 따른다. 파일을 쓰지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#44-예시-자료

import type {
  AttemptDetail,
  AttemptItem,
  AttemptList,
  CurrentModels,
  ModelKind,
  ModelResult,
  ModelSource,
  ReturnFigure,
} from "./contract.js";
import type { PortfolioAttempt } from "./portfolioModels.js";

const VALIDATION_START = "2023-01-02";
const VALIDATION_END = "2025-05-22";

function money(value: number, kospi: number, afterCosts: boolean): ReturnFigure {
  return {
    value,
    start: VALIDATION_START,
    end: VALIDATION_END,
    after_costs: afterCosts,
    benchmark: { name: "KOSPI", value: kospi },
  };
}

function experimentValidation(sharpe: number, net: number, gross: number, spread: number | null): Record<string, unknown> {
  return {
    start: VALIDATION_START,
    end: VALIDATION_END,
    adjusted_sharpe: sharpe,
    sample_count: 4,
    spread,
    total_return: money(net, 0.083, true),
    gross_return: money(gross, 0.083, false),
    annual_cost: 0.012,
  };
}

const PREDICTION: AttemptItem[] = [
  {
    number: 31,
    kind: "experiment",
    model: { architecture: "lightgbm", target: "return_5d", features: ["momentum_20", "volatility_20", "volume_ratio"], calibrated: true },
    created_at: "2026-12-20T02:00:00+00:00",
    finished_at: "2026-12-20T03:10:00+00:00",
    status: "succeeded",
    reason: "모멘텀과 변동성으로 5일 수익률 예측",
    proposed_by: "agent",
    quarter: "2026Q4",
    settings_id: "v5",
    error: null,
    validation: experimentValidation(0.41, 0.061, 0.094, 0.07),
    holdout_seen: true,
    // 2020년 앞의 자료(살아남은 종목뿐)를 알고 쓴 시도(Desktop.md 5.7의 옛 자료 경고).
    early_data: { start: "2016-01-04", backfill_first_day: "2016-01-04", survivors_only: true, accepted_survivors_only: true, delisted_count: 0 },
  },
  {
    number: 32,
    kind: "experiment",
    model: { architecture: "mlp", target: "return_5d", features: ["momentum_20"], calibrated: false },
    created_at: "2026-12-21T02:00:00+00:00",
    finished_at: "2026-12-21T02:05:00+00:00",
    status: "failed",
    reason: "작은 신경망",
    proposed_by: "agent",
    quarter: "2026Q4",
    settings_id: "v5",
    error: "ValueError: features has NaN on 2024-03-04",
    validation: null,
    holdout_seen: false,
  },
  {
    number: 33,
    kind: "experiment",
    model: {
      architecture: "lightgbm",
      target: "return_20d",
      features: ["momentum_20", "momentum_60", "volatility_20", "per", "pbr"],
      calibrated: true,
    },
    created_at: "2026-12-22T02:00:00+00:00",
    finished_at: "2026-12-22T04:20:00+00:00",
    status: "succeeded",
    reason: "20일 수익률과 가치 지표",
    proposed_by: "agent",
    quarter: "2026Q4",
    settings_id: "v5",
    error: null,
    validation: experimentValidation(0.63, 0.118, 0.152, 0.05),
    holdout_seen: false,
  },
  { number: 34, status: "broken", error: "JSONDecodeError: journal/0034/result.json" },
  {
    number: 35,
    kind: "combination",
    model: { members: [31, 33] },
    created_at: "2026-12-24T02:00:00+00:00",
    finished_at: null,
    status: "unfinished",
    reason: "31과 33을 합침",
    proposed_by: "agent",
    quarter: "2026Q4",
    settings_id: "v5",
    error: null,
    validation: null,
    holdout_seen: null,
  },
  {
    number: 36,
    kind: "strategy",
    model: { strategy: "market_wide", predictions: 33 },
    created_at: "2026-12-24T05:00:00+00:00",
    finished_at: "2026-12-24T05:40:00+00:00",
    status: "succeeded",
    reason: "예측 33번으로 시장 전체 전략",
    proposed_by: "agent",
    quarter: "2026Q4",
    settings_id: "v5",
    error: null,
    // 전략 시도: 한 기간의 전략과 지금 정책을 나란히(catalog의 _strategy_period).
    validation: {
      start: VALIDATION_START,
      end: VALIDATION_END,
      strategy: experimentValidation(0.52, 0.097, 0.131, 0.04),
      policy: experimentValidation(0.63, 0.118, 0.152, 0.05),
    },
    holdout_seen: false,
  },
];

// 운용 시도의 날마다 평균 순수익(비용과 무위험 수익률을 이미 뺌)과 보상(효용, 수익률 아님). Experiments.md 5.7의 모양.
function netReturn(mean: number, error: number, deflated: number | null, start: string, end: string): Record<string, unknown> {
  return {
    mean,
    error,
    deflated,
    unit: "return",
    per: "day",
    start,
    end,
    after_costs: true,
    benchmark: { name: "risk_free", already_subtracted: true },
  };
}

function utility(mean: number, error: number, deflated: number | null, start: string, end: string): Record<string, unknown> {
  return { mean, error, deflated, unit: "utility", per: "day", start, end };
}

function allocationValidation(mean: number, error: number, deflated: number): Record<string, unknown> {
  return {
    start: VALIDATION_START,
    end: VALIDATION_END,
    day_count: 580,
    reward: utility(mean * 0.6, error, deflated * 0.6, VALIDATION_START, VALIDATION_END),
    net_return: netReturn(mean, error, deflated, VALIDATION_START, VALIDATION_END),
    allocation_count: 4,
  };
}

const ALLOCATION: AttemptItem[] = [
  {
    number: 2,
    kind: "allocation",
    model: { rule: "mean_variance", rules_version: 2, predictions: 33 },
    created_at: "2026-12-23T05:00:00+00:00",
    finished_at: "2026-12-23T06:00:00+00:00",
    status: "succeeded",
    reason: "평균-분산 규칙",
    proposed_by: "user",
    quarter: "2026Q4",
    settings_id: "v5",
    error: null,
    validation: allocationValidation(0.00021, 0.00011, 0.00009),
    holdout_seen: false,
  },
  {
    number: 3,
    kind: "allocation",
    model: { rule: "grpo", rules_version: 2, predictions: 33 },
    created_at: "2026-12-23T07:00:00+00:00",
    finished_at: "2026-12-23T09:30:00+00:00",
    status: "succeeded",
    reason: "GRPO 운용",
    proposed_by: "user",
    quarter: "2026Q4",
    settings_id: "v5",
    error: null,
    validation: allocationValidation(0.00034, 0.00012, 0.00018),
    holdout_seen: false,
  },
  {
    number: 4,
    kind: "allocation",
    model: { rule: "grpo", rules_version: 2, predictions: 31 },
    created_at: "2026-12-24T07:00:00+00:00",
    finished_at: "2026-12-24T07:02:00+00:00",
    status: "failed",
    reason: "GRPO, 예측 31",
    proposed_by: "user",
    quarter: "2026Q4",
    settings_id: "v5",
    error: "RuntimeError: CUDA out of memory",
    validation: null,
    holdout_seen: null,
  },
];

function folds(item: AttemptItem): Array<Record<string, unknown>> {
  if (item.kind === "allocation") {
    return [
      {
        number: 1,
        training: { start: "2016-01-04", end: "2022-12-29" },
        validation: { start: "2023-01-02", end: "2023-12-28" },
        test: { start: "2024-01-02", end: "2025-05-22" },
        rewards: Object.fromEntries(
          (
            [
              ["grpo", 0.00031],
              ["equal_weight", 0.00012],
              ["mean_variance", 0.0002],
            ] as const
          ).map(([name, mean]) => [
            name,
            {
              reward: utility(mean * 0.6, 0.0001, null, "2024-01-02", "2025-05-22"),
              net_return: netReturn(mean, 0.0001, null, "2024-01-02", "2025-05-22"),
            },
          ]),
        ),
      },
    ];
  }
  const base = Number((item.validation as { total_return?: { value?: number } } | null)?.total_return?.value ?? 0);
  return [
    ["2016-01-04", "2022-12-29", "2023-01-02", "2023-09-27"],
    ["2016-01-04", "2023-09-27", "2023-10-04", "2024-07-24"],
    ["2016-01-04", "2024-07-24", "2024-07-25", "2025-05-22"],
  ].map(([trainStart, trainEnd, start, end], i) => ({
    training_start: trainStart,
    training_end: trainEnd,
    validation_start: start,
    validation_end: end,
    total_return: { value: base / 3 + (i - 1) * 0.01, start, end, after_costs: true, benchmark: { name: "KOSPI", value: 0.02 + i * 0.01 } },
    rank_correlation: 0.04 + i * 0.01,
    error_ratio: 0.97 - i * 0.01,
  }));
}

function detail(item: AttemptItem, list: AttemptItem[]): AttemptDetail {
  if (item.status === "broken") {
    return { ...item };
  }
  const prediction = item.kind !== "allocation";
  return {
    ...item,
    experiment: { ...(item.model ?? {}) },
    parent: null,
    seconds: 3600,
    whole: prediction ? item.validation ?? null : null,
    folds: item.status === "succeeded" ? folds(item) : [],
    references: prediction
      ? {
          // catalog의 _references: 견줄 기준의 지표(metrics)에 기간, 비용, 수익률 모양을 붙인 것.
          // 실제 기록처럼 최대 낙폭은 크기(양수)로 온다. 화면이 빼기로 쓴다.
          kospi: { metrics: { sharpe: 0.38, max_drawdown: 0.21, annual_return: 0.034, turnover: 0, excess_correlation: null }, start: VALIDATION_START, end: VALIDATION_END, after_costs: false, total_return: money(0.083, 0.083, false) },
          equal_weight: { metrics: { sharpe: 0.31, max_drawdown: 0.24, annual_return: 0.021, average_cash_ratio: 0.02, turnover: 0.35, blocked_buy_count: 4, blocked_sell_count: 1, excess_correlation: -0.12 }, start: VALIDATION_START, end: VALIDATION_END, after_costs: true, total_return: money(0.052, 0.083, true) },
          low_volatility: { metrics: { sharpe: 0.44, max_drawdown: -0.15, annual_return: 0.029 }, start: VALIDATION_START, end: VALIDATION_END, after_costs: true, total_return: money(0.071, 0.083, true) },
        }
      : {
          equal_weight: {
            reward: utility(0.00007, 0.0001, null, "2024-01-02", "2025-05-22"),
            net_return: netReturn(0.00012, 0.0001, null, "2024-01-02", "2025-05-22"),
          },
          mean_variance: {
            reward: utility(0.00012, 0.0001, null, "2024-01-02", "2025-05-22"),
            net_return: netReturn(0.0002, 0.0001, null, "2024-01-02", "2025-05-22"),
          },
        },
    multiple_testing: prediction
      ? item.kind === "strategy"
        ? { trial_count: list.length, chance_threshold: null, passes: null, broken_count: 1 }
        : { trial_count: list.length, chance_threshold: 0.48, passes: Number((item.validation as { adjusted_sharpe?: number } | null)?.adjusted_sharpe ?? 0) > 0.48, broken_count: 1 }
      : {
          allocation_count: list.length,
          reward: (item.validation as { reward?: { deflated?: number } } | null)?.reward?.deflated ?? null,
          net_return: (item.validation as { net_return?: { deflated?: number } } | null)?.net_return?.deflated ?? null,
        },
    holdout:
      item.holdout_seen === true
        ? {
            seen: true,
            evaluated: [
              {
                quarter: "2026Q3",
                started_at: "2026-10-02T01:00:00+00:00",
                passed: false,
                start: "2025-05-23",
                end: "2026-09-30",
                after_costs: true,
                benchmark: {
                  name: "KOSPI",
                  value: null,
                  why: "the ledger does not keep the KOSPI return of the holdout period; information_ratio in the metrics is measured against KOSPI",
                },
                metrics: { annual_return: 0.023, cagr: 0.022, sharpe: 0.21, information_ratio: -0.12, turnover: 0.4, fitness: null, max_drawdown: -0.09, margin_bps: null, average_holdings: 18, average_cash_ratio: 0.04, max_weight: 0.08 },
              },
            ],
            incomplete_count: 0,
            ledger_broken_count: 0,
          }
        : { seen: item.holdout_seen ?? null, evaluated: [], incomplete_count: 0, ledger_broken_count: 0 },
  };
}

const LOW_VOL = { strategy: "low_volatility", parameters: { slots: "20" }, settings: { rebalance: "band", speed: "1" } };

const PORTFOLIOS: PortfolioAttempt[] = [
  {
    number: null, id: "1".repeat(64), name: "low_vol", status: "passed", qualification: "provisional",
    model: { ...LOW_VOL, rules_version: 2, provisional: "1층 미합격" }, is_current: true,
    gates: { confirmation: true, stress: true, failed_conditions: [] },
    links: { prediction_experiment_id: "a".repeat(64), allocation_trials: [3], in_use: true },
    choice: { strategy: LOW_VOL.strategy, parameters: LOW_VOL.parameters },
    resolved: LOW_VOL, existing_names: ["market"], chosen_on: "2026-12-20", criteria_version: 2, weight: "0.5",
  },
  {
    number: null, id: "2".repeat(64), name: "market", status: "initial", qualification: "initial", is_current: true,
    model: { strategy: "market_wide", rules_version: 2 },
    resolved: { strategy: "market_wide", parameters: {}, settings: {} },
    links: { allocation_trials: [1, 3], in_use: true },
  },
  { number: null, id: "3".repeat(64), status: "broken", error: "JSONDecodeError" },
];

const CURRENT: CurrentModels = {
  portfolio: {
    number: null, source: "allocation_trial", allocation_trial: 3, rules_version: 2, count: 2,
    strategies: [
      { id: PORTFOLIOS[0].id, name: "low_vol", strategy: "low_volatility", qualification: "provisional", weight: "0.5" },
      { id: PORTFOLIOS[1].id, name: "market", strategy: "market_wide", qualification: "initial", weight: "0.5" },
    ],
  },
  targets_day: "2026-12-28",
  close_day: "2026-12-24",
  created_at: "2026-12-27T22:31:04+00:00",
  reason: null,
  prediction: {
    number: 33,
    experiment_id: "2026Q4-033",
    chosen_by: "ranking",
    ranking_quarter: "2026Q4",
    // 엔진은 영어로 준다. 화면은 chosen_by와 ranking_quarter로 우리말 까닭을 만든다.
    why: "the first of the ranking in 2026Q4",
    attempt: PREDICTION.find((item) => item.number === 33) ?? null,
  },
  allocation: {
    trial: 3,
    rule: "grpo",
    fold: 1,
    fingerprint: "sha256:3f1c…",
    learned_on: { attempt: 33, experiment_id: "2026Q4-033", settings_id: "v5" },
    roll_start: "2026-10-01",
    why: "the allocation attempt set for the trading service",
    attempt: ALLOCATION.find((item) => item.number === 3) ?? null,
  },
  configured_allocation: 3,
  allocation_mismatch: false,
};

// @doc: knowledge/semantic/design/Desktop.md#44-예시-자료
export function sampleModels(): ModelSource {
  const listOf = (kind: ModelKind): AttemptItem[] => (kind === "allocation" ? ALLOCATION : PREDICTION);
  return {
    async loadCurrentModels(): Promise<ModelResult<CurrentModels>> {
      return { data: structuredClone(CURRENT), failure: null };
    },
    async listAttempts(kind: ModelKind): Promise<ModelResult<AttemptList>> {
      const attempts = listOf(kind);
      return {
        data: {
          kind,
          attempt_count: attempts.length,
          broken_count: attempts.filter((item) => item.status === "broken").length,
          attempts: structuredClone(attempts),
        },
        failure: null,
      };
    },
    async showAttempt(kind: ModelKind, number: number): Promise<ModelResult<AttemptDetail>> {
      const list = listOf(kind);
      const item = list.find((entry) => entry.number === number);
      if (item === undefined) {
        return { data: null, failure: { code: "attempt_not_found", message: `no ${kind} attempt ${number}` } };
      }
      return { data: detail(item, list), failure: null };
    },
    async listPortfolios() {
      return {
        data: { kind: "portfolio", attempt_count: PORTFOLIOS.length, broken_count: 1, unreadable: [], attempts: structuredClone(PORTFOLIOS) },
        failure: null,
      };
    },
    async showPortfolio(id) {
      const item = PORTFOLIOS.find((entry) => entry.id === id);
      return item
        ? { data: structuredClone(item), failure: null }
        : { data: null, failure: { code: "attempt_not_found", message: "no portfolio with that id" } };
    },
  };
}
