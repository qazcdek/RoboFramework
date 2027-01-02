// 에이전트의 엔진 쪽, IPC, 링크 검사, 예시 자료를 가짜 fetch로 검사한다. 진짜 엔진과 에이전트는 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it, vi } from "vitest";

import { AGENT_CHANNELS, isAllowedLink } from "../../../../src/desktop/main/contract";
import { agentCardList, agentJournal, agentStatus, createEngineSource } from "../../../../src/desktop/main/engine";
import { isAgentCardId, registerAgentHandlers } from "../../../../src/desktop/main/ipc";
import { SAMPLE_AGENT_SCENES, sampleAgents } from "../../../../src/desktop/main/sampleAgents";
import { sampleScoreboard } from "../../../../src/desktop/main/sampleScoreboard";

const TOKEN = "tok_abcdefghijklmnopqrstuvwxyz0123456789ABCD";
const ENV = { ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/acct/api/token" };
const CARD = "c-0123456789abcdef";
const APP_URL = "file:///app/out/desktop/renderer/index.html";
const APP = { senderFrame: { url: APP_URL } };
const OTHER = { senderFrame: { url: "https://example.com/" } };
const NOW = () => new Date("2027-01-12T04:00:00Z");

const STATUS = {
  stopped: false,
  now: "2027-01-12T13:00:00+09:00",
  last_runs: { collect: { run: 3, started_at: "2027-01-12T09:00:00+09:00", reason: "done", finished_at: "2027-01-12T09:10:00+09:00" }, convert: null },
  cards: { count: 4, waiting: 2, waiting_code: 1, broken: 0, stop_at: 200, resume_at: 150 },
  week: {},
  spent: { today_krw: "10", month_krw: "200", free_shadow_today_krw: "0" },
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function engine(handler: (path: string, init?: RequestInit, search?: string) => Response | Promise<Response>) {
  const fetchImpl = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = new URL(String(input));
    return handler(url.pathname, init, url.search);
  });
  const source = createEngineSource(ENV, {
    fetch: fetchImpl as unknown as typeof fetch,
    readFile: async () => `${TOKEN}\n`,
    timeoutMs: 50,
    agentTimeoutMs: 50,
  });
  return { fetchImpl, source };
}

