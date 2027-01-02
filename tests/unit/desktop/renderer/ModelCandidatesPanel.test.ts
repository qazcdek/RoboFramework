// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면
import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { ModelCandidates } from "../../../../src/desktop/main/modelCandidates";
import type { ModelResult } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { sampleCandidates } from "../../../../src/desktop/main/sampleCandidates";
import App from "../../../../src/desktop/renderer/App.vue";
import ModelCandidatesPanel from "../../../../src/desktop/renderer/ModelCandidatesPanel.vue";

async function sample(scene: string): Promise<ModelCandidates> {
  const { data } = await sampleCandidates(scene).loadModelCandidates();
  if (data === null) throw new Error("예시 자료가 없다");
  return structuredClone(data);
}

async function panel(data: ModelCandidates) {
  const wrapper = mount(ModelCandidatesPanel, { props: { load: async () => ({ data, failure: null }) } });
  await flushPromises();
  return wrapper;
}

describe("모델 후보 화면", () => {
  it("예 1의 빈 목록과 못 읽은 운용 시도 번호를 구별한다", async () => {
    const wrapper = await panel(await sample("empty"));
    expect(wrapper.get("[data-test=candidates-unreadable]").text()).toContain("운용 시도 번호");
    expect(wrapper.find("[data-test=candidates-no-tasks]").exists()).toBe(false);
    expect(wrapper.get("[data-test=candidates-paper]").text()).toContain("아직 목표 파일이 없습니다.");
    expect(wrapper.get("[data-test=candidates-live]").text()).toContain("아직 실전 묶음이 없습니다.");
    expect(wrapper.get("[data-test=candidate-count]").text()).toBe("0");
    expect(wrapper.get("time").text()).toContain("12:00");
    wrapper.unmount();
  });

  it("예 2에서 확인을 지난 시도 34와 다음 일, 명령 안내, 남은 자리를 보인다", async () => {
    const wrapper = await panel(await sample("confirmed"));
    const next = wrapper.get("[data-test=candidates-next]");
    expect(next.text()).toContain("잠근 시험 · attempt 34");
    expect(next.text()).toContain("잠근 시험 자리 사용");
    expect(next.get("details").element.open).toBe(false);
    expect(next.get("[data-test=candidates-commands]").text()).toContain("holdout-prediction MODEL_34");
    expect(next.find("button").exists()).toBe(false);
    const row = wrapper.get("[data-test=candidate-row]");
    expect(row.text()).toContain("고르기 구간");
    expect(row.text()).toContain("고르기에 뽑힌 값이라 부풀어");
    expect(row.text()).toContain("m 1.31");
    expect(wrapper.get("[data-test=candidates-slot-prediction_confirmations]").text()).toContain("2 / 3");
    wrapper.unmount();
  });

  it("예 3에서 읽지 못한 관문과 자리를 모름으로 보여 주고 다른 층은 남긴다", async () => {
    const wrapper = await panel(await sample("broken"));
    expect(wrapper.get("[data-test=candidates-layer-prediction]").text()).toContain("후보 상태 모름");
    expect(wrapper.get("[data-test=candidates-layer-portfolio]").get("[data-test=candidate-count]").text()).toBe("0");
    expect(wrapper.get("[data-test=candidates-slot-prediction_confirmations]").text()).toContain("남은 자리 모름");
    expect(wrapper.find("[data-test=candidates-next]").exists()).toBe(false);
    expect(wrapper.find("[data-test=candidates-no-tasks]").exists()).toBe(false);
    wrapper.unmount();
  });

  it("예 4는 지금 쓰는 줄을 후보 수에 더하지 않고 받은 순서와 단순 규칙을 보존한다", async () => {
    const wrapper = await panel(await sample("in-use"));
    const portfolio = wrapper.get("[data-test=candidates-layer-portfolio]");
    expect(portfolio.get("[data-test=candidate-count]").text()).toBe("0");
    expect(portfolio.findAll("[data-test=candidate-name]").map((node) => node.text())).toEqual(["size", "top", "wide"]);
    const policy = wrapper.get("[data-test=candidates-layer-policy]");
    expect(policy.get("[data-test=candidate-count]").text()).toBe("0");
    expect(policy.get("[data-test=candidates-simple-rules]").get("[data-test=candidate-in-use]").text()).toBe("1");
    expect(wrapper.get("[data-test=candidates-paper]").text()).toContain("예측 시도 33");
    wrapper.unmount();
  });

  it("자격 사유 셋은 막힌 일의 사유와 다르게 쓰고 모르는 이름을 그대로 보인다", async () => {
    const data = await sample("in-use");
    const paper = data.now.paper;
    if (!paper) throw new Error("모의 자료가 없다");
    paper.unqualified = [
      { layer: "portfolio", name: "top", reason: "needs_review" },
      { layer: "portfolio", name: "size", reason: "rules_changed" },
      { layer: "policy", name: "grpo", reason: "other_predictions" },
      { layer: "prediction", name: null, reason: "future_qualification" },
    ];
    data.blocked = [
      { layer: "portfolio", action: "locked_test", name: "top", why: "needs_review" },
      { layer: "portfolio", action: "enter_trial", name: "size", why: "rules_changed" },
      { layer: "policy", action: "deploy_policy", name: null, why: "future_blocker" },
    ];
    data.unreadable = [{ name: "future_ledger", why: "future_error", count: 2 }];
    const wrapper = await panel(data);
    const bundle = wrapper.get("[data-test=candidates-unqualified]").text();
    const blocked = wrapper.get("[data-test=candidates-blocked]").text();
    expect(bundle).toContain("현재 예측으로는 이 합격 전략이");
    expect(bundle).toContain("현재 전략에는 그 합격을 적용할 수 없습니다");
    expect(bundle).toContain("지금의 예측과 다른 예측으로");
    expect(bundle).toContain("future_qualification");
    expect(blocked).toContain("이 작업을 하려면");
    expect(blocked).toContain("이 작업을 진행할 수 없습니다");
    expect(blocked).toContain("future_blocker");
    expect(wrapper.get("[data-test=candidates-unreadable]").text()).toContain("future_ledger · future_error · 2개");
    wrapper.unmount();
  });

  it("모르는 값은 모름, 쓰는 번호는 별도 값, 할 일 없음은 세 목록이 모두 빌 때만 보인다", async () => {
    const data = await sample("in-use");
    const policy = data.layers.policy;
    if (!policy) throw new Error("운용 자료가 없다");
    policy.candidates = [
      { ...policy.simple_rules[0], name: "later", number: 9, in_use_number: 3, stage: null,
        gates: [{ name: "choosing", status: null, failed_conditions: ["future_condition"] }] },
      { ...policy.simple_rules[0], name: "earlier", stage: "chosen" },
    ];
    data.now.paper = null;
    data.unreadable = [{ name: "targets", why: "broken", count: null }];
    data.next = [{ layer: "portfolio", action: "record_locked_test", name: "new", commands: [], fill_in: {}, guide: null, uses: null }];
    const wrapper = await panel(data);
    expect(wrapper.get("[data-test=candidates-paper]").text()).toContain("현재 묶음 모름");
    const rows = wrapper.get("[data-test=candidates-layer-policy]").findAll("[data-test=candidate-row]");
    expect(rows.map((row) => row.get("[data-test=candidate-name]").text())).toEqual(["later", "earlier", "allocation attempt 1"]);
    expect(rows[0].get("[data-test=candidate-in-use]").text()).toBe("3");
    expect(rows[0].get("summary").text()).toContain("모름");
    expect(rows[0].get("[data-test=candidate-gates]").text()).toMatch(/모름\s+· future_condition/);
    expect(wrapper.get("[data-test=candidates-next]").text()).toContain("시험 자리 사용 없음");
    expect(wrapper.find("[data-test=candidates-no-tasks]").exists()).toBe(false);
    wrapper.unmount();
    const empty = await panel({ ...data, unreadable: [], blocked: [], next: [] });
    expect(empty.get("[data-test=candidates-no-tasks]").text()).toBe("할 일 없음");
    empty.unmount();
  });

  it("예시 앱에서는 404를 후보 화면에만 알리고 기존 모델 메뉴를 열 수 있다", async () => {
    const bridge = { ...createSampleSource(), loadModelCandidates: vi.fn().mockResolvedValue({ data: null, failure: { code: "not_found", message: "404" } }) };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0 } });
    await wrapper.get("[data-test=menu-candidates]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=candidates-error]").text()).toContain("엔진이 낡아");
    await wrapper.get("[data-test=menu-models]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=models-current]").exists()).toBe(true);
    wrapper.unmount();
  });

  it("예시 앱에서 끊김 후 같은 메뉴를 복구하고, 이전 연결의 늦은 응답을 버린다", async () => {
    const base = createSampleSource();
    const ready = await base.engineStatus();
    const first = { data: await sample("confirmed"), failure: null };
    const fresh = { data: await sample("in-use"), failure: null };
    let finishOld!: (value: ModelResult<ModelCandidates>) => void;
    const old = new Promise<ModelResult<ModelCandidates>>((resolve) => { finishOld = resolve; });
    const loadModelCandidates = vi.fn().mockResolvedValueOnce(first).mockReturnValueOnce(old).mockResolvedValue(fresh);
    const engineStatus = vi.fn().mockResolvedValue(ready);
    const wrapper = mount(App, { props: { bridge: { ...base, loadModelCandidates, engineStatus }, refreshMs: 0 } });
    await wrapper.get("[data-test=menu-candidates]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=candidates-reload]").trigger("click");
    engineStatus.mockResolvedValue({ ...ready, phase: "exited" });
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=candidates-error]").text()).toContain("연결을 기다립니다");
    expect(wrapper.find("[data-test=candidates-next]").exists()).toBe(false);
    engineStatus.mockResolvedValue(ready);
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=candidates-paper]").text()).toContain("예측 시도 33");
    finishOld(first);
    await flushPromises();
    expect(wrapper.find("[data-test=candidates-next]").exists()).toBe(false);
    expect(wrapper.get("[data-test=menu-candidates]").attributes("aria-current")).toBe("page");
    expect(loadModelCandidates).toHaveBeenCalledTimes(3);
    wrapper.unmount();
  });
});
