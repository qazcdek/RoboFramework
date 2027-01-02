// Docker 정리 화면을 예시 자료와 가짜 쪽으로 검사한다. 확인 뒤에만 보내고, 실패 뒤에는 state.enabled로 보인다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { DockerCleanupChange, DockerCleanupSource, DockerCleanupStatus } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { sampleDockerCleanup } from "../../../../src/desktop/main/sampleCleanup";
import App from "../../../../src/desktop/renderer/App.vue";
import DockerCleanupPanel from "../../../../src/desktop/renderer/DockerCleanupPanel.vue";
import { TURNED_OFF_ALERT } from "../../../../src/desktop/renderer/dockerCleanup";

const NOW = () => new Date("2027-01-12T04:00:00Z");

async function panel(source: DockerCleanupSource, pollMs = 10) {
  const wrapper = mount(DockerCleanupPanel, { props: { source, pollMs } });
  await flushPromises();
  return wrapper;
}

function spied(scene: string | null, runMs = 20) {
  const base = sampleDockerCleanup(scene, NOW, runMs);
  return {
    loadDockerCleanup: vi.fn(() => base.loadDockerCleanup()),
    previewDockerCleanup: vi.fn(() => base.previewDockerCleanup()),
    setDockerCleanup: vi.fn((patch: Parameters<DockerCleanupSource["setDockerCleanup"]>[0]) => base.setDockerCleanup(patch)),
    runDockerCleanup: vi.fn(() => base.runDockerCleanup()),
  };
}

const texts = (wrapper: Awaited<ReturnType<typeof panel>>, test: string) => wrapper.findAll(`[data-test=${test}]`).map((node) => node.text());

