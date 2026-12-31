// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌

import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import { createEngineSource } from "../../../../src/desktop/main/engine";
import { sampleDashboard } from "../../../../src/desktop/main/sample";
import App from "../../../../src/desktop/renderer/App.vue";

const directory = { accounts: [
  { account: "paper", setup: "ready", missing: [] },
  { account: "live", setup: "ready", missing: [] },
] };
const now = "2027-03-05T00:00:00Z";
const auto = { enabled: false, changed_at: null, changed_by: null, reason: null, problem: null };

function reply(value: unknown, status = 200): Response {
  return Response.json(value, { status, headers: { Date: "Fri, 05 Mar 2027 00:00:00 GMT" } });
}

function today(lock: string | null = "running") {
  return {
    account: "live", day: "2027-03-05", status: "ok", as_of: now, problem: null,
    question: { state: "waiting", asked_at: now, expires_at: "2027-03-05T00:10:00Z" },
    order: { state: "not_yet", detail: null },
    lock: { state: lock, since: null, cause: lock === "locked" ? "unreadable" : null, message: null },
    permit: { state: "valid", level: "ask", from: "2027-03-01", until: "2027-03-31", max_account_value: "3600000" },
  };
}

type Override = (path: string, init?: RequestInit) => Response | Promise<Response> | undefined;

function fixture(override?: Override, installed = false) {
  const settings = { endpoint: "http://127.0.0.1:8731", tokenFile: "/fake/token" };
  const fetch = vi.fn<typeof globalThis.fetch>(async (input, init) => {
    const path = new URL(String(input)).pathname;
    const special = await override?.(path, init);
    if (special !== undefined) return special;
    if (path === "/v1/health") return reply({ status: "ok", api_version: 1, engine_version: "test" });
    if (path === "/v1/accounts") return reply(directory);
    if (path === "/v1/accounts/live/today") return reply(today());
    const scope = /^\/v1\/accounts\/(paper|live)\//.exec(path)?.[1];
    const resource = scope === undefined ? path.slice(4) : path.split("/").slice(4).join("/");
    if (resource === "auto-trading") return reply({ ...auto, ...(scope ? { account: scope } : {}) });
    const dash = sampleDashboard();
    const data: Record<string, object> = {
      account: dash.account, balance: { ...dash.account, mode: scope ?? "paper", equity: scope === "live" ? "98765432" : "12345678" },
      "targets/latest": dash.targets, orders: dash.orders, history: dash.history, safety: dash.safety,
    };
    if (data[resource]) return reply({ ...data[resource], ...(scope ? { account: scope } : {}) });
    return reply({ error: { code: "not_found", message: "no route" } }, 404);
  });
  const bridge = createEngineSource({ ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/fake/token" }, {
    fetch, readFile: async () => "sample", now: () => new Date(now),
    ...(installed ? { installedSettings: () => settings } : {}),
  });
  return { fetch, bridge, settings };
}

async function mounted(override?: Override, installed = false) {
  const instance = fixture(override, installed);
  const { bridge, settings } = instance;
  const wrapper = mount(App, { props: {
    bridge, refreshMs: 0,
    ...(installed ? { installed: {
      status: async () => ({ endpoint: settings.endpoint, hasTokenFile: true, appVersion: "test", health: await bridge.loadInstalledHealth() }),
      saveEndpoint: async () => true,
      chooseTokenFile: async () => "saved" as const,
      reconnect: async () => undefined,
      folders: bridge.loadEngineFolders,
      release: async () => ({ state: "disabled" as const }),
      openRelease: async () => undefined,
    } } : {}),
  } });
  await flushPromises();
  return { ...instance, wrapper };
}

