// 실제 `python -m roboframework.experiments catalog list|show|current` 출력을 본뜬 자료(catalog.py의 모양 그대로).
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import type { AttemptDetail, AttemptList, CurrentModels } from "../../../../src/desktop/main/contract";

function money(value: number, after_costs: boolean) {
  return { value, start: "2025-01-02", end: "2025-12-30", after_costs, benchmark: { name: "KOSPI", value: 0.08 } };
}

function period(sharpe: number) {
  return {
    start: "2025-01-02",
    end: "2025-12-30",
    adjusted_sharpe: sharpe,
    sample_count: 48,
    spread: 0.03,
    total_return: money(0.12, true),
    gross_return: money(0.15, false),
    annual_cost: 0.02,
  };
}

const HOLDOUT_WHY = "the ledger does not keep the KOSPI return of the holdout period; information_ratio in the metrics is measured against KOSPI";

export const EXPERIMENT_ENTRY = {
  number: 1,
  kind: "experiment",
  model: { architecture: "lightgbm", target: "return_5d", features: ["momentum_20", "volatility_20"], calibrated: false },
  created_at: "2026-12-20T03:00:00+00:00",
  finished_at: "2026-12-20T03:00:00+00:00",
  status: "succeeded",
  reason: "시도 1",
  proposed_by: "user",
  quarter: "2026Q4",
  settings_id: "v5",
  error: null,
  validation: period(0.6),
  holdout_seen: true,
};

export const STRATEGY_ENTRY = {
  ...EXPERIMENT_ENTRY,
  number: 3,
  kind: "strategy",
  model: { strategy: "market_wide", predictions: 1 },
  validation: { start: "2025-01-02", end: "2025-12-30", strategy: period(0.5), policy: period(0.6) },
  holdout_seen: false,
};

export const PREDICTION_LIST: AttemptList = {
  kind: "prediction",
  attempt_count: 3,
  broken_count: 1,
  attempts: [EXPERIMENT_ENTRY, { number: 2, status: "broken", error: "JSONDecodeError: Expecting value: line 1 column 1 (char 0)" }, STRATEGY_ENTRY],
};

export const EXPERIMENT_DETAIL: AttemptDetail = {
  ...EXPERIMENT_ENTRY,
  experiment: {},
  parent: null,
  seconds: 1.0,
  whole: period(0.6),
  folds: [
    {
      training_start: "2023-01-02",
      training_end: "2024-06-28",
      validation_start: "2024-12-02",
      validation_end: "2025-12-30",
      total_return: { value: 0.1, start: "2024-12-02", end: "2025-12-30", after_costs: true, benchmark: { name: "KOSPI", value: 0.07 } },
      rank_correlation: 0.03,
      error_ratio: 0.98,
    },
  ],
  references: {
    kospi: { total_return: money(0.08, false), metrics: { sharpe: 0.5 }, start: "2025-01-02", end: "2025-12-30", after_costs: false },
    equal_weight: { total_return: money(0.1, true), metrics: { sharpe: 0.4, max_drawdown: -0.2 }, start: "2025-01-02", end: "2025-12-30", after_costs: true },
  },
  multiple_testing: { trial_count: 3, chance_threshold: 0.45, passes: true, broken_count: 1 },
  holdout: {
    seen: true,
    evaluated: [
      {
        quarter: "2026Q4",
        started_at: "2026-12-20T03:00:00+00:00",
        passed: true,
        start: "2025-11-15",
        end: "2026-11-14",
        after_costs: true,
        benchmark: { name: "KOSPI", value: null, why: HOLDOUT_WHY },
        metrics: { annual_return: 0.1, cagr: 0.1, sharpe: 1.0, information_ratio: 0.5, turnover: 0.2, fitness: null, max_drawdown: -0.1, margin_bps: null, average_holdings: 10.0, average_cash_ratio: 0.05, max_weight: 0.1 },
      },
    ],
    incomplete_count: 0,
    ledger_broken_count: 0,
  },
};

