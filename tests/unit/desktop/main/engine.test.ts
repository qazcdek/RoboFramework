// 엔진 API를 부르는 쪽을 가짜 fetch로 검사한다. 실제 엔진은 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it, vi } from "vitest";

import { createEngineSource } from "../../../../src/desktop/main/engine";
import { sampleDashboard } from "../../../../src/desktop/main/sample";

const TOKEN = "tok_abcdefghijklmnopqrstuvwxyz0123456789ABCD";
const ENV = { ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/acct/api/token" };
const NOW = () => new Date("2026-12-28T00:06:00Z");

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function engineFetch(overrides: Record<string, () => Response | Promise<Response>> = {}) {
  const data = sampleDashboard();
  const bodies: Record<string, unknown> = {
    "/v1/account": data.account,
    "/v1/targets/latest": data.targets,
    "/v1/orders": data.orders,
    "/v1/history": data.history,
    "/v1/safety": data.safety,
  };
  return vi.fn(async (input: string | URL | Request, _init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    const override = overrides[path];
    if (override) {
      return override();
    }
    return json(bodies[path] ?? { error: { code: "not_found", message: "no" } }, path in bodies ? 200 : 404);
  });
}

function source(fetchImpl: ReturnType<typeof engineFetch>, env: Record<string, string | undefined> = ENV, readFile = async () => `${TOKEN}\n`) {
  return createEngineSource(env, { fetch: fetchImpl as unknown as typeof fetch, readFile, now: NOW, timeoutMs: 50 });
}

describe("createEngineSource", () => {
  it("다섯 경로를 토큰과 함께 불러 묶고, 결과에는 토큰이 없다", async () => {
    const fetchImpl = engineFetch();
    const result = await source(fetchImpl).loadDashboard();

    expect(result.failure).toBeNull();
    expect(result.source).toBe("engine");
    expect(result.fetchedAt).toBe("2026-12-28T00:06:00.000Z");
    expect(result.data?.account.mode).toBe("paper");
    const urls = fetchImpl.mock.calls.map(([input]) => String(input)).sort();
    expect(urls).toEqual([
      "http://127.0.0.1:8731/v1/account",
      "http://127.0.0.1:8731/v1/history",
      "http://127.0.0.1:8731/v1/orders",
      "http://127.0.0.1:8731/v1/safety",
      "http://127.0.0.1:8731/v1/targets/latest",
    ]);
    for (const [, init] of fetchImpl.mock.calls) {
      expect((init?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    }
    expect(JSON.stringify(result)).not.toContain(TOKEN);
  });

  it("empty와 broken은 실패가 아니라 그대로 넘긴다", async () => {
    const fetchImpl = engineFetch({
      "/v1/account": () => json({ status: "empty", as_of: null, problem: null, mode: null, positions: [] }),
      "/v1/orders": () => json({ status: "broken", as_of: null, problem: "journal.jsonl", orders: [] }),
    });
    const result = await source(fetchImpl).loadDashboard();
    expect(result.failure).toBeNull();
    expect(result.data?.account.status).toBe("empty");
    expect(result.data?.orders.status).toBe("broken");
  });

  it.each([
    [{}, "not_configured"],
    [{ ...ENV, ROBOFRAMEWORK_ENGINE_URL: "http://192.168.0.5:8731" }, "not_configured"],
    [{ ...ENV, ROBOFRAMEWORK_ENGINE_URL: "https://localhost:8731" }, "not_configured"],
  ])("설정이 없거나 이 컴퓨터가 아닌 주소면 부르지 않는다 (%o)", async (env, kind) => {
    const fetchImpl = engineFetch();
    const result = await source(fetchImpl, env).loadDashboard();
    expect(result.failure?.kind).toBe(kind);
    expect(result.data).toBeNull();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("[::1]과 localhost 주소는 받는다", async () => {
    for (const url of ["http://[::1]:9000", "http://localhost:9000"]) {
      const fetchImpl = engineFetch();
      const result = await source(fetchImpl, { ...ENV, ROBOFRAMEWORK_ENGINE_URL: url }).loadDashboard();
      expect(result.failure).toBeNull();
    }
  });

  it("토큰 파일이 없으면 닿지 못한 것으로 알린다", async () => {
    const fetchImpl = engineFetch();
    const result = await source(fetchImpl, ENV, async () => {
      throw new Error("ENOENT /acct/api/token");
    }).loadDashboard();
    expect(result.failure?.kind).toBe("unreachable");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("닿지 못함, 시간 초과, 401, JSON 아님, 이상한 답을 종류로 나누고 글에 토큰을 넣지 않는다", async () => {
    const cases: Array<[() => Response | Promise<Response>, string]> = [
      [() => Promise.reject(new TypeError(`fetch failed Bearer ${TOKEN}`)), "unreachable"],
      [() => new Promise<Response>(() => undefined), "timeout"],
      [() => json({ error: { code: "unauthorized", message: "no" } }, 401), "unauthorized"],
      [() => new Response("<html>", { status: 200 }), "bad_response"],
      [() => json({ hello: "world" }), "bad_response"],
      [() => json({ error: { code: "internal", message: "x" } }, 500), "bad_response"],
    ];
    for (const [respond, kind] of cases) {
      const fetchImpl = vi.fn(async (_input: string | URL | Request, init?: RequestInit) => {
        if (kind === "timeout") {
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
          });
        }
        return respond();
      });
      const result = await source(fetchImpl as never).loadDashboard();
      expect(result.failure?.kind, kind).toBe(kind);
      expect(result.data).toBeNull();
      expect(JSON.stringify(result)).not.toContain(TOKEN);
    }
  });

  it("정지는 까닭을 담아 보내고, 이미 정지면 그렇게 알린다", async () => {
    const fetchImpl = engineFetch({
      "/v1/safety/stop": () =>
        json({ status: "ok", stopped: true, already_halted: true, halt: { halted_at: "2026-12-28T00:09:30+00:00", reason: "desktop: x" } }),
    });
    const result = await source(fetchImpl).stopTrading("  화면에서 정지 ");
    expect(result).toEqual({ outcome: "stopped", stopped: true, alreadyHalted: true, haltedAt: "2026-12-28T00:09:30+00:00", message: null });
    const [input, init] = fetchImpl.mock.calls[0];
    expect(String(input)).toBe("http://127.0.0.1:8731/v1/safety/stop");
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(JSON.stringify({ reason: "화면에서 정지" }));

    await source(fetchImpl).stopTrading("");
    expect(fetchImpl.mock.calls[1][1]?.body).toBeUndefined();
  });

  it("stop_not_applied와 연결 실패는 정지되지 않았다고 안내하고 다시 보내지 않는다", async () => {
    const failed = engineFetch({
      "/v1/safety/stop": () => json({ error: { code: "stop_not_applied", message: "x" } }, 500),
    });
    const result = await source(failed).stopTrading("x");
    expect(result).toMatchObject({ outcome: "not_stopped", stopped: false });
    expect(result.message).toContain("정지되지 않았다. 주문이 계속 나갈 수 있다.");
    expect(result.message).toContain("증권사 앱");
    expect(result.message).not.toContain("거부");
    expect(failed).toHaveBeenCalledOnce();

    const down = vi.fn(async () => {
      throw new TypeError("fetch failed");
    });
    const offline = await source(down as never).stopTrading("x");
    expect(offline.outcome).toBe("not_stopped");
    expect(offline.message).toContain("엔진에 닿지 못했다");
    expect(down).toHaveBeenCalledOnce();
    expect(JSON.stringify(offline)).not.toContain(TOKEN);
  });
});

describe("정지 결과의 확실함", () => {
  it("엔진이 설정 깨짐으로 답한 때만 주문이 거부되고 있다고 알린다", async () => {
    const fetchImpl = engineFetch({
      "/v1/safety/stop": () => json({ error: { code: "stop_failed_settings_broken", message: "x" } }, 500),
    });
    const result = await source(fetchImpl).stopTrading("x");
    expect(result.outcome).toBe("not_stopped");
    expect(result.message).toContain("정지되지 않았다. 주문이 계속 나갈 수 있다.");
    expect(result.message).toContain("주문을 거부하고 있지만 정지는 걸리지 않았다");
    expect(result.message).toContain("설정을 고치는 순간 주문이 다시 나갈 수 있다");
    const notApplied = await source(
      engineFetch({ "/v1/safety/stop": () => json({ error: { code: "stop_not_applied", message: "x" } }, 500) }),
    ).stopTrading("x");
    expect(notApplied.message).toContain("python -m roboframework.risk halt");
    expect(notApplied.message).not.toContain("거부");
  });

  it("모르는 코드나 이상한 답은 정지되지 않았을 수 있다고 본다", async () => {
    for (const respond of [
      () => json({ error: { code: "halt_partial", message: "x" } }, 500),
      () => json({ error: { code: "stop_failed", message: "x" } }, 500),
      () => json({ error: { code: "internal", message: "OSError" } }, 500),
      () => json({ error: { code: "constructor", message: "x" } }, 500),
      () => json({ status: "ok", stopped: false }),
      () => new Response("<html>", { status: 502 }),
    ]) {
      const result = await source(engineFetch({ "/v1/safety/stop": respond })).stopTrading("x");
      expect(result.outcome).toBe("maybe");
      expect(result.message).toContain("정지되지 않았을 수 있다");
    }
  });

  it("보내기 전 실패와 401은 정지되지 않은 것이 확실하고, 시간 초과는 모른다", async () => {
    const notConfigured = await source(engineFetch(), {}).stopTrading("x");
    expect(notConfigured.outcome).toBe("not_stopped");
    const rejected = await source(engineFetch({ "/v1/safety/stop": () => json({ error: { code: "unauthorized" } }, 401) })).stopTrading("x");
    expect(rejected.outcome).toBe("not_stopped");
    const slow = vi.fn(
      async (_input: string | URL | Request, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => init?.signal?.addEventListener("abort", () => reject(new Error("aborted")))),
    );
    const late = await source(slow as never).stopTrading("x");
    expect(late.outcome).toBe("maybe");
  });

  it("제한 시간은 응답 본문을 읽는 데까지 건다", async () => {
    const stalled = vi.fn(async () => ({ status: 200, json: () => new Promise<unknown>(() => undefined) }) as unknown as Response);
    const result = await source(stalled as never).loadDashboard();
    expect(result.failure?.kind).toBe("timeout");
    const stop = await source(stalled as never).stopTrading("x");
    expect(stop.outcome).toBe("maybe");
  });
});
