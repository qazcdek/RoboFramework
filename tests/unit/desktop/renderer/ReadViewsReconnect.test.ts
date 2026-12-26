// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
import { flushPromises, mount } from "@vue/test-utils";
import { defineComponent, h, ref, type VNode } from "vue";
import { expect, it, vi } from "vitest";

import type { AttemptDetail, FillCompareDay, FillCompareResult, ModelResult } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { provideEngineConnection } from "../../../../src/desktop/renderer/engineConnection";
import FillComparePanel from "../../../../src/desktop/renderer/FillComparePanel.vue";
import ModelsPanel from "../../../../src/desktop/renderer/ModelsPanel.vue";

function mountConnected(render: () => VNode) {
  const online = ref(true);
  const wrapper = mount(defineComponent({ setup() {
    provideEngineConnection(online, () => { online.value = false; });
    return render;
  } }));
  return { wrapper, online };
}

it("모델 화면은 선택한 시도를 복구 뒤 다시 읽고 이전 시도의 응답을 버린다", async () => {
  const base = createSampleSource();
  let finish!: (data: ModelResult<AttemptDetail>) => void;
  const old = new Promise<ModelResult<AttemptDetail>>((resolve) => { finish = resolve; });
  const source = {
    ...base,
    loadCurrentModels: vi.fn(base.loadCurrentModels),
    showAttempt: vi.fn(base.showAttempt).mockReturnValueOnce(old),
  };
  const { wrapper, online } = mountConnected(() => h(ModelsPanel, { models: source }));
  await flushPromises();
  const row = wrapper.findAll("[data-test^=models-row-]").find((item) => item.element.tagName === "TR");
  expect(row).toBeDefined();
  await row!.trigger("click");
  const args = source.showAttempt.mock.calls[0];
  online.value = false;
  await flushPromises();
  expect(wrapper.get("[data-test=models-current-pending]").text()).toContain("현재 모델 모름");
  expect(wrapper.find("[data-test=models-list]").exists()).toBe(false);
  online.value = true;
  await flushPromises();
  expect(source.loadCurrentModels).toHaveBeenCalledTimes(2);
  expect(source.showAttempt).toHaveBeenLastCalledWith(...args);
  finish({ data: null, failure: { code: "unreachable", message: "옛 실패" } });
  await flushPromises();
  expect(online.value).toBe(true);
  expect(wrapper.find("[data-test=models-list]").exists()).toBe(true);
  wrapper.unmount();
});

it("체결 비교는 복구 뒤 날짜와 월을 유지하고 늦은 이전 내역은 버린다", async () => {
  const base = createSampleSource();
  let finish!: (data: FillCompareResult<FillCompareDay>) => void;
  const old = new Promise<FillCompareResult<FillCompareDay>>((resolve) => { finish = resolve; });
  const source = {
    ...base,
    loadFillDay: vi.fn(base.loadFillDay).mockImplementationOnce(base.loadFillDay).mockReturnValueOnce(old),
    loadFillMonth: vi.fn(base.loadFillMonth),
  };
  const { wrapper, online } = mountConnected(() => h(FillComparePanel, { source }));
  await flushPromises();
  await wrapper.get("[data-test=fills-day-input]").setValue("2026-12-11");
  await wrapper.get("[data-test=fills-month-input]").setValue("2026-12");
  online.value = false;
  await flushPromises();
  expect(wrapper.get("[data-test=fills-day-pending]").text()).toContain("체결 내역 모름");
  online.value = true;
  await flushPromises();
  expect(source.loadFillDay).toHaveBeenLastCalledWith("2026-12-11");
  expect(source.loadFillMonth).toHaveBeenLastCalledWith("2026-12");
  finish({ source: "app", data: null, failure: { code: "unreachable", message: "옛 실패" } });
  await flushPromises();
  expect(wrapper.find("[data-test=fills-day-failure]").exists()).toBe(false);
  expect(online.value).toBe(true);
  wrapper.unmount();
});
