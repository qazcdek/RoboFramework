// 전략 카드 화면의 글과 셈을 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import { SAME_FAILURE, repeatedFailure } from "../../../../src/desktop/renderer/dashboard";
import { AGENT_STATUSES } from "../../../../src/desktop/main/contract";
import type { AgentCardList, AgentJournal } from "../../../../src/desktop/main/contract";
import {
  STATUS_LABELS,
  cardRows,
  changeText,
  cleanLink,
  failureText,
  journalView,
  listNotes,
  longText,
  reloadNote,
  shortTitle,
  staleDays,
  statusLabel,
  statusView,
  stopNotes,
  endOf,
  LIMIT_REASONS,
} from "../../../../src/desktop/renderer/agents";

const NOW = new Date("2027-01-12T04:00:00Z");

function list(cards: AgentCardList["cards"], extra: Partial<AgentCardList> = {}): AgentCardList {
  return { count: cards.length, cards, broken: [], broken_decisions: [], dropped: 0, ...extra };
}

const CARDS: AgentCardList["cards"] = [
  { card_id: "c-1", status: "ready", title: "Momentum 효과", source: { kind: "arxiv", id: "1", url: null }, since: "2026-12-20T00:00:00Z" },
  { card_id: "c-2", status: "held", title: "거래량", source: { kind: "alpha_list", id: "C1", url: null }, since: "2027-01-10T00:00:00Z" },
  { card_id: "c-3", status: "weird", title: "", source: { kind: "rss", id: "x", url: null }, since: "2026-01-01T00:00:00Z" },
  { card_id: "c-4", status: "converted", title: "오래된 닫힌 카드", source: null, since: "2026-01-01T00:00:00Z" },
];

describe("이름과 글", () => {
  it("모든 상태에 쉬운 이름이 있고 모르는 상태는 알 수 없는 상태다", () => {
    for (const status of AGENT_STATUSES) {
      expect(STATUS_LABELS[status]).toBeTruthy();
    }
    expect(statusLabel("rejected_by_human")).toBe("거절함");
    expect(statusLabel("weird")).toBe("알 수 없는 상태");
    expect(statusLabel(undefined)).toBe("알 수 없는 상태");
  });

  it("제목은 80자에서 자르고 빈 제목은 (제목 없음)이다", () => {
    expect(shortTitle("가".repeat(81))).toBe(`${"가".repeat(80)}…`);
    expect(shortTitle("가".repeat(80))).toBe("가".repeat(80));
    expect(shortTitle("  ")).toBe("(제목 없음)");
    expect(shortTitle(null)).toBe("(제목 없음)");
  });

  it("긴 글은 2,000자에서 자른다", () => {
    expect(longText("a".repeat(2001))).toBe(`${"a".repeat(2000)} (길어서 줄임)`);
    expect(longText("짧다")).toBe("짧다");
    expect(longText("")).toBeNull();
  });
});

describe("staleDays", () => {
  it("열린 상태로 14일을 넘으면 날 수를, 닫혔거나 짧으면 null을 준다", () => {
    expect(staleDays({ status: "ready", since: "2026-12-20T00:00:00Z" }, NOW)).toBe(23);
    expect(staleDays({ status: "held", since: "2027-01-10T00:00:00Z" }, NOW)).toBeNull();
    expect(staleDays({ status: "converted", since: "2026-01-01T00:00:00Z" }, NOW)).toBeNull();
    expect(staleDays({ status: "ready", since: "모름" }, NOW)).toBeNull();
  });
});

describe("cardRows와 listNotes", () => {
  it("출처와 제목으로 거르고 쉬운 이름을 쓴다", () => {
    const all = cardRows(list(CARDS), { status: null, source: null, title: "" }, NOW);
    expect(all.map((row) => row.status)).toEqual(["차례를 기다림", "보류함", "알 수 없는 상태", "식으로 바꿈"]);
    expect(all[0].stale).toBe("14일 넘게 그대로(23일)");
    expect(all[0].source).toBe("arXiv 논문");
    expect(all[2].title).toBe("(제목 없음)");
    expect(all[1].canUndo).toBe(true);
    expect(all[0].canUndo).toBe(false);
    expect(cardRows(list(CARDS), { status: null, source: "alpha_list", title: "" }, NOW).map((row) => row.cardId)).toEqual(["c-2"]);
    expect(cardRows(list(CARDS), { status: null, source: "other", title: "" }, NOW).map((row) => row.cardId)).toEqual(["c-3", "c-4"]);
    expect(cardRows(list(CARDS), { status: null, source: null, title: "momentum" }, NOW).map((row) => row.cardId)).toEqual(["c-1"]);
  });

  it("빈 목록과 깨진 파일을 알린다", () => {
    expect(listNotes(list([]), false, 0).empty).toBe("아직 모은 카드가 없다.");
    expect(listNotes(list(CARDS), true, 0).empty).toBe("고른 조건에 맞는 카드가 없다.");
    const notes = listNotes(list(CARDS, { broken: ["x.json"], broken_decisions: ["c-1", "c-2"], dropped: 3 }), false, 4);
    expect(notes.empty).toBeNull();
    expect(notes.warnings).toEqual([
      "읽을 수 없는 카드 파일이 1개 있다.",
      "결정 파일이 깨진 카드 2개는 보류한 것으로 친다.",
      "읽을 수 없는 줄 3개를 뺐다.",
    ]);
  });
});

