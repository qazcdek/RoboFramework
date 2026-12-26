// 시작 화면과 엔진 알림을 검사한다. 예시 장면마다, 명령은 복사만, 메뉴를 옮겨도 긴급 정지, 정지 뒤 다시 확인.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { DashboardResult, EngineStatus } from "../../../../src/desktop/main/contract";
import { createSampleSource, sampleDashboard } from "../../../../src/desktop/main/sample";
import App from "../../../../src/desktop/renderer/App.vue";
import SetupPanel from "../../../../src/desktop/renderer/SetupPanel.vue";

const NOW = () => new Date("2026-12-28T03:00:00Z");

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SetupPanel", () => {
  it("준비 확인의 항목을 묶어 보이고 관리자 명령과 .env 채우기는 복사만 한다", async () => {
    const source = createSampleSource(NOW);
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const wrapper = mount(SetupPanel, { props: { launcher: source, status: await source.engineStatus() } });
    await flushPromises();
    expect(wrapper.get("[data-test=setup-ready]").text()).toBe("할 일이 있다");
    expect(wrapper.get("[data-test=setup-group-todo]").text()).toContain("Docker");
    expect(wrapper.get("[data-test=setup-group-todo]").text()).toContain("데이터 폴더");
    expect(wrapper.get("[data-test=setup-group-ok]").text()).toContain("uv");
    expect(wrapper.get("[data-test=setup-group-warning]").text()).toContain("DART_API_KEY");
    expect(wrapper.get("[data-test=setup-group-skipped]").text()).toContain("Toolkit");
    expect(wrapper.get("[data-test=setup-group-unknown]").text()).toContain("한국투자증권");
    expect(wrapper.get("[data-test=setup-steps]").text()).toContain("bash deploy/setup.sh install");

    const manual = wrapper.get("[data-test=setup-manual-electron_sandbox]");
    expect(manual.text()).toContain("sudo chmod 4755");
    await wrapper.get("[data-test=setup-copy-electron_sandbox]").trigger("click");
    await flushPromises();
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining("sudo chown root:root"));
    expect(wrapper.get("[data-test=setup-copied-electron_sandbox]").text()).toContain("직접 돌린다");

    expect(wrapper.get("[data-test=setup-fill-ROBOFRAMEWORK_DATA_DIR]").text()).toContain("ROBOFRAMEWORK_DATA_DIR=/home/me/RoboFramework/private/data");
    expect(wrapper.get("[data-test=setup-fill-ROBOFRAMEWORK_DATA_DIR]").text()).toContain("만든다");
    expect(wrapper.get("[data-test=setup-fill-command]").text()).toBe("bash deploy/setup.sh");
    await wrapper.get("[data-test=setup-copy-fill]").trigger("click");
    expect(writeText).toHaveBeenLastCalledWith("bash deploy/setup.sh");
    // 앱이 명령을 돌리는 단추는 없다.
    const labels = wrapper.findAll("button").map((node) => node.text());
    expect(labels.every((label) => ["복사", "다시 확인"].includes(label))).toBe(true);
  });

  it("복사하지 못하면 직접 고르라고 알린다", async () => {
    vi.stubGlobal("navigator", { clipboard: { writeText: vi.fn(async () => Promise.reject(new Error("denied"))) } });
    const source = createSampleSource(NOW);
    const wrapper = mount(SetupPanel, { props: { launcher: source, status: await source.engineStatus() } });
    await flushPromises();
    await wrapper.get("[data-test=setup-copy-electron_sandbox]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=setup-copied-electron_sandbox]").text()).toContain("직접 복사");
  });

  it("준비 확인이 실패하면 까닭을 보이고 다시 확인한다", async () => {
    const source = createSampleSource(NOW);
    const checkSetup = vi.fn(async () => ({ report: null, failure: { code: "spawn_failed", message: "" } }));
    const wrapper = mount(SetupPanel, { props: { launcher: { ...source, checkSetup }, status: null } });
    await flushPromises();
    expect(wrapper.get("[data-test=setup-failure]").text()).toContain("deploy/setup.sh를 찾지 못했다");
    await wrapper.get("[data-test=setup-recheck-button]").trigger("click");
    await flushPromises();
    expect(checkSetup).toHaveBeenCalledTimes(2);
  });

  it("붙은 엔진은 끄는 방법을 복사하게만 보인다", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const source = createSampleSource(NOW, "attached");
    const wrapper = mount(SetupPanel, { props: { launcher: source, status: await source.engineStatus() } });
    await flushPromises();
    expect(wrapper.get("[data-test=setup-attached]").text()).toContain("앱을 닫아도 끄지 않는다");
    await wrapper.get("[data-test=setup-copy-stop-attached]").trigger("click");
    expect(writeText).toHaveBeenCalledWith("pgrep -af 'roboframework.api --host 127.0.0.1'");
    const shown = wrapper.get("[data-test=setup-stop-attached-command]").text();
    expect(shown.split("\n")).toEqual(["pgrep -af 'roboframework.api --host 127.0.0.1'", "kill -TERM <번호>"]);
    expect(shown).not.toContain("pkill");
    const ready = createSampleSource(NOW);
    const other = mount(SetupPanel, { props: { launcher: ready, status: await ready.engineStatus() } });
    await flushPromises();
    expect(other.find("[data-test=setup-attached]").exists()).toBe(false);
  });

  it("엔진의 매매 컨테이너, 폴더, 다시 확인 결과를 보인다", async () => {
    const source = createSampleSource(NOW, "recheck_mismatch");
    const wrapper = mount(SetupPanel, { props: { launcher: source, status: await source.engineStatus() } });
    await flushPromises();
    expect(wrapper.get("[data-test=setup-container]").text()).toContain("돌고 있다");
    expect(wrapper.get("[data-test=setup-recheck]").text()).toContain("다르다");
    expect(wrapper.get("[data-test=engine-stop-unreachable]").text()).toBe("화면의 긴급 정지가 매매 서비스에 닿지 않는다.");
    expect(wrapper.text()).toContain("risk_settings");
    // 빈 설정은 쉬운 이름과 무엇이 안 되는지, 고칠 파일(.env)을 함께 보인다.
    expect(wrapper.text()).toContain("위험 관리 설정 파일 (risk_settings)");
    // 이 화면 위의 엔진 알림에 한 번만 보인다.
    const notes = wrapper.get("[data-test=engine-warnings]").text();
    expect(notes).toContain("긴급 정지가 걸리지 않고");
    expect(notes).toContain("저장소 맨 위의 설정 파일 .env");
    expect(wrapper.text().split("긴급 정지가 걸리지 않고").length - 1).toBe(1);
  });
});