describe("에이전트의 엔진 쪽", () => {
  it.each(["off", "open", "judged", "broken", "cost-broken"])("성적표 %s 예시를 GET으로 읽고 받은 값을 그대로 돌려준다", async (scene) => {
    const sample = await sampleScoreboard(scene).loadAgentScoreboard();
    const { fetchImpl, source } = engine((path, init, search) => {
      expect(path).toBe("/v1/agents/scoreboard");
      expect(search).toBe("");
      expect(init?.method ?? "GET").toBe("GET");
      expect(init?.body).toBeUndefined();
      expect((init?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
      return json(sample.data);
    });
    expect(await source.loadAgentScoreboard()).toEqual(sample);
    expect(fetchImpl).toHaveBeenCalledOnce();
  });

  it("costs 없이 응답하는 옛 엔진에서도 성적표를 읽는다", async () => {
    const { data } = await sampleScoreboard("open").loadAgentScoreboard();
    if (!data) throw new Error("예시 자료가 필요하다");
    const legacy = { ...data };
    delete legacy.costs;
    const { source } = engine(() => json(legacy));
    expect(await source.loadAgentScoreboard()).toEqual({ data: legacy, failure: null });
  });

  it("성적표의 판정과 숫자의 모양이 틀리면 읽을 수 없는 답으로 본다", async () => {
    const sample = await sampleScoreboard("judged").loadAgentScoreboard();
    let payload: unknown = { ...sample.data, contest: { ...sample.data?.contest, answers: { "model:1": "winner" } } };
    const { source } = engine(() => json(payload));
    expect(await source.loadAgentScoreboard()).toMatchObject({ data: null, failure: { code: "bad_response", from: "app" } });
    payload = { ...sample.data, week: { ...sample.data?.week, all_runs: { used: "4", cap: 35 } } };
    expect(await source.loadAgentScoreboard()).toMatchObject({ data: null, failure: { code: "bad_response", from: "app" } });
  });

  it("윌슨 구간이 반올림 오차로 경계를 조금 넘어도 성적표를 읽는다", async () => {
    const { data } = await sampleScoreboard("open").loadAgentScoreboard();
    if (!data) throw new Error("진행 예가 필요하다");
    const payload = {
      ...data, arms: [{ ...data.arms[0], pass_low: -Number.EPSILON, pass_high: 1 + Number.EPSILON }, data.arms[1]],
    };
    const { source } = engine(() => json(payload));
    expect(await source.loadAgentScoreboard()).toEqual({ data: payload, failure: null });
  });

  it("여섯 경로를 토큰과 함께 부르고 결과에 토큰이 없다", async () => {
    const { fetchImpl, source } = engine((path, init, search) => {
      if (path === "/v1/agents/status") return json(STATUS);
      if (path === "/v1/agents/cards") {
        expect(search).toBe("?status=held");
        return json({ count: 1, cards: [{ card_id: CARD, status: "held", title: "t" }], broken: [], broken_decisions: [] });
      }
      if (path === `/v1/agents/cards/${CARD}`) return json({ card_id: CARD, status: "held", history: [] });
      if (path === `/v1/agents/cards/${CARD}/decision`) {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toEqual({ choice: "reject", note: "싫다" });
        return json({ card_id: CARD, choice: "reject", at: "2027-01-12T13:00:00+09:00", note: "싫다", by: "api" });
      }
      if (path === "/v1/agents/stop") {
        expect(init?.method).toBe("POST");
        expect(init?.body).toBeUndefined();
        return json({ stopped: true });
      }
      if (path === "/v1/agents/resume") return json({ stopped: false });
      return json({ error: { code: "not_found", message: "no" } }, 404);
    });
    expect((await source.loadAgentStatus()).data?.stopped).toBe(false);
    expect((await source.listAgentCards("held")).data?.cards).toHaveLength(1);
    expect((await source.showAgentCard(CARD)).data?.card_id).toBe(CARD);
    const decided = await source.decideAgentCard(CARD, "reject", "싫다");
    expect(decided).toMatchObject({ outcome: "done", failure: null });
    expect(await source.stopAgents()).toEqual({ outcome: "done", data: { stopped: true }, failure: null });
    expect(await source.resumeAgents()).toEqual({ outcome: "done", data: { stopped: false }, failure: null });
    for (const [, init] of fetchImpl.mock.calls) {
      expect((init?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    }
    expect(JSON.stringify(decided)).not.toContain(TOKEN);
  });

  it("거를 상태가 없으면 묻지 않는다", async () => {
    const { source } = engine((_path, _init, search) => {
      expect(search).toBe("");
      return json({ count: 0, cards: [], broken: [], broken_decisions: [] });
    });
    expect((await source.listAgentCards(null)).data?.count).toBe(0);
  });

  it("엔진의 503과 500은 엔진의 코드로, 3.2가 아닌 오류와 연결 실패는 앱의 실패로 답한다", async () => {
    let reply: () => Response = () => json({ error: { code: "not_configured", message: "ROBOFRAMEWORK_AGENTS_DIR is not set" } }, 503);
    const { source } = engine(() => reply());
    expect((await source.loadAgentStatus()).failure).toMatchObject({ code: "not_configured", from: "engine" });
    reply = () => json({ error: { code: "agents_refused", message: "overlap" } }, 500);
    expect((await source.listAgentCards(null)).failure).toMatchObject({ code: "agents_refused", from: "engine" });
    reply = () => json({ detail: "bad gateway" }, 502);
    expect((await source.loadAgentStatus()).failure).toMatchObject({ code: "http_502", from: "app" });
    reply = () => {
      throw new TypeError("fetch failed");
    };
    const down = await source.loadAgentStatus();
    expect(down.data).toBeNull();
    expect(down.failure?.from).toBe("app");
  });

  it("200인데 모양이 틀리면 읽기는 bad_response, 바꾸기는 unknown이다", async () => {
    const { source } = engine((path) => {
      if (path === "/v1/agents/status") return json({ stopped: "no" });
      if (path === "/v1/agents/cards") return json({ cards: "x" });
      if (path === `/v1/agents/cards/${CARD}`) return json({ card_id: 3 });
      if (path === `/v1/agents/cards/${CARD}/decision`) return json({ choice: "hold" });
      return json({ stopped: "yes" });
    });
    expect((await source.loadAgentStatus()).failure?.code).toBe("bad_response");
    expect((await source.listAgentCards(null)).failure?.code).toBe("bad_response");
    expect((await source.showAgentCard(CARD)).failure?.code).toBe("bad_response");
    expect((await source.decideAgentCard(CARD, "reject", "")).outcome).toBe("unknown");
    expect((await source.stopAgents()).outcome).toBe("unknown");
  });

  it("바꾸기: 엔진의 오류는 refused, 실패와 시간 초과와 3.2가 아닌 오류는 unknown이다", async () => {
    let reply: () => Response = () => json({ error: { code: "card_not_found", message: "no" } }, 404);
    const { source } = engine(() => reply());
    expect(await source.decideAgentCard(CARD, "hold", "")).toMatchObject({ outcome: "refused", failure: { code: "card_not_found", from: "engine" } });
    reply = () => json({ error: { code: "not_configured", message: "x" } }, 503);
    expect((await source.stopAgents()).outcome).toBe("refused");
    reply = () => json({ error: { code: "agents_timeout", message: "x" } }, 504);
    expect((await source.stopAgents()).outcome).toBe("unknown");
    reply = () => json({ error: { code: "agents_failed", message: "x" } }, 500);
    expect((await source.resumeAgents()).outcome).toBe("unknown");
    reply = () => json({ detail: "bad gateway" }, 502);
    expect(await source.stopAgents()).toMatchObject({ outcome: "unknown", failure: { code: "http_502", from: "app" } });
  });

  it("토큰 파일 설정이 없으면 보내지 않았으므로 refused다", async () => {
    const fetchImpl = vi.fn();
    const source = createEngineSource({}, { fetch: fetchImpl as unknown as typeof fetch });
    const change = await source.stopAgents();
    expect(change.outcome).toBe("refused");
    expect(change.failure?.from).toBe("app");
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});

describe("에이전트 답의 모양", () => {
  it("상태는 stopped가 참·거짓이어야 한다", () => {
    expect(agentStatus(STATUS)?.stopped).toBe(false);
    expect(agentStatus({ stopped: null })).toBeNull();
    expect(agentStatus([])).toBeNull();
  });

  it("목록은 card_id가 글이 아닌 줄을 빼고 수를 센다", () => {
    const list = agentCardList({ count: 3, cards: [{ card_id: CARD }, { card_id: 1 }, "x"], broken: ["a.json", 3], broken_decisions: null });
    expect(list?.cards.map((card) => card.card_id)).toEqual([CARD]);
    expect(list?.dropped).toBe(2);
    expect(list?.broken).toEqual(["a.json"]);
    expect(list?.broken_decisions).toEqual([]);
    expect(agentCardList({ cards: {} })).toBeNull();
  });

  it("일지는 card_id가 글이어야 한다", () => {
    expect(agentJournal({ card_id: CARD })?.card_id).toBe(CARD);
    expect(agentJournal({ card_id: null })).toBeNull();
  });
});

describe("isAllowedLink와 isAgentCardId", () => {
  it("정해진 곳의 http·https만 연다", () => {
    expect(isAllowedLink("https://arxiv.org/abs/2701.00001v1")).toBe(true);
    expect(isAllowedLink("http://export.arxiv.org/api/query")).toBe(true);
    expect(isAllowedLink("https://ARXIV.org/abs/1")).toBe(true);
    expect(isAllowedLink("https://github.com/example/alphas")).toBe(true);
    expect(isAllowedLink("https://evil.example.com/arxiv.org/abs/1")).toBe(false);
    expect(isAllowedLink("https://arxiv.org.evil.com/")).toBe(false);
    expect(isAllowedLink("https://user:pw@arxiv.org/")).toBe(false);
    expect(isAllowedLink("https://arxiv.org:8443/")).toBe(false);
    expect(isAllowedLink("javascript:alert(1)")).toBe(false);
    expect(isAllowedLink("file:///etc/passwd")).toBe(false);
    expect(isAllowedLink(`https://arxiv.org/${"a".repeat(2000)}`)).toBe(false);
    expect(isAllowedLink(42)).toBe(false);
  });

  it("카드 ID는 c-와 16진수 16자다", () => {
    expect(isAgentCardId(CARD)).toBe(true);
    expect(isAgentCardId("c-0123456789ABCDEF")).toBe(false);
    expect(isAgentCardId("../c-0123456789abcdef")).toBe(false);
    expect(isAgentCardId(null)).toBe(false);
  });
});

type Handler = (event: unknown, ...args: unknown[]) => Promise<unknown>;

describe("registerAgentHandlers", () => {
  function setup(openExternal: (url: string) => Promise<void> = vi.fn(async (_url: string) => undefined)) {
    const source = {
      loadAgentStatus: vi.fn(async () => ({ data: STATUS, failure: null })),
      loadAgentScoreboard: vi.fn(sampleScoreboard("off").loadAgentScoreboard),
      listAgentCards: vi.fn(async () => ({ data: null, failure: null })),
      showAgentCard: vi.fn(async () => ({ data: null, failure: null })),
      decideAgentCard: vi.fn(async () => ({ outcome: "done", data: {}, failure: null })),
      stopAgents: vi.fn(async () => {
        throw new Error("boom");
      }),
      resumeAgents: vi.fn(async () => ({ outcome: "done", data: { stopped: false }, failure: null })),
    };
    const handlers = new Map<string, Handler>();
    registerAgentHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source as never, APP_URL, openExternal);
    return { source, handlers };
  }

  it("여덟 채널을 등록하고 앱의 화면이 아니면 거절한다", async () => {
    const { source, handlers } = setup();
    expect([...handlers.keys()].sort()).toEqual(Object.values(AGENT_CHANNELS).sort());
    await expect(handlers.get(AGENT_CHANNELS.stop)?.(OTHER)).rejects.toThrow("refused");
    await expect(handlers.get(AGENT_CHANNELS.decide)?.(OTHER, CARD, "reject", "")).rejects.toThrow("refused");
    await expect(handlers.get(AGENT_CHANNELS.scoreboard)?.(OTHER)).rejects.toThrow("refused");
    expect(source.stopAgents).not.toHaveBeenCalled();
    expect(source.decideAgentCard).not.toHaveBeenCalled();
    expect(source.loadAgentScoreboard).not.toHaveBeenCalled();
    expect(await handlers.get(AGENT_CHANNELS.scoreboard)?.(APP)).toMatchObject({ data: { records: "none" }, failure: null });
    expect(source.loadAgentScoreboard).toHaveBeenCalledExactlyOnceWith();
  });

  it("인자가 틀리면 엔진을 부르지 않고 bad_request로 답한다", async () => {
    const { source, handlers } = setup();
    expect(await handlers.get(AGENT_CHANNELS.cards)?.(APP, "weird")).toMatchObject({ failure: { code: "bad_request", from: "app" } });
    expect(await handlers.get(AGENT_CHANNELS.card)?.(APP, "../x")).toMatchObject({ failure: { code: "bad_request" } });
    expect(await handlers.get(AGENT_CHANNELS.decide)?.(APP, CARD, "delete", "")).toMatchObject({ outcome: "refused", failure: { code: "bad_request" } });
    expect(await handlers.get(AGENT_CHANNELS.decide)?.(APP, CARD, "hold", "가".repeat(401))).toMatchObject({ outcome: "refused" });
    expect(await handlers.get(AGENT_CHANNELS.decide)?.(APP, CARD, "hold", 3)).toMatchObject({ outcome: "refused" });
    expect(source.listAgentCards).not.toHaveBeenCalled();
    expect(source.showAgentCard).not.toHaveBeenCalled();
    expect(source.decideAgentCard).not.toHaveBeenCalled();
    await handlers.get(AGENT_CHANNELS.cards)?.(APP, null);
    await handlers.get(AGENT_CHANNELS.decide)?.(APP, CARD, "hold", "가".repeat(400));
    expect(source.listAgentCards).toHaveBeenCalledWith(null);
    expect(source.decideAgentCard).toHaveBeenCalledWith(CARD, "hold", "가".repeat(400));
  });

  it("예외는 바꾸기에서 unknown으로 바꾼다", async () => {
    const { handlers } = setup();
    expect(await handlers.get(AGENT_CHANNELS.stop)?.(APP)).toMatchObject({ outcome: "unknown", failure: { from: "app" } });
  });

  it("링크는 정해진 곳만 열고, 열지 못하면 false다", async () => {
    const opener = vi.fn(async (url: string) => {
      if (url.includes("doi.org")) throw new Error("no browser");
    });
    const { handlers } = setup(opener);
    expect(await handlers.get(AGENT_CHANNELS.openLink)?.(APP, "https://arxiv.org/abs/1")).toBe(true);
    expect(await handlers.get(AGENT_CHANNELS.openLink)?.(APP, "https://evil.example.com/")).toBe(false);
    expect(await handlers.get(AGENT_CHANNELS.openLink)?.(APP, "https://doi.org/10.1/x")).toBe(false);
    expect(opener).toHaveBeenCalledTimes(2);
    await expect(handlers.get(AGENT_CHANNELS.openLink)?.(OTHER, "https://arxiv.org/abs/1")).rejects.toThrow("refused");
  });
});

describe("sampleAgents", () => {
  it("기본 장면은 카드 여섯과 깨진 파일, 쓴 돈을 주고 결정과 멈춤이 메모리에서 바뀐다", async () => {
    const source = sampleAgents(null, NOW);
    const status = await source.loadAgentStatus();
    expect(status.data?.stopped).toBe(false);
    expect(status.data?.spent).toMatchObject({ today_krw: "1234.5" });
    const list = await source.listAgentCards(null);
    expect(list.data?.cards).toHaveLength(6);
    expect(list.data?.broken).toHaveLength(1);
    expect(list.data?.broken_decisions).toHaveLength(1);
    const ready = list.data?.cards.find((card) => card.status === "ready");
    const change = await source.decideAgentCard(ready!.card_id, "reject", "싫다");
    expect(change.outcome).toBe("done");
    expect((await source.showAgentCard(ready!.card_id)).data?.status).toBe("rejected_by_human");
    expect((await source.listAgentCards("rejected_by_human")).data?.cards.map((card) => card.card_id)).toContain(ready!.card_id);
    await source.stopAgents();
    expect((await source.loadAgentStatus()).data?.stopped).toBe(true);
    await source.resumeAgents();
    expect((await source.loadAgentStatus()).data?.stopped).toBe(false);
    expect((await source.showAgentCard("c-ffffffffffffffff")).failure?.code).toBe("card_not_found");
  });

  it("장면마다 경우를 낸다", async () => {
    expect(SAMPLE_AGENT_SCENES).toEqual(["on", "off", "refused", "empty", "stopped", "nocost", "givenup", "trade", "old", "down"]);
    expect((await sampleAgents("off", NOW).loadAgentStatus()).failure).toMatchObject({ code: "not_configured", from: "engine" });
    expect((await sampleAgents("refused", NOW).listAgentCards(null)).failure).toMatchObject({ code: "agents_refused" });
    expect((await sampleAgents("down", NOW).stopAgents()).outcome).toBe("unknown");
    expect((await sampleAgents("off", NOW).stopAgents()).outcome).toBe("refused");
    expect((await sampleAgents("empty", NOW).listAgentCards(null)).data).toMatchObject({ count: 0, broken: [] });
    expect((await sampleAgents("stopped", NOW).loadAgentStatus()).data?.stopped).toBe(true);
    expect((await sampleAgents("nocost", NOW).loadAgentStatus()).data?.spent).toBeNull();
    expect((await sampleAgents("모름", NOW).listAgentCards(null)).data?.cards).toHaveLength(6);
  });
});


describe("에이전트의 고친 점(M5-T3 평가)", () => {
  it("확실히 바뀌지 않은 코드만 refused이고, 꺼지는 중·내부 오류·모르는 코드는 unknown이다", async () => {
    let code = "shutting_down";
    const { source } = engine(() => json({ error: { code, message: "x" } }, code === "card_not_found" ? 404 : 503));
    for (const name of ["shutting_down", "internal", "agents_unreadable", "brand_new_code"]) {
      code = name;
      expect((await source.decideAgentCard(CARD, "reject", "")).outcome).toBe("unknown");
    }
    for (const name of ["bad_request", "card_not_found", "not_configured", "agents_refused"]) {
      code = name;
      expect((await source.decideAgentCard(CARD, "reject", "")).outcome).toBe("refused");
    }
  });

  it("멈춤은 stopped가 참, 다시 돎은 거짓일 때만 된 것이다", async () => {
    const { source } = engine((path) => json({ stopped: path.endsWith("/stop") ? false : true }));
    expect(await source.stopAgents()).toMatchObject({ outcome: "unknown", failure: { code: "bad_response" } });
    expect(await source.resumeAgents()).toMatchObject({ outcome: "unknown", failure: { code: "bad_response" } });
  });

  it("모양이 틀린 일지는 읽지 못한 것이다", () => {
    expect(agentJournal({ card_id: CARD, history: "x" })).toBeNull();
    expect(agentJournal({ card_id: CARD, proposals: {} })).toBeNull();
    expect(agentJournal({ card_id: CARD, source: "arxiv" })).toBeNull();
    expect(agentJournal({ card_id: CARD, cost: [] })).toBeNull();
    expect(agentJournal({ card_id: CARD, history: null, source: null })?.card_id).toBe(CARD);
  });

  it("링크는 다듬은 주소로 연다", async () => {
    const opener = vi.fn(async (_url: string) => undefined);
    const handlers = new Map<string, Handler>();
    registerAgentHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, {} as never, APP_URL, opener);
    expect(await handlers.get(AGENT_CHANNELS.openLink)?.(APP, "HTTPS://ArXiv.org/abs/1")).toBe(true);
    expect(opener).toHaveBeenCalledWith("https://arxiv.org/abs/1");
  });
});
