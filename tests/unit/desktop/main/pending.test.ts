// 보내는 중 닫기(4.1): 긴급 정지·자동 투자·키의 요청을 세고, 답을 기다리는 동안 창 닫기를 미룬다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { readdirSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

import type { AccountsResult } from "../../../../src/desktop/main/accounts";
import type { AutoTradingChange, KeyChangeResult, StopResult, TransferResult } from "../../../../src/desktop/main/contract";
import {
  CLOSE_WAIT_MS,
  autoOutcome,
  createPendingTracker,
  holdClose,
  keyOutcome,
  pendingCloseMessage,
  stopOutcome,
  trackMoneySources,
  transferOutcome,
  type ClosableWindow,
} from "../../../../src/desktop/main/pending";

function deferred<T>() {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((done) => (resolve = done));
  return { promise, resolve };
}

function fakeWindow() {
  let listener: ((event: { preventDefault: () => void }) => void) | null = null;
  const window: ClosableWindow & { closes: number; tryClose: () => boolean } = {
    closes: 0,
    on: (_event, handler) => {
      listener = handler;
    },
    close: () => {
      window.closes += 1;
      window.tryClose();
    },
    // 닫기를 누른 것처럼 close 이벤트를 낸다. 막혔으면 거짓.
    tryClose: () => {
      let blocked = false;
      listener?.({ preventDefault: () => (blocked = true) });
      return !blocked;
    },
  };
  return window;
}

const STOPPED: StopResult = { outcome: "stopped", stopped: true, alreadyHalted: false, haltedAt: null, message: null };

afterEach(() => {
  vi.useRealTimers();
});

