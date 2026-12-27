// 모델 관리 화면을 검사한다. 예시 자료, 깨진 기록, 설정 없음, 바꾸는 단추가 없음, 메뉴를 옮겨도 긴급 정지.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { ModelSource } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import App from "../../../../src/desktop/renderer/App.vue";
import ModelsPanel from "../../../../src/desktop/renderer/ModelsPanel.vue";

const NOW = () => new Date("2026-12-28T03:00:00Z");

async function panel(models: ModelSource) {
  const wrapper = mount(ModelsPanel, { props: { models } });
  await flushPromises();
  return wrapper;
}

describe("ModelsPanel", () => {
  it("예시 자료로 지금 쓰는 모델, 시도 목록, 자세히를 보인다", async () => {
    const wrapper = await panel(createSampleSource());
    expect(wrapper.get("[data-test=models-current-prediction]").text()).toContain("예측 33번");
    expect(wrapper.get("[data-test=models-current-prediction]").text()).toContain("2026Q4 분기 순위 1위");
    expect(wrapper.get("[data-test=models-current-allocation]").text()).toContain("운용 3번");
    expect(wrapper.find("[data-test=models-current-deployment]").exists()).toBe(false);
    expect(wrapper.find("[data-test=models-mismatch]").exists()).toBe(false);
    expect(wrapper.get("[data-test=models-warning]").text()).toBe("여러 번 시도한 뒤 고른 성적이라 실제보다 좋게 나올 수 있다.");
    expect(wrapper.get("[data-test=models-count]").text()).toContain("깨진 기록 1개");
    const row = wrapper.get("[data-test=models-row-33]").text();
    expect(row).toContain("성공");
    expect(row).toContain("+11.8% (2023-01-02~2025-05-22, 비용 뺌) · 같은 기간 KOSPI +8.3%");
    expect(row).toContain("최종 시험 구간을 본 적 없음");
    expect(wrapper.get("[data-test=models-row-32]").text()).toContain("ValueError");
    expect(wrapper.get("[data-test=models-row-34]").text()).toContain("깨진 기록");
    expect(wrapper.get("[data-test=models-row-35]").text()).toContain("최종 시험 구간을 본 적이 있는지 모름");

    await wrapper.get("[data-test=models-row-33]").trigger("click");
    await flushPromises();
    const detail = wrapper.get("[data-test=models-detail]").text();
    expect(detail).toContain("여러 번 시도한 뒤 고른 성적");
    expect(wrapper.get("[data-test=models-multiple]").text()).toContain("우연의 기준");
    expect(wrapper.findAll("[data-test=models-folds] tbody tr")).toHaveLength(3);
    expect(wrapper.get("[data-test=models-references]").text()).toContain("KOSPI 지수 (2023-01-02~2025-05-22, 비용 없음");
    expect(wrapper.get("[data-test=models-holdout]").text()).toContain("본 적 없음");
    expect(wrapper.get("[data-test=models-list] thead").text()).toContain("수익률(비교 기간)");
    expect(wrapper.get("[data-test=models-comparison]").text()).toContain("비교 기간: +11.8% (2023-01-02~2025-05-22, 비용 뺌)");
    expect(wrapper.get("[data-test=models-whole]").text()).toContain("검증 구간 전체:");
    expect(wrapper.get("[data-test=models-references]").text()).not.toMatch(/\+\d+(\.\d+)?% · 같은 기간 KOSPI.*KOSPI 지수/);
    expect(wrapper.get("[data-test=models-references]").text()).toContain("최대 낙폭 −21.0%");

    await wrapper.get("[data-test=models-row-31]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=models-holdout]").text()).toContain("2026Q3 분기에 평가함: 통과 못 함 (2025-05-23~2026-09-30, 비용 뺌)");
    expect(wrapper.get("[data-test=models-holdout]").text()).toContain("KOSPI와 견준 정보 비율 −0.12");

    await wrapper.get("[data-test=models-row-34]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=models-detail-broken]").text()).toContain("JSONDecodeError");

    await wrapper.get("[data-test=models-kind-allocation]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=models-detail]").exists()).toBe(false);
    expect(wrapper.get("[data-test=models-row-3]").text()).toContain("비용과 무위험 수익률을 뺀 하루 평균");
    expect(wrapper.get("[data-test=models-row-3]").text()).not.toContain("보상");
    await wrapper.get("[data-test=models-row-3]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=models-reward]").text()).toContain("보상(효용, 수익률 아님)");
    expect(wrapper.get("[data-test=models-folds]").text()).toContain("시험 기간(2024-01-02~2025-05-22)의 하루 평균");
    expect(wrapper.get("[data-test=models-references]").text()).toContain("평균-분산");
    expect(wrapper.get("[data-test=models-row-4]").text()).toContain("실패");
  });

  it("전략 시도는 전략과 지금 정책의 성적을 각각 보이고, 운용 시도는 빌려 온 예측이 본 것을 적는다", async () => {
    const wrapper = await panel(createSampleSource());
    expect(wrapper.get("[data-test=models-row-36]").text()).toContain("조정 샤프: 전략 0.52, 지금 정책 0.63");
    await wrapper.get("[data-test=models-row-36]").trigger("click");
    await flushPromises();
    const lines = wrapper.findAll("[data-test=models-strategy]").map((node) => node.text());
    expect(lines).toHaveLength(4);
    expect(lines[2]).toContain("검증 구간 전체 전략");
    expect(lines[0]).toContain("비교 기간 전략: +9.7% (2023-01-02~2025-05-22, 비용 뺌)");
    expect(lines[1]).toContain("비교 기간 지금 정책: +11.8%");
    expect(wrapper.get("[data-test=models-multiple]").text()).toContain("넘었는지 모름");
    expect(wrapper.get("[data-test=models-holdout]").text()).toContain("예측 33번이 최종 시험 구간을 본 적 없음");
    await wrapper.get("[data-test=models-kind-allocation]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=models-row-3]").text()).toContain("GRPO 정책 판 2 · 예측 33번");
  });

  it("목록과 구간의 항목이 null이면 건너뛰고 읽지 못한 수를 알린다", async () => {
    const sample = createSampleSource();
    const models = {
      ...sample,
      listAttempts: async (kind: "prediction" | "allocation") => {
        const result = await sample.listAttempts(kind);
        return { ...result, data: result.data ? { ...result.data, attempts: [null, ...result.data.attempts, 7] as never } : null };
      },
      showAttempt: async (kind: "prediction" | "allocation", number: number) => {
        const result = await sample.showAttempt(kind, number);
        return { ...result, data: result.data ? { ...result.data, folds: [null, ...(result.data.folds ?? [])] as never } : null };
      },
    };
    const wrapper = await panel(models);
    expect(wrapper.get("[data-test=models-list-unread]").text()).toBe("읽지 못한 항목 2개(건너뜀)");
    await wrapper.get("[data-test=models-row-33]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=models-folds-unread]").text()).toBe("읽지 못한 항목 1개(건너뜀)");
    expect(wrapper.findAll("[data-test=models-folds] tbody tr")).toHaveLength(3);
  });

  it("모델을 바꾸는 단추는 없고 바꾸는 방법을 글로 적는다", async () => {
    const wrapper = await panel(createSampleSource());
    const buttons = wrapper.findAll("button:not([aria-label])").map((node) => node.text());
    expect(buttons).toEqual(["예측 시도", "운용 시도"]);
    expect(wrapper.findAll("button[aria-label]").every((node) => node.attributes("aria-label")?.endsWith("자세히 보기"))).toBe(true);
    expect(wrapper.get("[data-test=models-how]").text()).toContain("ROBOFRAMEWORK_ALLOCATION_TRIAL");
  });

  it("설정과 목표 파일이 다르면 눈에 띄게 알린다", async () => {
    const source = createSampleSource();
    const base = await source.loadCurrentModels();
    source.loadCurrentModels = async () => ({ data: { ...base.data, configured_allocation: 2, allocation_mismatch: true }, failure: null });
    const wrapper = await panel(source);
    expect(wrapper.get("[data-test=models-mismatch]").text()).toContain("설정의 운용 시도(2번)와 목표 파일의 운용 시도(3번)가 다르다");
  });

  it("다시 배운 정책을 보여 주며 배포 자료가 없으면 각 값을 모름으로 표시한다", async () => {
    const source = createSampleSource();
    source.loadCurrentModels = async () => ({
      data: {
        targets_day: "2027-01-04",
        prediction: { number: 33, chosen_by: "policy" },
        allocation: { trial: 3, fold: null, source: "deployed" },
        configured_allocation: 3,
        allocation_mismatch: true,
      },
      failure: null,
    });
    const wrapper = await panel(source);
    expect(wrapper.get("[data-test=models-current-prediction]").text()).toContain("다시 배운 정책에 맞춰 고정된 예측 모델");
    expect(wrapper.get("[data-test=models-current-allocation]").text()).toContain("운용 3번 — 다시 배운 정책");
    expect(wrapper.get("[data-test=models-current-deployment]").text()).toBe("배운 달 모름 · 배운 자료의 끝 모름 · 바꾼 때 모름");
    expect(wrapper.get("[data-test=models-mismatch]").text()).toBe("다시 배운 정책과 운용 시도 번호가 함께 설정됨");
    expect(wrapper.find("[data-test=models-configured-note]").exists()).toBe(false);
    wrapper.unmount();
  });

  it("실험 기록 폴더 설정이 없으면 까닭을 한 번만 보인다", async () => {
    const failure = { data: null, failure: { code: "not_configured", message: "not set" } };
    const wrapper = await panel({
      loadCurrentModels: async () => failure,
      listAttempts: async () => failure,
      showAttempt: async () => failure,
    });
    expect(wrapper.get("[data-test=models-current-failure]").text()).toContain("실험 기록 폴더 설정이 없다");
    // 같은 까닭은 아래 칸에서 다시 쓰지 않는다(Desktop.md 5.6).
    expect(wrapper.get("[data-test=models-list-failure]").text()).toBe("위와 같은 까닭으로 읽지 못했다.");
    expect(wrapper.find("[data-test=models-list]").exists()).toBe(false);
  });

  it("예외가 나도 화면이 멈추지 않고 늦게 온 옛 목록은 버린다", async () => {
    const source = createSampleSource();
    let release: () => void = () => undefined;
    const list = source.listAttempts.bind(source);
    source.listAttempts = vi.fn(async (kind) => {
      if (kind === "prediction") {
        await new Promise<void>((resolve) => (release = resolve));
      }
      return list(kind);
    });
    source.loadCurrentModels = async () => {
      throw new Error("boom");
    };
    const wrapper = mount(ModelsPanel, { props: { models: source } });
    await flushPromises();
    await wrapper.get("[data-test=models-kind-allocation]").trigger("click");
    await flushPromises();
    release();
    await flushPromises();
    expect(wrapper.find("[data-test=models-row-3]").exists()).toBe(true);
    expect(wrapper.find("[data-test=models-row-33]").exists()).toBe(false);
    expect(wrapper.get("[data-test=models-current-failure]").text()).toContain("엔진의 답을 읽을 수 없다");
  });
});

