// 전략 카드 화면을 예시 자료와 가짜 쪽으로 검사한다. 멈춤은 한 번에, 다시 돌리기와 거절은 확인 뒤에만 보낸다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { AgentCardList, AgentChange, AgentResult, AgentSource } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { sampleAgents } from "../../../../src/desktop/main/sampleAgents";
import AgentsPanel from "../../../../src/desktop/renderer/AgentsPanel.vue";
import App from "../../../../src/desktop/renderer/App.vue";

const NOW = () => new Date("2027-01-12T04:00:00Z");

function spied(scene: string | null) {
  const base = sampleAgents(scene, NOW);
  return {
    loadAgentStatus: vi.fn(() => base.loadAgentStatus()),
    listAgentCards: vi.fn((status: string | null) => base.listAgentCards(status)),
    showAgentCard: vi.fn((cardId: string) => base.showAgentCard(cardId)),
    decideAgentCard: vi.fn((cardId: string, choice: Parameters<AgentSource["decideAgentCard"]>[1], note: string) =>
      base.decideAgentCard(cardId, choice, note),
    ),
    stopAgents: vi.fn(() => base.stopAgents()),
    resumeAgents: vi.fn(() => base.resumeAgents()),
  };
}

async function panel(source: AgentSource, extra: Record<string, unknown> = {}) {
  const wrapper = mount(AgentsPanel, { props: { source, pollMs: 0, now: NOW, ...extra } });
  await flushPromises();
  return wrapper;
}

const texts = (wrapper: Awaited<ReturnType<typeof panel>>, test: string) => wrapper.findAll(`[data-test=${test}]`).map((node) => node.text());