describe("failureText", () => {
  it("엔진의 코드마다 글을 주고, 앱의 실패는 받은 글을 쓴다", () => {
    expect(failureText({ code: "not_configured", message: "x", from: "engine" })).toContain("에이전트를 아직 켜지 않았다");
    expect(failureText({ code: "agents_refused", message: "x", from: "engine" })).toContain("폴더 설정을 고쳐야 한다");
    expect(failureText({ code: "other", message: "x", from: "engine" })).toBe("엔진이 요청을 처리하지 못했다.");
    expect(failureText({ code: "not_configured", message: "엔진 토큰 파일이 정해지지 않았다.", from: "app" })).toBe("엔진 토큰 파일이 정해지지 않았다.");
    expect(failureText({ code: "bad_request", message: "x", from: "app" })).toBe("요청의 모양이 틀려 보내지 않았다.");
    expect(failureText(null)).toBe("");
  });
});

describe("statusView", () => {
  it("도는 중, 마지막 실행, 쓴 돈, 기다리는 카드를 보인다", () => {
    const view = statusView({
      data: {
        stopped: false,
        last_runs: { collect: { run: 1, started_at: "2027-01-12T00:00:00Z", finished_at: "2027-01-12T00:10:00Z" }, convert: null, other: { started_at: "2027-01-12T01:00:00Z", finished_at: null } },
        cards: { count: 3, waiting: 2, waiting_code: 1, broken: 1 },
        spent: { today_krw: "1234", month_krw: "5678" },
      },
      failure: null,
    });
    expect(view.headline).toBe("에이전트: 도는 중");
    expect(view.lines).toEqual([
      "전략 모으기: 1월 12일 09:00에 시작 · 끝남",
      "식으로 바꾸기: 아직 돈 적 없음",
      "다른 일(other): 1월 12일 10:00에 시작 · 도는 중이거나 멈춤",
      "오늘 쓴 돈: 1,234원 · 이번 달: 5,678원",
      "기다리는 카드 2개(코드가 필요한 것 1개)",
    ]);
    expect(view.warnings).toEqual(["읽을 수 없는 카드 파일 1개"]);
  });

  it("쓴 돈이 없으면 아직 볼 수 없음, 멈춤과 모름을 구별한다", () => {
    const stopped = statusView({ data: { stopped: true, last_runs: {}, spent: null }, failure: null });
    expect(stopped.headline).toBe("에이전트: 멈춤");
    expect(stopped.lines).toContain("쓴 돈: 아직 볼 수 없음");
    expect(stopped.lines).toContain("아직 돈 적 없음");
    const unknown = statusView({ data: null, failure: { code: "not_configured", message: "x", from: "engine" } });
    expect(unknown.tone).toBe("unknown");
    expect(unknown.failure).toContain("에이전트를 아직 켜지 않았다");
  });
});

describe("changeText", () => {
  it("done, refused, unknown을 나눈다", () => {
    expect(changeText("stop", { outcome: "done", data: { stopped: true }, failure: null }).text).toBe(
      "멈췄다. 하던 일 하나는 마저 끝내고, 그 뒤로는 새 일을 시작하지 않는다.",
    );
    expect(changeText("approve", { outcome: "done", data: {}, failure: null }).text).toContain("막은 것을 풀었다.");
    expect(changeText("reject", { outcome: "done", data: {}, failure: null }).text).toContain("에이전트가 다음 일 앞에서 이 결정을 본다");
    const refused = changeText("hold", { outcome: "refused", data: null, failure: { code: "card_not_found", message: "no", from: "engine" } });
    expect(refused).toEqual({ text: "바뀌지 않았다. 이 카드를 찾을 수 없다. 목록을 다시 읽는다.", failed: true });
    expect(changeText("resume", { outcome: "unknown", data: null, failure: null }).text).toContain("바뀌었는지 모른다");
  });
});

