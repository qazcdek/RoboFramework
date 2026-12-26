// 자동 투자 칸을 검사한다. 확인 뒤에만 바꿈, 요청 실패와 시간 초과 뒤 다시 읽음, 긴급 정지와 함께 켜진 때, 실계좌 거부, 긴급 정지와 나눔.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AutoTradingChange, AutoTradingResponse, AutoTradingResult, AutoTradingSource } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import App from "../../../../src/desktop/renderer/App.vue";
import AutoTradingPanel from "../../../../src/desktop/renderer/AutoTradingPanel.vue";

const NOW = () => new Date("2026-12-28T03:00:00Z");
const ON: AutoTradingResponse = { enabled: true, changed_at: null, changed_by: null, reason: null, problem: null };
afterEach(() => vi.useRealTimers());

function fake(states: AutoTradingResult[], change: AutoTradingChange | Error) {
  let i = 0;
  return {
    loadAutoTrading: vi.fn(async () => states[Math.min(i++, states.length - 1)]),
    setAutoTrading: vi.fn(async () => {
      if (change instanceof Error) {
        throw change;
      }
      return change;
    }),
  };
}

async function panel(source: ReturnType<typeof fake>, halted: boolean | null = false) {
  const wrapper = mount(AutoTradingPanel, { props: { source, halted, refreshKey: 0, lateMs: 10 } });
  await flushPromises();
  return wrapper;
}