describe("AgentsPanel", () => {
  it("에이전트가 한 일: 문제가 없으면 접어 두고, 그만둔 일이 있으면 펴고 붉게 보인다(M5-T2)", async () => {
    const calm = await panel(spied(null));
    const box = calm.get("[data-test=agents-activity]");
    expect(box.attributes("open")).toBeUndefined();
    expect(box.classes()).not.toContain("agents__activity--attention");
    expect(texts(calm, "agents-activity-money")[1]).toContain("무료 호출을 유료로 셈하면 오늘 860원");
    expect(texts(calm, "agents-given-up-note")).toEqual(["그만둔 일 없음"]);
    expect(texts(calm, "agents-activity-run").length).toBe(3);

    const trouble = await panel(spied("givenup"));
    const open = trouble.get("[data-test=agents-activity]");
    expect(open.attributes("open")).toBeDefined();
    expect(open.classes()).toContain("agents__activity--attention");
    expect(trouble.get("[data-test=agents-activity-title]").text()).toContain("사람이 볼 것이 있다");
    expect(texts(trouble, "agents-given-up")).toHaveLength(2);
    expect(texts(trouble, "agents-activity-alarm")).toHaveLength(1);
    expect(texts(trouble, "agents-activity-week")[0]).toContain("다 씀");

    const old = await panel(spied("old"));
    expect(texts(old, "agents-activity-week")).toEqual(["이번 주에 쓴 몫: 모름"]);
    expect(texts(old, "agents-given-up-note")).toEqual(["그만둔 일: 모름"]);
    expect(texts(old, "agents-activity-unknown")).toEqual(["살린 기록을 읽었는지 모름"]);
    expect(texts(trouble, "agents-given-up-command")).toHaveLength(2);
    expect(texts(trouble, "agents-activity-unknown")).toEqual([]);
  });

  it("상태, 쓴 돈, 카드 목록과 깨진 파일을 보인다", async () => {
    const wrapper = await panel(spied(null));
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 도는 중");
    expect(texts(wrapper, "agents-status-line")).toContain("오늘 쓴 돈: 1,234.5원 · 이번 달: 18,200원");
    expect(texts(wrapper, "agents-status-warning")).toEqual(["읽을 수 없는 카드 파일 1개"]);
    expect(wrapper.findAll("[data-test^=agents-row-]")).toHaveLength(6);
    expect(wrapper.text()).toContain("14일 넘게 그대로");
    expect(texts(wrapper, "agents-list-warning")).toContain("읽을 수 없는 카드 파일이 1개 있다.");
    expect(wrapper.html()).not.toContain("c-0123456789abcdef</span>");
  });

  it("모두 멈춤은 한 번에 보내고, 다시 돌리기는 확인 뒤에만 보낸다", async () => {
    const source = spied(null);
    const wrapper = await panel(source);
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    await flushPromises();
    expect(source.stopAgents).toHaveBeenCalledTimes(1);
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 멈춤");
    expect(wrapper.get("[data-test=agents-result]").text()).toContain("하던 일 하나는 마저 끝내고");
    await wrapper.get("[data-test=agents-resume]").trigger("click");
    expect(wrapper.get("[data-test=agents-resume-confirm]").text()).toContain("다시 돌릴까요?");
    await wrapper.get("[data-test=agents-resume-no]").trigger("click");
    expect(source.resumeAgents).not.toHaveBeenCalled();
    await wrapper.get("[data-test=agents-resume]").trigger("click");
    await wrapper.get("[data-test=agents-resume-yes]").trigger("click");
    await flushPromises();
    expect(source.resumeAgents).toHaveBeenCalledTimes(1);
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 도는 중");
  });

  it("카드를 열면 기록을 보이고, 거절은 확인 뒤에만, 보류는 바로 보낸다", async () => {
    const source = spied(null);
    const wrapper = await panel(source);
    await wrapper.get("[data-test=agents-row-c-4444444444444444]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=agents-journal-title]").text()).toBe("주가 대비 장부가치");
    expect(wrapper.find("[data-test=agents-approve]").exists()).toBe(false);
    await wrapper.get("[data-test=agents-note]").setValue("자료가 없다");
    await wrapper.get("[data-test=agents-reject]").trigger("click");
    expect(wrapper.get("[data-test=agents-reject-confirm]").text()).toContain("거절할까요?");
    await wrapper.get("[data-test=agents-reject-no]").trigger("click");
    expect(source.decideAgentCard).not.toHaveBeenCalled();
    await wrapper.get("[data-test=agents-reject]").trigger("click");
    await wrapper.get("[data-test=agents-reject-yes]").trigger("click");
    await flushPromises();
    expect(source.decideAgentCard).toHaveBeenCalledWith("c-4444444444444444", "reject", "자료가 없다");
    expect(wrapper.get("[data-test=agents-result]").text()).toContain("거절했다: 주가 대비 장부가치.");
    // 거절한 카드에는 되돌리기가 보인다.
    await wrapper.get("[data-test=agents-approve]").trigger("click");
    await flushPromises();
    expect(source.decideAgentCard).toHaveBeenLastCalledWith("c-4444444444444444", "approve", "자료가 없다");
    expect(wrapper.get("[data-test=agents-result]").text()).toContain("막은 것을 풀었다: 주가 대비 장부가치.");
    await wrapper.get("[data-test=agents-hold]").trigger("click");
    await flushPromises();
    expect(source.decideAgentCard).toHaveBeenLastCalledWith("c-4444444444444444", "hold", "자료가 없다");
  });

  it("밖에서 온 글은 HTML로 풀지 않고, 링크는 정해진 곳만 연다", async () => {
    const opener = { openAgentLink: vi.fn(async () => true) };
    const wrapper = await panel(spied(null), { opener });
    await wrapper.get("[data-test=agents-row-c-5555555555555555]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=agents-journal-idea] b").exists()).toBe(false);
    expect(wrapper.get("[data-test=agents-journal-idea]").text()).toContain("(길어서 줄임)");
    await wrapper.get("[data-test=agents-open-link]").trigger("click");
    await flushPromises();
    expect(opener.openAgentLink).toHaveBeenCalledWith("https://arxiv.org/abs/2701.00005v1");
    await wrapper.get("[data-test=agents-row-c-2222222222222222]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=agents-open-link]").exists()).toBe(false);
    expect(wrapper.get("[data-test=agents-link-refused]").text()).toContain("정해진 곳이 아니라 열지 않는다.");
    expect(opener.openAgentLink).toHaveBeenCalledTimes(1);
  });

  it("상태로 거르면 엔진에 묻고, 제목과 출처는 화면 안에서 거른다", async () => {
    const source = spied(null);
    const wrapper = await panel(source);
    await wrapper.get("[data-test=agents-filter-status]").setValue("held");
    await flushPromises();
    expect(source.listAgentCards).toHaveBeenLastCalledWith("held");
    expect(wrapper.findAll("[data-test^=agents-row-]")).toHaveLength(1);
    await wrapper.get("[data-test=agents-filter-status]").setValue("");
    await flushPromises();
    await wrapper.get("[data-test=agents-filter-source]").setValue("alpha_list");
    expect(wrapper.findAll("[data-test^=agents-row-]")).toHaveLength(2);
    await wrapper.get("[data-test=agents-filter-title]").setValue("없는 제목");
    expect(wrapper.get("[data-test=agents-empty]").text()).toBe("고른 조건에 맞는 카드가 없다.");
  });

  it("켜지 않음, 폴더 거절, 빈 목록, 쓴 돈 없음, 닿지 못함을 글로 보인다", async () => {
    const off = await panel(spied("off"));
    expect(off.get("[data-test=agents-headline]").text()).toBe("에이전트: 모름");
    expect(off.get("[data-test=agents-status-failure]").text()).toContain("에이전트를 아직 켜지 않았다");
    expect(off.find("[data-test=agents-stop]").exists()).toBe(true);
    const refused = await panel(spied("refused"));
    expect(refused.get("[data-test=agents-status-failure]").text()).toContain("폴더 설정을 고쳐야 한다");
    // 같은 까닭은 목록 칸에서 다시 쓰지 않는다(5.6).
    expect(refused.get("[data-test=agents-list-failure]").text()).toBe("위와 같은 까닭으로 읽지 못했다.");
    const empty = await panel(spied("empty"));
    expect(empty.get("[data-test=agents-empty]").text()).toBe("아직 모은 카드가 없다.");
    const nocost = await panel(spied("nocost"));
    expect(texts(nocost, "agents-status-line")).toContain("쓴 돈: 아직 볼 수 없음");
    const down = await panel(spied("down"));
    await down.get("[data-test=agents-stop]").trigger("click");
    await flushPromises();
    expect(down.get("[data-test=agents-result]").text()).toContain("바뀌었는지 모른다");
  });

  it("숨겨진 동안에는 상태를 다시 읽지 않고, 다시 보이면 새로 읽는다", async () => {
    vi.useFakeTimers();
    try {
      const source = spied(null);
      const wrapper = mount(AgentsPanel, { props: { source, pollMs: 1000, now: NOW, active: true } });
      await flushPromises();
      const first = source.loadAgentStatus.mock.calls.length;
      await vi.advanceTimersByTimeAsync(1000);
      expect(source.loadAgentStatus.mock.calls.length).toBe(first + 1);
      await wrapper.setProps({ active: false });
      await vi.advanceTimersByTimeAsync(3000);
      expect(source.loadAgentStatus.mock.calls.length).toBe(first + 1);
      await wrapper.setProps({ active: true });
      await flushPromises();
      expect(source.loadAgentStatus.mock.calls.length).toBe(first + 2);
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("메뉴의 전략 카드", () => {
  it("체결 견줌과 Docker 정리 사이에 있고, 옮겨도 화면을 지우지 않는다", async () => {
    const wrapper = mount(App, { props: { bridge: createSampleSource(NOW), refreshMs: 0, now: NOW } });
    await flushPromises();
    const labels = wrapper.findAll("[data-test=menu] button").map((node) => node.text());
    expect(labels.indexOf("전략 카드")).toBe(labels.indexOf("체결 견줌") + 1);
    expect(labels.indexOf("Docker 정리")).toBe(labels.indexOf("전략 카드") + 1);
    await wrapper.get("[data-test=menu-agents]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 도는 중");
    await wrapper.get("[data-test=menu-account]").trigger("click");
    expect(wrapper.find("[data-test=agents]").exists()).toBe(true);
    expect(wrapper.find("[data-test=stop-button]").exists()).toBe(true);
  });
});


describe("전략 카드 화면의 고친 점(M5-T3 평가, M5-T7)", () => {
  it("멈춘 까닭과 다시 돌리는 방법을 쉬운 말로 보이고, 오류와 읽지 못한 실행 기록은 붉게 드러낸다", async () => {
    const base = sampleAgents("stopped", NOW);
    const source = {
      ...base,
      loadAgentStatus: async () => ({
        data: {
          stopped: true,
          last_runs: {
            collect: { run: 3, started_at: "2027-01-12T00:00:00Z", finished_at: "2027-01-12T00:10:00Z", reason: "budget" },
            convert: { run: 2, started_at: "2027-01-12T00:00:00Z", finished_at: "2027-01-12T00:05:00Z", reason: "error" },
            execute: { run: 9, broken: true },
          },
          spent: { error: "LLMBudgetError" },
        },
        failure: null,
      }),
    };
    const wrapper = await panel(source);
    const notes = wrapper.findAll("[data-test=agents-stop-note]");
    expect(notes.map((node) => node.text())).toEqual([
      "누군가 모두 멈춤을 눌렀다(이 앱, 명령줄, 텔레그램 가운데 하나). 아래 '다시 돌리기'를 누르면 다음 차례부터 다시 돈다.",
      "전략 모으기: 정해 둔 AI 쓰기 한도(돈, 부르는 횟수, 무료 몫 가운데 하나)에 닿아 멈췄다. 한도가 다시 차면 다음 차례에 저절로 다시 돈다.",
      "식으로 바꾸기: 뜻밖의 오류로 멈췄다. 다음 차례에 다시 해 본다. 되풀이되면 엔진의 기록을 본다.",
    ]);
    expect(notes[2].classes()).toContain("agents__alarm");
    expect(notes[1].classes()).not.toContain("agents__alarm");
    expect(wrapper.get("[data-test=agents-status-alarm]").text()).toBe("제안 시험: 마지막 실행의 기록을 읽지 못했다(파일이 깨졌을 수 있다).");
    expect(wrapper.text()).toContain("쓴 돈의 기록을 읽지 못했다.");
    expect(wrapper.find("[data-test=agents-resume]").exists()).toBe(true);
  });

  it("바뀌었는지 모르면 상태를 다시 읽었는지를 사실대로 적는다", async () => {
    const base = sampleAgents(null, NOW);
    let statusOk = true;
    const source = {
      ...base,
      loadAgentStatus: async () =>
        statusOk ? base.loadAgentStatus() : { data: null, failure: { code: "unreachable", message: "엔진에 닿지 못했다.", from: "app" as const } },
      stopAgents: async () => ({ outcome: "unknown" as const, data: null, failure: null }),
    };
    const wrapper = await panel(source);
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=agents-result]").text()).toBe("엔진의 답을 받지 못해 바뀌었는지 모른다. 다시 읽은 상태: 에이전트 도는 중.");
    statusOk = false;
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=agents-result]").text()).toBe("엔진의 답을 받지 못해 바뀌었는지 모른다. 상태도 다시 읽지 못했다.");
  });

  it("App: 끊긴 동안 화면을 유지하고 다시 읽은 에이전트 상태를 늦은 멈춤 답이 덮지 않는다", async () => {
    const base = createSampleSource(NOW);
    const ready = await base.engineStatus();
    let phase = ready.phase;
    let finish!: (change: AgentChange) => void;
    const pending = new Promise<AgentChange>((resolve) => { finish = resolve; });
    const bridge = { ...base, engineStatus: async () => ({ ...ready, phase }), stopAgents: vi.fn().mockReturnValue(pending) };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=menu-agents]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    phase = "exited";
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=menu-agents]").attributes("aria-current")).toBe("page");
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 모름");
    phase = ready.phase;
    await wrapper.get("[data-test=refresh]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 도는 중");
    finish({ outcome: "done", data: { stopped: true }, failure: null });
    await flushPromises();
    expect(wrapper.get("[data-test=agents-result]").text()).toContain("다시 읽은 상태: 에이전트 도는 중.");
    expect(bridge.stopAgents).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("App: 느린 카드 목록이 시간 초과돼도 상태는 표시하고 모두 멈춤을 보낸다", async () => {
    const base = createSampleSource(NOW);
    let finishList!: (value: AgentResult<AgentCardList>) => void;
    const slowList = new Promise<AgentResult<AgentCardList>>((resolve) => { finishList = resolve; });
    const bridge = { ...base, listAgentCards: vi.fn(base.listAgentCards).mockReturnValueOnce(slowList), stopAgents: vi.fn(base.stopAgents) };
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=menu-agents]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=agents-stop]").attributes("disabled")).toBeUndefined();
    finishList({ data: null, failure: { code: "timeout", message: "늦음", from: "app" } });
    await flushPromises();
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 도는 중");
    expect(wrapper.find("[data-test=agents-list-failure]").exists()).toBe(true);
    expect(wrapper.find("[data-test=safety-unknown]").exists()).toBe(false);
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    await flushPromises();
    expect(bridge.stopAgents).toHaveBeenCalledOnce();
    expect(wrapper.get("[data-test=agents-headline]").text()).toBe("에이전트: 멈춤");
    wrapper.unmount();
  });

  it("늦게 끝난 앞 일의 다시 읽기는 뒤 일의 결과 줄을 덮지 않고, 다른 카드를 열어 지운 줄을 되살리지 않는다", async () => {
    const base = sampleAgents(null, NOW);
    let release: () => void = () => {};
    let slow = false;
    const source = {
      ...base,
      loadAgentStatus: async () => {
        if (slow) {
          await new Promise<void>((resolve) => {
            const before = release;
            release = () => {
              before();
              resolve();
            };
          });
        }
        return base.loadAgentStatus();
      },
      stopAgents: async () => ({ outcome: "refused" as const, data: null, failure: { code: "agents_refused", message: "멈춤 파일을 쓸 수 없다.", from: "engine" as const } }),
    };
    const wrapper = await panel(source);
    await wrapper.get("[data-test=agents-row-c-4444444444444444]").trigger("click");
    await flushPromises();
    // 첫째 차례: 보류는 끝났으나 다시 읽기가 늦다. 둘째 차례: 모두 멈춤이 거절된다.
    slow = true;
    await wrapper.get("[data-test=agents-hold]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    await flushPromises();
    slow = false;
    release();
    await flushPromises();
    const text = wrapper.get("[data-test=agents-result]").text();
    expect(text).toContain("바뀌지 않았다");
    expect(text).not.toContain("보류했다");
    // 다시 읽기가 늦는 동안 다른 카드를 열면 지운 결과 줄이 되살아나지 않는다.
    slow = true;
    await wrapper.get("[data-test=agents-hold]").trigger("click");
    await flushPromises();
    const rows = wrapper.findAll("[data-test^=agents-row-]");
    await rows[rows.length - 1].trigger("click");
    slow = false;
    release();
    await flushPromises();
    expect(wrapper.find("[data-test=agents-result]").exists()).toBe(false);
  });

  it("보류, 카드 열기, 답 도착, 모두 멈춤, 카드 열기의 차례에서 멈춤의 실패는 보이고 다시 읽기는 늘 한다", async () => {
    const base = sampleAgents(null, NOW);
    let release: () => void = () => {};
    let holdOutcome: "done" | "refused" = "done";
    const gate = () =>
      new Promise<void>((resolve) => {
        release = resolve;
      });
    const loadAgentStatus = vi.fn(() => base.loadAgentStatus());
    const source = {
      ...base,
      loadAgentStatus,
      decideAgentCard: async (cardId: string, choice: Parameters<AgentSource["decideAgentCard"]>[1], note: string) => {
        await gate();
        return holdOutcome === "done"
          ? base.decideAgentCard(cardId, choice, note)
          : { outcome: "refused" as const, data: null, failure: { code: "card_not_found", message: "no", from: "engine" as const } };
      },
      stopAgents: async () => {
        await gate();
        return { outcome: "refused" as const, data: null, failure: { code: "agents_refused", message: "멈춤 파일을 쓸 수 없다.", from: "engine" as const } };
      },
    };
    const wrapper = await panel(source);
    const rows = () => wrapper.findAll("[data-test^=agents-row-]");
    await wrapper.get("[data-test=agents-row-c-4444444444444444]").trigger("click");
    await flushPromises();
    // 보류를 보내고 답을 기다리는 동안 다른 카드를 연다. 답(성공)이 와도 다른 카드의 화면에 그 줄을 쓰지 않지만 다시 읽는다.
    await wrapper.get("[data-test=agents-hold]").trigger("click");
    await rows()[rows().length - 1].trigger("click");
    const before = loadAgentStatus.mock.calls.length;
    release();
    await flushPromises();
    expect(wrapper.find("[data-test=agents-result]").exists()).toBe(false);
    expect(loadAgentStatus.mock.calls.length).toBeGreaterThan(before);
    // 모두 멈춤을 보내고 기다리는 동안 다시 다른 카드를 연다. 멈춤의 실패는 반드시 보인다.
    await wrapper.get("[data-test=agents-stop]").trigger("click");
    await wrapper.get("[data-test=agents-row-c-4444444444444444]").trigger("click");
    release();
    await flushPromises();
    expect(wrapper.get("[data-test=agents-result]").text()).toContain("바뀌지 않았다");
    // 보류가 실패한 채 다른 카드를 열었으면 제목과 함께 보인다.
    holdOutcome = "refused";
    await wrapper.get("[data-test=agents-hold]").trigger("click");
    await rows()[rows().length - 1].trigger("click");
    release();
    await flushPromises();
    expect(wrapper.get("[data-test=agents-result]").text()).toBe("주가 대비 장부가치: 바뀌지 않았다. 이 카드를 찾을 수 없다. 목록을 다시 읽는다.");
  });

  it("한도로 멈춘 까닭은 단정하지 않고, 엔진이 한도의 종류를 실으면 그대로 고르며 무료 몫을 연결 실패로 말하지 않는다", async () => {
    const base = sampleAgents(null, NOW);
    const run = (reason: string, limit?: string) => ({ run: 1, started_at: "2027-01-12T00:00:00Z", finished_at: "2027-01-12T00:05:00Z", reason, limit });
    const source = {
      ...base,
      loadAgentStatus: async () => ({
        data: { stopped: false, last_runs: { collect: run("llm", "day"), convert: run("budget") }, cards: null },
        failure: null,
      }),
    };
    const wrapper = await panel(source);
    const notes = wrapper.findAll("[data-test=agents-stop-note]");
    expect(notes.map((node) => node.text())).toEqual([
      "전략 모으기: 오늘 AI를 부를 수 있는 횟수(무료 몫 포함)를 다 써서 멈췄다. 날이 바뀌면 다음 차례에 저절로 다시 돈다.",
      "식으로 바꾸기: 정해 둔 AI 쓰기 한도(돈, 부르는 횟수, 무료 몫 가운데 하나)에 닿아 멈췄다. 한도가 다시 차면 다음 차례에 저절로 다시 돈다.",
    ]);
    expect(notes[0].classes()).not.toContain("agents__alarm");
    expect(wrapper.text()).toContain("하루 횟수의 한도로 그만둠");
    expect(wrapper.text()).not.toContain("AI의 답을 받지 못해");
  });

  it("링크는 다듬은 주소로 열고, 위의 알림과 같은 오류 글은 다시 쓰지 않는다", async () => {
    const base = sampleAgents(null, NOW);
    const opener = { openAgentLink: vi.fn(async () => true) };
    const source = {
      ...base,
      showAgentCard: async (cardId: string) => {
        const read = await base.showAgentCard(cardId);
        return read.data === null ? read : { data: { ...read.data, source: { kind: "arxiv", url: "HTTPS://ArXiv.org/abs/1 " } }, failure: null };
      },
    };
    const wrapper = await panel(source, { opener });
    await wrapper.get("[data-test=agents-row-c-4444444444444444]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=agents-open-link]").trigger("click");
    await flushPromises();
    expect(opener.openAgentLink).toHaveBeenCalledWith("https://arxiv.org/abs/1");
    const down = await panel(sampleAgents("down", NOW), { shownFailure: "엔진 API에 닿지 못했다. 엔진이 켜져 있는지 본다." });
    expect(down.get("[data-test=agents-status-failure]").text()).toBe("위와 같은 까닭으로 읽지 못했다.");
  });

  it("모양이 틀린 줄은 빼고 알린다", async () => {
    const base = sampleAgents(null, NOW);
    const source = {
      ...base,
      showAgentCard: async () => ({ data: { card_id: "c-4444444444444444", title: "t", history: ["x", { status: "ready" }] }, failure: null }),
    };
    const wrapper = await panel(source as never);
    await wrapper.get("[data-test=agents-row-c-4444444444444444]").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("이 카드의 기록 가운데 읽지 못한 줄이 있다.");
  });
});