describe("journalView", () => {
  const journal: AgentJournal = {
    card_id: "c-0123456789abcdef",
    status: "screened",
    title: "<b>하루</b> 크게 뛴 종목",
    idea: "a".repeat(2100),
    source: { kind: "arxiv", id: "2701.00001", url: "https://arxiv.org/abs/2701.00001", title: "Lottery" },
    calculation: { kind: "formula", formula: "neg(x)", written: "-x" },
    horizon_days: 20,
    history: [{ at: "2027-01-10T00:00:00Z", status: "ready", by: "collect", reason: null }, { at: "2027-01-11T00:00:00Z", status: "screened", by: "execute", reason: "통과" }],
    decision_log: [{ at: "2027-01-11T00:00:00Z", choice: "hold", note: "보자", by: "telegram", applied: true }, { broken: true }],
    proposals: [{ submitted_at: "2027-01-11T00:00:00Z", mark: { state: "done", reason: "통과" } }, { submitted_at: "2027-01-12T00:00:00Z", mark: null }],
    cost: { cost_krw: "45.5", shared: true },
    decision_broken: true,
    raw: { text_sha256: "abc", file: "collect/raw/x.json" },
  };

  it("글로만 보이고 쉬운 이름과 자세히 보기를 나눈다", () => {
    const view = journalView(journal);
    expect(view.title).toBe("<b>하루</b> 크게 뛴 종목");
    expect(view.status).toBe("시험을 마침");
    expect(view.idea?.endsWith("(길어서 줄임)")).toBe(true);
    expect(view.link).toEqual({ url: "https://arxiv.org/abs/2701.00001", allowed: true });
    expect(view.formula).toBe("-x");
    expect(view.horizon).toBe("20거래일 뒤를 본다");
    expect(view.history).toEqual(["1월 10일 09:00 차례를 기다림 (모으기)", "1월 11일 09:00 시험을 마침 (시험) · 까닭: 통과"]);
    expect(view.decisions).toEqual(["1월 11일 09:00 보류 (텔레그램) · 메모: 보자 · 지금 쓰이는 결정", "결정의 이력 파일을 읽지 못했다."]);
    expect(view.tests).toEqual(["1월 11일 09:00에 낸 시험 · 처리: done · 통과", "1월 12일 09:00에 낸 시험 · 아직 처리하지 않음"]);
    expect(view.cost).toBe("이 카드를 만드는 데 쓴 돈: 45.5원 (한 번의 호출로 카드 여럿을 만들어 나눈 값)");
    expect(view.warnings).toEqual(["결정 파일이 깨져 보류한 것으로 친다. 다시 결정하면 고쳐진다."]);
    expect(view.details[0]).toEqual(["카드 ID", "c-0123456789abcdef"]);
  });

  it("정해지지 않은 링크, 코드가 필요한 식, 빈 기록", () => {
    const view = journalView({
      card_id: "c-1",
      status: "needs_data",
      source: { kind: "arxiv", url: "https://evil.example.com/x" },
      calculation: { kind: "code_needed", formula: null, written: null },
    });
    expect(view.link).toEqual({ url: "https://evil.example.com/x", allowed: false });
    expect(view.formula).toBe("식이 아직 없다. 코드로 만들어야 한다.");
    expect(view.title).toBe("(제목 없음)");
    expect(view.history).toEqual(["기록 없음"]);
    expect(view.decisions).toEqual(["사람의 결정 없음"]);
    expect(view.tests).toEqual(["아직 시험하지 않음"]);
    expect(view.cost).toBe("이 카드를 만드는 데 쓴 돈: 모름");
  });
});


