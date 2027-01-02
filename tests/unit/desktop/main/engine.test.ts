// 엔진 API를 부르는 쪽을 가짜 fetch로 검사한다. 실제 엔진은 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it, vi } from "vitest";
import { sampleCandidates } from "../../../../src/desktop/main/sampleCandidates";

import { connectionNotMade, createEngineSource } from "../../../../src/desktop/main/engine";
import { createPendingTracker, stopOutcome, trackMoneySources } from "../../../../src/desktop/main/pending";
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
      throw new TypeError("fetch failed", { cause: Object.assign(new Error("connect"), { code: "ECONNREFUSED" }) });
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

describe("회원 계정", () => {
  const PASSWORD = "pw-should-never-leak-1234";
  const SESSION = {
    status: "signed_in",
    problem: null,
    email: "a***@example.com",
    email_confirmed: true,
    owner_bound: true,
    owner_matches: true,
    uploads: "on",
  };

  it("로그인 상태를 토큰과 함께 읽는다", async () => {
    const fetchImpl = engineFetch({ "/v1/auth/session": () => json(SESSION) });
    const result = await source(fetchImpl).loadSession();
    expect(result).toEqual({ session: SESSION, failure: null });
    expect((fetchImpl.mock.calls[0][1]?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    const broken = await source(engineFetch({ "/v1/auth/session": () => json({ status: "weird" }) })).loadSession();
    expect(broken.failure?.kind).toBe("bad_response");
    const offline = await source(vi.fn(async () => Promise.reject(new Error("ECONNREFUSED"))) as never).loadSession();
    expect(offline.failure?.kind).toBe("unreachable");
  });

  it("로그인과 회원가입은 본문에 이메일과 비밀번호를 담아 POST하고, 결과에는 비밀번호가 없다", async () => {
    const fetchImpl = engineFetch({
      "/v1/auth/sign-in": () => json({ status: "ok", email: "a***@example.com", email_confirmed: true, owner_bound: true }),
      "/v1/auth/sign-up": () =>
        json({ status: "ok", signed_in: false, needs_confirmation: true, email: "a***@example.com", owner_bound: false }),
    });
    const signedIn = await source(fetchImpl).signIn("a@example.com", PASSWORD);
    expect(signedIn).toEqual({ ok: true, code: null, signedIn: true, needsConfirmation: false, email: "a***@example.com" });
    const [input, init] = fetchImpl.mock.calls[0];
    expect(String(input)).toBe("http://127.0.0.1:8731/v1/auth/sign-in");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ email: "a@example.com", password: PASSWORD });
    const signedUp = await source(fetchImpl).signUp("a@example.com", PASSWORD);
    expect(signedUp).toMatchObject({ ok: true, signedIn: false, needsConfirmation: true });
    expect(JSON.stringify([signedIn, signedUp])).not.toContain(PASSWORD);
  });

  it.each([
    [400, "invalid_credentials"],
    [409, "user_exists"],
    [409, "other_user"],
    [503, "supabase_unreachable"],
    [503, "not_configured"],
    [429, "rate_limited"],
  ])("실패 %i %s는 그 code를 준다", async (status, code) => {
    const fetchImpl = engineFetch({ "/v1/auth/sign-in": () => json({ error: { code, message: "fixed" } }, status) });
    const result = await source(fetchImpl).signIn("a@example.com", PASSWORD);
    expect(result).toEqual({ ok: false, code, signedIn: false, needsConfirmation: false, email: null });
  });

  it("엔진에 닿지 못하거나 설정이 없으면 그 종류를 code로 준다", async () => {
    const down = vi.fn(async () =>
      Promise.reject(new TypeError(`fetch failed ${PASSWORD}`, { cause: Object.assign(new Error(PASSWORD), { code: "ECONNREFUSED" }) })),
    );
    const offline = await source(down as never).signIn("a@example.com", PASSWORD);
    expect(offline).toMatchObject({ ok: false, code: "unreachable" });
    expect(JSON.stringify(offline)).not.toContain(PASSWORD);
    // 까닭을 모르는 실패는 엔진이 받았을 수 있어 dropped다.
    const unknown = await source(vi.fn(async () => Promise.reject(new Error(`ECONNREFUSED ${PASSWORD}`))) as never).signIn("a@example.com", PASSWORD);
    expect(unknown).toMatchObject({ ok: false, code: "dropped" });
    expect(JSON.stringify(unknown)).not.toContain(PASSWORD);
    const notConfigured = await source(engineFetch(), {}).signIn("a@example.com", PASSWORD);
    expect(notConfigured.code).toBe("not_configured");
    const odd = await source(engineFetch({ "/v1/auth/sign-in": () => new Response("<html>", { status: 502 }) })).signIn("a@example.com", PASSWORD);
    expect(odd.code).toBe("bad_response");
  });

  it("로그아웃은 본문 없이 POST한다", async () => {
    const fetchImpl = engineFetch({ "/v1/auth/sign-out": () => json({ status: "ok", signed_in: false }) });
    const result = await source(fetchImpl).signOut();
    expect(result).toMatchObject({ ok: true, signedIn: false });
    expect(fetchImpl.mock.calls[0][1]?.body).toBeUndefined();
  });

  it("회원 계정 요청은 읽기보다 긴 제한 시간을 쓴다", async () => {
    vi.useFakeTimers();
    try {
      const slow = vi.fn(
        async (_input: string | URL | Request, init?: RequestInit) =>
          new Promise<Response>((resolve, reject) => {
            setTimeout(() => resolve(json({ status: "ok", email: null })), 3000);
            init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
          }),
      );
      const auth = createEngineSource(ENV, { fetch: slow as never, readFile: async () => TOKEN, now: NOW, timeoutMs: 1000, authTimeoutMs: 5000 });
      const pending = auth.signIn("a@example.com", PASSWORD);
      await vi.advanceTimersByTimeAsync(3500);
      expect((await pending).ok).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("연결 실패의 확실함", () => {
  const coded = (code: string) => new TypeError("fetch failed", { cause: Object.assign(new Error("x"), { code }) });

  it("연결이 맺어지지 않은 실패만 정지되지 않았다고 단정한다", async () => {
    for (const code of ["ECONNREFUSED", "ENOTFOUND", "EHOSTUNREACH"]) {
      const result = await source(vi.fn(async () => Promise.reject(coded(code))) as never).stopTrading("x");
      expect(result.outcome).toBe("not_stopped");
    }
    const aggregate = new TypeError("fetch failed", {
      cause: new AggregateError([Object.assign(new Error("a"), { code: "ECONNREFUSED" })]),
    });
    expect(connectionNotMade(aggregate)).toBe(true);
  });

  it("보낸 뒤 끊긴 것과 까닭을 모르는 실패는 모름이다", async () => {
    for (const error of [coded("ECONNRESET"), coded("UND_ERR_SOCKET"), coded("EPIPE"), new TypeError("fetch failed"), new Error("ECONNREFUSED")]) {
      const result = await source(vi.fn(async () => Promise.reject(error)) as never).stopTrading("x");
      expect(result.outcome).toBe("maybe");
      expect(result.message).toContain("정지되지 않았을 수 있다");
    }
  });

  it("키와 로그인의 바꾸는 요청은 보낸 뒤 끊기면 dropped, 맺지 못했으면 unreachable이다", async () => {
    const reset = source(vi.fn(async () => Promise.reject(coded("ECONNRESET"))) as never);
    expect((await reset.deleteKey("GEMINI_API_KEY")).code).toBe("dropped");
    expect((await reset.setKey("GEMINI_API_KEY", "v")).code).toBe("dropped");
    expect((await reset.signIn("a@example.com", "pw")).code).toBe("dropped");
    expect((await reset.signOut()).code).toBe("dropped");
    const refused = source(vi.fn(async () => Promise.reject(coded("ECONNREFUSED"))) as never);
    expect((await refused.deleteKey("GEMINI_API_KEY")).code).toBe("unreachable");
    expect((await refused.signOut()).code).toBe("unreachable");
  });

  it("읽기에서는 둘 다 닿지 못함이다", async () => {
    const reset = await source(vi.fn(async () => Promise.reject(coded("ECONNRESET"))) as never).loadDashboard();
    expect(reset.failure?.kind).toBe("unreachable");
  });
});

describe("키 관리", () => {
  const VALUE = "key-value-should-never-leak-9876";
  const KEYS = {
    status: "ok",
    problem: null,
    store_exists: true,
    live_keys: "market_data_only",
    keys: [
      {
        name: "KIS_APP_KEY",
        group: "broker",
        purpose: "실전",
        mode: "live",
        use: "market_data_only",
        stored: true,
        updated_at: null,
        services: ["collection", "realtime"],
      },
    ],
  };
  const REACH = { service: "trading", key_file: "secrets-trading.json", when: "after_split_and_restart", command: "uv run x" };

  it("키 목록을 토큰과 함께 읽는다", async () => {
    const fetchImpl = engineFetch({ "/v1/keys": () => json(KEYS) });
    expect(await source(fetchImpl).loadKeys()).toEqual({ keys: KEYS, failure: null });
    expect((fetchImpl.mock.calls[0][1]?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    const odd = await source(engineFetch({ "/v1/keys": () => json({ status: "ok" }) })).loadKeys();
    expect(odd.failure?.kind).toBe("bad_response");
    const broken = await source(engineFetch({ "/v1/keys": () => json({ ...KEYS, status: "broken", problem: "secrets.json" }) })).loadKeys();
    expect(broken.keys?.status).toBe("broken");
  });

  it("넣기는 PUT 본문에 값을 담고, 결과에는 값이 없다", async () => {
    const fetchImpl = engineFetch({
      "/v1/keys/KIS_PAPER_APP_KEY": () =>
        json({ status: "ok", name: "KIS_PAPER_APP_KEY", created: false, stored: true, updated_at: "2026-12-28T00:10:00+00:00", reaches: [REACH, { bad: 1 }] }),
    });
    const result = await source(fetchImpl).setKey("KIS_PAPER_APP_KEY", VALUE);
    expect(result).toEqual({
      ok: true,
      code: null,
      name: "KIS_PAPER_APP_KEY",
      created: false,
      existed: null,
      updatedAt: "2026-12-28T00:10:00+00:00",
      reaches: [REACH],
    });
    const [input, init] = fetchImpl.mock.calls[0];
    expect(String(input)).toBe("http://127.0.0.1:8731/v1/keys/KIS_PAPER_APP_KEY");
    expect(init?.method).toBe("PUT");
    expect(JSON.parse(String(init?.body))).toEqual({ value: VALUE });
    expect(JSON.stringify(result)).not.toContain(VALUE);
  });

  it("지우기는 본문 없이 DELETE한다", async () => {
    const fetchImpl = engineFetch({
      "/v1/keys/GEMINI_API_KEY": () => json({ status: "ok", name: "GEMINI_API_KEY", existed: true, stored: false, reaches: [] }),
    });
    const result = await source(fetchImpl).deleteKey("GEMINI_API_KEY");
    expect(result).toMatchObject({ ok: true, existed: true, reaches: [] });
    expect(fetchImpl.mock.calls[0][1]?.method).toBe("DELETE");
    expect(fetchImpl.mock.calls[0][1]?.body).toBeUndefined();
  });

  it.each([
    [400, "bad_value"],
    [404, "unknown_key"],
    [409, "trading_running"],
    [409, "account_in_use"],
    [500, "store_broken"],
    [500, "key_file_problem"],
    [500, "journal_broken"],
  ])("실패 %i %s는 그 code를 준다", async (status, code) => {
    const fetchImpl = engineFetch({ "/v1/keys/KIS_PAPER_ACCOUNT_NO": () => json({ error: { code, message: "fixed" } }, status) });
    const result = await source(fetchImpl).setKey("KIS_PAPER_ACCOUNT_NO", VALUE);
    expect(result).toMatchObject({ ok: false, code, name: "KIS_PAPER_ACCOUNT_NO", reaches: [] });
  });

  it("엔진에 닿지 못하면 그 종류를 code로 주고 값을 넣지 않는다", async () => {
    const down = vi.fn(async () => Promise.reject(new TypeError(`fetch failed ${VALUE}`, { cause: Object.assign(new Error("x"), { code: "ECONNREFUSED" }) })));
    const result = await source(down as never).setKey("GEMINI_API_KEY", VALUE);
    expect(result).toMatchObject({ ok: false, code: "unreachable" });
    expect(JSON.stringify(result)).not.toContain(VALUE);
  });
});

describe("로그인 제한 시간의 기본값", () => {
  it("엔진이 Supabase를 기다리는 30초보다 길다", async () => {
    vi.useFakeTimers();
    try {
      const slow = vi.fn(
        async (_input: string | URL | Request, init?: RequestInit) =>
          new Promise<Response>((resolve, reject) => {
            setTimeout(() => resolve(json({ error: { code: "supabase_unreachable", message: "x" } }, 503)), 31000);
            init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
          }),
      );
      const auth = createEngineSource(ENV, { fetch: slow as never, readFile: async () => TOKEN, now: NOW });
      const pending = auth.signIn("a@example.com", "pw");
      await vi.advanceTimersByTimeAsync(32000);
      expect((await pending).code).toBe("supabase_unreachable");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("모델 관리", () => {
  it.each(["empty", "confirmed", "broken", "in-use"])("모델 후보 %s의 GET은 부분 읽기 결과와 순서를 보존한다", async (scene) => {
    const sample = await sampleCandidates(scene).loadModelCandidates();
    const fetchImpl = engineFetch({ "/v1/models/candidates": () => json(sample.data) });
    expect(await source(fetchImpl).loadModelCandidates()).toEqual(sample);
    expect(fetchImpl).toHaveBeenCalledOnce();
    const [[url, init]] = fetchImpl.mock.calls;
    expect(String(url)).toBe("http://127.0.0.1:8731/v1/models/candidates");
    expect(init?.method ?? "GET").toBe("GET");
    expect(init?.body).toBeUndefined();
  });

  it("모델 후보 404와 모양이 틀린 200을 구분한다", async () => {
    const old = source(engineFetch({ "/v1/models/candidates": () => json({ error: { code: "not_found", message: "" } }, 404) }));
    expect((await old.loadModelCandidates()).failure?.code).toBe("not_found");
    const invalid = source(engineFetch({ "/v1/models/candidates": () => json({ next: [] }) }));
    expect((await invalid.loadModelCandidates()).failure?.code).toBe("bad_response");
  });

  it("세 경로를 토큰과 함께 GET으로 부르고 JSON을 그대로 돌려준다", async () => {
    const list = { kind: "allocation", attempt_count: 1, broken_count: 0, attempts: [{ number: 2, status: "succeeded" }] };
    const fetchImpl = engineFetch({
      "/v1/models/current": () => json({ prediction: null, allocation: null, reason: "목표 파일 없음" }),
      "/v1/models/attempts": () => json(list),
      "/v1/models/attempts/allocation/2": () => json({ number: 2, status: "succeeded", folds: [] }),
    });
    const engine = source(fetchImpl);
    expect(await engine.loadCurrentModels()).toEqual({ data: { prediction: null, allocation: null, reason: "목표 파일 없음" }, failure: null });
    expect(await engine.listAttempts("allocation")).toEqual({ data: list, failure: null });
    expect((await engine.showAttempt("allocation", 2)).data?.number).toBe(2);
    const urls = fetchImpl.mock.calls.map(([input]) => String(input));
    expect(urls).toEqual([
      "http://127.0.0.1:8731/v1/models/current",
      "http://127.0.0.1:8731/v1/models/attempts?kind=allocation",
      "http://127.0.0.1:8731/v1/models/attempts/allocation/2",
    ]);
    for (const [, init] of fetchImpl.mock.calls) {
      expect(init?.method ?? "GET").toBe("GET");
      expect((init?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    }
  });

  it("설정 없음, 없는 번호, 닿지 못함을 code로 알린다", async () => {
    const fetchImpl = engineFetch({
      "/v1/models/current": () => json({ error: { code: "not_configured", message: "ROBOFRAMEWORK_JOURNAL_DIR is not set" } }, 503),
      "/v1/models/attempts/prediction/99": () => json({ error: { code: "attempt_not_found", message: "no attempt 99" } }, 404),
      "/v1/models/attempts": () => Promise.reject(new TypeError("fetch failed", { cause: Object.assign(new Error("c"), { code: "ECONNREFUSED" }) })),
    });
    const engine = source(fetchImpl);
    expect((await engine.loadCurrentModels()).failure?.code).toBe("not_configured");
    expect((await engine.showAttempt("prediction", 99)).failure?.code).toBe("attempt_not_found");
    const unreachable = await engine.listAttempts("prediction");
    expect(unreachable.failure?.code).toBe("unreachable");
    expect(JSON.stringify(unreachable)).not.toContain(TOKEN);
  });
});

describe("안전 상태를 따로 듣기(4.1)", () => {
  it("다른 읽기가 실패해도 안전 상태를 주고, 안전 상태가 깨졌거나 실패하면 정지 안 됨으로 말하지 않는다", async () => {
    const broken = () => json({ error: { code: "internal", message: "x" } }, 500);
    const load = async (overrides: Parameters<typeof engineFetch>[0]) => {
      const heard = vi.fn();
      const begin = vi.fn(() => heard);
      const engine = source(engineFetch(overrides));
      engine.watchSafety?.(begin);
      const result = await engine.loadDashboard();
      await new Promise((done) => setTimeout(done, 0));
      expect(begin).toHaveBeenCalledOnce();
      return { result, heard: heard.mock.calls };
    };
    const safety = (settings_ok: boolean, halted: boolean) => () => json({ status: "ok", settings_ok, halted });
    const partial = await load({ "/v1/history": broken, "/v1/safety": safety(true, false) });
    expect(partial.result.data).toBeNull();
    expect(partial.result.failure?.kind).toBe("bad_response");
    expect(partial.heard).toEqual([[false]]);
    expect((await load({ "/v1/safety": safety(true, true) })).heard).toEqual([[true]]);
    expect((await load({ "/v1/safety": safety(false, false) })).heard).toEqual([[null]]);
    expect((await load({ "/v1/safety": broken })).heard).toEqual([]);
  });

  it("다른 읽기가 늘 실패해도 앱 밖에서 푼 정지를 잊어, 다시 누른 정지의 실패를 알린다", async () => {
    const tracker = createPendingTracker();
    const engine = trackMoneySources(
      source(
        engineFetch({
          "/v1/history": () => json({}, 500),
          "/v1/safety": () => json({ status: "ok", settings_ok: true, halted: false }),
        }),
      ),
      tracker,
    );
    const stop = (outcome: "stopped" | "not_stopped") =>
      tracker.track("stop", Promise.resolve({ outcome, stopped: outcome === "stopped", alreadyHalted: false, haltedAt: null, message: null }), stopOutcome);
    await stop("stopped");
    await engine.loadDashboard();
    await new Promise((done) => setTimeout(done, 0));
    void stop("not_stopped");
    expect(await tracker.settled(1000)).toEqual([{ kind: "stop", outcome: "failed" }]);
  });
});

describe("앱이 띄운 엔진의 토큰 파일", () => {
  it("부를 때마다 getter의 토큰 파일을 쓰고, 없으면 부르지 않는다", async () => {
    const fetchImpl = engineFetch();
    let file: string | null = null;
    const readFile = vi.fn(async (path: string) => `${TOKEN}-${path}\n`);
    const engine = createEngineSource(
      { ROBOFRAMEWORK_ENGINE_URL: "http://127.0.0.1:8731" },
      { fetch: fetchImpl as unknown as typeof fetch, readFile, now: NOW, timeoutMs: 50, tokenFile: () => file },
    );
    const waiting = await engine.loadDashboard();
    expect(waiting.failure?.kind).toBe("unreachable");
    expect(waiting.failure?.message).toContain("시작 화면");
    expect(fetchImpl).not.toHaveBeenCalled();
    file = "/launched/token";
    expect((await engine.loadDashboard()).failure).toBeNull();
    expect(readFile).toHaveBeenCalledWith("/launched/token");
  });
});

describe("입출금 기록(POST /v1/accounts/{account}/transfers)", () => {
  const PATH = "/v1/accounts/live/transfers";
  const OK = { status: "ok", account: "live", amount: "-500000", note: "출금", recorded_at: "2027-01-01T09:00:00+00:00" };
  const refusal = (status: number, code: string, account: string | null = "live") => () =>
    json({ ...(account === null ? {} : { account }), error: { code, message: code } }, status);

  it("고른 계좌의 경로로 금액과 메모를 보내고, 같은 계좌와 금액의 201만 기록으로 본다", async () => {
    const fetchImpl = engineFetch({ [PATH]: () => json(OK, 201) });
    const result = await source(fetchImpl).recordTransfer!("live", "-500000", "출금");
    expect(result).toEqual({ outcome: "recorded", account: "live", amount: "-500000", note: "출금", recordedAt: OK.recorded_at, code: null, message: null });
    const [input, init] = fetchImpl.mock.calls[0];
    expect(new URL(String(input)).pathname).toBe(PATH);
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("Idempotency-Key")).toMatch(/^[a-f0-9-]{36}$/);
    expect(JSON.parse(String(init?.body))).toEqual({ amount: "-500000", note: "출금" });
    const paper = engineFetch({ "/v1/accounts/paper/transfers": () => json({ ...OK, account: "paper", amount: "1000", note: "" }, 201) });
    await source(paper).recordTransfer!("paper", "1000", "");
    expect(JSON.parse(String(paper.mock.calls[0][1]?.body))).toEqual({ amount: "1000" });
  });

  it("같은 요청 번호의 중복 응답을 이미 기록된 결과로 읽는다", async () => {
    const requestId = "test-transfer-key";
    const fetchImpl = engineFetch({ [PATH]: () => json({ ...OK, request_id: requestId, duplicate: true }, 200) });
    const engine = source(fetchImpl);
    expect(await engine.recordTransfer!("live", "-500000", "출금", requestId)).toMatchObject({ outcome: "recorded", duplicate: true, recordedAt: OK.recorded_at });
    expect(new Headers(fetchImpl.mock.calls[0][1]?.headers).get("Idempotency-Key")).toBe(requestId);
    expect(await engine.recordTransfer!("live", "-500000", "출금", "other-key")).toMatchObject({ outcome: "unknown", code: "bad_response" });
  });

  it("다른 계좌나 다른 금액의 201, 읽을 수 없는 답은 기록됐는지 모른다", async () => {
    for (const body of [{ ...OK, account: "paper" }, { ...OK, amount: "-50000" }, { status: "ok" }, "oops"]) {
      const fetchImpl = engineFetch({ [PATH]: () => json(body, 201) });
      expect(await source(fetchImpl).recordTransfer!("live", "-500000", "출금")).toMatchObject({ outcome: "unknown", code: "bad_response" });
    }
  });

  it.each([
    [400, "invalid_request"],
    [404, "not_found"],
    [409, "wrong_account"],
    [409, "journal_locked"],
    [409, "idempotency_conflict"],
    [409, "not_adopted"],
    [503, "not_configured"],
    [503, "account_not_configured"],
  ])("%i %s는 기록하지 않은 것이 확실하다", async (status, code) => {
    const fetchImpl = engineFetch({ [PATH]: refusal(status, code) });
    expect(await source(fetchImpl).recordTransfer!("live", "-500000", "")).toMatchObject({ outcome: "refused", account: "live", code });
  });

  it("엔진 안의 오류, 다른 계좌의 거절, 시간 초과와 끊김은 모르고, 보내기 전 실패와 토큰 거절은 거부다", async () => {
    for (const make of [refusal(500, "journal_error"), refusal(500, "transfer_unwritable"), refusal(500, "internal", null),
      refusal(409, "journal_locked", "paper"), () => new Response("oops", { status: 502 })]) {
      expect(await source(engineFetch({ [PATH]: make })).recordTransfer!("live", "1000", "")).toMatchObject({ outcome: "unknown" });
    }
    const slow = engineFetch({ [PATH]: () => new Promise<Response>(() => undefined) });
    expect(await source(slow).recordTransfer!("live", "1000", "")).toMatchObject({ outcome: "unknown", code: "timeout" });
    const dropped = engineFetch({ [PATH]: () => Promise.reject(Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNRESET" } })) });
    expect(await source(dropped).recordTransfer!("live", "1000", "")).toMatchObject({ outcome: "unknown", code: "unreachable" });
    const closed = engineFetch({ [PATH]: () => Promise.reject(Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } })) });
    expect(await source(closed).recordTransfer!("live", "1000", "")).toMatchObject({ outcome: "refused", code: "unreachable" });
    const unauthorized = engineFetch({ [PATH]: refusal(401, "unauthorized", null) });
    expect(await source(unauthorized).recordTransfer!("live", "1000", "")).toMatchObject({ outcome: "refused", code: "unauthorized" });
  });

  it("보내는 중에 창을 닫으면 닫기를 미루고, 모르는 결과와 실패를 알린다", async () => {
    const tracker = createPendingTracker();
    let answer: (response: Response) => void = () => undefined;
    const fetchImpl = engineFetch({ [PATH]: () => new Promise<Response>((resolve) => (answer = resolve)) });
    const engine = trackMoneySources(createEngineSource(ENV, { fetch: fetchImpl as unknown as typeof fetch, readFile: async () => `${TOKEN}\n`, now: NOW, timeoutMs: 5000 }), tracker);
    const request = engine.recordTransfer!("live", "1000", "");
    const settled = tracker.settled(1000);
    await vi.waitFor(() => expect(fetchImpl).toHaveBeenCalled());
    answer(json({ error: { code: "journal_error", message: "x" } }, 500));
    await request;
    expect(await settled).toEqual([{ kind: "transfer", outcome: "unsure" }]);
  });
});

describe("자동 투자(GET·PUT /v1/auto-trading)", () => {
  const OFF = { enabled: false, changed_at: "2026-12-28T00:10:00+00:00", changed_by: "app", reason: "쉰다", problem: null };

  it("읽기는 상태를 그대로 주고, enabled가 참·거짓이 아니면 읽을 수 없는 답이다", async () => {
    const ok = await source(engineFetch({ "/v1/auto-trading": () => json(OFF) })).loadAutoTrading();
    expect(ok).toEqual({ state: OFF, failure: null });
    const broken = await source(engineFetch({ "/v1/auto-trading": () => json({ enabled: "yes" }) })).loadAutoTrading();
    expect(broken).toMatchObject({ state: null, failure: { code: "bad_response" } });
    const missing = await source(
      engineFetch({ "/v1/auto-trading": () => json({ error: { code: "not_configured", message: "no account dir" } }, 503) }),
    ).loadAutoTrading();
    expect(missing).toMatchObject({ state: null, failure: { code: "not_configured" } });
  });

  it("바꾸기는 PUT으로 enabled와 까닭을 보내고 바뀐 상태를 준다. 까닭이 비면 보내지 않는다", async () => {
    const fetchImpl = engineFetch({ "/v1/auto-trading": () => json(OFF) });
    const change = await source(fetchImpl).setAutoTrading(false, "  쉰다 ");
    expect(change).toEqual({ outcome: "changed", state: OFF, code: null, message: null });
    const [, init] = fetchImpl.mock.calls[0];
    expect(init?.method).toBe("PUT");
    expect(JSON.parse(String(init?.body))).toEqual({ enabled: false, reason: "쉰다" });
    await source(fetchImpl).setAutoTrading(true, "   ");
    expect(JSON.parse(String(fetchImpl.mock.calls[1][1]?.body))).toEqual({ enabled: true });
  });

  it("실계좌에서 켜기는 live_account로 거부된다(바뀌지 않음이 확실)", async () => {
    const fetchImpl = engineFetch({
      "/v1/auto-trading": () => json({ error: { code: "live_account", message: "refusing to enable on a live account" } }, 409),
    });
    expect(await source(fetchImpl).setAutoTrading(true, "")).toMatchObject({ outcome: "refused", code: "live_account", state: null });
  });

  it("보낸 뒤 시간 초과나 끊김은 모름, 보내기 전 실패와 토큰 거절은 거부다", async () => {
    const slow = engineFetch({ "/v1/auto-trading": () => new Promise<Response>(() => undefined) });
    expect(await source(slow).setAutoTrading(false, "")).toMatchObject({ outcome: "unknown", code: "timeout" });
    const dropped = engineFetch({
      "/v1/auto-trading": () => Promise.reject(Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNRESET" } })),
    });
    expect(await source(dropped).setAutoTrading(false, "")).toMatchObject({ outcome: "unknown", code: "unreachable" });
    const refused = engineFetch({
      "/v1/auto-trading": () => Promise.reject(Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } })),
    });
    expect(await source(refused).setAutoTrading(false, "")).toMatchObject({ outcome: "refused", code: "unreachable" });
    const noToken = await source(engineFetch(), ENV, async () => {
      throw new Error("ENOENT");
    }).setAutoTrading(false, "");
    expect(noToken).toMatchObject({ outcome: "refused" });
    const unauthorized = engineFetch({ "/v1/auto-trading": () => json({ error: { code: "unauthorized", message: "no" } }, 401) });
    expect(await source(unauthorized).setAutoTrading(true, "")).toMatchObject({ outcome: "refused", code: "unauthorized" });
    const odd = engineFetch({ "/v1/auto-trading": () => new Response("oops", { status: 502 }) });
    expect(await source(odd).setAutoTrading(true, "")).toMatchObject({ outcome: "unknown" });
    // 엔진 안의 오류는 바꾸는 도중에 났을 수 있다.
    const internal = async () => json({ error: { code: "internal", message: "OSError" } }, 500);
    expect(await source(internal as never).setAutoTrading(true, "")).toMatchObject({ outcome: "unknown", code: "internal" });
    const badBody = engineFetch({ "/v1/auto-trading": () => json({ status: "ok" }) });
    expect(await source(badBody).setAutoTrading(true, "")).toMatchObject({ outcome: "unknown", code: "bad_response" });
  });
});