describe("메뉴의 모델", () => {
  it("모델 화면에서도 계좌 띠와 긴급 정지가 보이고 된다", async () => {
    const bridge = createSampleSource(NOW);
    const stop = vi.spyOn(bridge, "stopTrading");
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=menu-models]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=models]").exists()).toBe(true);
    expect(wrapper.find("[data-test=equity]").exists()).toBe(false);
    expect(wrapper.get("[data-test=mode]").text()).toBe("모의매매");
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    expect(stop).toHaveBeenCalledOnce();
    expect(wrapper.get("[data-test=stop-result]").text()).toContain("정지했다.");
    expect(wrapper.find("[data-test=models]").exists()).toBe(true);
  });

  it("모델 함수가 없는 쪽이면 메뉴에 모델이 없다", async () => {
    const { loadDashboard, stopTrading } = createSampleSource();
    const wrapper = mount(App, { props: { bridge: { loadDashboard, stopTrading }, refreshMs: 0 } });
    await flushPromises();
    expect(wrapper.find("[data-test=menu-models]").exists()).toBe(false);
  });

  it("옛 자료 경고가 목록, 자세히, 지금 쓰는 모델에 보이고 표시 없는 시도에는 없다", async () => {
    const wrapper = await panel(createSampleSource());
    // 예시 자료의 예측 31번에 표시가 있다(살아남은 종목뿐).
    const early = wrapper.findAll("[data-test=models-row-early-31]").map((line) => line.text());
    expect(early[0]).toContain("2020년 앞의 자료를 썼다(2016-01-04부터)");
    expect(early[1]).toContain("상장폐지된 종목이 빠져 있어");
    expect(wrapper.find("[data-test=models-row-early-33]").exists()).toBe(false);
    expect(wrapper.find("[data-test=models-current-prediction-early]").exists()).toBe(false);
    await wrapper.get("[data-test=models-row-31]").trigger("click");
    await flushPromises();
    const detail = wrapper.findAll("[data-test=models-detail-early]").map((line) => line.text());
    expect(detail).toHaveLength(2);
    await wrapper.get("[data-test=models-row-33]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=models-detail-early]").exists()).toBe(false);
  });

  it("지금 쓰는 모델의 표시와 모양이 틀린 표시도 보인다", async () => {
    const mark = { start: "2016-01-04", backfill_first_day: "2016-01-04", survivors_only: false, accepted_survivors_only: false, delisted_count: 12 };
    const models: ModelSource = {
      loadCurrentModels: vi.fn(async () => ({
        data: {
          targets_day: "2026-12-28",
          prediction: { number: 5, chosen_by: "user", attempt: { number: 5, status: "succeeded", kind: "experiment", early_data: mark } },
          allocation: { trial: 2, attempt: { number: 2, status: "succeeded", kind: "allocation", early_data: { start: "옛날" } as never } },
        },
        failure: null,
      })),
      listAttempts: vi.fn(async () => ({
        data: { kind: "prediction" as const, attempt_count: 1, broken_count: 0, attempts: [{ number: 5, status: "succeeded", kind: "experiment", early_data: "yes" as never }] },
        failure: null,
      })),
      showAttempt: vi.fn(async () => ({ data: null, failure: { code: "attempt_not_found", message: "x" } })),
    };
    const wrapper = await panel(models);
    expect(wrapper.get("[data-test=models-current-prediction-early]").text()).toBe(
      "2020년 앞의 자료를 썼다(2016-01-04부터). 다른 시도와 성적을 견줄 수 없고 매매에 쓰지 않는다.",
    );
    expect(wrapper.get("[data-test=models-current-allocation-early]").text()).toContain("모양이 틀려 읽지 못했다");
    expect(wrapper.get("[data-test=models-row-early-5]").text()).toContain("모양이 틀려 읽지 못했다");
  });
});
