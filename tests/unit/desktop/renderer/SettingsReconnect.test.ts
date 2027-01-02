// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
import { flushPromises, mount } from "@vue/test-utils";
import { defineComponent, h, ref, type VNode } from "vue";
import { expect, it, vi } from "vitest";

import type { DockerCleanupChange, KeyChangeResult } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { provideEngineConnection } from "../../../../src/desktop/renderer/engineConnection";
import DockerCleanupPanel from "../../../../src/desktop/renderer/DockerCleanupPanel.vue";
import KeysPanel from "../../../../src/desktop/renderer/KeysPanel.vue";

function mountConnected(render: () => VNode) {
  const online = ref(true);
  const wrapper = mount(defineComponent({ setup() {
    provideEngineConnection(online, () => { online.value = false; });
    return render;
  } }));
  return { wrapper, online };
}

it("키 등록이 끊기면 목록을 숨기고, 돌아온 목록만 보고 늦은 성공 문구를 무시한다", async () => {
  const base = createSampleSource();
  let finish!: (change: KeyChangeResult) => void;
  const pending = new Promise<KeyChangeResult>((resolve) => { finish = resolve; });
  const source = { ...base, loadKeys: vi.fn(base.loadKeys), setKey: vi.fn().mockReturnValue(pending) };
  const { wrapper, online } = mountConnected(() => h(KeysPanel, { keys: source }));
  await flushPromises();
  await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
  if (wrapper.find("[data-test=key-continue]").exists()) await wrapper.get("[data-test=key-continue]").trigger("click");
  await wrapper.get("[data-test=key-value]").setValue("test-only-value");
  await wrapper.get("[data-test=key-form]").trigger("submit");
  await flushPromises();
  expect(source.setKey).toHaveBeenCalledOnce();
  online.value = false;
  await flushPromises();
  expect(wrapper.get("[data-test=keys-state]").text()).toContain("보관된 키를 모른다");
  expect(wrapper.find("[data-test=key-row-GEMINI_API_KEY]").exists()).toBe(false);
  expect(wrapper.html()).not.toContain("test-only-value");
  online.value = true;
  await flushPromises();
  const observed = wrapper.get("[data-test=key-result]").text();
  expect(observed).toContain("다시 읽어 보니 보관소에");
  finish({ ok: true, code: null, name: "GEMINI_API_KEY", created: true, existed: null, updatedAt: null, reaches: [] });
  await flushPromises();
  expect(wrapper.get("[data-test=key-result]").text()).toBe(observed);
  expect(source.loadKeys).toHaveBeenCalledTimes(2);
  wrapper.unmount();
});

it("Docker 저장이 끊기면 이전 설정을 숨기고 돌아온 실제 주기를 표시한다", async () => {
  const base = createSampleSource();
  let finish!: (change: DockerCleanupChange) => void;
  const pending = new Promise<DockerCleanupChange>((resolve) => { finish = resolve; });
  const initial = await base.loadDockerCleanup();
  expect(initial.data?.settings).toBeTruthy();
  const actualTime = initial.data!.settings!.time;
  const source = { ...base, loadDockerCleanup: vi.fn(base.loadDockerCleanup), setDockerCleanup: vi.fn().mockReturnValue(pending) };
  const { wrapper, online } = mountConnected(() => h(DockerCleanupPanel, { source, pollMs: 0 }));
  await flushPromises();
  await wrapper.get("[data-test=cleanup-time]").setValue("23:55");
  await wrapper.get("[data-test=cleanup-save]").trigger("click");
  await flushPromises();
  expect(source.setDockerCleanup).toHaveBeenCalledWith({ time: "23:55" });
  online.value = false;
  await flushPromises();
  expect(wrapper.get("[data-test=cleanup-headline]").text()).toBe("Docker 정리: 모름");
  expect(wrapper.find("[data-test=cleanup-settings]").exists()).toBe(false);
  online.value = true;
  await flushPromises();
  const observed = wrapper.get("[data-test=cleanup-change]").text();
  expect(observed).toContain("다시 읽은 주기");
  expect(observed).toContain(actualTime);
  expect((wrapper.get("[data-test=cleanup-time]").element as HTMLInputElement).value).toBe(actualTime);
  finish({ outcome: "changed", status: initial.data, state: null, code: null, message: null });
  await flushPromises();
  expect(wrapper.get("[data-test=cleanup-change]").text()).toBe(observed);
  expect(source.setDockerCleanup).toHaveBeenCalledOnce();
  wrapper.unmount();
});