describe("AutoTradingPanel", () => {
  it("끄기는 확인을 누른 뒤에만 보내고, 취소하면 보내지 않는다", async () => {
    const off = { ...ON, enabled: false, changed_at: "2026-12-28T03:00:00Z", changed_by: "app", reason: "쉰다" };
    const source = fake([{ state: ON, failure: null }, { state: off, failure: null }], { outcome: "changed", state: off, code: null, message: null });
    const wrapper = await panel(source);
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 켜짐");
    expect(wrapper.find("[data-test=auto-on]").exists()).toBe(false);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    expect(wrapper.get("[data-test=auto-confirm]").text()).toContain("이미 낸 주문은 취소되지 않는다");
    expect(source.setAutoTrading).not.toHaveBeenCalled();
    await wrapper.get("[data-test=auto-cancel]").trigger("click");
    expect(source.setAutoTrading).not.toHaveBeenCalled();
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-reason]").setValue("쉰다");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setAutoTrading).toHaveBeenCalledWith(false, "쉰다");
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("자동 투자를 껐다.");
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 꺼짐");
    expect(source.loadAutoTrading).toHaveBeenCalledTimes(2);
  });

  it("긴급 정지가 켜져 있을 때 켜기의 확인 글과 켠 뒤의 알림", async () => {
    const off = { ...ON, enabled: false };
    const source = fake([{ state: off, failure: null }, { state: ON, failure: null }], { outcome: "changed", state: ON, code: null, message: null });
    const wrapper = await panel(source, true);
    await wrapper.get("[data-test=auto-on]").trigger("click");
    const text = wrapper.get("[data-test=auto-confirm]").text();
    expect(text).toContain("켜도 주문이 나가지 않는다");
    expect(text).toContain("/resume");
    expect(text).toContain("그날 주문은 다시 나가지 않는다");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setAutoTrading).toHaveBeenCalledWith(true, "");
    expect(wrapper.get("[data-test=auto-warning]").text()).toContain("긴급 정지가 켜져 있어 지금은 주문이 나가지 않는다");
  });

  it("실계좌에서 켜기가 거부되면 그 글을 보이고 꺼짐 그대로다", async () => {
    const off = { ...ON, enabled: false };
    const source = fake([{ state: off, failure: null }], { outcome: "refused", state: null, code: "live_account", message: "refusing" });
    const wrapper = await panel(source);
    await wrapper.get("[data-test=auto-on]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("실계좌에서는 앱이 자동 투자를 켜지 않는다. 상태는 그대로다.");
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 꺼짐");
  });

  it("시간 초과로 답을 받지 못하면 다시 읽어 확인한다", async () => {
    const off = { ...ON, enabled: false };
    const source = fake([{ state: ON, failure: null }, { state: off, failure: null }], { outcome: "unknown", state: null, code: "timeout", message: "x" });
    const wrapper = await panel(source);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.loadAutoTrading).toHaveBeenCalledTimes(2);
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("다시 읽어 보니 꺼져 있다.");
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 꺼짐");
  });

  it("답을 받지 못하고 다시 읽어도 그대로면 잠시 뒤 한 번 더 읽어 결과 글을 고친다", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const off = { ...ON, enabled: false };
    const late = fake(
      [{ state: ON, failure: null }, { state: ON, failure: null }, { state: off, failure: null }],
      { outcome: "unknown", state: null, code: "timeout", message: "x" },
    );
    const wrapper = await panel(late);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-result]").text()).toContain("엔진이 늦게 바꿀 수 있어 잠시 뒤 다시 읽는다.");
    expect(wrapper.get("[data-test=auto-result]").classes()).toContain("auto__warn");
    await vi.advanceTimersByTimeAsync(10);
    await flushPromises();
    expect(late.loadAutoTrading).toHaveBeenCalledTimes(3);
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("다시 읽어 보니 꺼져 있다.");

    const still = fake([{ state: ON, failure: null }], { outcome: "unknown", state: null, code: "timeout", message: "x" });
    const other = await panel(still);
    await other.get("[data-test=auto-off]").trigger("click");
    await other.get("[data-test=auto-confirm-button]").trigger("click");
    await vi.advanceTimersByTimeAsync(10);
    await flushPromises();
    expect(other.get("[data-test=auto-result]").text()).toBe("자동 투자가 아직 켜져 있다.");
    expect(other.get("[data-test=auto-result]").classes()).toContain("auto__warn");
  });

  it("끄기가 거절되면 다시 읽은 켜짐과 거절 까닭을 경고로 보이고, 꺼짐을 확인하면 경고를 지운다", async () => {
    const source = fake([{ state: ON, failure: null }], { outcome: "refused", state: null, code: "bad_request", message: "x" });
    const wrapper = await panel(source);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    const warning = wrapper.get("[data-test=auto-result]");
    expect(warning.classes()).toContain("auto__warn");
    expect(warning.text()).toContain("자동 투자가 아직 켜져 있다.");
    expect(warning.text()).toContain("요청이 틀렸다");

    source.loadAutoTrading.mockResolvedValue({ state: { ...ON, enabled: false }, failure: null });
    await wrapper.get("[data-test=auto-reload]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=auto-result]").exists()).toBe(false);
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 꺼짐");
    wrapper.unmount();
  });

  it("느린 첫 조회나 변경 뒤 재조회 중에도 끄기를 보낼 수 있다", async () => {
    const off = { ...ON, enabled: false };
    let finishInitial!: (value: AutoTradingResult) => void;
    const initial = new Promise<AutoTradingResult>((resolve) => { finishInitial = resolve; });
    let finishReread!: (value: AutoTradingResult) => void;
    const reread = new Promise<AutoTradingResult>((resolve) => { finishReread = resolve; });
    const source = fake([{ state: off, failure: null }], { outcome: "changed", state: off, code: null, message: null });
    source.loadAutoTrading.mockReturnValueOnce(initial).mockReturnValueOnce(reread);
    const wrapper = await panel(source);
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setAutoTrading).toHaveBeenCalledOnce();
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setAutoTrading).toHaveBeenCalledTimes(2);
    finishInitial({ state: ON, failure: null });
    finishReread({ state: ON, failure: null });
    await flushPromises();
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 꺼짐");
    wrapper.unmount();
  });

  it("늦은 읽기를 기다리는 동안 새 요청이나 새 읽기가 있으면 늦은 답이 결과 글을 덮지 않는다", async () => {
    const off = { ...ON, enabled: false };
    // 세 번째 읽기(늦은 읽기)의 답을 손으로 늦춘다.
    function gated() {
      let release: (value: AutoTradingResult) => void = () => undefined;
      const gate = new Promise<AutoTradingResult>((resolve) => {
        release = resolve;
      });
      let i = 0;
      const source = {
        loadAutoTrading: vi.fn(async () => {
          i += 1;
          return i === 3 ? gate : { state: ON, failure: null };
        }),
        setAutoTrading: vi.fn(async (): Promise<AutoTradingChange> => ({ outcome: "unknown", state: null, code: "timeout", message: "x" })),
      };
      return { source, release: (value: AutoTradingResult) => release(value) };
    }

    // 새 요청: 늦은 읽기가 나간 뒤 끄기를 다시 눌러 확인 글을 연다.
    const first = gated();
    const wrapper = await panel(first.source as unknown as ReturnType<typeof fake>);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(first.source.loadAutoTrading).toHaveBeenCalledTimes(3);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    expect(wrapper.find("[data-test=auto-result]").exists()).toBe(false);
    first.release({ state: off, failure: null });
    await flushPromises();
    expect(wrapper.find("[data-test=auto-result]").exists()).toBe(false);
    expect(wrapper.find("[data-test=auto-confirm]").exists()).toBe(true);

    // 새 읽기: 늦은 읽기가 나간 뒤 다시 읽기 단추가 더 새 상태를 읽었다.
    const second = gated();
    const other = await panel(second.source as unknown as ReturnType<typeof fake>);
    await other.get("[data-test=auto-off]").trigger("click");
    await other.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(second.source.loadAutoTrading).toHaveBeenCalledTimes(3);
    await other.get("[data-test=auto-reload]").trigger("click");
    await flushPromises();
    expect(other.get("[data-test=auto-result]").text()).toContain("엔진이 늦게 바꿀 수 있어 잠시 뒤 다시 읽는다.");
    second.release({ state: off, failure: null });
    await flushPromises();
    expect(other.get("[data-test=auto-headline]").text()).toBe("자동 투자: 켜짐");
    expect(other.get("[data-test=auto-result]").text()).toContain("엔진이 늦게 바꿀 수 있어 잠시 뒤 다시 읽는다.");
  });

  it("나중에 읽은 상태가 결과 글과 다르면 결과 글을 지운다", async () => {
    const off = { ...ON, enabled: false };
    const source = fake(
      [{ state: ON, failure: null }, { state: off, failure: null }, { state: ON, failure: null }],
      { outcome: "changed", state: off, code: null, message: null },
    );
    const wrapper = await panel(source);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("자동 투자를 껐다.");
    // 다른 곳(텔레그램 등)에서 다시 켰다.
    await wrapper.setProps({ refreshKey: 1 });
    await flushPromises();
    expect(wrapper.find("[data-test=auto-result]").exists()).toBe(false);
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 켜짐");
  });

  it("낡은 엔진은 그 까닭을 보인다", async () => {
    const source = fake([{ state: null, failure: { code: "not_found", message: "Not Found" } }], { outcome: "changed", state: ON, code: null, message: null });
    const wrapper = await panel(source);
    expect(wrapper.text()).toContain("엔진이 낡아 자동 투자를 모른다. 엔진을 새 판으로 바꾼다.");
    expect(wrapper.find("[data-test=auto-off]").exists()).toBe(false);
  });

  it("요청이 예외로 끝나고 다시 읽지도 못하면 모름이다", async () => {
    const source = fake(
      [{ state: ON, failure: null }, { state: null, failure: { code: "unreachable", message: "엔진에 닿지 못했다." } }],
      new Error("boom"),
    );
    const wrapper = await panel(source);
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    expect(wrapper.get("[data-test=auto-result]").text()).toContain("상태를 모른다");
  });

  it("읽지 못하면 켜짐·꺼짐 대신 모름과 까닭", async () => {
    const source = fake([{ state: null, failure: { code: "not_configured", message: "설정이 없다." } }], { outcome: "changed", state: ON, code: null, message: null });
    const wrapper = await panel(source);
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    expect(wrapper.text()).toContain("설정이 없다.");
    expect(wrapper.find("[data-test=auto-on]").exists()).toBe(false);
    expect(wrapper.text()).not.toMatch(/자동 투자: (켜짐|꺼짐)/);
  });
});

