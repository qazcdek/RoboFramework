// 체결 견줌의 주 프로세스 쪽을 검사한다: 엔진의 두 경로(가짜 fetch), 모양 검사, IPC의 인자 검사, 예시 자료의 장면.
// 실제 엔진은 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it, vi } from "vitest";

import { FILL_COMPARE_CHANNELS } from "../../../../src/desktop/main/contract";
import type { FillCompareSource } from "../../../../src/desktop/main/contract";
import { createEngineSource, fillCompareDay, fillCompareMonth } from "../../../../src/desktop/main/engine";
import { isFillDay, isFillMonth, registerFillCompareHandlers } from "../../../../src/desktop/main/ipc";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { SAMPLE_FILL_SCENES, sampleFillCompare, sampleFillRows } from "../../../../src/desktop/main/sampleFillCompare";

const TOKEN = "tok_abcdefghijklmnopqrstuvwxyz0123456789ABCD";
const ENV = { ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/acct/api/token" };
const APP_URL = "file:///app/out/desktop/renderer/index.html";
const APP = { senderFrame: { url: APP_URL } };
const OTHER = { senderFrame: { url: "https://example.com/" } };

type Handler = (event: unknown, ...args: unknown[]) => Promise<unknown>;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function dayDoc(day = "2026-12-28") {
  return { format: "roboframework.fill-compare", format_version: 1, day, missing: null, rows: sampleFillRows(day) };
}

function engine(reply: (url: URL) => Response | Promise<Response>) {
  const fetchImpl = vi.fn(async (input: string | URL | Request, _init?: RequestInit) => reply(new URL(String(input))));
  const source = createEngineSource(ENV, {
    fetch: fetchImpl as unknown as typeof fetch,
    readFile: async () => `${TOKEN}\n`,
    timeoutMs: 50,
    fillCompareTimeoutMs: 50,
  });
  return { fetchImpl, source };
}

function register(source: unknown): Map<string, Handler> {
  const handlers = new Map<string, Handler>();
  registerFillCompareHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source as never, APP_URL);
  return handlers;
}