describe("App의 엔진 알림과 시작 화면", () => {
  it.each(["엔진 종료 중", "새 응답 대기 중", "새 응답 뒤"])("종료 시 즉시 모름을 표시하고 옛 응답을 버린다 (%s)", async (oldReplyTiming) => {
    const source = createSampleSource(NOW);
    const ready = await source.engineStatus();
    const exited: EngineStatus = { ...ready, phase: "exited", exitCode: 1 };
    const running: DashboardResult = { ...(await source.loadDashboard()), source: "engine" };
    const halted: DashboardResult = {
      ...running,
      data: sampleDashboard({ halted_at: NOW().toISOString(), reason: "이전 엔진" }),
    };
    let resolveOld!: (result: DashboardResult) => void;
    let resolveNew!: (result: DashboardResult) => void;
    const oldReply = new Promise<DashboardResult>((resolve) => { resolveOld = resolve; });
    const newReply = new Promise<DashboardResult>((resolve) => { resolveNew = resolve; });
    const bridge = {
      ...source,
      loadDashboard: vi.fn().mockResolvedValueOnce(halted).mockReturnValueOnce(oldReply).mockReturnValueOnce(newReply),
      engineStatus: vi.fn().mockResolvedValueOnce(ready).mockResolvedValueOnce(exited).mockResolvedValue(ready),
      startEngine: vi.fn().mockResolvedValue({ ...ready, phase: "starting" }),
    };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    try {
      await flushPromises();
      expect(wrapper.find("[data-test=halted-note]").exists()).toBe(true);
      await wrapper.get("[data-test=refresh]").trigger("click");
      await flushPromises();
      expect(wrapper.get("[data-test=menu-account]").attributes("aria-current")).toBe("page");
      expect(wrapper.find("[data-test=halted-note]").exists()).toBe(false);
      expect(wrapper.get("[data-test=safety-unknown]").text()).toBe("정지 여부 모름");
      if (oldReplyTiming === "엔진 종료 중") {
        resolveOld(halted);
        await flushPromises();
        expect(wrapper.find("[data-test=safety-unknown]").exists()).toBe(true);
        expect(wrapper.find("[data-test=halted-note]").exists()).toBe(false);
      }

      await wrapper.get("[data-test=engine-restart]").trigger("click");
      await flushPromises();
      expect(bridge.loadDashboard).toHaveBeenCalledTimes(3);
      expect(wrapper.find("[data-test=engine-restart]").exists()).toBe(false);
      expect(wrapper.find("[data-test=safety-unknown]").exists()).toBe(true);
      if (oldReplyTiming === "새 응답 대기 중") {
        resolveOld(halted);
        await flushPromises();
        expect(wrapper.find("[data-test=safety-unknown]").exists()).toBe(true);
        expect(wrapper.find("[data-test=halted-note]").exists()).toBe(false);
      }

      resolveNew(running);
      await flushPromises();
      await wrapper.get("[data-test=menu-account]").trigger("click");
      expect(wrapper.get("[data-test=safety] .big").text()).toBe("정상");
      if (oldReplyTiming === "새 응답 뒤") {
        resolveOld(halted);
        await flushPromises();
        expect(wrapper.get("[data-test=safety] .big").text()).toBe("정상");
        expect(wrapper.find("[data-test=halted-note]").exists()).toBe(false);
      }
    } finally {
      wrapper.unmount();
    }
  });

  it("늦게 온 정지 뒤 재확인으로 엔진 종료를 덮지 않는다", async () => {
    const source = createSampleSource(NOW);
    const ready = await source.engineStatus();
    const exited: EngineStatus = { ...ready, phase: "exited", exitCode: 1 };
    let resolveRecheck!: (status: EngineStatus) => void;
    const recheck = new Promise<EngineStatus>((resolve) => { resolveRecheck = resolve; });
    const bridge = {
      ...source,
      engineStatus: vi.fn().mockResolvedValueOnce(ready).mockResolvedValue(exited),
      recheckEngine: vi.fn().mockReturnValue(recheck),
    };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    try {
      await flushPromises();
      await wrapper.get("[data-test=stop-button]").trigger("click");
      await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
      await flushPromises();
      expect(bridge.recheckEngine).toHaveBeenCalledOnce();
      await wrapper.get("[data-test=refresh]").trigger("click");
      await flushPromises();
      expect(wrapper.get("[data-test=engine-title]").text()).toContain("도중에 멈췄다");
      resolveRecheck(ready);
      await flushPromises();
      expect(wrapper.get("[data-test=engine-title]").text()).toContain("도중에 멈췄다");
      expect(wrapper.find("[data-test=safety-unknown]").exists()).toBe(true);
    } finally {
      wrapper.unmount();
    }
  });

  it.each([
    ["mismatch", "매매 컨테이너와 다르다", true],
    ["bad_settings", "엔진 설정이 틀렸다", false],
    ["port_in_use", "포트(8731)", false],
    ["exited", "도중에 멈췄다", false],
    ["spawn_failed", "uv를 찾지 못해", false],
  ])("%s이면 시작 화면으로 옮기고 까닭을 보인다", async (scene, title, unreachable) => {
    const bridge = createSampleSource(NOW, scene);
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(wrapper.get("[data-test=menu-setup]").classes()).toContain("menu__item--active");
    expect(wrapper.get("[data-test=engine-title]").text()).toContain(title);
    expect(wrapper.find("[data-test=engine-telegram]").exists()).toBe(unreachable);
    if (unreachable) {
      expect(wrapper.get("[data-test=engine-telegram]").text()).toContain("/halt");
    }
    // 다시 띄우면(예시는 ready로) 알림이 바뀐다.
    await wrapper.get("[data-test=engine-restart]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=setup-engine-ok]").exists()).toBe(true);
  });

  it("이미 떠 있는 엔진에 붙으면 작게 알리고 계좌 화면에 머문다", async () => {
    const wrapper = mount(App, { props: { bridge: createSampleSource(NOW, "attached"), refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(wrapper.find("[data-test=equity]").exists()).toBe(true);
    expect(wrapper.get("[data-test=engine-title]").text()).toContain("이미 떠 있던");
  });

  it("시작 화면에서도 긴급 정지가 되고, 정지 뒤 다시 확인해 폴더가 다르면 크게 알린다", async () => {
    const bridge = createSampleSource(NOW, "recheck_mismatch");
    const order: string[] = [];
    const stop = bridge.stopTrading.bind(bridge);
    const recheck = bridge.recheckEngine.bind(bridge);
    bridge.stopTrading = vi.fn(async (reason: string) => {
      order.push("stop");
      return stop(reason);
    });
    bridge.recheckEngine = vi.fn(async () => {
      order.push("recheck");
      return recheck();
    });
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=menu-setup]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=setup]").exists()).toBe(true);
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    expect(order).toEqual(["stop", "recheck"]);
    expect(wrapper.get("[data-test=stop-result]").text()).toContain("정지했다.");
    expect(wrapper.get("[data-test=stop-reach]").text()).toContain("정지가 매매에 닿지 않았을 수 있다");
    expect(wrapper.get("[data-test=stop-reach]").text()).toContain("/halt");
  });

  it("정지 뒤 확인하는 동안 확인하는 중을, 같으면 같다고 작게 보인다", async () => {
    const bridge = createSampleSource(NOW, "attached");
    let release: () => void = () => undefined;
    const recheck = bridge.recheckEngine.bind(bridge);
    bridge.recheckEngine = vi.fn(async () => {
      await new Promise<void>((resolve) => (release = resolve));
      return recheck();
    });
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=stop-reach]").text()).toBe("정지가 매매에 닿았는지 확인하는 중이다.");
    release();
    await flushPromises();
    expect(wrapper.get("[data-test=stop-reach]").classes()).toContain("stop-reach--ok");
    expect(wrapper.get("[data-test=stop-reach]").text()).toContain("같은 폴더를 쓴다고 다시 확인했다");
  });

  it("견줄 매매 컨테이너가 없거나 확인이 예외면 확인하지 못했다고 크게 알린다", async () => {
    const bridge = createSampleSource(NOW);
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    const reach = wrapper.get("[data-test=stop-reach]");
    expect(reach.classes()).toContain("stop-reach--danger");
    expect(reach.text()).toContain("정지가 매매에 닿았는지 확인하지 못했다(견줄 매매 컨테이너가 없었다");
    expect(reach.text()).toContain("/halt");

    const broken = createSampleSource(NOW, "attached");
    broken.recheckEngine = vi.fn(async () => {
      throw new Error("boom");
    });
    const other = mount(App, { props: { bridge: broken, refreshMs: 0, now: NOW } });
    await flushPromises();
    await other.get("[data-test=stop-button]").trigger("click");
    await other.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    expect(other.get("[data-test=stop-reach]").text()).toContain("확인하다가 앱 안에서 오류가 났다");
  });

  it("엔진이 떠 있지 않을 때 정지하면 확인하지 못했다고 한다", async () => {
    const wrapper = mount(App, { props: { bridge: createSampleSource(NOW, "exited"), refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=stop-reach]").text()).toContain("엔진 API가 떠 있지 않다");
  });

  it("시작 함수가 없으면 메뉴와 알림이 없다", async () => {
    const { loadDashboard, stopTrading } = createSampleSource();
    const wrapper = mount(App, { props: { bridge: { loadDashboard, stopTrading }, refreshMs: 0 } });
    await flushPromises();
    expect(wrapper.find("[data-test=menu-setup]").exists()).toBe(false);
    expect(wrapper.find("[data-test=engine-banner]").exists()).toBe(false);
  });
});
