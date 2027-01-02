// @doc: knowledge/semantic/design/Desktop.md#5111-에이전트-성적표
import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { AgentScoreboard, ContestAnswer } from "../../../../src/desktop/main/agentScoreboard";
import type { AgentResult } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { sampleScoreboard } from "../../../../src/desktop/main/sampleScoreboard";
import AgentScoreboardPanel from "../../../../src/desktop/renderer/AgentScoreboardPanel.vue";
import App from "../../../../src/desktop/renderer/App.vue";

async function scoreboard(scene: string) {
  const wrapper = mount(AgentScoreboardPanel, { props: { load: sampleScoreboard(scene).loadAgentScoreboard, active: true } });
  await flushPromises();
  return wrapper;
}

describe("에이전트 성적표", () => {
  it("켜기 앞에는 꺼짐과 기록 없음을 따로 보이고 쓴 몫의 0은 그대로 보인다", async () => {
    const wrapper = await scoreboard("off");
    expect(wrapper.get("[data-test=scoreboard-off]").text()).toBe("모델 에이전트 꺼져 있음");
    expect(wrapper.get("[data-test=scoreboard-records]").text()).toBe("아직 성적표 기록이 없습니다.");
    expect(wrapper.get("[data-test=scoreboard-usage]").text()).toContain("0 / 13회");
    expect(wrapper.get("[data-test=scoreboard-left]").text()).toBe("남은 제안 없음");
    expect(wrapper.get("[data-test=scoreboard-cost]").text()).toContain("기록 없음");
    expect(wrapper.find("[data-test=scoreboard-contest]").exists()).toBe(false);
    expect(wrapper.findAll("button").map((button) => button.text())).toEqual(["성적표 다시 읽기"]);
    wrapper.unmount();
  });

  it("두 주를 돈 겨룸에는 두 쪽과 판의 수치, 주마다 차이, 한국 시각을 보이고 우열은 표시하지 않는다", async () => {
    const wrapper = await scoreboard("open");
    expect(wrapper.get("[data-test=scoreboard-contest-state]").text()).toContain("판정 대기");
    expect(wrapper.find("[data-test=scoreboard-answer]").exists()).toBe(false);
    expect(wrapper.get("[data-test=scoreboard-contest]").text()).toContain("모델 16회 · 값 없음 6.3%");
    expect(wrapper.get("[data-test=scoreboard-contest]").text()).toContain("무작위 16회 · 값 없음 0.0%");
    expect(wrapper.get("[data-test=scoreboard-usage]").text()).toContain("전체4 / 35회");
    expect(wrapper.get("[data-test=scoreboard-left]").text()).toContain("모델 에이전트 1개");
    const arms = wrapper.findAll("[data-test=scoreboard-arm]");
    const cost = wrapper.get("[data-test=scoreboard-cost]");
    expect(cost.text()).toContain("쓴 돈1,520.4원");
    expect(cost.text()).toContain("버린 비율21.9%");
    expect(wrapper.findAll("[data-test=scoreboard-cost]")).toHaveLength(1);
    expect(arms[0].text()).not.toContain("쓴 돈");
    expect(arms[0].text()).toContain("새것2개 · 12.5%");
    expect(arms[1].text()).not.toContain("LLM 비용");
    expect(wrapper.get("[data-test=scoreboard-weeks]").text()).toContain("+0.4");
    expect(wrapper.get('time[datetime="2027-01-18T12:00:00+00:00"]').text()).toContain("21:00");
    expect(wrapper.get('time[datetime="2026-12-30T03:00:00+00:00"]').text()).toContain("12:00");
    wrapper.unmount();
  });

  it("판정한 예는 확정된 답과 분기별 확인 기록을 보인다", async () => {
    const wrapper = await scoreboard("judged");
    expect(wrapper.get("[data-test=scoreboard-contest-state]").text()).toContain("판정 완료");
    expect(wrapper.get("[data-test=scoreboard-answer]").text()).toBe("무작위 제안보다 나음");
    expect(wrapper.get('time[datetime="2027-07-12T12:00:00+00:00"]').text()).toContain("21:00");
    expect(wrapper.text()).toContain("자료가 모자람");
    wrapper.unmount();
  });

  it("깨진 기록에서는 기록 오류와 읽을 수 있는 나머지 칸을 함께 보인다", async () => {
    const wrapper = await scoreboard("broken");
    expect(wrapper.get("[data-test=scoreboard-records]").text()).toBe("성적표 기록을 읽을 수 없습니다.");
    expect(wrapper.find("[data-test=scoreboard-off]").exists()).toBe(false);
    expect(wrapper.get("[data-test=scoreboard-usage]").text()).toContain("2 / 13회");
    expect(wrapper.get("[data-test=scoreboard-left]").text()).toBe("남은 제안 없음");
    expect(wrapper.find("[data-test=scoreboard-arm]").exists()).toBe(false);
    expect(wrapper.get("[data-test=scoreboard-cost]").text()).toContain("1,520.4원");
    wrapper.unmount();
  });

  it.each<[ContestAnswer, string]>([
    ["passed", "무작위 제안보다 나음"],
    ["not_passed", "기준 미통과 · 나은지 알 수 없음"],
    ["worse", "기준 미통과 · 무작위 제안보다 못함"],
    ["undecided", "판정할 수 없음 · 두 쪽의 실패 비율이 너무 다름"],
  ])("판정 %s를 구별하고 판정 상태가 아니면 답을 보이지 않는다", async (answer, text) => {
    const { data } = await sampleScoreboard("judged").loadAgentScoreboard();
    if (!data?.contest) throw new Error("판정 예가 필요하다");
    const contest = {
      ...data.contest,
      answers: { "model:1": answer },
      checks: data.contest.checks.map((item) => ({
        ...item, reasons: { "model:1": "failures_differ" as const },
      })),
    };
    const load = vi.fn().mockResolvedValue({ data: { ...data, contest }, failure: null });
    const wrapper = mount(AgentScoreboardPanel, { props: { load, active: true } });
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-answer]").text()).toBe(text);
    load.mockResolvedValue({ data: { ...data, contest: { ...contest, state: "closed", recommended: 1 } }, failure: null });
    await wrapper.get("[data-test=scoreboard-reload]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-contest-state]").text()).toContain("판정 없이 종료");
    expect(wrapper.find("[data-test=scoreboard-answer]").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("엔진 추천");
    wrapper.unmount();
  });

  it("꺼져 있어도 과거 기록과 판정은 보이며, 읽을 수 없는 칸과 비용을 0으로 바꾸지 않는다", async () => {
    const { data } = await sampleScoreboard("judged").loadAgentScoreboard();
    if (!data) throw new Error("판정 예가 필요하다");
    const partial: AgentScoreboard = {
      ...data, costs: undefined, enabled: false, versions: null, week: null, left: null, unreadable: ["versions", "week", "left"],
      arms: data.arms.map((arm) => ({ ...arm, spent_krw: null, checked: null, dropped: null, drop_rate: null })),
    };
    const wrapper = mount(AgentScoreboardPanel, { props: { load: async () => ({ data: partial, failure: null }), active: true } });
    await flushPromises();
    expect(wrapper.find("[data-test=scoreboard-off]").exists()).toBe(true);
    expect(wrapper.get("[data-test=scoreboard-answer]").text()).toBe("무작위 제안보다 나음");
    expect(wrapper.text()).toContain("지시문 판 정보를 읽을 수 없습니다.");
    expect(wrapper.text()).toContain("이번 주에 쓴 몫을 읽을 수 없습니다.");
    expect(wrapper.text()).toContain("남은 제안을 읽을 수 없습니다.");
    expect(wrapper.get("[data-test=scoreboard-arm]").text()).toContain("쓴 돈확인할 수 없음");
    expect(wrapper.get("[data-test=scoreboard-arm]").text()).toContain("버린 비율확인할 수 없음");
    wrapper.unmount();
  });

  it("비용이 읽히지 않으면 예전 arms의 금액을 대신 보이지 않는다", async () => {
    const wrapper = await scoreboard("cost-broken");
    expect(wrapper.get("[data-test=scoreboard-cost]").text()).toContain("읽지 못함");
    expect(wrapper.get("[data-test=scoreboard]").text()).not.toContain("1,520.4원");
    expect(wrapper.get("[data-test=scoreboard-contest-state]").text()).toContain("진행 중");
    wrapper.unmount();
  });

  it("성적표 없이 비용만 오면 확인한 0원과 금액을 모르는 호출 수를 함께 보인다", async () => {
    const { data } = await sampleScoreboard("off").loadAgentScoreboard();
    if (!data) throw new Error("예시 자료가 필요하다");
    const found: AgentScoreboard = {
      ...data,
      costs: [{ arm: "model:1", version: 1, state: "ok", spent_krw: 0, checked: 0, dropped: 0, drop_rate: null, unknown_calls: 2 }],
    };
    const wrapper = mount(AgentScoreboardPanel, { props: { load: async () => ({ data: found, failure: null }), active: true } });
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-records]").text()).toContain("아직 성적표 기록이 없습니다.");
    const costs = wrapper.get("[data-test=scoreboard-cost]");
    expect(costs.text()).toContain("0원");
    expect(costs.text()).toContain("검사한 제안 없음");
    expect(costs.text()).toContain("값을 모르는 호출 2번");
    wrapper.unmount();
  });

  it("costs 칸이 없는 옛 엔진은 arms의 비용을 그대로 보인다", async () => {
    const { data } = await sampleScoreboard("open").loadAgentScoreboard();
    if (!data) throw new Error("예시 자료가 필요하다");
    const legacy = { ...data };
    delete legacy.costs;
    const wrapper = mount(AgentScoreboardPanel, { props: { load: async () => ({ data: legacy, failure: null }), active: true } });
    await flushPromises();
    expect(wrapper.find("[data-test=scoreboard-costs]").exists()).toBe(false);
    const arms = wrapper.findAll("[data-test=scoreboard-arm]");
    expect(arms[0].text()).toContain("쓴 돈1,520.4원");
    expect(arms[1].text()).toContain("LLM 비용해당 없음");
    wrapper.unmount();
  });

  it("예시 앱에서 끊기면 기존 자료를 비우고 같은 화면에서 다시 읽는다", async () => {
    const bridge = { ...createSampleSource(), ...sampleScoreboard("disconnect") };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0 } });
    await wrapper.get("[data-test=menu-agents]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-contest-state]").text()).toContain("진행 중");
    await wrapper.get("[data-test=scoreboard-reload]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-error]").text()).toContain("성적표 상태를 모릅니다.");
    expect(wrapper.find("[data-test=scoreboard-contest]").exists()).toBe(false);
    expect(wrapper.find("[data-test=scoreboard-usage]").exists()).toBe(false);
    expect(wrapper.get("[data-test=menu-agents]").attributes("aria-current")).toBe("page");
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-answer]").text()).toBe("무작위 제안보다 나음");
    wrapper.unmount();
  });

  it("복구 뒤 새 성적표를 띄우고 이전 연결에서 시작한 늦은 답은 버린다", async () => {
    const base = createSampleSource();
    const ready = await base.engineStatus();
    const open = await sampleScoreboard("open").loadAgentScoreboard();
    const finished = await sampleScoreboard("judged").loadAgentScoreboard();
    let resolveOld!: (value: AgentResult<AgentScoreboard>) => void;
    const old = new Promise<AgentResult<AgentScoreboard>>((resolve) => { resolveOld = resolve; });
    const load = vi.fn().mockResolvedValueOnce(open).mockReturnValueOnce(old).mockResolvedValue(finished);
    const engineStatus = vi.fn().mockResolvedValue(ready);
    const wrapper = mount(App, { props: { bridge: { ...base, loadAgentScoreboard: load, engineStatus }, refreshMs: 0 } });
    await wrapper.get("[data-test=menu-agents]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=scoreboard-reload]").trigger("click");
    engineStatus.mockResolvedValue({ ...ready, phase: "exited" });
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-error]").text()).toContain("성적표 상태를 모릅니다.");
    engineStatus.mockResolvedValue(ready);
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-answer]").text()).toBe("무작위 제안보다 나음");
    resolveOld(open);
    await flushPromises();
    expect(wrapper.get("[data-test=scoreboard-contest-state]").text()).toContain("판정 완료");
    expect(load).toHaveBeenCalledTimes(3);
    wrapper.unmount();
  });
});
