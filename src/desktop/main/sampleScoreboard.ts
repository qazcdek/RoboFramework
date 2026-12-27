// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기

import type { AgentScoreboard, ScoreboardContest, ScoreboardWeekDifference } from "./agentScoreboard.js";
import type { AgentScoreboardSource } from "./contract.js";

const versions = { current: 1, running: [1], alternating_from: null };
const week = { week: "2027-W03", model: { used: 2, cap: 13 }, random: { used: 1, cap: 12 }, all_runs: { used: 4, cap: 35 } };
const off: AgentScoreboard = {
  now: "2027-01-04T00:00:00+00:00", enabled: false, records: "none", arms: [], weekly: {}, contests: null, contest: null,
  versions, week: { week: "2027-W01", model: { used: 0, cap: 13 }, random: { used: 0, cap: 12 }, all_runs: { used: 0, cap: 35 } },
  costs: [{
    arm: "model:1", version: 1, state: "none", spent_krw: null, checked: null, dropped: null, drop_rate: null, unknown_calls: null,
  }],
  left: {}, unreadable: [],
};
const differences: ScoreboardWeekDifference[] = [
  { week: "2027-W01", n: 8, n_control: 8, difference: 0.4 },
  { week: "2027-W02", n: 7, n_control: 8, difference: 0.4 },
];
const openContest: ScoreboardContest = {
  number: 1, state: "open", closed_by: null, start_week: "2027-W01",
  opened_at: "2026-12-30T03:00:00+00:00", ended_at: null,
  arms: ["model:1"], control: "random:2", versions: [1], chosen: null, recommended: null,
  novelty: {}, answers: null, checks: [],
  comparison: {
    "model:1": {
      weeks: 2, difference: 0.4, effective_bases: 8, z: 1.1, ran: 16, ran_control: 16,
      missing: 0.0625, missing_control: 0, by_week: differences,
    },
  },
};
const open: AgentScoreboard = {
  now: "2027-01-18T12:00:00+00:00", enabled: true, records: "ok",
  arms: [
    {
      arm: "model:1", agent: "model", version: 1, n: 16, passed: 6, pass_rate: 0.375, pass_low: 0.185,
      pass_high: 0.614, mean_m: 0.8, error_m: 0.061, new: 2, new_share: 0.125, bases: 8, top_base_share: 0.125,
      unscored: 0, spent_krw: 1520.4, checked: 41, dropped: 9, drop_rate: 0.2195, without_value: 1,
    },
    {
      arm: "random:2", agent: "random", version: 2, n: 16, passed: 4, pass_rate: 0.25, pass_low: 0.102,
      pass_high: 0.495, mean_m: 0.4, error_m: 0.061, new: 1, new_share: 0.0625, bases: 8, top_base_share: 0.125,
      unscored: 0, spent_krw: null, checked: null, dropped: null, drop_rate: null, without_value: 0,
    },
  ],
  weekly: { "model:1": differences },
  contests: { closed: 0, open: 1, judged_early: 0, judged_at_end: 0, chance_at_most: 0.05 },
  costs: [{ arm: "model:1", version: 1, state: "ok", spent_krw: 1520.4, checked: 41, dropped: 9, drop_rate: 0.2195, unknown_calls: 0 }],
  contest: openContest, versions, week, left: { model: 1 }, unreadable: [],
};
const judged: AgentScoreboard = {
  ...open,
  now: "2027-07-12T12:00:00+00:00",
  week: { ...week, week: "2027-W28" },
  contests: { closed: 0, open: 0, judged_early: 1, judged_at_end: 0, chance_at_most: 0.05 },
  contest: {
    ...openContest,
    state: "judged", ended_at: "2027-07-12T12:00:00+00:00", answers: { "model:1": "passed" },
    checks: [
      { check: 1, at: "2027-04-12T12:00:00+00:00", decision: "wait", reasons: { "model:1": "few" } },
      { check: 2, at: "2027-07-12T12:00:00+00:00", decision: "judged", reasons: { "model:1": null } },
    ],
  },
};
const broken: AgentScoreboard = {
  ...off,
  now: open.now, enabled: true, records: "broken", costs: open.costs, week, unreadable: ["records"],
};

// @doc: knowledge/semantic/design/Desktop.md#4121-성적표-읽기
export function sampleScoreboard(scene: string | null): AgentScoreboardSource {
  let reads = 0;
  return {
    async loadAgentScoreboard() {
      const read = ++reads;
      switch (scene) {
        case "off": return { data: off, failure: null };
        case "judged": return { data: judged, failure: null };
        case "broken": return { data: broken, failure: null };
        case "cost-broken":
          return {
            data: { ...open, costs: [{
              arm: "model:1", version: 1, state: "broken", spent_krw: null, checked: null, dropped: null, drop_rate: null, unknown_calls: null,
            }] },
            failure: null,
          };
        case "disconnect":
          if (read === 2) {
            return { data: null, failure: { code: "dropped", message: "엔진 연결이 끊겼다.", from: "app" } };
          }
          return { data: read === 1 ? open : judged, failure: null };
        default: return { data: open, failure: null };
      }
    },
  };
}
