// @doc: knowledge/semantic/design/Desktop.md#481-모델-후보-읽기
import type { ModelCandidatesSource } from "./contract.js";
import type { CandidateRow, ModelCandidates } from "./modelCandidates.js";

const confirmations = {
  used: 0, quarter_used: 0, quarter_left: 3, quarter_limit: 3, total_left: 10, total_limit: 10,
  chance_any_luck_passed: [0, 0] as [number, number],
};
const layer = { candidates: [], chosen_count: 0, unmeasured_count: 32, broken_count: 0 };
const empty: ModelCandidates = {
  created_at: "2026-12-28T03:00:00+00:00", quarter: "2026Q4", now: { paper: null, live: null },
  next: [], blocked: [], unreadable: [{ name: "allocation_trial", why: "not_given", count: null }],
  layers: {
    prediction: layer,
    portfolio: { ...layer, unmeasured_count: null },
    policy: { ...layer, unmeasured_count: 0, simple_rules: [] },
  },
  slots: {
    prediction_confirmations: { ...confirmations, chance_up_to_gate: 2 },
    portfolio_confirmations: { ...confirmations, chance_up_to_gate: 5 },
    locked_tests: { used: 0, quarter_used: 0, quarter_left: 3, quarter_limit: 3 },
  },
};

const gateNames = ["choosing", "confirmation", "stress", "locked_test", "cost"];
const note = "the value of selected candidates, so it is inflated";
const attempt34: CandidateRow = {
  name: "attempt 34", candidate_id: "sample-attempt-34", number: 34, proposed_by: "agent.model", stage: "confirmed",
  gates: gateNames.map((name, index) => ({ name, status: index < 3 ? "passed" : "not_yet", failed_conditions: [] })),
  next_gate: "locked_test", replacement: null,
  choosing: {
    value: { m: 1.31, sharpe: 0.8 }, trial_count: 34, note,
    period: { what: "the last trading days of the open period", first_day: "2022-06-01", last_day: "2024-07-08", day_count: 504 },
  },
};
const confirmed: ModelCandidates = {
  ...empty,
  next: [{
    layer: "prediction", action: "locked_test", name: "attempt 34", uses: "locked_tests", guide: null,
    commands: [
      "python -m roboframework.experiments holdout-prediction MODEL_34 --incumbent MODEL_33 --settings SETTINGS_FILE --data-dir DATA_DIR --journal-dir JOURNAL_DIR --confirmation-dir LAYER1_CONFIRMATION_DIR --portfolio-confirmation-dir LAYER2_CONFIRMATION_DIR --holdout-dir HOLDOUT_DIR --new-ledger",
    ],
    fill_in: {
      SETTINGS_FILE: "the research settings file", DATA_DIR: "the market data folder", JOURNAL_DIR: "the attempt journal folder",
      LAYER1_CONFIRMATION_DIR: "the layer 1 confirmation folder", LAYER2_CONFIRMATION_DIR: "the layer 2 confirmation folder",
      HOLDOUT_DIR: "the holdout ledger folder of all layers", MODEL_33: "the saved model folder of attempt 33",
      MODEL_34: "the saved model folder of attempt 34",
    },
  }],
  layers: { ...empty.layers, prediction: { ...layer, chosen_count: 1, candidates: [attempt34] } },
  slots: {
    ...empty.slots,
    prediction_confirmations: {
      ...confirmations, used: 1, quarter_used: 1, quarter_left: 2, total_left: 9, chance_up_to_gate: 2,
      chance_any_luck_passed: [0.021, 0.029],
    },
  },
};
const broken: ModelCandidates = {
  ...empty,
  unreadable: [{ name: "prediction_confirmations", why: "broken", count: null }, ...empty.unreadable],
  layers: { ...empty.layers, prediction: null },
  slots: { ...empty.slots, prediction_confirmations: null },
};

const initial = [
  { name: "size", strategy: "low_volatility", status: "initial" },
  { name: "top", strategy: "cost_aware_top_equal", status: "initial" },
  { name: "wide", strategy: "market_wide", status: "initial" },
];
const incumbent: CandidateRow = {
  name: "attempt 33", candidate_id: "sample-attempt-33", number: 33, proposed_by: "agent.model", stage: "in_use",
  gates: gateNames.map((name) => ({ name, status: "not_yet", failed_conditions: name === "choosing" ? ["not_measured"] : [] })),
  next_gate: null, replacement: null,
  choosing: { value: null, period: null, trial_count: 33, note: "not measured: the attempt has no saved values of the first gate" },
};
const rule: CandidateRow = {
  name: "allocation attempt 1", candidate_id: "sample-allocation-1", number: 1, proposed_by: "user", stage: "in_use",
  in_use_number: 1, next_gate: null,
  gates: [{ name: "choosing", status: "passed", failed_conditions: [] }, { name: "two_period_test", status: "not_needed", failed_conditions: [] }],
  choosing: {
    value: {
      cash_t: 2, index_t: null,
      reward: { mean: 0.0004, error: 0.0002, deflated: 0.0004, unit: "utility", per: "day", start: "2023-01-02", end: "2024-07-08" },
      net_return: {
        mean: 0.0004, error: 0.0002, deflated: 0.0004, unit: "return", per: "day", start: "2023-01-02", end: "2024-07-08",
        after_costs: true, benchmark: { name: "risk_free", already_subtracted: true },
      },
    },
    period: { what: "the test periods of the allocation attempt", first_day: "2023-01-02", last_day: "2024-07-08", day_count: 300 },
    trial_count: 1, note,
  },
};
const inUse: ModelCandidates = {
  ...empty,
  now: {
    paper: {
      targets_day: "2026-12-28", since: "2026-12-28",
      prediction: { number: 33, experiment_id: "sample-attempt-33", is_full_history: false },
      portfolios: initial, policy: { trial: 1, rule: "equal_weight" },
      unqualified: [
        { layer: "prediction", name: "attempt 33", reason: "not_accepted" },
        { layer: "prediction", name: "attempt 33", reason: "not_full_history" },
      ],
    },
    live: null,
  },
  layers: {
    prediction: { ...layer, candidates: [incumbent] },
    portfolio: {
      ...layer, unmeasured_count: null,
      candidates: initial.map(({ name }) => ({
        name, candidate_id: null, number: null, proposed_by: null, stage: "in_use",
        gates: [...incumbent.gates, { name: "trial", status: "not_yet", failed_conditions: [] }],
        next_gate: null, choosing: { value: null, period: null, trial_count: null, note: "not measured: this strategy has no confirmation record" },
      })),
    },
    policy: { ...layer, unmeasured_count: 0, simple_rules: [rule] },
  },
};

// @doc: knowledge/semantic/design/Desktop.md#481-모델-후보-읽기
export function sampleCandidates(scene: string | null): ModelCandidatesSource {
  let reads = 0;
  return {
    async loadModelCandidates() {
      switch (scene) {
        case "empty": return { data: empty, failure: null };
        case "broken": return { data: broken, failure: null };
        case "in-use": return { data: inUse, failure: null };
        case "disconnect":
          reads += 1;
          if (reads === 2) return { data: null, failure: { code: "dropped", message: "엔진 연결이 끊겼다." } };
          return { data: reads === 1 ? confirmed : inUse, failure: null };
        default: return { data: confirmed, failure: null };
      }
    },
  };
}