export const STRATEGY_DETAIL: AttemptDetail = {
  ...STRATEGY_ENTRY,
  experiment: {},
  parent: null,
  seconds: 1.0,
  whole: { start: "2024-01-02", end: "2025-12-30", strategy: period(0.4), policy: period(0.55) },
  folds: [],
  references: null,
  multiple_testing: { trial_count: 3, chance_threshold: null, passes: null, broken_count: 1 },
  holdout: { seen: false, evaluated: [], incomplete_count: 0, ledger_broken_count: 0 },
};

function utility(mean: number, error: number, deflated: number | null, start: string, end: string) {
  return { mean, error, deflated, unit: "utility", per: "day", start, end };
}

function net(mean: number, error: number, deflated: number | null, start: string, end: string) {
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

export const ALLOCATION_ENTRY = {
  number: 1,
  kind: "allocation",
  model: { rule: "equal_weight", rules_version: 2, predictions: 1 },
  created_at: "2026-12-20T03:00:00+00:00",
  finished_at: "2026-12-20T03:00:00+00:00",
  status: "succeeded",
  reason: "운용",
  proposed_by: "user",
  quarter: "2026Q4",
  settings_id: "v5",
  error: null,
  validation: {
    start: "2025-06-02",
    end: "2025-12-30",
    day_count: 140,
    reward: utility(0.0004, 0.0002, 0.00025, "2025-06-02", "2025-12-30"),
    net_return: net(0.0005, 0.0003, 0.0003, "2025-06-02", "2025-12-30"),
    allocation_count: 1,
  },
  holdout_seen: true,
};

export const ALLOCATION_DETAIL: AttemptDetail = {
  ...ALLOCATION_ENTRY,
  experiment: {},
  parent: null,
  seconds: 1.0,
  whole: null,
  folds: [
    {
      number: 1,
      training: null,
      validation: null,
      test: { start: "2025-06-02", end: "2025-09-30" },
      rewards: {
        grpo: {
          reward: utility(0.0003, 0.0002, null, "2025-06-02", "2025-09-30"),
          net_return: net(0.0004, 0.0002, null, "2025-06-02", "2025-09-30"),
        },
      },
    },
  ],
  references: {
    B_hold: {
      reward: utility(0.0001, 0.0001, null, "2025-06-02", "2025-12-30"),
      net_return: net(0.0002, 0.0001, null, "2025-06-02", "2025-12-30"),
    },
  },
  // 운용의 multiple_testing은 수(deflated 키 없음).
  multiple_testing: { allocation_count: 1, reward: 0.00025, net_return: 0.0003 },
  holdout: { seen: true, evaluated: [], incomplete_count: 0, ledger_broken_count: 0 },
};

export const CURRENT_WITH_ALLOCATION: CurrentModels = {
  targets_day: "2026-12-28",
  close_day: "2026-12-24",
  created_at: "2026-12-27T22:31:04+00:00",
  prediction: {
    number: 1,
    experiment_id: "e1",
    chosen_by: "ranking",
    ranking_quarter: "2026Q4",
    why: "the first of the ranking in 2026Q4",
    attempt: EXPERIMENT_ENTRY,
  },
  allocation: {
    trial: 1,
    rule: "grpo",
    fold: 1,
    fingerprint: "abc",
    learned_on: { attempt: 1, experiment_id: "e1", settings_id: "v5" },
    roll_start: "2026-10-01",
    why: "the allocation attempt set for the trading service",
    attempt: ALLOCATION_ENTRY,
  },
  configured_allocation: 1,
  allocation_mismatch: false,
  reason: null,
};

export const CURRENT_NO_FOLDER: CurrentModels = {
  targets_day: null,
  close_day: null,
  created_at: null,
  prediction: null,
  allocation: null,
  configured_allocation: null,
  allocation_mismatch: false,
  reason: "the targets folder is not known",
};