describe("보내는 중 닫기", () => {
  it("감싼 쪽은 바꾸는 요청만 세고 결과와 읽기는 그대로다", async () => {
    const tracker = createPendingTracker();
    const stop = deferred<StopResult>();
    const source = {
      stopTrading: vi.fn((_reason: string) => stop.promise),
      loadDashboard: vi.fn(async () => "read"),
      setAutoTrading: vi.fn(async (): Promise<AutoTradingChange> => ({ outcome: "changed", state: null, code: null, message: null })),
      deleteKey: vi.fn(async (name: string): Promise<KeyChangeResult> => ({ ok: true, code: null, name, created: null, existed: true, updatedAt: null, reaches: [] })),
    };
    const wrapped = trackMoneySources(source as never, tracker) as unknown as typeof source;
    const pendingStop = wrapped.stopTrading("까닭");
    expect(source.stopTrading).toHaveBeenCalledWith("까닭");
    expect(tracker.kinds()).toEqual(["stop"]);
    expect(await wrapped.loadDashboard()).toBe("read");
    expect(tracker.kinds()).toEqual(["stop"]);
    stop.resolve(STOPPED);
    expect(await pendingStop).toBe(STOPPED);
    await Promise.resolve();
    expect(tracker.kinds()).toEqual([]);
    await wrapped.deleteKey("GEMINI_API_KEY");
    expect(tracker.kinds()).toEqual([]);
  });

  it("실패한 요청도 끝난 것으로 센다", async () => {
    const tracker = createPendingTracker();
    await expect(tracker.track("key", Promise.reject(new Error("x")), keyOutcome)).rejects.toThrow("x");
    expect(tracker.kinds()).toEqual([]);
    expect(await tracker.settled(10)).toEqual([]);
  });

  it("결과를 성공, 확실하지 않음, 확실한 실패로 가른다", () => {
    const stop = (outcome: StopResult["outcome"]): StopResult => ({ ...STOPPED, outcome, stopped: outcome === "stopped" });
    expect([stopOutcome(stop("stopped")), stopOutcome(stop("not_stopped")), stopOutcome(stop("maybe"))]).toEqual(["done", "failed", "unsure"]);
    const auto = (outcome: AutoTradingChange["outcome"]): AutoTradingChange => ({ outcome, state: null, code: null, message: null });
    expect([autoOutcome(auto("changed")), autoOutcome(auto("refused")), autoOutcome(auto("unknown"))]).toEqual(["done", "failed", "unsure"]);
    const key = (ok: boolean, code: string | null): KeyChangeResult => ({ ok, code, name: "K", created: null, existed: null, updatedAt: null, reaches: [] });
    expect(keyOutcome(key(true, null))).toBe("done");
    expect(new Set(["timeout", "dropped", "bad_response", "http_500", "internal", null].map((code) => keyOutcome(key(false, code))))).toEqual(new Set(["unsure"]));
    // 보내기 전의 실패와 엔진의 거절은 바뀌지 않은 것이 확실하다.
    expect(new Set(["unreachable", "not_configured", "unauthorized", "unknown_key", "bad_value"].map((code) => keyOutcome(key(false, code))))).toEqual(new Set(["failed"]));
  });

  it("닫기를 미루는 동안 확실하지 않게 끝난 요청은 한도 전이라도 그 종류를 준다", async () => {
    const tracker = createPendingTracker();
    const stop = deferred<StopResult>();
    const auto = deferred<AutoTradingChange>();
    const source = { stopTrading: (_reason: string) => stop.promise, setAutoTrading: (_enabled: boolean, _reason: string) => auto.promise };
    const wrapped = trackMoneySources(source as never, tracker) as unknown as typeof source;
    void wrapped.stopTrading("");
    void wrapped.setAutoTrading(false, "");
    const waiting = tracker.settled(60000);
    auto.resolve({ outcome: "changed", state: null, code: null, message: null });
    stop.resolve({ ...STOPPED, outcome: "maybe", stopped: false });
    expect(await waiting).toEqual([{ kind: "stop", outcome: "unsure" }]);
    // 기다리기 전에 끝난 것은 화면이 이미 보였으므로 다음 닫기에 넘기지 않는다.
    expect(await tracker.settled(10)).toEqual([]);
    const key = deferred<KeyChangeResult>();
    void tracker.track("key", key.promise, keyOutcome);
    const next = tracker.settled(60000);
    key.resolve({ ok: true, code: null, name: "K", created: true, existed: null, updatedAt: null, reaches: [] });
    expect(await next).toEqual([]);
  });

  it("거부된 요청은 확실하지 않게 끝난 것이다", async () => {
    const tracker = createPendingTracker();
    const failing = deferred<never>();
    const work = failing.promise.then(() => Promise.reject(new Error("x")));
    work.catch(() => undefined);
    void tracker.track("auto", work, autoOutcome);
    const waiting = tracker.settled(60000);
    failing.resolve(undefined as never);
    expect(await waiting).toEqual([{ kind: "auto", outcome: "unsure" }]);
  });

  it("미루는 동안 요청이 timeout이나 maybe로 끝나면 한도를 기다리지 않고 알린 뒤 닫는다", async () => {
    vi.useFakeTimers();
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn);
    const stop = deferred<StopResult>();
    const key = deferred<KeyChangeResult>();
    void tracker.track("stop", stop.promise, stopOutcome);
    void tracker.track("key", key.promise, keyOutcome);
    expect(window.tryClose()).toBe(false);
    // 엔진 요청의 제한 시간(5초)이 닫기 한도(8초)보다 먼저 온다.
    await vi.advanceTimersByTimeAsync(5000);
    key.resolve({ ok: false, code: "timeout", name: "K", created: null, existed: null, updatedAt: null, reaches: [] });
    await vi.advanceTimersByTimeAsync(10);
    // 다른 요청이 남아 있으면 더 기다린다.
    expect(window.closes).toBe(0);
    stop.resolve({ ...STOPPED, outcome: "maybe", stopped: false });
    await vi.advanceTimersByTimeAsync(10);
    expect(window.closes).toBe(1);
    expect(warn).toHaveBeenCalledOnce();
    expect(String(warn.mock.calls[0][0])).toBe(
      pendingCloseMessage([
        { kind: "stop", outcome: "unsure" },
        { kind: "key", outcome: "unsure" },
      ]),
    );
  });

  it("미루는 동안 확실히 실패하면 종류마다 바뀌지 않았다고 알리고 닫는다. 긴급 정지가 맨 앞이다", async () => {
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn, 1000);
    const stop = deferred<StopResult>();
    const auto = deferred<AutoTradingChange>();
    const key = deferred<KeyChangeResult>();
    void tracker.track("key", key.promise, keyOutcome);
    void tracker.track("auto", auto.promise, autoOutcome);
    void tracker.track("stop", stop.promise, stopOutcome);
    expect(window.tryClose()).toBe(false);
    key.resolve({ ok: false, code: "bad_value", name: "K", created: null, existed: null, updatedAt: null, reaches: [] });
    auto.resolve({ outcome: "refused", state: null, code: "x", message: null });
    stop.resolve({ ...STOPPED, outcome: "not_stopped", stopped: false, message: "정지되지 않았다." });
    await new Promise((done) => setTimeout(done, 0));
    expect(window.closes).toBe(1);
    expect(warn).toHaveBeenCalledOnce();
    const lines = String(warn.mock.calls[0][0]).split("\n");
    expect(lines).toHaveLength(3);
    expect(lines[0].startsWith("긴급 정지가 걸리지 않았다.")).toBe(true);
    expect(lines[0]).toContain("/halt");
    expect(lines[1]).toContain("자동 투자가 바뀌지 않았다");
    expect(lines[2]).toContain("키는 바뀌지 않았다");
  });

  it.each([true, null, false] as const)("전체 끄기 중 닫고 실전이 %s로 답하면 같은 계좌의 정지 경고와 끄기 상태를 각각 알린다", async (liveEnabled) => {
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn);
    const auto = deferred<AutoTradingChange>();
    const stop = deferred<StopResult>();
    const source = trackMoneySources({
      setAutoTrading: (_enabled: boolean, _reason: string) => auto.promise,
      stopTrading: (_reason: string) => stop.promise,
    }, tracker);
    const off = source.setAutoTrading(false, "");
    const halt = source.stopTrading("");
    expect(window.tryClose()).toBe(false);
    auto.resolve({
      outcome: liveEnabled === null ? "unknown" : liveEnabled ? "refused" : "changed",
      state: null, code: null, message: null,
      accounts: { paper: { enabled: false, code: null }, live: { enabled: liveEnabled, code: null } },
    });
    stop.resolve({
      ...STOPPED, outcome: "maybe", stopped: false,
      accounts: { paper: { stopped: true, already_halted: true, code: null }, live: { stopped: null, already_halted: null, code: null } },
    });
    await Promise.all([off, halt]);
    await vi.waitFor(() => expect(window.closes).toBe(1));
    expect(warn).toHaveBeenCalledOnce();
    const lines = String(warn.mock.calls[0][0]).split("\n");
    expect(lines[0]).toContain("실전 계좌의 긴급 정지가 걸렸는지 확인하지 못했습니다");
    if (liveEnabled === false) {
      expect(lines).toHaveLength(1);
    } else {
      expect(lines[1]).toContain("모의 계좌의 자동 투자가 꺼져 있습니다");
      expect(lines[2]).toContain(liveEnabled === true ? "실전 계좌의 자동 투자가 켜져 있습니다" : "실전 계좌의 자동 투자가 꺼졌는지 확인하지 못했습니다");
      expect(lines[2]).toContain("/auto off 실전");
    }
  });

  it("키에 확실하지 않은 것과 확실한 실패가 섞이면 순서와 상관없이 확실하지 않은 것 하나다", async () => {
    for (const codes of [["timeout", "bad_value"], ["bad_value", "timeout"]]) {
      const tracker = createPendingTracker();
      const keys = codes.map(() => deferred<KeyChangeResult>());
      keys.forEach((key) => void tracker.track("key", key.promise, keyOutcome));
      const waiting = tracker.settled(60000);
      keys.forEach((key, index) => key.resolve({ ok: false, code: codes[index], name: "K", created: null, existed: null, updatedAt: null, reaches: [] }));
      expect(await waiting).toEqual([{ kind: "key", outcome: "unsure" }]);
    }
  });

  it("긴급 정지는 성공이 하나라도 있으면 조용히, 없고 하나라도 모르면 모름, 모두 실패면 실패로 알린다", async () => {
    const notice = (outcome: "unsure" | "failed") => [{ kind: "stop", outcome }];
    const cases = [
      ["not_stopped", "stopped", []],
      ["maybe", "stopped", []],
      ["stopped", "not_stopped", []],
      ["stopped", "maybe", []],
      ["not_stopped", "maybe", notice("unsure")],
      ["maybe", "not_stopped", notice("unsure")],
      ["not_stopped", "not_stopped", notice("failed")],
    ] as const;
    // closeAfter: 닫기를 누르기 전에 끝난 요청의 수. 순서는 답이 오는 차례다.
    for (const closeAfter of [0, 1]) {
      for (const order of [[0, 1], [1, 0]]) {
        for (const [first, second, notices] of cases) {
          const tracker = createPendingTracker();
          const stops = [deferred<StopResult>(), deferred<StopResult>()];
          stops.forEach((stop) => void tracker.track("stop", stop.promise, stopOutcome));
          const answer = async (index: number): Promise<void> => {
            const outcome = [first, second][index];
            stops[index].resolve({ ...STOPPED, outcome, stopped: outcome === "stopped" });
            await new Promise((done) => setTimeout(done, 0));
          };
          for (const index of order.slice(0, closeAfter)) {
            await answer(index);
          }
          const waiting = tracker.settled(60000);
          for (const index of order.slice(closeAfter)) {
            await answer(index);
          }
          expect(await waiting, `${first} ${second} ${order} ${closeAfter}`).toEqual(notices);
        }
      }
    }
  });

  it("느린 첫 정지와 바로 실패한 둘째 뒤에 닫으면 모름으로, 첫째가 늦게 성공하면 조용히 닫는다", async () => {
    vi.useFakeTimers();
    for (const late of [false, true]) {
      const tracker = createPendingTracker();
      const window = fakeWindow();
      const warn = vi.fn();
      holdClose(window, tracker, warn);
      const slow = deferred<StopResult>();
      void tracker.track("stop", slow.promise, stopOutcome);
      void tracker.track("stop", Promise.resolve<StopResult>({ ...STOPPED, outcome: "not_stopped", stopped: false }), stopOutcome);
      await vi.advanceTimersByTimeAsync(1000);
      expect(window.tryClose()).toBe(false);
      await vi.advanceTimersByTimeAsync(3000);
      expect(window.closes).toBe(0);
      if (late) {
        slow.resolve(STOPPED);
      }
      await vi.advanceTimersByTimeAsync(CLOSE_WAIT_MS);
      expect(window.closes).toBe(1);
      expect(warn.mock.calls).toEqual(late ? [] : [[pendingCloseMessage([{ kind: "stop", outcome: "unsure" }])]]);
    }
  });

  it("성공한 정지 뒤의 정지가 한도까지 답이 없어도 조용히 닫는다", async () => {
    const tracker = createPendingTracker();
    void tracker.track("stop", Promise.resolve(STOPPED), stopOutcome);
    await Promise.resolve();
    void tracker.track("stop", new Promise<StopResult>(() => undefined), stopOutcome);
    expect(await tracker.settled(20)).toEqual([]);
  });

  it.each([false, null])("이전 모의 정지 성공 뒤 창을 닫으면 이번 실전 정지 %s 결과를 알린다", async (stopped) => {
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn, 1000);
    const current = deferred<StopResult>();
    const stops = [Promise.resolve(STOPPED), current.promise];
    const source = trackMoneySources({ stopTrading: (_reason: string) => stops.shift()! }, tracker);
    await source.stopTrading("이전 모의 정지");
    const pending = source.stopTrading("이번 양쪽 정지");
    expect(window.tryClose()).toBe(false);
    current.resolve({
      ...STOPPED,
      outcome: stopped === false ? "not_stopped" : "maybe",
      stopped: false,
      accounts: {
        paper: { stopped: true, already_halted: true, code: null },
        live: { stopped, already_halted: null, code: stopped === false ? "stop_live_not_applied" : "stop_live_unknown" },
      },
    });
    await pending;
    await Promise.resolve();
    expect(window.closes).toBe(1);
    expect(warn).toHaveBeenCalledOnce();
    const message = String(warn.mock.calls[0][0]);
    expect(message).toContain("실전 계좌");
    expect(message).toContain(stopped === false ? "긴급 정지가 걸리지 않았습니다" : "긴급 정지가 걸렸는지 확인하지 못했습니다");
    expect(message).toContain("/halt");
    expect(message).not.toContain("모의 계좌");
  });

  it("실전 설정을 읽은 뒤 정지 응답이 끊기면 이전 모의 성공과 무관하게 실전 경고를 낸다", async () => {
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn, 1000);
    const current = deferred<StopResult>();
    const stops = [Promise.resolve(STOPPED), current.promise];
    const source = trackMoneySources({
      stopTrading: (_reason: string) => stops.shift()!,
      loadAccounts: async () => ({
        kind: "supported" as const,
        accounts: [{ account: "live" as const, setup: "ready" as const, missing: [] }],
      }),
    }, tracker);
    await source.stopTrading("이전 모의 정지");
    await source.loadAccounts();
    const pending = source.stopTrading("이번 양쪽 정지");
    expect(window.tryClose()).toBe(false);
    current.resolve({ ...STOPPED, outcome: "maybe", stopped: false });
    await pending;
    await Promise.resolve();
    expect(window.closes).toBe(1);
    expect(warn).toHaveBeenCalledOnce();
    expect(String(warn.mock.calls[0][0])).toContain("실전 계좌의 긴급 정지가 걸렸는지 확인하지 못했습니다");
  });

  it.each(["계좌 목록", "정지 응답"])("%s이 먼저 끝나도 다른 답을 기다려 실전 경고를 낸다", async (first) => {
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn, 1000);
    const directory = deferred<AccountsResult>();
    const current = deferred<StopResult>();
    const stops = [Promise.resolve(STOPPED), current.promise];
    const source = trackMoneySources({
      stopTrading: (_reason: string) => stops.shift()!,
      loadAccounts: () => directory.promise,
    }, tracker);
    await source.stopTrading("이전 모의 정지");
    const earlyRead = first === "정지 응답" ? source.loadAccounts() : null;
    const pending = source.stopTrading("이번 양쪽 정지");
    const accounts = earlyRead ?? source.loadAccounts();
    expect(window.tryClose()).toBe(false);
    const replyAccounts = async () => {
      directory.resolve({
        kind: "supported",
        accounts: [{ account: "live", setup: "ready", missing: [] }],
      });
      await accounts;
    };
    const replyStop = async () => {
      current.resolve({ ...STOPPED, outcome: "maybe", stopped: false });
      await pending;
    };
    const results = first === "계좌 목록" ? [replyAccounts, replyStop] : [replyStop, replyAccounts];
    await results[0]();
    await new Promise((done) => setTimeout(done, 0));
    const stillOpen = window.closes === 0;
    await results[1]();
    await vi.waitFor(() => expect(window.closes).toBe(1));

    expect(stillOpen).toBe(true);
    expect(warn).toHaveBeenCalledOnce();
    expect(String(warn.mock.calls[0][0])).toContain("실전 계좌의 긴급 정지가 걸렸는지 확인하지 못했습니다");
  });

  it("정지 응답 뒤 계좌 목록이 계속 오지 않으면 닫기 한도에서 실전 경고를 낸다", async () => {
    vi.useFakeTimers();
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn);
    const directory = deferred<AccountsResult>();
    const current = deferred<StopResult>();
    const stops = [Promise.resolve(STOPPED), current.promise];
    const source = trackMoneySources({
      stopTrading: (_reason: string) => stops.shift()!,
      loadAccounts: () => directory.promise,
    }, tracker);
    await source.stopTrading("이전 모의 정지");
    void source.loadAccounts();
    const pending = source.stopTrading("이번 양쪽 정지");
    expect(window.tryClose()).toBe(false);
    current.resolve({ ...STOPPED, outcome: "maybe", stopped: false });
    await pending;
    await vi.advanceTimersByTimeAsync(CLOSE_WAIT_MS - 1);
    expect(window.closes).toBe(0);
    await vi.advanceTimersByTimeAsync(1);
    expect(window.closes).toBe(1);
    expect(warn).toHaveBeenCalledOnce();
    expect(String(warn.mock.calls[0][0])).toContain("실전 계좌의 긴급 정지가 걸렸는지 확인하지 못했습니다");
    directory.resolve({ kind: "legacy" });
  });

  it.each(["조회 전", "조회 중", "응답 시간 초과"])("새 주소에서 %s에도 이전 주소의 정지 성공으로 경고를 가리지 않는다", async (scenario) => {
    vi.useFakeTimers();
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn);
    const directory = deferred<AccountsResult>();
    const current = deferred<StopResult>();
    const stops = [Promise.resolve(STOPPED), current.promise];
    const formerEndpoint = "http://127.0.0.1:8731";
    let settings = { endpoint: formerEndpoint, tokenFile: "/fake/token" };
    const source = trackMoneySources({
      stopTrading: (_reason: string, observeCredentials?: (id: number) => void) => {
        observeCredentials?.(1);
        return stops.shift()!;
      },
      loadAccounts: async (observeCredentials?: (id: number) => void): Promise<AccountsResult> => {
        observeCredentials?.(1);
        return settings.endpoint === formerEndpoint ? { kind: "legacy" } : directory.promise;
      },
    }, tracker, () => ({ settings, credentialsId: 1 }));

    await source.loadAccounts();
    await source.stopTrading("이전 엔진의 모의 정지");
    settings = { ...settings, endpoint: "http://127.0.0.1:8732" };
    const accounts = scenario === "조회 전" ? null : source.loadAccounts();
    const pending = source.stopTrading("새 엔진의 정지");
    expect(window.tryClose()).toBe(false);
    if (scenario === "응답 시간 초과") {
      await vi.advanceTimersByTimeAsync(CLOSE_WAIT_MS - 1);
      expect(window.closes).toBe(0);
      await vi.advanceTimersByTimeAsync(1);
    } else {
      current.resolve({ ...STOPPED, outcome: "maybe", stopped: false });
      await pending;
      if (accounts !== null) {
        await vi.advanceTimersByTimeAsync(0);
        expect(window.closes).toBe(0);
        directory.resolve({ kind: "supported", accounts: [{ account: "live", setup: "ready", missing: [] }] });
        await accounts;
      }
      await vi.advanceTimersByTimeAsync(0);
    }
    expect(window.closes).toBe(1);
    expect(warn).toHaveBeenCalledOnce();
    expect(String(warn.mock.calls[0][0])).toContain("실전 계좌의 긴급 정지가 걸렸는지 확인하지 못했습니다");
    expect(String(warn.mock.calls[0][0])).toContain("/halt");
  });

  it("성공 뒤에 보낸 읽기가 정지 안 됨이면 앞의 성공을 잊고, 먼저 보낸 읽기·모름·실패면 잊지 않는다", async () => {
    const read = (safety: unknown) => ({ source: "engine", fetchedAt: "x", data: safety === null ? null : { safety }, failure: null });
    const free = read({ settings_ok: true, halted: false });
    const cases: Array<[string, unknown, boolean]> = [
      ["after", free, true],
      ["before", free, false],
      ["after", read({ settings_ok: true, halted: true }), false],
      ["after", read({ settings_ok: false, halted: null }), false],
      ["after", read({ settings_ok: false, halted: false }), false],
      ["after", read(null), false],
      ["after", new Error("x"), false],
    ];
    for (const [when, answer, forgets] of cases) {
      const tracker = createPendingTracker();
      const window = fakeWindow();
      const warn = vi.fn();
      holdClose(window, tracker, warn, 1000);
      const load = deferred<void>();
      const again = deferred<StopResult>();
      const stops = [Promise.resolve(STOPPED), again.promise];
      const source = {
        stopTrading: (_reason: string) => stops.shift() as Promise<StopResult>,
        loadDashboard: async () => {
          await load.promise;
          if (answer instanceof Error) {
            throw answer;
          }
          return answer;
        },
      };
      const wrapped = trackMoneySources(source as never, tracker) as unknown as typeof source;
      const early = when === "before" ? wrapped.loadDashboard() : null;
      await wrapped.stopTrading("");
      await new Promise((done) => setTimeout(done, 0));
      const reading = early ?? wrapped.loadDashboard();
      load.resolve();
      expect(await reading.catch((error: unknown) => error)).toBe(answer);
      // 다시 누른 정지가 실패하는 중에 닫는다.
      void wrapped.stopTrading("");
      expect(window.tryClose()).toBe(false);
      again.resolve({ ...STOPPED, outcome: "not_stopped", stopped: false });
      await new Promise((done) => setTimeout(done, 0));
      expect(window.closes).toBe(1);
      expect(warn.mock.calls).toEqual(forgets ? [[pendingCloseMessage([{ kind: "stop", outcome: "failed" }])]] : []);
    }
  });

  it("정지 안 됨 읽기는 먼저 끝난 모름도 잊어, 뒤의 실패를 실패로 알린다", async () => {
    // [읽기를 시작한 때, 정지됨, 알릴 것]
    const cases: Array<["before" | "after", boolean | null, "unsure" | "failed"]> = [
      ["after", false, "failed"],
      ["after", null, "unsure"],
      ["after", true, "unsure"],
      ["before", false, "unsure"],
    ];
    const missed = (outcome: "maybe" | "not_stopped"): StopResult => ({ ...STOPPED, outcome, stopped: false });
    for (const [when, halted, expected] of cases) {
      const tracker = createPendingTracker();
      const early = when === "before" ? tracker.startSafetyRead() : null;
      await tracker.track("stop", Promise.resolve(missed("maybe")), stopOutcome);
      (early ?? tracker.startSafetyRead())(halted);
      void tracker.track("stop", Promise.resolve(missed("not_stopped")), stopOutcome);
      expect(await tracker.settled(1000)).toEqual([{ kind: "stop", outcome: expected }]);
    }
    // 닫기를 미루는 동안 온 읽기도 같다.
    const tracker = createPendingTracker();
    const first = deferred<StopResult>();
    const second = deferred<StopResult>();
    void tracker.track("stop", first.promise, stopOutcome);
    void tracker.track("stop", second.promise, stopOutcome);
    const waiting = tracker.settled(1000);
    first.resolve(missed("maybe"));
    await new Promise((done) => setTimeout(done, 0));
    tracker.startSafetyRead()(false);
    second.resolve(missed("not_stopped"));
    expect(await waiting).toEqual([{ kind: "stop", outcome: "failed" }]);
  });

  it("미루는 동안 성공한 정지를 앱 밖에서 풀어도 걸리지 않았다고 알리지 않는다", async () => {
    const tracker = createPendingTracker();
    const key = deferred<KeyChangeResult>();
    const stop = deferred<StopResult>();
    void tracker.track("stop", stop.promise, stopOutcome);
    void tracker.track("key", key.promise, keyOutcome);
    const waiting = tracker.settled(1000);
    stop.resolve(STOPPED);
    await new Promise((done) => setTimeout(done, 0));
    tracker.startSafetyRead()(false);
    key.resolve({ ok: true, code: null, name: "K", created: null, existed: null, updatedAt: null, reaches: [] });
    expect(await waiting).toEqual([]);
  });

  it("화면에 이미 보인 정지의 실패만 있고 기다리는 정지가 없으면 알리지 않는다", async () => {
    const tracker = createPendingTracker();
    for (const outcome of ["not_stopped", "maybe"] as const) {
      await tracker.track("stop", Promise.resolve<StopResult>({ ...STOPPED, outcome, stopped: false }), stopOutcome);
    }
    await Promise.resolve();
    expect(await tracker.settled(10)).toEqual([]);
    const key = deferred<KeyChangeResult>();
    void tracker.track("key", key.promise, keyOutcome);
    const waiting = tracker.settled(60000);
    key.resolve({ ok: false, code: "bad_value", name: "K", created: null, existed: null, updatedAt: null, reaches: [] });
    expect(await waiting).toEqual([{ kind: "key", outcome: "failed" }]);
  });

  it("알리다가 실패해도 창은 닫는다", async () => {
    const tracker = createPendingTracker();
    const window = fakeWindow();
    holdClose(
      window,
      tracker,
      () => {
        throw new Error("no display");
      },
      1000,
    );
    const stop = deferred<StopResult>();
    void tracker.track("stop", stop.promise, stopOutcome);
    expect(window.tryClose()).toBe(false);
    stop.resolve({ ...STOPPED, outcome: "maybe", stopped: false });
    await new Promise((done) => setTimeout(done, 0));
    expect(window.closes).toBe(1);
    // 닫은 뒤의 close는 막지 않는다.
    expect(window.tryClose()).toBe(true);
  });

  it("기다리는 요청이 없으면 바로 닫고, 있으면 답이 올 때까지 미룬 뒤 알림 없이 닫는다", async () => {
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn, 1000);
    expect(window.tryClose()).toBe(true);

    const stop = deferred<StopResult>();
    void tracker.track("stop", stop.promise, stopOutcome);
    expect(window.tryClose()).toBe(false);
    // 기다리는 동안 다시 눌러도 한 번만 기다린다.
    expect(window.tryClose()).toBe(false);
    expect(window.closes).toBe(0);
    stop.resolve(STOPPED);
    await new Promise((done) => setTimeout(done, 0));
    expect(window.closes).toBe(1);
    expect(warn).not.toHaveBeenCalled();
  });

  it("한도까지 답이 없으면 정지가 걸리지 않았을 수 있다고 알리고 닫는다", async () => {
    vi.useFakeTimers();
    const tracker = createPendingTracker();
    const window = fakeWindow();
    const warn = vi.fn();
    holdClose(window, tracker, warn);
    void tracker.track("stop", new Promise<StopResult>(() => undefined), stopOutcome);
    void tracker.track("key", new Promise<KeyChangeResult>(() => undefined), keyOutcome);
    expect(window.tryClose()).toBe(false);
    await vi.advanceTimersByTimeAsync(CLOSE_WAIT_MS - 100);
    expect(window.closes).toBe(0);
    await vi.advanceTimersByTimeAsync(200);
    expect(window.closes).toBe(1);
    expect(warn).toHaveBeenCalledOnce();
    const message = String(warn.mock.calls[0][0]);
    expect(message.split("\n")[0]).toContain("정지가 걸리지 않았을 수 있다");
    expect(message).toContain("키를 넣거나 지우는 요청");
    expect(CLOSE_WAIT_MS).toBeGreaterThan(5000);
  });

  it("화면과 preload는 미루기를 타지 않는 window.close()를 부르지 않는다", () => {
    const root = resolve(process.cwd(), "src/desktop");
    const files = [
      ...readdirSync(join(root, "renderer"), { recursive: true, encoding: "utf8" }).map((name) => join(root, "renderer", name)),
      ...readdirSync(join(root, "main"), { encoding: "utf8" }).filter((name) => name.startsWith("preload")).map((name) => join(root, "main", name)),
    ].filter((path) => /\.(ts|cts|vue|html)$/.test(path));
    expect(files.length).toBeGreaterThan(10);
    expect(files.some((path) => path.includes("preload"))).toBe(true);
    const calling = files.filter((path) => /\b(window|self|globalThis|top|parent)\s*\.\s*close\s*\(/.test(readFileSync(path, "utf8")));
    expect(calling).toEqual([]);
  });

  it("알림의 글은 종류마다 하나씩, 긴급 정지를 먼저 쓴다", () => {
    expect(pendingCloseMessage([])).toBe("");
    expect(pendingCloseMessage([{ kind: "auto", outcome: "unsure" }])).toContain("자동 투자");
    const both = pendingCloseMessage([
      { kind: "key", outcome: "failed" },
      { kind: "stop", outcome: "unsure" },
    ]);
    expect(both.split("\n")).toHaveLength(2);
    expect(both.startsWith("긴급 정지")).toBe(true);
  });
});