describe("모의와 실전 계좌", () => {
  it("계좌 목록이 404인 옛 엔진은 기존 모의 화면과 주소만 쓴다", async () => {
    const { wrapper, fetch } = await mounted((path) => path === "/v1/accounts" ? new Response("not found", { status: 404 }) : undefined);
    expect(wrapper.get("[data-test=mode]").text()).toBe("모의매매");
    expect(wrapper.find("[data-test=account-live]").exists()).toBe(false);
    expect(wrapper.find("[data-test=live-today]").exists()).toBe(false);
    expect(wrapper.find("[data-test=all-auto-off]").exists()).toBe(false);
    expect(fetch.mock.calls.map(([url]) => new URL(String(url)).pathname)).toContain("/v1/account");
    expect(fetch.mock.calls.some(([url]) => String(url).includes("/v1/accounts/"))).toBe(false);
    wrapper.unmount();
  });

  it("처음에는 모의이며 전환 뒤 늦게 도착한 실전 잔고와 오늘 상태를 버린다", async () => {
    let balance!: (result: Response) => void;
    let daily!: (result: Response) => void;
    const { wrapper } = await mounted((path) => {
      if (path === "/v1/accounts/live/balance") return new Promise((resolve) => { balance = resolve; });
      if (path === "/v1/accounts/live/today") return new Promise((resolve) => { daily = resolve; });
    });
    expect(wrapper.get("[data-test=account-paper]").attributes("aria-pressed")).toBe("true");
    expect(wrapper.get("[data-test=equity]").text()).toContain("12,345,678");
    await wrapper.get("[data-test=account-live]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=mode]").text()).toContain("실전");
    expect(wrapper.find("[data-test=equity]").exists()).toBe(false);
    await wrapper.get("[data-test=account-paper]").trigger("click");
    await flushPromises();
    balance(reply({ ...sampleDashboard().account, account: "live", mode: "live", equity: "98765432" }));
    daily(reply(today("locked")));
    await flushPromises();
    expect(wrapper.get("[data-test=equity]").text()).toContain("12,345,678");
    expect(wrapper.find("[data-test=live-today]").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("98,765,432");
    wrapper.unmount();
  });

  it("다른 계좌의 응답, 잠금 여부 모름, 알 수 없는 자동 투자와 총액을 분리한다", async () => {
    const { wrapper } = await mounted((path) => {
      if (path === "/v1/accounts/live/balance") return reply({ ...sampleDashboard().account, account: "paper", equity: "43219876" });
      if (path === "/v1/accounts/live/auto-trading") return reply({ ...auto, account: "live", enabled: null, problem: "스위치를 확인하지 못했습니다." });
      if (path === "/v1/accounts/live/today") return reply(today(null));
      return undefined;
    });
    await wrapper.get("[data-test=account-live]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=equity]").text()).toContain("읽을 수 없음");
    expect(wrapper.get("[data-test=equity]").text()).not.toMatch(/43,219,876|0원/);
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    expect(wrapper.get("[data-test=live-lock]").text()).toContain("모름");
    expect(wrapper.find("[data-test=auto-on]").exists()).toBe(false);
    expect(wrapper.find("[data-test=auto-off]").exists()).toBe(false);
    wrapper.unmount();
  });

  it("실전 체결 견줌은 실전 주소로 읽고 모의 서버 안내를 쓰지 않는다", async () => {
    const { wrapper, fetch } = await mounted((path) => {
      if (path === "/v1/accounts/live/fill-compare/day") return reply({ account: "live", day: "2027-03-05", missing: "no_run", rows: [] });
      if (path === "/v1/accounts/live/fill-compare/month") return reply({ account: "live", month: "2027-03", missing: "no_run", days: [], summary: null });
      return undefined;
    });
    await wrapper.get("[data-test=account-live]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=menu-fills]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=fills]").text()).toContain("실전 체결 견줌");
    expect(wrapper.find("[data-test=fills-mock-note]").exists()).toBe(false);
    expect(fetch.mock.calls.map(([url]) => new URL(String(url)).pathname)).toContain("/v1/accounts/live/fill-compare/day");
    expect(fetch.mock.calls.map(([url]) => new URL(String(url)).pathname)).toContain("/v1/accounts/live/fill-compare/month");
    wrapper.unmount();
  });

  it("실전 자리가 없으면 꺼짐을 추측하지 않고 실전 선택을 막는다", async () => {
    const { wrapper, fetch } = await mounted((path) => path === "/v1/accounts" ? reply({
      accounts: [directory.accounts[0], { account: "live", setup: "not_given", missing: [] }],
    }) : undefined);
    expect(wrapper.get("[data-test=account-live]").attributes("disabled")).toBeDefined();
    expect(wrapper.get("[data-test=live-not-given]").text()).toBe("이 엔진은 실전을 모릅니다.");
    expect(fetch.mock.calls.some(([url]) => String(url).includes("/v1/accounts/live/"))).toBe(false);
    wrapper.unmount();
  });

  it("다른 계좌를 담은 오류도 선택한 계좌의 상태로 쓰지 않는다", async () => {
    const { bridge } = fixture((path) => path === "/v1/accounts/live/auto-trading" ? reply({
      account: "paper", error: { code: "account_not_configured", message: "모의의 오류" },
    }, 503) : undefined);
    expect(await bridge.loadAutoTrading("live")).toMatchObject({ state: null, failure: { code: "bad_response" } });
  });

  it("running과 읽지 못한 잠금 파일을 다른 상태로 표시한다", async () => {
    let state = "running";
    const { wrapper } = await mounted((path) => path === "/v1/accounts/live/today" ? reply(today(state)) : undefined);
    await wrapper.get("[data-test=account-live]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=live-lock]").text()).toBe("매매 도는 중");
    expect(wrapper.get("[data-test=live-question]").text()).toContain("10분 남음");
    state = "locked";
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=live-lock]").text()).toContain("실전 잠김");
    expect(wrapper.get("[data-test=live-lock]").text()).toContain("까닭을 읽을 수 없음");
    expect(wrapper.get("[data-test=live-lock]").text()).toContain("live clear");
    wrapper.unmount();
  });

  it("앱의 현재 날짜 대신 엔진의 시각 차이와 받은 뒤 지난 시간으로 승인 기한을 센다", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    let elapsed = 200;
    const monotonic = vi.spyOn(performance, "now").mockImplementation(() => elapsed);
    let reads = 0;
    try {
      const { wrapper } = await mounted((path) => {
        if (path !== "/v1/accounts/live/today") return undefined;
        reads += 1;
        const value = today();
        value.question.expires_at = "2027-03-05T00:00:01Z";
        if (reads > 1) value.question.state = "expired";
        return reply(value);
      });
      await wrapper.get("[data-test=account-live]").trigger("click");
      await flushPromises();
      expect(wrapper.get("[data-test=live-question]").text()).toContain("1분 남음");
      elapsed += 1000;
      await vi.advanceTimersByTimeAsync(1000);
      await flushPromises();
      expect(reads).toBe(2);
      expect(wrapper.get("[data-test=live-question]").text()).toContain("만료됨");
      wrapper.unmount();
    } finally {
      monotonic.mockRestore();
      vi.useRealTimers();
    }
  });

  it("파일이 같아도 500의 계좌별 정지 결과 중 실패를 성공으로 표시하지 않는다", async () => {
    const matched = { status: "same", code: null };
    let paperHalted = false;
    const { wrapper, fetch } = await mounted((path) => {
      if (path === "/v1/safety/stop") {
        paperHalted = true;
        return reply({
          error: { code: "stop_live_not_applied", message: "실전을 멈추지 못했다." },
          accounts: { paper: { stopped: true, already_halted: false, code: null }, live: { stopped: false, already_halted: null, code: "stop_live_not_applied" } },
        }, 500);
      }
      if (path === "/v1/accounts/paper/safety") return reply({
        ...sampleDashboard().safety, account: "paper", halted: paperHalted,
      });
      if (path === "/v1/engine-check") return reply({
        status: "same", reason: null, findings: [], checked_at: "2027-03-05T00:00:02Z",
        accounts: { paper: { halt: matched, auto_trading: matched }, live: { halt: matched, auto_trading: matched } },
      });
      return undefined;
    });
    await wrapper.get("[data-test=stop-button]").trigger("click");
    expect(wrapper.get("[data-test=stop-confirm]").text()).toContain("두 계좌 모두");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    const results = wrapper.get("[data-test=account-stop-results]");
    expect(results.get("[data-test=account-result-paper]").text()).toContain("정지 확인");
    expect(results.get("[data-test=account-result-live]").text()).toContain("정지 요청 실패");
    expect(results.get("[data-test=account-result-live]").text()).toContain("같은 파일");
    expect(results.get("[data-test=account-result-live]").text()).toContain("/halt");
    expect(fetch.mock.calls.filter(([url]) => String(url).endsWith("/v1/safety/stop"))).toHaveLength(1);
    wrapper.unmount();
  });

  it.each(["paper", "live"] as const)("양쪽 정지 뒤 실전만 외부에서 풀면 %s 화면에서 실전 성공을 걷는다", async (selected) => {
    const matched = { status: "same", code: null };
    const stopped = { stopped: true, already_halted: false, code: null };
    let liveHalted = true;
    const { wrapper, fetch } = await mounted((path) => {
      if (path === "/v1/safety/stop") return reply({
        stopped: true, already_halted: false, accounts: { paper: stopped, live: stopped },
      });
      if (path === "/v1/engine-check") return reply({
        status: "same", reason: null, findings: [], checked_at: "2027-03-05T00:00:02Z",
        accounts: { paper: { halt: matched, auto_trading: matched }, live: { halt: matched, auto_trading: matched } },
      });
      if (path === "/v1/accounts/paper/safety") return reply({
        ...sampleDashboard().safety, account: "paper", halted: true,
      });
      if (path === "/v1/accounts/live/safety") return reply({
        ...sampleDashboard().safety, account: "live", halted: liveHalted,
      });
      return undefined;
    });
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    const results = wrapper.get("[data-test=account-stop-results]");
    const paper = results.get("[data-test=account-result-paper]");
    const live = results.get("[data-test=account-result-live]");
    expect(paper.text()).toContain("정지 확인");
    expect(live.text()).toContain("정지 확인");
    expect(live.text()).not.toContain("/halt");

    liveHalted = false;
    fetch.mockClear();
    await wrapper.get(selected === "live" ? "[data-test=account-live]" : "[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get(`[data-test=account-${selected}]`).attributes("aria-pressed")).toBe("true");
    const requests = fetch.mock.calls.map(([url]) => new URL(String(url)).pathname);
    expect(requests).toContain("/v1/accounts/live/safety");
    if (selected === "paper") {
      expect(requests.filter((path) => path.startsWith("/v1/accounts/live/"))).toEqual(["/v1/accounts/live/safety"]);
      expect(wrapper.get("[data-test=safety]").text()).toContain("긴급 정지 켜짐");
    }
    expect(live.text()).not.toContain("정지 확인");
    expect(live.text()).toContain("정지 해제 확인");
    expect(live.text()).toContain("/halt");
    expect(paper.text()).toContain("정지 확인");
    expect(paper.text()).not.toContain("/halt");
    wrapper.unmount();
  });

  it("모의가 꺼져 있어도 전체 끄기를 한 번 보내고 실전만 켜진 응답을 따로 표시한다", async () => {
    const { wrapper, fetch } = await mounted((path, init) => {
      if (path === "/v1/auto-trading" && init?.method === "PUT") return reply({
        error: { code: "auto_trading_partial", message: "실전만 끄지 못했다." },
        accounts: { paper: { enabled: false, code: null }, live: { enabled: true, code: "auto_trading_unwritable" } },
      }, 500);
      if (path === "/v1/accounts/live/auto-trading") return reply({ ...auto, account: "live", enabled: true });
      return undefined;
    });
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 꺼짐");
    await wrapper.get("[data-test=all-auto-off]").trigger("click");
    expect(wrapper.get("[data-test=all-off-confirm]").text()).toContain("두 계좌 모두");
    await wrapper.get("[data-test=confirm-all-off]").trigger("click");
    await flushPromises();
    const puts = fetch.mock.calls.filter(([, init]) => init?.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(new URL(String(puts[0][0])).pathname).toBe("/v1/auto-trading");
    expect(JSON.parse(String(puts[0][1]?.body))).toEqual({ enabled: false });
    const results = wrapper.get("[data-test=account-off-results]");
    expect(results.get("[data-test=account-result-paper]").text()).toContain("꺼짐 확인");
    expect(results.get("[data-test=account-result-live]").text()).toContain("아직 켜짐");
    expect(results.get("[data-test=account-result-live]").text()).toContain("/auto off 실전");
    wrapper.unmount();
  });

  it("두 계좌의 끄기 성공 응답 뒤 실전이 켜짐으로 읽히면 최신 상태와 실전 끄기 안내를 보인다", async () => {
    const matched = { status: "same", code: null };
    let liveEnabled: boolean | null = true;
    const { wrapper } = await mounted((path, init) => {
      if (path === "/v1/auto-trading" && init?.method === "PUT") return reply({
        ...auto, accounts: { paper: { enabled: false, code: null }, live: { enabled: false, code: null } },
      });
      if (path === "/v1/accounts/live/auto-trading") return reply({ ...auto, account: "live", enabled: liveEnabled });
      if (path === "/v1/engine-check") return reply({
        status: "same", reason: null, findings: [],
        accounts: { paper: { auto_trading: matched }, live: { auto_trading: matched } },
      });
      return undefined;
    }, true);
    await wrapper.get("[data-test=all-auto-off]").trigger("click");
    await wrapper.get("[data-test=confirm-all-off]").trigger("click");
    await flushPromises();
    const result = wrapper.get("[data-test=account-off-results]");
    const paper = result.get("[data-test=account-result-paper]");
    const live = result.get("[data-test=account-result-live]");
    expect(live.get("strong").text()).toBe("실전 · 아직 켜짐");
    expect(live.text()).toContain("/auto off 실전");
    expect(paper.get("strong").text()).toBe("모의 · 꺼짐 확인");
    expect(paper.text()).not.toContain("/auto off");
    liveEnabled = null;
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(live.get("strong").text()).toBe("실전 · 자동 투자 상태 모름");
    expect(live.text()).toContain("/auto off 실전");
    liveEnabled = false;
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(live.get("strong").text()).toBe("실전 · 꺼짐 확인");
    expect(live.text()).not.toContain("/auto off");
    wrapper.unmount();
  });

  it.each([
    { status: "same", reason: null, paper: "매매 서비스와 같은 파일", fallback: false },
    { status: "different", reason: "trading_mount_differs", paper: "매매 서비스와 다른 파일", fallback: true },
    { status: "unknown", reason: "timeout", paper: "매매 서비스와 같은 파일인지 확인 못함", fallback: true },
    { status: "different", reason: "live_not_given", paper: "매매 서비스와 같은 파일인지 확인 못함", fallback: true },
  ])("실전 미설정에서 모의 정지 파일 확인이 $status 이면 모의에만 맞는 글을 표시한다", async ({ status, reason, paper, fallback }) => {
    const { wrapper } = await mounted((path) => {
      if (path === "/v1/accounts") return reply({
        accounts: [directory.accounts[0], { account: "live", setup: "not_given", missing: [] }],
      });
      if (path === "/v1/safety/stop") return reply({ stopped: true, already_halted: true });
      if (path === "/v1/accounts/paper/safety") return reply({
        ...sampleDashboard().safety, account: "paper", halted: true,
      });
      if (path === "/v1/engine-check") return reply({
        status, reason, findings: reason === null ? [] : [{ code: reason, reach: status === "different" ? "no" : "unknown" }],
        checked_at: "2027-03-05T00:00:02Z",
      });
      return undefined;
    }, true);
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    const result = wrapper.get("[data-test=account-stop-results]");
    const paperResult = result.get("[data-test=account-result-paper]");
    expect(paperResult.get("span").text()).toContain(paper);
    if (status === "same") expect(paperResult.get("span").text()).not.toContain("확인 못함");
    expect(paperResult.find("code").exists()).toBe(fallback);
    const liveResult = result.get("[data-test=account-result-live]");
    expect(liveResult.text()).toContain("같은 파일인지 확인 못함");
    expect(liveResult.text()).toContain("/halt");
    wrapper.unmount();
  });
});