describe("운용 시도와 계산을 시작하지 못한 날", () => {
  it("칸이 있으면 보이고 사람이 볼 것이 있으면 펴며, 옛 엔진이면 제목도 보이지 않는다", async () => {
    const wrapper = await panel(sampleAgents("trade", NOW));
    expect(wrapper.get("[data-test=agents-activity]").attributes("open")).toBeDefined();
    expect(wrapper.findAll("[data-test=agents-trade-alarm]")).toHaveLength(2);
    expect(wrapper.text()).toContain("운용 시도와 강화학습");
    expect(wrapper.findAll("[data-test=agents-closed-line]")).toHaveLength(2);
    const usual = await panel(sampleAgents(null, NOW));
    expect(usual.get("[data-test=agents-activity]").attributes("open")).toBeUndefined();
    expect(usual.text()).toContain("운용 시도 제안: 아직 없음");
    const old = await panel(sampleAgents("old", NOW));
    expect(old.text()).not.toContain("운용 시도와 강화학습");
    expect(old.text()).not.toContain("시험 계산을 시작하지 못한 날");
    expect(old.find("[data-test=agents-trade-line]").exists()).toBe(false);
  });
});

describe("같은 오류 글은 한 번만(M5-T7)", () => {
  it("엔진에 닿지 못하면 위의 알림만 그 글을 쓰고 모델·Docker 정리 칸은 짧게 쓴다", async () => {
    const failing = createSampleSource(NOW);
    const fail = { data: null, failure: { code: "unreachable", message: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다." } };
    const bridge = {
      ...failing,
      loadDashboard: async () => ({
        source: "engine" as const,
        fetchedAt: NOW().toISOString(),
        data: null,
        failure: { kind: "unreachable" as const, message: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다." },
      }),
      loadCurrentModels: async () => fail,
      listAttempts: async () => fail,
      loadDockerCleanup: async () => fail,
    };
    const wrapper = mount(App, { props: { bridge: bridge as never, refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(wrapper.get("[data-test=failure]").text()).toContain("엔진에 닿지 못했다");
    await wrapper.get("[data-test=menu-models]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=models]").text()).not.toContain("엔진에 닿지 못했다");
    await wrapper.get("[data-test=menu-cleanup]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=cleanup]").text()).not.toContain("엔진에 닿지 못했다");
  });
});