describe("입출금 기록의 닫기 알림", () => {
  const base: TransferResult = { outcome: "recorded", account: "paper", amount: "1000", note: "", recordedAt: null, code: null, message: null };

  it("기록은 조용히, 거절은 실패로, 모름은 확실하지 않은 것으로 가른다", () => {
    expect(transferOutcome(base)).toBe("done");
    expect(transferOutcome({ ...base, outcome: "refused" })).toBe("failed");
    expect(transferOutcome({ ...base, outcome: "unknown" })).toBe("unsure");
  });

  it("알림 글은 입출금 목록을 확인하고 없을 때만 다시 보내라고 하며 긴급 정지 뒤에 둔다", () => {
    const message = pendingCloseMessage([
      { kind: "transfer", outcome: "unsure" },
      { kind: "stop", outcome: "unsure" },
    ]).split("\n");
    expect(message[0]).toContain("긴급 정지");
    expect(message[1]).toBe("입출금 기록 요청의 답을 받기 전에 앱을 닫는다. 기록됐는지 모른다. 앱을 다시 켜서 입출금 목록을 확인하고, 없을 때만 다시 보낸다.");
    expect(pendingCloseMessage([{ kind: "transfer", outcome: "failed" }])).toBe("입출금을 기록하지 못했다. 앱을 다시 켜서 다시 보낸다.");
  });
});
