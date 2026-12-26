// 체결 견줌 화면을 검사한다: 예시 자료의 장면마다의 모습, 늘 보이는 한 줄, 아직 없는 기능, 바꾸는 단추 없음, 메뉴.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { FillCompareDay, FillCompareResult, FillCompareSource } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import { sampleFillCompare } from "../../../../src/desktop/main/sampleFillCompare";
import App from "../../../../src/desktop/renderer/App.vue";
import FillComparePanel from "../../../../src/desktop/renderer/FillComparePanel.vue";
import { MOCK_SERVER_NOTE } from "../../../../src/desktop/renderer/fillCompare";

const NOW = () => new Date("2026-12-28T03:00:00Z");

async function panel(source: FillCompareSource, shownFailure: string | null = null) {
  const wrapper = mount(FillComparePanel, { props: { source, shownFailure } });
  await flushPromises();
  return wrapper;
}

describe("FillComparePanel", () => {
  it("예시 자료의 하루와 한 달: 줄, 차이, 까닭, 결론, 모자람, 표, 비운 날", async () => {
    const wrapper = await panel(sampleFillCompare());
    expect(wrapper.get("[data-test=fills-sample]").text()).toBe("예시 자료");
    expect(wrapper.get("[data-test=fills-mock-note]").text()).toBe(MOCK_SERVER_NOTE);
    const day = wrapper.get("[data-test=fills-day]").text();
    expect(day).toContain("2026년 12월 28일");
    expect(wrapper.get("[data-test=fills-day-counts]").text()).toContain("주문 9개");
    expect(day).toContain("삼성전자(005930)");
    expect(day).toContain("시가보다 300원(0.42%) 비싸게 삼");
    // 쪽의 말은 나쁨·좋음만 따로 붙인다(같음은 앞의 글로 충분하다).
    expect(wrapper.findAll("[data-test=fills-row-tone]").map((node) => node.text())).toEqual(["나쁨", "나쁨"]);
    expect(day).toContain("시가와 같음(0원, 0.00%)");
    expect(day).toContain("상한가로 잠겨 사지 못했다");
    expect(day).toContain("위험 관리가 막았다: 한 종목 비중 한도를 넘음");
    expect(day).toContain("앞 주문이 실패해 남은 주문을 내지 않았다");
    expect(day).toContain("일봉 없음");
    expect(day).toContain("체결 없음");
    expect(wrapper.findAll("[data-test=fills-row-reason]").length).toBe(6);
    const month = wrapper.get("[data-test=fills-month]").text();
    expect(month).toContain("2026년 12월");
    expect(wrapper.get("[data-test=fills-month-conclusion]").text()).toContain("오차 안에서 맞는다");
    expect(wrapper.get("[data-test=fills-month-conclusion]").text()).toContain("아직 판단하기에 모자라다");
    expect(wrapper.get("[data-test=fills-month-enough]").text()).toContain("견줄 수 있는 체결 주문이 23개로, 200개는 있어야 한다.");
    expect(wrapper.findAll("[data-test=fills-month-table] tbody tr")).toHaveLength(4);
    expect(wrapper.get("[data-test=fills-estimate-slippage]").text()).toContain("+0.18%");
    expect(wrapper.get("[data-test=fills-month-missing-days]").text()).toContain("12월 3일: 일봉 없음");
    // 영어 한 줄 말은 자세히 보기 안에만 있다.
    expect(wrapper.get("[data-test=fills-month-conclusion]").text()).not.toContain("backtest");
  });

  it("무엇을 바꾸는 단추가 없다(입력은 고르기만)", async () => {
    const wrapper = await panel(sampleFillCompare());
    expect(wrapper.findAll("button")).toHaveLength(0);
    expect(wrapper.findAll("input").map((node) => node.attributes("type"))).toEqual(["date", "month"]);
  });

  it("날짜와 달을 고르면 그것을 읽는다", async () => {
    const source = sampleFillCompare();
    const loadFillDay = vi.spyOn(source, "loadFillDay");
    const loadFillMonth = vi.spyOn(source, "loadFillMonth");
    const wrapper = await panel(source);
    expect(loadFillDay).toHaveBeenCalledWith(null);
    expect(loadFillMonth).toHaveBeenCalledWith(null);
    await wrapper.get("[data-test=fills-day-input]").setValue("2026-12-29");
    await wrapper.get("[data-test=fills-day-input]").trigger("change");
    await wrapper.get("[data-test=fills-month-input]").setValue("2026-11");
    await wrapper.get("[data-test=fills-month-input]").trigger("change");
    await flushPromises();
    expect(loadFillDay).toHaveBeenLastCalledWith("2026-12-29");
    expect(loadFillMonth).toHaveBeenLastCalledWith("2026-11");
    expect(wrapper.get("[data-test=fills-day]").text()).toContain("2026년 12월 29일");
    expect(wrapper.get("[data-test=fills-month]").text()).toContain("2026년 11월");
  });

  it("비운 날의 까닭은 0이 아니라 자료 없음이다", async () => {
    for (const [scene, word] of [["norun", "회차가 없었다"], ["nobars", "일봉이 아직 없어"], ["nofills", "체결 기록이 아직 없어"], ["noorders", "낸 주문이 없었다"]]) {
      const wrapper = await panel(sampleFillCompare(scene));
      expect(wrapper.get("[data-test=fills-day-missing]").text()).toContain(word);
      expect(wrapper.find("[data-test=fills-day-table]").exists()).toBe(false);
      expect(wrapper.get("[data-test=fills-mock-note]").text()).toBe(MOCK_SERVER_NOTE);
    }
    const norun = await panel(sampleFillCompare("norun"));
    expect(norun.get("[data-test=fills-month-missing]").text()).toContain("그달에는 매매 회차가 없었다");
  });

  it("모르는 까닭으로만 비운 달은 그렇다고 결론을 낸다", async () => {
    const wrapper = await panel(sampleFillCompare("newreason"));
    expect(wrapper.get("[data-test=fills-day-missing]").text()).toContain("이 앱이 모르는 까닭(future_reason)");
    expect(wrapper.get("[data-test=fills-month-conclusion]").text()).toContain("이 앱이 모르는 까닭으로 비운 날이 있어 견줄 수 없다");
  });

  it("주문이 없던 날과 체결된 주문이 없는 달", async () => {
    const wrapper = await panel(sampleFillCompare("empty"));
    expect(wrapper.get("[data-test=fills-day-empty]").text()).toBe("그날 회차는 돌았지만 낸 주문이 없었다.");
    expect(wrapper.get("[data-test=fills-month-conclusion]").text()).toContain("체결된 주문이 없어 견줄 수 없다");
    expect(wrapper.get("[data-test=fills-estimate-slippage]").text()).toContain("자료 없음");
  });

  it("판단할 만큼 모인 달은 권함을 보이고 바꾸지 않는다", async () => {
    const wrapper = await panel(sampleFillCompare("enough"));
    expect(wrapper.get("[data-test=fills-month-conclusion]").text()).toContain("백테스트가 후하다");
    expect(wrapper.get("[data-test=fills-month-enough]").text()).toContain("판단할 만큼 모였다");
    expect(wrapper.get("[data-test=fills-month-recommend]").text()).toContain("사람이 정한다");
  });

  it("진짜 엔진이 경로를 모르면 '아직 없는 기능'이고 예시 띠가 없다", async () => {
    const absent: FillCompareSource = {
      loadFillDay: async () => ({ source: "engine", data: null, failure: { code: "not_found", message: "no route" } }),
      loadFillMonth: async () => ({ source: "engine", data: null, failure: { code: "http_404", message: "HTTP 404" } }),
    };
    const wrapper = await panel(absent);
    expect(wrapper.get("[data-test=fills-day-failure]").text()).toContain("아직 없는 기능");
    expect(wrapper.get("[data-test=fills-day-failure]").classes()).toContain("fills-absent");
    expect(wrapper.get("[data-test=fills-month-failure]").text()).toContain("아직 없는 기능");
    expect(wrapper.find("[data-test=fills-sample]").exists()).toBe(false);
    expect(wrapper.get("[data-test=fills-mock-note]").text()).toBe(MOCK_SERVER_NOTE);
  });

  it("닿지 못함은 위의 알림과 같은 글을 되풀이하지 않고, 예외는 실패로 보인다", async () => {
    const down = await panel(sampleFillCompare("down"), "엔진에 닿지 못했다.");
    expect(down.get("[data-test=fills-day-failure]").text()).toBe("위와 같은 까닭으로 읽지 못했다.");
    expect(down.get("[data-test=fills-day-failure]").classes()).toContain("warn");
    expect(down.get("[data-test=fills-month-failure]").text()).toBe("위와 같은 까닭으로 읽지 못했다.");
    const alone = await panel(sampleFillCompare("down"));
    expect(alone.get("[data-test=fills-day-failure]").text()).toBe("엔진에 닿지 못했다.");
    expect(alone.get("[data-test=fills-month-failure]").text()).toBe("위와 같은 까닭으로 읽지 못했다.");
    const throwing: FillCompareSource = {
      loadFillDay: async () => {
        throw new Error("boom");
      },
      loadFillMonth: async () => {
        throw new Error("boom");
      },
    };
    const broken = await panel(throwing);
    expect(broken.get("[data-test=fills-day-failure]").text()).toBe("엔진의 답을 읽을 수 없다.");
  });

  it("늦게 온 옛 하루는 버린다", async () => {
    let release: (value: FillCompareResult<FillCompareDay>) => void = () => undefined;
    const sample = sampleFillCompare();
    const source: FillCompareSource = {
      loadFillDay: (day) =>
        day === "2026-12-01"
          ? new Promise((resolve) => {
              release = resolve;
            })
          : sample.loadFillDay(day),
      loadFillMonth: (month) => sample.loadFillMonth(month),
    };
    const wrapper = await panel(source);
    await wrapper.get("[data-test=fills-day-input]").setValue("2026-12-01");
    await wrapper.get("[data-test=fills-day-input]").trigger("change");
    await wrapper.get("[data-test=fills-day-input]").setValue("2026-12-02");
    await wrapper.get("[data-test=fills-day-input]").trigger("change");
    await flushPromises();
    release({ source: "sample", data: { day: "2026-12-01", missing: "no_run", rows: [] }, failure: null });
    await flushPromises();
    expect(wrapper.get("[data-test=fills-day]").text()).toContain("2026년 12월 2일");
    expect(wrapper.find("[data-test=fills-day-missing]").exists()).toBe(false);
  });

  it("메뉴의 체결 견줌과 #fills, 함수가 없으면 메뉴도 없다", async () => {
    const wrapper = mount(App, { props: { bridge: createSampleSource(NOW), refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(wrapper.get("[data-test=menu-fills]").text()).toBe("체결 견줌");
    await wrapper.get("[data-test=menu-fills]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=fills]").exists()).toBe(true);
    expect(wrapper.find("[data-test=equity]").exists()).toBe(false);
    expect(wrapper.get("[data-test=mode]").text()).toBe("모의매매");
    wrapper.unmount();

    const loadDashboard = vi.fn(async () => createSampleSource(NOW).loadDashboard());
    const stopTrading = vi.fn();
    const bare = mount(App, { props: { bridge: { loadDashboard, stopTrading }, refreshMs: 0 } });
    await flushPromises();
    expect(bare.find("[data-test=menu-fills]").exists()).toBe(false);
    bare.unmount();

    window.location.hash = "#fills";
    const hashed = mount(App, { props: { bridge: createSampleSource(NOW), refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(hashed.find("[data-test=fills]").exists()).toBe(true);
    hashed.unmount();
    window.location.hash = "";
  });

  it("저녁 일봉 수집 전의 달은 '아직 없어'라고 쓰고, 모르는 판은 알리며, 종목 칸은 줄을 바꾼다", async () => {
    const wrapper = await panel(sampleFillCompare("pending"));
    expect(wrapper.get("[data-test=fills-day-missing]").text()).toContain("일봉이 아직 없어");
    const conclusion = wrapper.get("[data-test=fills-month-conclusion]").text();
    expect(conclusion).toContain("일봉이나 체결 기록이 아직 없어 견줄 수 없다");
    expect(conclusion).not.toContain("체결된 주문이 없어");
    expect(wrapper.get("[data-test=fills-month-enough]").text()).toContain("견줄 수 있는 체결 주문이 0개로");
    expect(wrapper.find("[data-test=fills-month-version]").exists()).toBe(false);

    const sample = sampleFillCompare();
    const newer: FillCompareSource = {
      loadFillDay: async (day) => {
        const result = await sample.loadFillDay(day);
        return { ...result, data: result.data && { ...result.data, format_version: 2 } };
      },
      loadFillMonth: (month) => sample.loadFillMonth(month),
    };
    const versioned = await panel(newer);
    expect(versioned.get("[data-test=fills-day-version]").text()).toContain("모르는 판(2)");
    expect(versioned.findAll("[data-test=fills-day-table] tbody tr").length).toBeGreaterThan(0);
    expect(versioned.find("td.fills-stock").exists()).toBe(true);
  });
});