describe("계좌 화면의 자동 투자 칸", () => {
  it("예시 자료로 보이고, 긴급 정지와 다른 자리·색이며 안전 칸에 한 줄이 있다", async () => {
    const wrapper = mount(App, { props: { bridge: createSampleSource(NOW), refreshMs: 0, now: NOW } });
    await flushPromises();
    const auto = wrapper.get("[data-test=auto]");
    expect(auto.text()).toContain("자동 투자: 켜짐");
    expect(auto.text()).toContain("긴급 정지와 다르다");
    expect(auto.find(".danger").exists()).toBe(false);
    expect(wrapper.get("[data-test=safety-auto]").text()).toBe("자동 투자: 켜짐 (아래 칸에서 바꾼다)");
    // 긴급 정지 단추는 위의 붙은 칸에만 있다.
    expect(wrapper.get(".top").find("[data-test=stop-button]").exists()).toBe(true);
    expect(auto.find("[data-test=stop-button]").exists()).toBe(false);
  });

  it("긴급 정지를 걸면 켜기 확인에 /resume이 나온다(예시 자료)", async () => {
    const bridge = createSampleSource(NOW, null, "off");
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await bridge.stopTrading("");
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=auto-on]").trigger("click");
    expect(wrapper.get("[data-test=auto-confirm]").text()).toContain("/resume");
  });

  it("App: 끄는 중에 메뉴를 옮겼다 와도 결과 줄이 남고, 숨은 동안 읽지 않으며, 돌아오면 실제 상태를 읽는다", async () => {
    const base = createSampleSource(NOW);
    let enabled = true;
    let finish: (change: AutoTradingChange) => void = () => undefined;
    const loadAutoTrading = vi.fn(async (): Promise<AutoTradingResult> => ({ state: { ...ON, enabled }, failure: null }));
    const loadDashboard = vi.fn(base.loadDashboard);
    const bridge = {
      ...base,
      loadDashboard,
      loadAutoTrading,
      setAutoTrading: vi.fn(() => new Promise<AutoTradingChange>((done) => (finish = done))),
    };
    window.location.hash = "";
    const wrapper = mount(App, { props: { bridge, refreshMs: 20, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=menu-models]").trigger("click");
    await flushPromises();
    enabled = false;
    finish({ outcome: "changed", state: { ...ON, enabled: false }, code: null, message: null });
    await flushPromises();
    // 숨은 동안 계좌 자료는 30초(여기서는 20ms)마다 읽어도 자동 투자는 읽지 않는다.
    const readsWhileHidden = loadAutoTrading.mock.calls.length;
    const dashboardBefore = loadDashboard.mock.calls.length;
    await new Promise((done) => setTimeout(done, 90));
    await flushPromises();
    expect(loadDashboard.mock.calls.length).toBeGreaterThan(dashboardBefore);
    expect(loadAutoTrading.mock.calls.length).toBe(readsWhileHidden);
    await wrapper.get("[data-test=menu-account]").trigger("click");
    await flushPromises();
    // 돌아오면 읽는다(20ms마다의 계좌 읽기가 겹쳐 한 번 더 읽을 수 있다).
    expect(loadAutoTrading.mock.calls.length).toBeGreaterThan(readsWhileHidden);
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("자동 투자를 껐다.");
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 꺼짐");
    wrapper.unmount();
  });

  it("떠날 때 요청 중이 아니면 확인 칸과 까닭을 닫고, \"모름\"에서는 켜기를 보내지 않는다", async () => {
    const off = { ...ON, enabled: false };
    const source = fake([{ state: off, failure: null }], { outcome: "changed", state: ON, code: null, message: null });
    const wrapper = mount(AutoTradingPanel, { props: { source, halted: false, refreshKey: 0, lateMs: 10, active: true } });
    await flushPromises();
    await wrapper.get("[data-test=auto-on]").trigger("click");
    await wrapper.get("[data-test=auto-reason]").setValue("다시");
    await wrapper.setProps({ active: false });
    expect(wrapper.find("[data-test=auto-confirm]").exists()).toBe(false);
    await wrapper.setProps({ active: true });
    await flushPromises();
    await wrapper.get("[data-test=auto-on]").trigger("click");
    expect((wrapper.get("[data-test=auto-reason]").element as HTMLInputElement).value).toBe("");

    // 확인 칸이 열린 채 엔진이 꺼져 상태가 "모름"이 되면 켜기 확인 칸을 닫는다.
    source.loadAutoTrading.mockResolvedValue({ state: null, failure: { code: "unreachable", message: "x" } });
    await wrapper.setProps({ refreshKey: 1 });
    await flushPromises();
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    expect(wrapper.find("[data-test=auto-confirm]").exists()).toBe(false);
    expect(source.setAutoTrading).not.toHaveBeenCalled();
  });

  it("App: 켜기 확인을 열고 떠났다가 엔진이 꺼진 뒤 돌아오면 켤 수 없다", async () => {
    const base = createSampleSource(NOW);
    let state: AutoTradingResult = { state: { ...ON, enabled: false }, failure: null };
    const setAutoTrading = vi.fn(async (): Promise<AutoTradingChange> => ({ outcome: "changed", state: ON, code: null, message: null }));
    const bridge = { ...base, loadAutoTrading: vi.fn(async () => state), setAutoTrading };
    window.location.hash = "";
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=auto-on]").trigger("click");
    await wrapper.get("[data-test=menu-models]").trigger("click");
    await flushPromises();
    state = { state: null, failure: { code: "unreachable", message: "x" } };
    await wrapper.get("[data-test=menu-account]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    expect(wrapper.find("[data-test=auto-confirm-button]").exists()).toBe(false);
    expect(setAutoTrading).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("App: 끊긴 끄기 요청의 늦은 답을 버리고 복구 뒤 읽은 상태를 알린다", async () => {
    const base = createSampleSource(NOW);
    const ready = await base.engineStatus();
    let phase = ready.phase;
    let finish!: (change: AutoTradingChange) => void;
    const pending = new Promise<AutoTradingChange>((resolve) => { finish = resolve; });
    const loadAutoTrading = vi.fn().mockResolvedValue({ state: ON, failure: null });
    const bridge = {
      ...base,
      engineStatus: async () => ({ ...ready, phase }),
      loadAutoTrading,
      setAutoTrading: vi.fn().mockReturnValue(pending),
    };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=auto-off]").trigger("click");
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    phase = "exited";
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    expect(wrapper.get("[data-test=safety-auto]").text()).toContain("자동 투자: 모름");

    phase = ready.phase;
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("자동 투자가 아직 켜져 있다.");
    expect(wrapper.get("[data-test=auto-result]").classes()).toContain("auto__warn");
    finish({ outcome: "changed", state: { ...ON, enabled: false }, code: null, message: null });
    await flushPromises();
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 켜짐");
    expect(wrapper.get("[data-test=auto-result]").text()).toBe("자동 투자가 아직 켜져 있다.");
    expect(bridge.setAutoTrading).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("App: 연결을 기다리는 동안에도 끄기 확인과 모두 멈춤을 직접 보낼 수 있다", async () => {
    const base = createSampleSource(NOW);
    const ready = await base.engineStatus();
    const engineStatus = vi.fn(base.engineStatus);
    const bridge = {
      ...base,
      engineStatus,
      setAutoTrading: vi.fn<AutoTradingSource["setAutoTrading"]>().mockResolvedValue({
        outcome: "unknown", state: null, code: "dropped", message: null,
      }),
      stopAgents: vi.fn<typeof base.stopAgents>().mockResolvedValue({ outcome: "unknown", data: null, failure: null }),
    };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=auto-off]").trigger("click");
    engineStatus.mockResolvedValue({ ...ready, phase: "exited" });
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auto-headline]").text()).toBe("자동 투자: 모름");
    expect(wrapper.find("[data-test=auto-on]").exists()).toBe(false);
    await wrapper.get("[data-test=auto-confirm-button]").trigger("click");
    await flushPromises();
    expect(bridge.setAutoTrading).toHaveBeenCalledExactlyOnceWith(false, "");
    expect(wrapper.get("[data-test=auto-result]").text()).toContain("자동 투자 상태를 모른다.");

    await wrapper.get("[data-test=menu-agents]").trigger("click");
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    await flushPromises();
    expect(bridge.stopAgents).toHaveBeenCalledOnce();
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 모름");
    expect(wrapper.get("[data-test=agents-result]").text()).toContain("바뀌었는지 모른다");
    wrapper.unmount();
  });
});
