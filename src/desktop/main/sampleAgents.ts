// 예시 에이전트(Desktop.md 4.12). 메모리에만 두고 엔진과 에이전트 폴더를 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#412-에이전트

import type {
  AgentCardItem,
  AgentCardList,
  AgentChange,
  AgentChoice,
  AgentJournal,
  AgentResult,
  AgentSource,
  AgentStatus,
} from "./contract.js";

// 주소의 `&agents=<장면>`으로 고른다. 없거나 모르는 값이면 on(도는 중, 카드 여섯).
// @doc: knowledge/semantic/design/Desktop.md#412-에이전트
export const SAMPLE_AGENT_SCENES = ["on", "off", "refused", "empty", "stopped", "nocost", "givenup", "trade", "old", "down"] as const;

const LONG_TITLE =
  "아주 긴 제목의 카드: 거래량이 평소보다 크게 늘어난 날의 다음 날부터 스무 거래일 동안의 수익률이 시장 평균보다 높은지를 업종마다 나누어 보는 방법";
const LONG_IDEA = `${"거래량이 크게 늘어난 종목은 관심이 몰려 한동안 더 오른다는 생각이다. ".repeat(60)}<b>꺾쇠 글도 글로만 보인다</b>`;

interface SampleCard {
  item: AgentCardItem;
  journal: AgentJournal;
}

function card(
  id: string,
  status: string,
  title: string,
  since: string,
  source: { kind: string; id: string; url: string | null; title: string },
  extra: Partial<AgentJournal> = {},
): SampleCard {
  const item: AgentCardItem = {
    card_id: id,
    status,
    stored_status: status,
    title,
    category: "rank",
    source: { kind: source.kind, id: source.id, url: source.url },
    since,
    created_at: since,
    feasibility: "ready",
    overlap: "new",
  };
  const journal: AgentJournal = {
    card_id: id,
    status,
    stored_status: status,
    title,
    idea: "최근 한 달에 하루 크게 오른 종목은 그 뒤 덜 오른다.",
    category: "rank",
    source: { ...source, license: "arxiv", retrieved_at: since },
    calculation: { kind: "formula", formula: "neg(ts_max(...))", written: "-ts_max(close / delay(close, 1) - 1, 20)", notes: null },
    horizon_days: 20,
    evidence: "paper",
    feasibility: { verdict: "ready", window_days: 21, reasons: [] },
    overlap: { verdict: "new", with: [] },
    created_by: { agent: "collect", run: 3 },
    history: [{ at: since, status: "ready", by: "collect", reason: null }],
    decision: null,
    decision_broken: false,
    decision_log: [],
    proposals: [],
    runs: [],
    cost: { cost_krw: "120", shared: false },
    raw: { kind: source.kind, id: source.id, text_sha256: "9f2c…", file: "collect/raw/arxiv/2701.00001.json" },
    ...extra,
  };
  return { item, journal };
}

function startCards(now: Date): SampleCard[] {
  const day = (back: number) => new Date(now.getTime() - back * 86400000).toISOString();
  return [
    card("c-0123456789abcdef", "screened", "하루 크게 뛴 종목", day(2), {
      kind: "arxiv",
      id: "2701.00001",
      url: "https://arxiv.org/abs/2701.00001v1",
      title: "Lottery stocks in Korea",
    }, {
      history: [
        { at: day(6), status: "ready", by: "collect", reason: null },
        { at: day(5), status: "taken", by: "convert", reason: "taken" },
        { at: day(4), status: "converted", by: "convert", reason: "converted" },
        { at: day(2), status: "screened", by: "execute", reason: "screened" },
      ],
      proposals: [{ agent: "model", number: 4, kind: "screen", submitted_at: day(3), mark: { state: "done", reason: "통과", at: day(2) } }],
      cost: { cost_krw: "45.5", shared: true },
    }),
    card("c-1111111111111111", "held", "공개 목록의 거래대금 순위", day(4), {
      kind: "alpha_list",
      id: "C7",
      url: null,
      title: "공개 alpha 목록 C7",
    }, {
      decision: { choice: "hold", at: day(4), note: "주말에 다시 본다" },
      decision_log: [{ at: day(4), choice: "hold", note: "주말에 다시 본다", by: "api", applied: true }],
    }),
    card("c-2222222222222222", "rejected_by_human", "뉴스 감성으로 고르기", day(3), {
      kind: "arxiv",
      id: "2701.00002",
      url: "https://evil.example.com/arxiv.org/abs/2701.00002",
      title: "News sentiment",
    }, {
      decision: { choice: "reject", at: day(3), note: "뉴스 자료가 없다" },
      decision_log: [{ at: day(3), choice: "reject", note: "뉴스 자료가 없다", by: "telegram", applied: true }],
    }),
    card("c-3333333333333333", "needs_data", "공매도 잔고의 변화", day(8), {
      kind: "arxiv",
      id: "2701.00003",
      url: "https://arxiv.org/abs/2701.00003v2",
      title: "Short interest",
    }, {
      calculation: { kind: "code_needed", formula: null, written: null, notes: null },
      history: [{ at: day(8), status: "needs_data", by: "collect", reason: "short_interest" }],
    }),
    card("c-4444444444444444", "ready", "주가 대비 장부가치", day(22), {
      kind: "alpha_list",
      id: "C2",
      url: "https://github.com/example/alphas#c2",
      title: "공개 alpha 목록 C2",
    }),
    card("c-5555555555555555", "ready", LONG_TITLE, day(1), {
      kind: "arxiv",
      id: "2701.00005",
      url: "https://arxiv.org/abs/2701.00005v1",
      title: LONG_TITLE,
    }, { idea: LONG_IDEA }),
  ];
}

