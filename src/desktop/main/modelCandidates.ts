// @doc: knowledge/semantic/design/Desktop.md#481-모델-후보-읽기

// @doc: knowledge/semantic/design/Desktop.md#481-모델-후보-읽기
export interface CandidateBundle {
  targets_day: string | null;
  since: string | null;
  prediction: { number: number | null; experiment_id: string; is_full_history: boolean | null } | null;
  portfolios: Array<{ name: string | null; strategy: string | null; status: string | null }>;
  policy: { trial: number | null; rule: string | null } | null;
  unqualified: Array<{ layer: string; name: string | null; reason: string }> | null;
}

// @doc: knowledge/semantic/design/Desktop.md#481-모델-후보-읽기
export interface CandidateRow {
  name: string;
  candidate_id: string | null;
  number: number | null;
  proposed_by: string | null;
  stage: string | null;
  gates: Array<{ name: string; status: string | null; failed_conditions: string[] }>;
  next_gate: string | null;
  replacement?: { passed: boolean; failed_conditions: string[] } | null;
  in_use_number?: number | null;
  choosing: {
    value: Record<string, unknown> | null;
    period: { what: string; first_day: string; last_day: string; day_count: number } | null;
    trial_count: number | null;
    note: string;
  };
}

interface CandidateLayer {
  candidates: CandidateRow[];
  chosen_count: number;
  unmeasured_count: number | null;
  broken_count: number;
}

interface CandidateSlots {
  used: number;
  quarter_used: number;
  quarter_left: number;
  quarter_limit: number;
}

interface ConfirmationSlots extends CandidateSlots {
  total_left: number;
  total_limit: number;
  chance_any_luck_passed: [number, number];
  chance_up_to_gate: number;
}

// @doc: knowledge/semantic/design/Desktop.md#481-모델-후보-읽기
export interface ModelCandidates {
  created_at: string;
  quarter: string;
  now: { paper: CandidateBundle | null; live: CandidateBundle | null };
  next: Array<{
    layer: string; action: string; name: string; commands: string[];
    fill_in: Record<string, string>; guide: string | null; uses: string | null;
  }>;
  blocked: Array<{ layer: string; action: string; name: string | null; why: string }>;
  unreadable: Array<{ name: string; why: string; count: number | null }>;
  slots: {
    prediction_confirmations: ConfirmationSlots | null;
    portfolio_confirmations: ConfirmationSlots | null;
    locked_tests: CandidateSlots | null;
  };
  layers: {
    prediction: CandidateLayer | null;
    portfolio: CandidateLayer | null;
    policy: (CandidateLayer & { simple_rules: CandidateRow[] }) | null;
  };
}

type Check = (value: unknown) => boolean;

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function shape(fields: Record<string, Check>): Check {
  return (value) => record(value) && Object.entries(fields).every(([key, check]) => check(value[key]));
}

function rows(check: Check): Check {
  return (value) => Array.isArray(value) && value.every(check);
}

function nullable(check: Check): Check {
  return (value) => value === null || check(value);
}

const text: Check = (value) => typeof value === "string";
const integer: Check = (value) => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
const flag: Check = (value) => typeof value === "boolean";
const timestamp: Check = (value) =>
  typeof value === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value));
const strings = rows(text);
const maybeText = nullable(text);
const maybeNumber = nullable(integer);
const bundle = shape({
  targets_day: maybeText, since: maybeText,
  prediction: nullable(shape({ number: maybeNumber, experiment_id: text, is_full_history: nullable(flag) })),
  portfolios: rows(shape({ name: maybeText, strategy: maybeText, status: maybeText })),
  policy: nullable(shape({ trial: maybeNumber, rule: maybeText })),
  unqualified: nullable(rows(shape({ layer: text, name: maybeText, reason: text }))),
});
const row = shape({
  name: text, candidate_id: maybeText, number: maybeNumber, proposed_by: maybeText, stage: maybeText, next_gate: maybeText,
  gates: rows(shape({ name: text, status: maybeText, failed_conditions: strings })),
  replacement: (value) => value === undefined || nullable(shape({ passed: flag, failed_conditions: strings }))(value),
  in_use_number: (value) => value === undefined || maybeNumber(value),
  choosing: shape({
    value: nullable(record),
    period: nullable(shape({ what: text, first_day: text, last_day: text, day_count: integer })),
    trial_count: maybeNumber,
    note: text,
  }),
});
const layer = { candidates: rows(row), chosen_count: integer, unmeasured_count: maybeNumber, broken_count: integer };
const slot = { used: integer, quarter_used: integer, quarter_left: integer, quarter_limit: integer };
const confirmation = shape({
  ...slot, total_left: integer, total_limit: integer, chance_up_to_gate: integer,
  chance_any_luck_passed: (value) => Array.isArray(value) && value.length === 2 &&
    value.every((end) => typeof end === "number" && end >= 0 && end <= 1),
});
const envelope = shape({
  created_at: timestamp, quarter: text, now: shape({ paper: nullable(bundle), live: nullable(bundle) }),
  next: rows(shape({
    layer: text, action: text, name: text, commands: strings, guide: maybeText, uses: maybeText,
    fill_in: (value) => record(value) && Object.values(value).every(text),
  })),
  blocked: rows(shape({ layer: text, action: text, name: maybeText, why: text })),
  unreadable: rows(shape({ name: text, why: text, count: maybeNumber })),
  slots: shape({
    prediction_confirmations: nullable(confirmation), portfolio_confirmations: nullable(confirmation),
    locked_tests: nullable(shape(slot)),
  }),
  layers: shape({
    prediction: nullable(shape(layer)), portfolio: nullable(shape(layer)),
    policy: nullable(shape({ ...layer, simple_rules: rows(row) })),
  }),
});

// @doc: knowledge/semantic/design/Desktop.md#481-모델-후보-읽기
export function parseModelCandidates(value: unknown): ModelCandidates | null {
  return envelope(value) ? value as ModelCandidates : null;
}
