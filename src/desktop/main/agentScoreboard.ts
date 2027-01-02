// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기

type ScoreboardAgent = "model" | "random";

// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export type ContestAnswer = "passed" | "not_passed" | "worse" | "undecided";
// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export type ContestReason = "few" | "failures_differ" | null;

interface ScoreboardArm {
  arm: string;
  agent: ScoreboardAgent;
  version: number;
  n: number;
  without_value: number;
  passed: number;
  pass_rate: number | null;
  pass_low: number | null;
  pass_high: number | null;
  mean_m: number | null;
  error_m: number | null;
  new: number;
  new_share: number | null;
  bases: number;
  top_base_share: number | null;
  unscored: number;
  spent_krw: number | null;
  checked: number | null;
  dropped: number | null;
  drop_rate: number | null;
}

// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export interface ScoreboardWeekDifference {
  week: string;
  n: number;
  n_control: number;
  difference: number;
}

interface ScoreboardComparison {
  weeks: number;
  difference: number | null;
  effective_bases: number;
  z: number | null;
  ran: number;
  ran_control: number;
  missing: number | null;
  missing_control: number | null;
  by_week: ScoreboardWeekDifference[];
}

type ScoreboardUsage = { used: number; cap: number };

// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export interface ScoreboardContest {
  number: number;
  state: "open" | "judged" | "closed";
  closed_by: "person" | null;
  start_week: string;
  opened_at: string;
  ended_at: string | null;
  arms: string[];
  control: string;
  versions: number[];
  recommended: number | null;
  chosen: number | null;
  answers: Record<string, ContestAnswer> | null;
  checks: Array<{
    check: number;
    at: string;
    decision: "wait" | "judged" | "closed";
    reasons: Record<string, ContestReason>;
  }>;
  comparison: Record<string, ScoreboardComparison>;
  novelty: Record<string, { n: number; new: number; new_share: number | null }>;
}

// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export type ScoreboardCost = { arm: string; version: number } & (
  | { state: "none" | "broken"; spent_krw: null; checked: null; dropped: null; drop_rate: null; unknown_calls: null }
  | { state: "ok"; spent_krw: number; checked: number; dropped: number; drop_rate: number | null; unknown_calls: number }
);

// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export interface AgentScoreboard {
  now: string;
  enabled: boolean;
  records: "none" | "ok" | "broken";
  unreadable: string[];
  arms: ScoreboardArm[];
  costs?: ScoreboardCost[];
  weekly: Record<string, ScoreboardWeekDifference[]>;
  contests: { judged_early: number; judged_at_end: number; closed: number; open: number; chance_at_most: number } | null;
  contest: ScoreboardContest | null;
  versions: { current: number; running: number[]; alternating_from: string | null } | null;
  week: { week: string; model: ScoreboardUsage; random: ScoreboardUsage; all_runs: ScoreboardUsage } | null;
  left: Record<string, number> | null;
}

type Check = (value: unknown) => boolean;

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function shape(fields: Record<string, Check>): Check {
  return (value) => object(value) && Object.entries(fields).every(([key, check]) => check(value[key]));
}

function dictionary(check: Check): Check {
  return (value) => object(value) && Object.values(value).every(check);
}

function array(check: Check): Check {
  return (value) => Array.isArray(value) && value.every(check);
}

function nullable(check: Check): Check {
  return (value) => value === null || check(value);
}

function oneOf(...values: readonly string[]): Check {
  return (value) => typeof value === "string" && values.includes(value);
}

const number = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const count: Check = (value) => number(value) && Number.isSafeInteger(value) && value >= 0;
const version: Check = (value) => number(value) && count(value) && value > 0;
const fraction: Check = (value) => number(value) && value >= 0 && value <= 1;
// 윌슨 구간은 부동소수점 오차로 0과 1의 경계를 조금 넘을 수 있다.
const intervalBound: Check = (value) => number(value) && value >= -Number.EPSILON && value <= 1 + Number.EPSILON;
const timestamp: Check = (value) =>
  typeof value === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value));
const isoWeek: Check = (value) => typeof value === "string" && /^\d{4}-W(?:0[1-9]|[1-4]\d|5[0-3])$/.test(value);
const armName: Check = (value) => typeof value === "string" && /^(?:model|random):[1-9]\d*$/.test(value);
const usage = shape({ used: count, cap: count });
const weeks = array(shape({ week: isoWeek, n: count, n_control: count, difference: number }));
const novelty = { n: count, new: count, new_share: nullable(fraction) };
const arm = shape({
  arm: armName, agent: oneOf("model", "random"), version, ...novelty,
  without_value: count, passed: count, pass_rate: nullable(fraction), pass_low: nullable(intervalBound), pass_high: nullable(intervalBound),
  mean_m: nullable(number), error_m: nullable(number), bases: count, top_base_share: nullable(fraction), unscored: count,
  spent_krw: nullable(number), checked: nullable(count), dropped: nullable(count), drop_rate: nullable(fraction),
});
const check = shape({
  check: version, at: timestamp, decision: oneOf("wait", "judged", "closed"),
  reasons: dictionary(nullable(oneOf("few", "failures_differ"))),
});
const contest = shape({
  number: version, state: oneOf("open", "judged", "closed"), closed_by: nullable(oneOf("person")),
  start_week: isoWeek, opened_at: timestamp, ended_at: nullable(timestamp), arms: array(armName), control: armName,
  versions: array(version), recommended: nullable(version), chosen: nullable(version),
  answers: nullable(dictionary(oneOf("passed", "not_passed", "worse", "undecided"))), checks: array(check),
  comparison: dictionary(shape({
    weeks: count, difference: nullable(number), effective_bases: count, z: nullable(number),
    ran: count, ran_control: count, missing: nullable(fraction), missing_control: nullable(fraction), by_week: weeks,
  })),
  novelty: dictionary(shape(novelty)),
});
const modelArm: Check = (value) => typeof value === "string" && /^model:[1-9]\d*$/.test(value);
const nil: Check = (value) => value === null;
const availableCost = shape({
  arm: modelArm, version, state: oneOf("ok"), spent_krw: number, checked: count, dropped: count,
  drop_rate: nullable(fraction), unknown_calls: count,
});
const unavailableCost = shape({
  arm: modelArm, version, state: oneOf("none", "broken"), spent_krw: nil, checked: nil, dropped: nil, drop_rate: nil, unknown_calls: nil,
});
const costs = array((value) => availableCost(value) || unavailableCost(value));

const envelope = shape({
  now: timestamp,
  enabled: (value) => typeof value === "boolean",
  records: oneOf("none", "ok", "broken"),
  unreadable: array((value) => typeof value === "string"),
  arms: array(arm),
  costs: (value) => value === undefined || costs(value),
  weekly: dictionary(weeks),
  contests: nullable(shape({ judged_early: count, judged_at_end: count, closed: count, open: count, chance_at_most: fraction })),
  contest: nullable(contest),
  versions: nullable(shape({ current: version, running: array(version), alternating_from: nullable(isoWeek) })),
  week: nullable(shape({ week: isoWeek, model: usage, random: usage, all_runs: usage })),
  left: nullable(dictionary(count)),
});

// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export function parseAgentScoreboard(value: unknown): AgentScoreboard | null {
  return envelope(value) ? value as AgentScoreboard : null;
}