// @doc: knowledge/semantic/design/Desktop.md#412-에이전트
export function sampleAgents(scene: string | null, now: () => Date = () => new Date()): AgentSource {
  const chosen = (SAMPLE_AGENT_SCENES as readonly string[]).includes(scene ?? "") ? (scene as string) : "on";
  let stopped = chosen === "stopped";
  const cards = chosen === "empty" ? [] : startCards(now());
  const failure = (): AgentResult<never> | null => {
    if (chosen === "off") {
      return { data: null, failure: { code: "not_configured", message: "ROBOFRAMEWORK_AGENTS_DIR is not set", from: "engine" } };
    }
    if (chosen === "refused") {
      return { data: null, failure: { code: "agents_refused", message: "agents folder overlaps a protected place", from: "engine" } };
    }
    if (chosen === "down") {
      return { data: null, failure: { code: "unreachable", message: "엔진 API에 닿지 못했다. 엔진이 켜져 있는지 본다.", from: "app" } };
    }
    return null;
  };
  const changeFailure = (): AgentChange | null => {
    const failed = failure();
    return failed === null ? null : { outcome: failed.failure?.from === "app" ? "unknown" : "refused", data: null, failure: failed.failure };
  };

  return {
    async loadAgentStatus(): Promise<AgentResult<AgentStatus>> {
      const failed = failure();
      if (failed !== null) {
        return failed;
      }
      const at = now();
      const started = new Date(at.getTime() - 3 * 3600000).toISOString();
      const ended = new Date(at.getTime() - 2.5 * 3600000).toISOString();
      const old = chosen === "old";
      const givenUp = chosen === "givenup";
      const trading = chosen === "trade";
      return {
        data: {
          stopped,
          now: at.toISOString(),
          last_runs: old
            ? {
                collect: { run: 12, started_at: started, reason: stopped ? "stopped" : "backlog", finished_at: ended, spent: "310" },
                convert: { run: 7, started_at: started, reason: null, finished_at: null, spent: "0" },
              }
            : {
                collect: {
                  run: 12,
                  started_at: started,
                  reason: stopped ? "stopped" : "backlog",
                  finished_at: ended,
                  spent: { day_krw: "310", month_krw: "17275.5", free_shadow_day_krw: "0" },
                  limit: null,
                  counts: { done: 5, failed: 1, skipped: 1 },
                  seconds: 200.4,
                  calls: { free: 12, paid: 3 },
                },
                convert: { run: 7, started_at: started, reason: null, finished_at: null, spent: null, counts: null, seconds: null, calls: null },
                execute: {
                  run: 3,
                  started_at: started,
                  reason: "idle",
                  finished_at: ended,
                  spent: { day_krw: "310", month_krw: "17275.5", free_shadow_day_krw: "0" },
                  limit: null,
                  counts: { done: 2, given_up: givenUp ? 1 : 0 },
                  seconds: 3725,
                  calls: null,
                },
              },
          cards: { count: cards.length, waiting: 42, waiting_code: 1, broken: chosen === "empty" ? 0 : 1, stop_at: 40, resume_at: 20 },
          ...(old
            ? {}
            : {
                week: {
                  new_candidates: givenUp ? 30 : 12,
                  runs: 5,
                  allocations: 1,
                  per_source: { arxiv: givenUp ? 10 : 4, alpha_list: 8 },
                  caps: { new_candidates: 30, runs: 35, allocations: 15, per_source: 10 },
                },
                given_up: givenUp
                  ? { collect: { "arxiv:2701.00042v1": 3 }, convert: {}, model: {}, trade: {}, execute: { "proposal:execute:000017": 4 } }
                  : { collect: {}, convert: {}, model: {}, trade: {}, execute: {} },
                revived_broken: givenUp ? ["convert"] : [],
                trade: {
                  enabled: trading,
                  proposals: trading
                    ? {
                        total: 12,
                        waiting: 2,
                        running: 2,
                        paused: 1,
                        left_for_person: 1,
                        pauses: 4,
                        done: 3,
                        broken: 1,
                        refused: { before_training: 2, too_long: 1 },
                        failed: { too_many_pauses: 1 },
                        expired: {},
                      }
                    : { total: 0, waiting: 0, running: 0, paused: 0, left_for_person: 0, pauses: 0, done: 0, broken: 0, refused: {}, failed: {}, expired: {} },
                  training: trading
                    ? { open: false, reason: "layers_not_passed", layer1: "passed", layer2: "not_passed" }
                    : { open: false, reason: "trade_agent_off", layer1: "unknown", layer2: "unknown" },
                },
                closed: {
                  ...(trading ? { homework_lock_missing: { days: 2, last_at: ended } } : {}),
                  homework_wanted: { days: 1, last_at: new Date(at.getTime() - 50 * 3600000).toISOString() },
                },
              }),
          spent:
            chosen === "nocost"
              ? null
              : old
                ? { today_krw: "1234.5", month_krw: "18200" }
                : { today_krw: "1234.5", month_krw: "18200", free_shadow_today_krw: "860" },
        },
        failure: null,
      };
    },

    async listAgentCards(status: string | null): Promise<AgentResult<AgentCardList>> {
      const failed = failure();
      if (failed !== null) {
        return failed;
      }
      const picked = cards.filter((entry) => status === null || entry.item.status === status).map((entry) => structuredClone(entry.item));
      const extra = chosen === "empty" ? {} : { broken: ["c-9999999999999999.json"], broken_decisions: ["c-1111111111111111"] };
      return {
        data: { count: picked.length, cards: picked, broken: [], broken_decisions: [], dropped: 0, ...extra },
        failure: null,
      };
    },

    async showAgentCard(cardId: string): Promise<AgentResult<AgentJournal>> {
      const failed = failure();
      if (failed !== null) {
        return failed;
      }
      const found = cards.find((entry) => entry.item.card_id === cardId);
      if (found === undefined) {
        return { data: null, failure: { code: "card_not_found", message: "no such card", from: "engine" } };
      }
      // 엔진처럼 매번 새 값을 준다(화면이 같은 객체를 받아 바뀐 것을 놓치지 않게).
      return { data: structuredClone(found.journal), failure: null };
    },

    async decideAgentCard(cardId: string, choice: AgentChoice, note: string): Promise<AgentChange> {
      const failed = changeFailure();
      if (failed !== null) {
        return failed;
      }
      const found = cards.find((entry) => entry.item.card_id === cardId);
      if (found === undefined) {
        return { outcome: "refused", data: null, failure: { code: "card_not_found", message: "no such card", from: "engine" } };
      }
      const at = now().toISOString();
      const status = choice === "reject" ? "rejected_by_human" : choice === "hold" ? "held" : found.item.stored_status === "ready" ? "approved" : (found.item.stored_status ?? "ready");
      found.item.status = status;
      found.journal.status = status;
      found.journal.decision = { choice, at, note };
      found.journal.decision_log = [
        ...(found.journal.decision_log ?? []).map((line) => ({ ...line, applied: false })),
        { at, choice, note, by: "api", applied: true },
      ];
      return { outcome: "done", data: { card_id: cardId, choice, at, note, by: "api" }, failure: null };
    },

    async stopAgents(): Promise<AgentChange> {
      const failed = changeFailure();
      if (failed !== null) {
        return failed;
      }
      stopped = true;
      return { outcome: "done", data: { stopped: true }, failure: null };
    },

    async resumeAgents(): Promise<AgentChange> {
      const failed = changeFailure();
      if (failed !== null) {
        return failed;
      }
      stopped = false;
      return { outcome: "done", data: { stopped: false }, failure: null };
    },
  };
}