describe("DockerCleanupPanel", () => {
  it("켜짐: 주기, 빌드 캐시, 마지막 정리, 지우지 않는 것의 안내", async () => {
    const wrapper = await panel(spied(null));
    expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 켜짐");
    expect(wrapper.get("[data-test=cleanup-note]").text()).toContain("다른 프로젝트의 이미지는 지우지 않는다");
    const lines = texts(wrapper, "cleanup-line");
    expect(lines).toContain("주기: 매주 일요일 04:30");
    expect(lines).toContain("빌드 캐시: 지우지 않음");
    expect(lines.join()).toContain("끝남 · 이미지 2개, 6.2GB를 되찾음");
    expect(wrapper.get("[data-test=cleanup-run-button]").attributes("disabled")).toBeUndefined();
  });

  it("끄기와 켜기는 확인 뒤에만 보내고 취소하면 보내지 않는다", async () => {
    const source = spied(null);
    const wrapper = await panel(source);
    await wrapper.get("[data-test=cleanup-off]").trigger("click");
    expect(wrapper.get("[data-test=cleanup-confirm-text]").text()).toContain("이미 지운 것은 돌아오지 않는다");
    await wrapper.get("[data-test=cleanup-cancel]").trigger("click");
    expect(source.setDockerCleanup).not.toHaveBeenCalled();
    await wrapper.get("[data-test=cleanup-off]").trigger("click");
    await wrapper.get("[data-test=cleanup-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setDockerCleanup).toHaveBeenCalledWith({ enabled: false });
    expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 꺼짐");
    expect(texts(wrapper, "cleanup-change-line")).toEqual(["바꿨다. Docker 정리: 꺼짐."]);
    await wrapper.get("[data-test=cleanup-on]").trigger("click");
    expect(wrapper.get("[data-test=cleanup-confirm-text]").text()).toContain("다른 프로젝트의 이미지는 지우지 않는다");
    await wrapper.get("[data-test=cleanup-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setDockerCleanup).toHaveBeenLastCalledWith({ enabled: true });
  });

  it("빌드 캐시는 다른 프로젝트의 것도 지워진다고 따로 확인받아 켠다", async () => {
    const source = spied(null);
    const wrapper = await panel(source);
    await wrapper.get("[data-test=cleanup-cache-on]").trigger("click");
    expect(wrapper.get("[data-test=cleanup-confirm-text]").text()).toContain("다른 프로젝트의 빌드 캐시도 14일보다 오래되면 지워진다");
    expect(source.setDockerCleanup).not.toHaveBeenCalled();
    await wrapper.get("[data-test=cleanup-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setDockerCleanup).toHaveBeenCalledWith({ build_cache: { enabled: true } });
    expect(texts(wrapper, "cleanup-warning").join()).toContain("다른 프로젝트의 빌드 캐시도 지워진다");
    await wrapper.get("[data-test=cleanup-cache-off]").trigger("click");
    await flushPromises();
    expect(source.setDockerCleanup).toHaveBeenLastCalledWith({ build_cache: { enabled: false } });
  });

  it("저장은 바뀐 칸만 보내고, 틀린 시각은 보내지 않는다", async () => {
    const source = spied(null);
    const wrapper = await panel(source);
    expect(wrapper.get("[data-test=cleanup-save]").attributes("disabled")).toBeDefined();
    await wrapper.get("[data-test=cleanup-schedule]").setValue("daily");
    expect(wrapper.find("[data-test=cleanup-weekday]").exists()).toBe(false);
    await wrapper.get("[data-test=cleanup-time]").setValue("25:00");
    expect(wrapper.get("[data-test=cleanup-form-problem]").text()).toContain("HH:MM");
    expect(wrapper.get("[data-test=cleanup-save]").attributes("disabled")).toBeDefined();
    await wrapper.get("[data-test=cleanup-time]").setValue("03:00");
    await wrapper.get("[data-test=cleanup-save]").trigger("click");
    await flushPromises();
    expect(source.setDockerCleanup).toHaveBeenCalledWith({ schedule: "daily", time: "03:00" });
    expect(texts(wrapper, "cleanup-line")).toContain("주기: 매일 03:00");
  });

  it("지금 정리하기: 확인, 도는 동안, 끝난 결과", async () => {
    const source = spied(null, 25);
    const wrapper = await panel(source);
    await wrapper.get("[data-test=cleanup-run-button]").trigger("click");
    expect(wrapper.get("[data-test=cleanup-run-confirm]").text()).toContain("30분까지 걸릴 수 있고");
    expect(source.runDockerCleanup).not.toHaveBeenCalled();
    await wrapper.get("[data-test=cleanup-run-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.runDockerCleanup).toHaveBeenCalledTimes(1);
    expect(wrapper.get("[data-test=cleanup-run-result]").text()).toContain("정리를 시작했다");
    expect(texts(wrapper, "cleanup-line").join()).toContain("지금 정리하는 중");
    expect(wrapper.get("[data-test=cleanup-run-blocked]").text()).toBe("이미 정리하는 중이다.");
    await new Promise((done) => setTimeout(done, 80));
    await flushPromises();
    expect(wrapper.get("[data-test=cleanup-run-result]").text()).toBe("정리가 끝났다. 위의 마지막 정리를 본다.");
    expect(texts(wrapper, "cleanup-line").join()).toContain("이미지 2개, 4.6GB를 되찾음");
    expect(source.loadDockerCleanup.mock.calls.length).toBeGreaterThan(2);
  });

  it("꺼져 있으면 지금 정리를 누를 수 없고 까닭을 말한다. 정리한 적이 없다고 말한다", async () => {
    const wrapper = await panel(spied("off"));
    expect(wrapper.get("[data-test=cleanup-run-button]").attributes("disabled")).toBeDefined();
    expect(wrapper.get("[data-test=cleanup-run-blocked]").text()).toBe("정리가 꺼져 있어 지금 정리할 수 없다. 먼저 켠다.");
    expect(texts(wrapper, "cleanup-line")).toContain("정리한 적이 없다.");
  });

  it("설정 바꾸기가 실패하면 state.enabled로 보이고, 켜져 있던 정리가 꺼졌으면 붉은 띠", async () => {
    const wrapper = await panel(spied("turnoff"));
    await wrapper.get("[data-test=cleanup-time]").setValue("05:00");
    await wrapper.get("[data-test=cleanup-save]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=cleanup-alert]").text()).toBe(TURNED_OFF_ALERT);
    expect(texts(wrapper, "cleanup-change-line")[0]).toContain("Docker 정리는 지금 꺼져 있다.");
    expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 꺼짐");

    const unsure = await panel(spied("unknownstate"));
    await unsure.get("[data-test=cleanup-time]").setValue("05:00");
    await unsure.get("[data-test=cleanup-save]").trigger("click");
    await flushPromises();
    expect(texts(unsure, "cleanup-change-line")[0]).toContain("켜져 있는지 확인하지 못했다");
    expect(unsure.find("[data-test=cleanup-alert]").exists()).toBe(false);
  });

  it("글이 꺼졌다고 해도 state.enabled가 참이면 켜져 있다고 보인다(left_on)", async () => {
    const base = sampleDockerCleanup(null, NOW);
    const change: DockerCleanupChange = {
      outcome: "refused",
      status: null,
      state: { outcome: "left_on", enabled: true, schedule_installed: true },
      code: "schedule_failed",
      message: "cleanup that was on is now off",
    };
    const wrapper = await panel({ ...base, setDockerCleanup: vi.fn(async () => change) });
    await wrapper.get("[data-test=cleanup-off]").trigger("click");
    await wrapper.get("[data-test=cleanup-confirm-button]").trigger("click");
    await flushPromises();
    expect(texts(wrapper, "cleanup-change-line")[0]).toContain("Docker 정리는 지금 켜져 있다.");
    expect(wrapper.find("[data-test=cleanup-alert]").exists()).toBe(false);
  });

  it("답이 오지 않으면 상태를 다시 읽어 보인다", async () => {
    const source = spied("slow");
    const wrapper = await panel(source);
    await wrapper.get("[data-test=cleanup-off]").trigger("click");
    await wrapper.get("[data-test=cleanup-confirm-button]").trigger("click");
    await flushPromises();
    expect(texts(wrapper, "cleanup-change-line")).toEqual(["답을 받지 못해 바뀌었는지 모른다. 상태를 다시 읽는다.", "다시 읽어 보니 Docker 정리는 꺼져 있다."]);
    expect(source.loadDockerCleanup).toHaveBeenCalledTimes(2);
  });

  it("깨진 설정은 끄기와 다섯 키 새로 쓰기만 있다", async () => {
    const source = spied("broken");
    const wrapper = await panel(source);
    expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 설정이 깨짐");
    expect(wrapper.find("[data-test=cleanup-on]").exists()).toBe(false);
    expect(wrapper.find("[data-test=cleanup-save]").exists()).toBe(false);
    expect(wrapper.find("[data-test=cleanup-cache-on]").exists()).toBe(false);
    expect(wrapper.get("[data-test=cleanup-run-blocked]").text()).toBe("설정 파일이 깨져 정리할 수 없다.");
    await wrapper.get("[data-test=cleanup-rewrite]").trigger("click");
    expect(wrapper.get("[data-test=cleanup-confirm-text]").text()).toContain("정리는 꺼진 채다");
    await wrapper.get("[data-test=cleanup-confirm-button]").trigger("click");
    await flushPromises();
    expect(source.setDockerCleanup).toHaveBeenCalledWith({
      enabled: false,
      schedule: "weekly",
      weekday: "sun",
      time: "04:30",
      build_cache: { enabled: false, older_than_days: 14 },
    });
    expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 꺼짐");
  });

  it("정리 중(409), Docker 없음, 엔진 꺼짐, 겹친 정리의 모습", async () => {
    const running = await panel(spied("running"), 1_000_000);
    expect(texts(running, "cleanup-line").join()).toContain("지금 정리하는 중");
    expect(running.get("[data-test=cleanup-run-button]").attributes("disabled")).toBeDefined();
    await running.get("[data-test=cleanup-off]").trigger("click");
    await running.get("[data-test=cleanup-confirm-button]").trigger("click");
    await flushPromises();
    expect(texts(running, "cleanup-change-line")[0]).toContain("이미 도는 중이다");
    running.unmount();

    const nodocker = await panel(spied("nodocker"));
    expect(nodocker.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 켜짐");
    await nodocker.get("[data-test=cleanup-preview-button]").trigger("click");
    await flushPromises();
    expect(texts(nodocker, "cleanup-preview-warning")[0]).toBe("Docker가 없거나 멈춰 있다. Docker를 켠 뒤 다시 한다.");

    const down = await panel(spied("down"));
    expect(down.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 모름");
    expect(down.get("[data-test=cleanup-failure]").text()).toContain("엔진에 닿지 못했다");
    expect(down.find("[data-test=cleanup-settings]").exists()).toBe(false);
    expect(down.find("[data-test=cleanup-run]").exists()).toBe(false);
    expect(down.find("[data-test=cleanup-reload]").exists()).toBe(true);

    const partial = await panel(spied("failed"));
    expect(texts(partial, "cleanup-warning").slice(0, 3)).toEqual([
      "마지막 정리: 1월 10일 04:30 · 일부 실패 · 이미지 1개, 2.1GB를 되찾음",
      "실패 1건:",
      "image sha256:333333333333: conflict: unable to remove image, it is being used by a stopped container",
    ]);
    expect(partial.findAll("[data-test=cleanup-warning]").every((node) => node.classes().includes("cleanup__warn"))).toBe(true);

    const disabled = await panel(spied("disabled"));
    expect(texts(disabled, "cleanup-line")).toContain("마지막 정리: 1월 12일 04:30 · 꺼져 있어 정리하지 않았다.");
    expect(disabled.get("[data-test=cleanup-run-button]").attributes("disabled")).toBeDefined();

    const lock = await panel(spied("lock"));
    expect(texts(lock, "cleanup-line").join()).toContain("다른 정리가 돌고 있어 이번에는 하지 않았다");
    expect(texts(lock, "cleanup-warning")).toEqual([]);
  });

  it("미리 보기는 지울 수와 어림 크기, 쓰는 이미지와 다른 프로젝트를 지우지 않는다는 말", async () => {
    const source = spied(null);
    const wrapper = await panel(source);
    expect(source.previewDockerCleanup).not.toHaveBeenCalled();
    await wrapper.get("[data-test=cleanup-preview-button]").trigger("click");
    await flushPromises();
    const lines = texts(wrapper, "cleanup-preview-line");
    expect(lines[0]).toContain("이미지 2개, 어림 4.6GB를 지운다");
    expect(lines).toContain("쓰는 중이라 지우지 않는 이미지 2개.");
    expect(lines).toContain("쓰는 이미지와 다른 프로젝트의 이미지는 지우지 않는다.");
  });

  it("메뉴에 Docker 정리가 있고 #cleanup으로 열린다", async () => {
    window.location.hash = "#cleanup";
    const wrapper = mount(App, { props: { bridge: createSampleSource(NOW), refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(wrapper.findAll("[data-test=menu] button").map((node) => node.text())).toContain("Docker 정리");
    expect(wrapper.find("[data-test=cleanup]").exists()).toBe(true);
    // 이 화면에서도 긴급 정지가 위에 있다.
    expect(wrapper.find("[data-test=stop-button]").exists()).toBe(true);
    window.location.hash = "";
    wrapper.unmount();
  });

  it("시작의 답을 잃고 도는 것도 새 기록도 보지 못하면 끝났다고 하지 않는다", async () => {
    const base = sampleDockerCleanup(null, NOW);
    const wrapper = await panel({ ...base, runDockerCleanup: vi.fn(async () => ({ outcome: "unknown" as const, startedAt: null, code: "timeout", message: "x" })) });
    await wrapper.get("[data-test=cleanup-run-button]").trigger("click");
    await wrapper.get("[data-test=cleanup-run-confirm-button]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=cleanup-run-result]").text()).toBe("정리가 시작된 흔적이 없다. 상태를 다시 읽거나 다시 정리한다.");
  });

  it("도는 동안 읽기가 한 번 실패해도 다시 읽고, 겹침으로 끝나면 그렇게 말한다", async () => {
    let calls = 0;
    const running: DockerCleanupStatus = { ...(await sampleDockerCleanup(null, NOW).loadDockerCleanup()).data!, running: true, run_started_at: "2027-01-12T04:00:00Z" };
    const ended: DockerCleanupStatus = {
      ...running,
      running: false,
      last: { at: "2027-01-12T04:00:05Z", status: "failed", images: [], failures: [{ what: "lock", detail: "held" }] },
    };
    const base = sampleDockerCleanup(null, NOW);
    const load = vi.fn(async () => {
      calls += 1;
      if (calls === 1) return { data: { ...running, running: false }, failure: null };
      if (calls === 2) return { data: running, failure: null };
      if (calls === 3) return { data: null, failure: { code: "timeout", message: "x" } };
      return { data: ended, failure: null };
    });
    const wrapper = await panel({ ...base, loadDockerCleanup: load, runDockerCleanup: vi.fn(async () => ({ outcome: "started" as const, startedAt: "2027-01-12T04:00:00Z", code: null, message: null })) });
    await wrapper.get("[data-test=cleanup-run-button]").trigger("click");
    await wrapper.get("[data-test=cleanup-run-confirm-button]").trigger("click");
    await flushPromises();
    await new Promise((done) => setTimeout(done, 60));
    await flushPromises();
    expect(load.mock.calls.length).toBeGreaterThanOrEqual(4);
    expect(wrapper.get("[data-test=cleanup-run-result]").text()).toBe("다른 정리가 돌고 있어 이번에는 하지 않고 끝났다.");
  });

  it("App: 설정을 바꾸는 중에 메뉴를 옮겼다 와도 결과와 붉은 띠가 남고 실제 상태가 보인다", async () => {
    const base = sampleDockerCleanup(null, NOW);
    let finish: (change: DockerCleanupChange) => void = () => undefined;
    let enabled = true;
    const cleanup: DockerCleanupSource = {
      ...base,
      loadDockerCleanup: vi.fn(async () => {
        const status = (await base.loadDockerCleanup()).data!;
        return { data: { ...status, settings: { ...status.settings!, enabled } }, failure: null };
      }),
      setDockerCleanup: vi.fn(
        () =>
          new Promise<DockerCleanupChange>((done) => {
            finish = done;
          }),
      ),
    };
    window.location.hash = "#cleanup";
    const wrapper = mount(App, { props: { bridge: { ...createSampleSource(NOW), ...cleanup }, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=cleanup-time]").setValue("05:00");
    await wrapper.get("[data-test=cleanup-save]").trigger("click");
    await flushPromises();
    const menu = () => wrapper.findAll("[data-test=menu] button");
    await menu().find((node) => node.text() === "계좌")!.trigger("click");
    await flushPromises();
    // 엔진이 예약을 걸다 실패해 정리를 껐다.
    enabled = false;
    finish({ outcome: "refused", status: null, state: { outcome: "turned_off", enabled: false, schedule_installed: false }, code: "schedule_failed", message: "x" });
    await flushPromises();
    await menu().find((node) => node.text() === "Docker 정리")!.trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=cleanup-alert]").text()).toBe(TURNED_OFF_ALERT);
    expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 꺼짐");

    // 실제로는 켜진 채인데 화면이 옛 "꺼짐"을 남기지 않는다: 다시 보이면 상태를 다시 읽는다.
    await menu().find((node) => node.text() === "계좌")!.trigger("click");
    enabled = true;
    await menu().find((node) => node.text() === "Docker 정리")!.trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 켜짐");
    window.location.hash = "";
    wrapper.unmount();
  });
});