describe("체결 견줌의 엔진 쪽", () => {
  it("두 경로를 토큰과 함께 부르고, 날과 달이 없으면 묻지 않는다", async () => {
    const { fetchImpl, source } = engine((url) =>
      url.pathname === "/v1/fill-compare/day" ? json(dayDoc(url.searchParams.get("date") ?? "2026-12-28")) : json({ month: "2026-12", days: [dayDoc()], summary: null }),
    );
    const day = await source.loadFillDay("2026-12-29");
    expect(day.source).toBe("engine");
    expect(day.failure).toBeNull();
    expect(day.data?.day).toBe("2026-12-29");
    expect(day.data?.rows).toHaveLength(9);
    expect(day.data?.skipped).toBe(0);
    await source.loadFillDay(null);
    const month = await source.loadFillMonth("2026-12");
    expect(month.data?.days).toHaveLength(1);
    await source.loadFillMonth(null);
    expect(fetchImpl.mock.calls.map(([input]) => String(input))).toEqual([
      "http://127.0.0.1:8731/v1/fill-compare/day?date=2026-12-29",
      "http://127.0.0.1:8731/v1/fill-compare/day",
      "http://127.0.0.1:8731/v1/fill-compare/month?month=2026-12",
      "http://127.0.0.1:8731/v1/fill-compare/month",
    ]);
    for (const [, init] of fetchImpl.mock.calls) {
      expect((init?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    }
    expect(JSON.stringify([day, month])).not.toContain(TOKEN);
  });

  it("경로를 모르는 엔진은 not_found, 3.2 모양이 아니면 http_<상태>, 엔진의 code는 그대로", async () => {
    const absent = await engine(() => json({ error: { code: "not_found", message: "no such route" } }, 404)).source.loadFillDay(null);
    expect(absent.failure?.code).toBe("not_found");
    const plain = await engine(() => json({ detail: "Method Not Allowed" }, 405)).source.loadFillMonth(null);
    expect(plain.failure).toEqual({ code: "http_405", message: "HTTP 405" });
    const broken = await engine(() => json({ error: { code: "fill_compare_unreadable", message: "journal line 3" } }, 500)).source.loadFillDay(null);
    expect(broken.failure).toEqual({ code: "fill_compare_unreadable", message: "journal line 3" });
  });

  it("닿지 못함, 시간 초과, 토큰 없음은 연결 실패의 종류", async () => {
    const down = await engine(() => {
      throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
    }).source.loadFillDay(null);
    expect(down.failure?.code).toBe("unreachable");
    const slow = await engine(() => new Promise<Response>(() => undefined)).source.loadFillMonth(null);
    expect(slow.failure?.code).toBe("timeout");
    const none = await createEngineSource({}, { fetch: vi.fn() as never }).loadFillDay(null);
    expect(none.failure?.code).toBe("not_configured");
  });

  it("200인데 모양이 틀리면 bad_response", async () => {
    for (const body of [{ day: "2026-12-28", rows: [] }, { format: "roboframework.fill-compare", day: 3, rows: [] }, { format: "roboframework.fill-compare", day: "x", rows: {} }, []]) {
      const result = await engine(() => json(body)).source.loadFillDay(null);
      expect(result.failure?.code).toBe("bad_response");
      expect(result.data).toBeNull();
    }
    const month = await engine(() => json({ month: "2026-12", days: [{ day: "x" }], summary: null })).source.loadFillMonth(null);
    expect(month.failure?.code).toBe("bad_response");
  });

  it("모양 검사: 틀린 줄은 빼고 수를 세며, 한 달은 하루 문서와 요약을 본다", () => {
    const day = fillCompareDay({ ...dayDoc(), rows: [...sampleFillRows("2026-12-28"), { symbol: 5 }, null, "x"] });
    expect(day?.rows).toHaveLength(9);
    expect(day?.skipped).toBe(3);
    // 글이어야 할 칸이 글이 아니면 답 전체를 읽지 않는다.
    expect(fillCompareDay({ ...dayDoc(), missing: 7 })).toBeNull();
    for (const field of ["name", "reason", "status", "side", "client_order_id", "average_price", "missing"]) {
      const rows = sampleFillRows("2026-12-28");
      expect(fillCompareDay({ ...dayDoc(), rows: [{ ...rows[0], [field]: 5 }, ...rows.slice(1)] }), field).toBeNull();
      expect(fillCompareDay({ ...dayDoc(), rows: [{ ...rows[0], [field]: null }, ...rows.slice(1)] }), field).not.toBeNull();
    }
    expect(fillCompareDay({ ...dayDoc(), rows: [{ ...sampleFillRows("2026-12-28")[0], name: ["x"] }] })).toBeNull();
    // 모르는 판도 읽는다(화면이 알린다).
    expect(fillCompareDay({ ...dayDoc(), format_version: 2 })?.format_version).toBe(2);
    expect(fillCompareMonth({ month: "2026-12", days: [], summary: null, missing: "no_run" })).toEqual({ month: "2026-12", days: [], summary: null, missing: "no_run" });
    expect(fillCompareMonth({ month: "2026-12", days: [] })?.summary).toBeNull();
    expect(fillCompareMonth({ month: "2026-12", days: [], summary: "x" })).toBeNull();
    expect(fillCompareMonth({ month: 12, days: [] })).toBeNull();
    expect(fillCompareMonth({ month: "2026-12", days: {} })).toBeNull();
    // 요약의 모양: 배열이 아닌 reasons·recommend, 글이 아닌 verdict, 틀린 사전과 값은 읽지 않는다.
    const month = (summary: unknown) => fillCompareMonth({ month: "2026-12", days: [], summary });
    expect(month({ reasons: ["days 7 < 15"], recommend: [], verdict: "ok", missing_days: { "2026-12-03": "no_bars" }, statuses: { filled: 3 } })).not.toBeNull();
    expect(month({})).not.toBeNull();
    for (const bad of [
      { reasons: "days 7 < 15" },
      { reasons: [1] },
      { recommend: {} },
      { recommend: [null] },
      { verdict: 3 },
      { first_day: 20261201 },
      { missing_days: { "2026-12-03": 1 } },
      { missing_days: [] },
      { statuses: { filled: "3" } },
      { slippage: 0.1 },
    ]) {
      expect(month(bad), JSON.stringify(bad)).toBeNull();
    }
    expect(fillCompareMonth({ month: "2026-12", days: [], summary: null, missing: 3 })).toBeNull();
  });
});

describe("registerFillCompareHandlers", () => {
  it("두 채널을 등록하고 앱 화면의 요청만 넘긴다", async () => {
    const handlers = register(createSampleSource());
    expect([...handlers.keys()].sort()).toEqual(Object.values(FILL_COMPARE_CHANNELS).sort());
    const day = (await handlers.get(FILL_COMPARE_CHANNELS.day)?.(APP, "2026-12-29")) as { source: string; data: { day: string } };
    expect(day.source).toBe("sample");
    expect(day.data.day).toBe("2026-12-29");
    const month = (await handlers.get(FILL_COMPARE_CHANNELS.month)?.(APP, null)) as { data: { month: string } };
    expect(month.data.month).toBe("2026-12");
    await expect(handlers.get(FILL_COMPARE_CHANNELS.day)?.(OTHER, null)).rejects.toThrow("refused");
    await expect(handlers.get(FILL_COMPARE_CHANNELS.month)?.({ senderFrame: null }, null)).rejects.toThrow("refused");
  });

  it("틀린 날과 달은 엔진을 부르지 않고 bad_request, 예외는 bad_response", async () => {
    const source = {
      loadFillDay: vi.fn(async () => {
        throw new Error("boom");
      }),
      loadFillMonth: vi.fn(),
    };
    const handlers = register(source);
    for (const bad of ["2026-02-30", "2026-13-01", "26-12-28", "2026-12-28T00:00", 20261228, undefined, ""]) {
      const result = (await handlers.get(FILL_COMPARE_CHANNELS.day)?.(APP, bad)) as { source: string; failure: { code: string } };
      expect(result.source).toBe("app");
      expect(result.failure.code).toBe("bad_request");
    }
    for (const bad of ["2026-00", "2026-13", "2026-1", "2026-12-01", 202612, undefined]) {
      const result = (await handlers.get(FILL_COMPARE_CHANNELS.month)?.(APP, bad)) as { failure: { code: string } };
      expect(result.failure.code).toBe("bad_request");
    }
    expect(source.loadFillDay).not.toHaveBeenCalled();
    expect(source.loadFillMonth).not.toHaveBeenCalled();
    const thrown = (await handlers.get(FILL_COMPARE_CHANNELS.day)?.(APP, "2028-02-29")) as { failure: { code: string } };
    expect(thrown.failure.code).toBe("bad_response");
    expect(source.loadFillDay).toHaveBeenCalledWith("2028-02-29");
  });

  it("날과 달의 모양", () => {
    expect(isFillDay("2026-12-28")).toBe(true);
    expect(isFillDay("2028-02-29")).toBe(true);
    expect(isFillDay("2027-02-29")).toBe(false);
    expect(isFillMonth("2026-01")).toBe(true);
    expect(isFillMonth("2026-12")).toBe(true);
    expect(isFillMonth("2026-12 ")).toBe(false);
  });
});

describe("sampleFillCompare", () => {
  it("장면마다의 모양과 고른 날·달을 그대로 쓴다", async () => {
    const load = async (scene: string | null) => {
      const source: FillCompareSource = sampleFillCompare(scene);
      return { day: await source.loadFillDay(null), month: await source.loadFillMonth(null) };
    };
    const mixed = await load(null);
    expect(mixed.day.source).toBe("sample");
    expect(mixed.day.data?.day).toBe("2026-12-28");
    expect(mixed.day.data?.format).toBe("roboframework.fill-compare");
    expect(mixed.day.data?.rows.map((row) => row.status)).toEqual([
      "filled", "filled", "partial", "unfilled", "unfilled", "rejected", "not_placed", "place_failed", "filled",
    ]);
    expect(mixed.day.data?.rows.filter((row) => !row.name)).toHaveLength(2);
    expect(mixed.month.data?.summary?.reasons).toEqual(["filled orders 23 < 200", "days 7 < 15"]);
    expect(mixed.month.data?.days.filter((day) => day.missing).map((day) => day.missing)).toEqual(["no_bars", "no_fills", "no_orders"]);
    expect(mixed.month.data?.summary?.excess_over_triangular?.days).toBe(7);
    expect((await load("unknown")).day.data?.rows).toHaveLength(9);
    expect((await load("enough")).month.data?.summary?.recommend).toHaveLength(1);
    expect((await load("norun")).day.data?.missing).toBe("no_run");
    expect((await load("norun")).month.data).toEqual({ month: "2026-12", days: [], summary: null, missing: "no_run" });
    expect((await load("nobars")).day.data?.missing).toBe("no_bars");
    expect((await load("nofills")).day.data?.missing).toBe("no_fills");
    expect((await load("noorders")).day.data?.missing).toBe("no_orders");
    const newReason = await load("newreason");
    expect(newReason.day.data?.missing).toBe("future_reason");
    expect(newReason.month.data?.summary?.missing_days).toEqual({ "2026-12-28": "future_reason" });
    const empty = await load("empty");
    expect(empty.day.data?.rows).toEqual([]);
    expect(empty.day.data?.missing).toBeNull();
    expect(empty.month.data?.summary?.slippage?.mean).toBeNull();
    expect((await load("absent")).day.failure?.code).toBe("not_found");
    expect((await load("absent")).month.failure?.code).toBe("not_found");
    expect((await load("down")).day.failure?.code).toBe("unreachable");
    const pending = await load("pending");
    expect(pending.day.data?.missing).toBe("no_bars");
    expect(pending.month.data?.summary?.missing_days).toEqual({ "2026-12-28": "no_bars" });
    expect(pending.month.data?.summary?.excess_over_triangular?.mean).toBeNull();
    expect(SAMPLE_FILL_SCENES).toContain("mixed");
    const chosen = sampleFillCompare();
    expect((await chosen.loadFillDay("2026-11-03")).data?.rows[0].day).toBe("2026-11-03");
    expect((await chosen.loadFillMonth("2026-11")).data?.month).toBe("2026-11");
  });

  it("createSampleSource가 다섯째 뒤의 장면을 받는다", async () => {
    const source = createSampleSource(undefined, null, null, null, null, "absent");
    expect((await source.loadFillDay(null)).failure?.code).toBe("not_found");
  });
});