describe("끝난 까닭과 멈춘 까닭(M5-T3 평가, M5-T7)", () => {
  it("실행기 줄에 끝난 까닭의 짧은 이름을 붙인다", () => {
    const view = statusView({
      data: {
        stopped: false,
        last_runs: {
          collect: { started_at: "2027-01-12T00:00:00Z", finished_at: "2027-01-12T00:10:00Z", reason: "idle" },
          convert: { started_at: "2027-01-12T00:00:00Z", finished_at: "2027-01-12T00:10:00Z", reason: "weird" },
        },
      },
      failure: null,
    });
    expect(view.lines.slice(0, 2)).toEqual([
      "전략 모으기: 1월 12일 09:00에 시작 · 끝남 · 할 일이 없어 쉼",
      "식으로 바꾸기: 1월 12일 09:00에 시작 · 끝남 · 알 수 없는 까닭",
    ]);
    expect(view.stops.map((note) => note.text)).toEqual(["식으로 바꾸기: 알 수 없는 까닭으로 멈췄다. 다음 차례에 다시 해 본다."]);
    expect(view.details).toEqual([["collect", "idle"], ["convert", "weird"]]);
  });

  it("한도의 종류는 budget과 llm에만 쓰고, 모르는 종류는 버린다", () => {
    expect(endOf({ reason: "llm", limit: "minute" })).toEqual({ reason: "budget", limit: "minute" });
    expect(endOf({ reason: "budget", limit: "money" })).toEqual({ reason: "budget", limit: "money" });
    expect(endOf({ reason: "budget", limit: "week" })).toEqual({ reason: "budget", limit: null });
    expect(endOf({ reason: "error", limit: "day" })).toEqual({ reason: "error", limit: null });
    expect(endOf({ reason: "budget", limit: "toString" })).toEqual({ reason: "budget", limit: null });
    expect(endOf({})).toEqual({ reason: null, limit: null });
    expect(Object.keys(LIMIT_REASONS)).toEqual(["money", "day", "minute"]);
    const notes = stopNotes({ stopped: false, last_runs: { a: { started_at: "x", finished_at: "y", reason: "budget", limit: "money" } } });
    expect(notes).toEqual([{ text: `다른 일(a): ${LIMIT_REASONS.money.text}`, alarm: false }]);
  });

  it("까닭마다 다시 도는 방법을 쓰고, 정상으로 끝났거나 도는 중이면 쓰지 않는다", () => {
    const run = (reason: string) => ({ started_at: "2027-01-12T00:00:00Z", finished_at: "2027-01-12T00:10:00Z", reason });
    const notes = stopNotes({
      stopped: false,
      last_runs: { collect: run("backlog"), convert: run("stopped"), a: run("ledger"), b: run("llm"), c: run("sandbox"), d: run("limit"), e: { started_at: "x", finished_at: null } },
      cards: { waiting: 42, resume_at: 20 },
    });
    expect(notes).toEqual([
      { text: "전략 모으기: 다음 단계가 밀려 쉬는 중이다(식으로 바꾸기를 기다리는 카드 42개). 20개 아래로 줄면 저절로 다시 돈다.", alarm: false },
      { text: "식으로 바꾸기: 모두 멈춤 때문에 멈췄다. 다음 차례에 하던 것을 이어서 한다.", alarm: false },
      { text: "다른 일(a): 쓴 돈의 기록을 읽지 못해 멈췄다. 기록 파일을 고쳐야 다시 돈다.", alarm: true },
      { text: "다른 일(b): AI의 답을 잇달아 받지 못해 멈췄다(연결 실패나 붐빔). 다음 차례에 저절로 다시 해 본다.", alarm: true },
      { text: "다른 일(c): 시험을 돌릴 격리된 자리를 쓸 수 없어 멈췄다. 격리 도구(Docker)가 돌아가야 다시 돈다.", alarm: true },
    ]);
    expect(stopNotes({ stopped: false, last_runs: { collect: run("backlog") } })[0].text).toBe(
      "전략 모으기: 다음 단계가 밀려 쉬는 중이다. 기다리는 카드가 줄면 저절로 다시 돈다.",
    );
    expect(stopNotes({ stopped: false, last_runs: { convert: run("backlog") } })[0].text).toBe(
      "식으로 바꾸기: 다음 단계가 밀려 쉬는 중이다. 기다리는 일이 줄면 저절로 다시 돈다.",
    );
  });

  it("결과 줄의 제목, 다시 읽기의 사실, 다듬은 링크", () => {
    expect(changeText("reject", { outcome: "done", data: {}, failure: null }, "가".repeat(90)).text).toBe(
      `거절했다: ${"가".repeat(80)}…. 에이전트가 다음 일 앞에서 이 결정을 본다.`,
    );
    const unknown = changeText("stop", { outcome: "unknown", data: null, failure: null });
    expect(reloadNote(unknown, "unknown", false)).toBe("엔진의 답을 받지 못해 바뀌었는지 모른다. 상태도 다시 읽지 못했다.");
    expect(reloadNote(unknown, "unknown", true)).toBe("엔진의 답을 받지 못해 바뀌었는지 모른다. 상태를 다시 읽었다.");
    const done = changeText("stop", { outcome: "done", data: {}, failure: null });
    expect(reloadNote(done, "done", false)).toBe(done.text);
    expect(cleanLink(" HTTPS://ArXiv.org/abs/1")).toBe("https://arxiv.org/abs/1");
    expect(cleanLink("아님")).toBeNull();
  });

  it("같은 오류 글은 짧은 글로 바꾼다", () => {
    expect(repeatedFailure("가", ["가", null])).toBe(SAME_FAILURE);
    expect(repeatedFailure("가", ["나", undefined])).toBe("가");
    expect(repeatedFailure(null, ["가"])).toBeNull();
  });
});
