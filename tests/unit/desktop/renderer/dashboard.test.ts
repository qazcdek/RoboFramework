// 계좌 화면의 표시 규칙과 셈을 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { DashboardResult } from "../../../../src/desktop/main/contract";
import { sampleDashboard } from "../../../../src/desktop/main/sample";
import {
  applyResult,
  cashWeight,
  equityChart,
  formatCompactWon,
  formatKst,
  formatPercent,
  formatWon,
  initialState,
  modeBanner,
  orderRows,
  changeTitle,
  stopOutcomeLine,
  KNOWN_REASONS,
  reasonLabel,
  safetySummary,
  stockLabel,
  targetsLabel,
  todayChange,
  weightGaps,
} from "../../../../src/desktop/renderer/dashboard";

describe("formatWon", () => {
  it.each([
    ["10012000", false, "10,012,000원"],
    ["70950.5", false, "70,950.5원"],
    ["1.239", false, "1.23원"],
    ["0", true, "0원"],
    ["10000", true, "+10,000원"],
    ["-3500", true, "−3,500원"],
    ["-3500", false, "−3,500원"],
    ["999", false, "999원"],
  ])("%s → %s", (value, signed, expected) => {
    expect(formatWon(value, signed)).toBe(expected);
  });

  it("모르는 값은 —다", () => {
    for (const value of [null, undefined, "", "abc", "1e5", "NaN"]) {
      expect(formatWon(value)).toBe("—");
    }
  });
});

describe("formatPercent", () => {
  it("비율을 퍼센트로, signed면 부호를 붙인다", () => {
    expect(formatPercent("0.0142857", 2)).toBe("1.43%");
    expect(formatPercent(0.7, 1)).toBe("70.0%");
    expect(formatPercent(-0.0021, 2, true)).toBe("−0.21%");
    expect(formatPercent(0.0021, 2, true)).toBe("+0.21%");
    expect(formatPercent(0, 1, true)).toBe("0.0%");
    expect(formatPercent(null)).toBe("—");
    expect(formatPercent("x")).toBe("—");
  });
});

describe("formatKst", () => {
  it("UTC 시각을 한국 시각으로 보인다", () => {
    expect(formatKst("2026-12-28T00:05:12+00:00")).toBe("12월 28일 09:05");
    expect(formatKst("2026-12-31T15:30:00Z")).toBe("1월 1일 00:30");
    expect(formatKst(null)).toBe("—");
    expect(formatKst("어제")).toBe("—");
  });
});

describe("modeBanner", () => {
  it("모의와 실제와 모름을 구별한다", () => {
    expect(modeBanner("paper")).toEqual({ label: "모의매매", tone: "paper" });
    expect(modeBanner("live")).toEqual({ label: "실제 매매 · 실제 돈", tone: "live" });
    expect(modeBanner(null).tone).toBe("unknown");
    expect(modeBanner("real").tone).toBe("unknown");
  });
});

describe("account values", () => {
  it("현금 비중은 현금 ÷ 총액이고 모르면 null이다", () => {
    const data = sampleDashboard();
    expect(cashWeight(data.account)).toBeCloseTo(6998950 / 9899550, 10);
    expect(cashWeight({ ...data.account, equity: null })).toBeNull();
    expect(cashWeight({ ...data.account, equity: "0" })).toBeNull();
    expect(cashWeight({ ...data.account, status: "empty" })).toBeNull();
    expect(cashWeight(null)).toBeNull();
  });

  it("오늘 바뀐 금액은 앞선 마지막 날과 견주고 그 사이 입출금을 뺀다", () => {
    const data = sampleDashboard();
    const history = {
      ...data.history,
      days: [
        { day: "2026-12-23", equity: "9000000", cash: "0", holdings_value: "9000000", taken_at: "" },
        { day: "2026-12-24", equity: "9500000", cash: "0", holdings_value: "9500000", taken_at: "" },
        { day: "2026-12-28", equity: data.account.equity as string, cash: "0", holdings_value: "0", taken_at: "" },
      ],
      transfers: [{ day: "2026-12-26", amount: "300000", note: "deposit" }],
    };
    const change = todayChange(data.account, history, new Date("2026-12-29T03:00:00Z"));
    expect(change).toEqual({
      amount: String(9899550 - 9500000 - 300000),
      rate: (9899550 - 9500000 - 300000) / 9500000,
      since: "2026-12-24",
      transfers: 300000,
      day: "2026-12-28",
      isToday: false,
    });
    expect(todayChange(data.account, { ...history, days: history.days.slice(2) })).toBeNull();
    expect(todayChange(data.account, { ...history, status: "empty" })).toBeNull();
  });

  it("목표와 실제 비중의 차이를 크기 순으로, 현금 줄을 함께 만든다", () => {
    const data = sampleDashboard();
    const gaps = weightGaps(data.targets, data.account);
    const cash = gaps.find((row) => row.symbol === "현금");
    expect(cash?.target).toBe(0.7);
    expect(cash?.gap).toBeCloseTo(6998950 / 9899550 - 0.7, 10);
    const samsung = gaps.find((row) => row.symbol === "005930");
    expect(samsung?.actual).toBeCloseTo(710000 / 9899550, 10);
    expect(samsung?.gap).toBeCloseTo(710000 / 9899550 - 0.07, 10);
    const sizes = gaps.map((row) => Math.abs(row.gap ?? 0));
    expect([...sizes].sort((a, b) => b - a)).toEqual(sizes);

    const extra = weightGaps({ ...data.targets, weights: [{ symbol: "999999", asset_class: "stock", weight: "0.1" }] }, data.account);
    expect(extra.find((row) => row.symbol === "999999")).toMatchObject({ target: 0.1, actual: 0 });
    expect(extra.find((row) => row.symbol === "005930")?.target).toBe(0);
    expect(weightGaps(null, null)).toEqual([]);
  });
});

describe("equityChart", () => {
  it("날을 꺾은선으로 바꾸고 기준선 높이를 준다", () => {
    const data = sampleDashboard();
    const chart = equityChart(data.history, 760, 200);
    expect(chart?.points).toHaveLength(data.history.days.length);
    expect(chart?.path.startsWith("M72 ")).toBe(true);
    expect(chart?.points[chart.points.length - 1].x).toBe(752);
    expect(chart?.baselineY).not.toBeNull();
    for (const point of chart?.points ?? []) {
      expect(point.y).toBeGreaterThanOrEqual(8);
      expect(point.y).toBeLessThanOrEqual(178);
    }
  });

  it("금액 눈금과 날짜를 두고, 세로축이 0에서 시작하지 않음을 알린다", () => {
    const history = {
      ...sampleDashboard().history,
      baseline_equity: null,
      days: ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"].map((day, i) => ({
        day,
        equity: String(9930000 + i * 40000),
        cash: "0",
        holdings_value: "0",
        taken_at: "",
      })),
    };
    const chart = equityChart(history, 760, 200);
    expect(chart?.min).toBe(9900000);
    expect(chart?.max).toBe(10050000);
    expect(chart?.yTicks.map((tick) => tick.label)).toEqual(["990만원", "995만원", "1,000만원", "1,005만원"]);
    expect(chart?.yTicks[0].y).toBe(178);
    expect(chart?.xLabels.map((label) => label.label)).toEqual(["12월 21일", "12월 22일", "12월 23일", "12월 24일"]);
    expect(chart?.zeroBased).toBe(false);
    expect(chart?.points[1].value).toBe(9970000);
  });

  it("짧은 금액은 만원과 억원으로 쓴다", () => {
    expect(formatCompactWon(9900000)).toBe("990만원");
    expect(formatCompactWon(9925000)).toBe("992.5만원");
    expect(formatCompactWon(100000000)).toBe("1억원");
    expect(formatCompactWon(120000000)).toBe("1억 2,000만원");
    expect(formatCompactWon(Number.NaN)).toBe("—");
  });

  it("이틀이 안 되거나 비었으면 null이고, 입출금 날을 표시한다", () => {
    const data = sampleDashboard();
    expect(equityChart({ ...data.history, days: data.history.days.slice(0, 1) }, 760, 180)).toBeNull();
    expect(equityChart({ ...data.history, status: "empty", days: [] }, 760, 180)).toBeNull();
    const day = data.history.days[3].day;
    const chart = equityChart({ ...data.history, transfers: [{ day, amount: "1", note: "deposit" }] }, 760, 180);
    expect(chart?.points.filter((point) => point.transfer).map((point) => point.day)).toEqual([day]);
  });
});

describe("orders and safety", () => {
  it("주문 줄은 한국어 결과와 체결 수를 보인다", () => {
    const rows = orderRows(sampleDashboard().orders.orders);
    expect(rows.map((row) => row.result)).toEqual(["결과 모름", "위험 관리가 막음", "접수", "접수"]);
    expect(rows[1]).toMatchObject({ symbol: "SK하이닉스 000660", side: "매수", warn: true, reasons: "주문 한 번의 한도를 넘음", averagePrice: "—" });
    expect(rows[2]).toMatchObject({ filled: "3/5", averagePrice: "210,000원", warn: false });
  });

  it("종목은 이름과 코드를, 이름이 없으면 코드만 보인다", () => {
    expect(stockLabel("005930", "삼성전자")).toBe("삼성전자 005930");
    expect(stockLabel("069500", null)).toBe("069500");
    expect(stockLabel("069500", "  ")).toBe("069500");
    expect(stockLabel("069500")).toBe("069500");
  });

  it("거부 까닭 13개를 모두 쉬운 글로 바꾸고, 모르는 이름은 그대로 보인다", () => {
    const expected: Record<string, string> = {
      order_value: "주문 한 번의 한도를 넘음",
      daily_order_value: "하루 주문 금액 한도를 넘음",
      daily_order_count: "하루 주문 수 한도를 넘음",
      position_weight: "한 종목 비중 한도를 넘음",
      price_deviation: "기준가와 너무 다른 가격",
      daily_loss: "하루 손실 한도에 닿음",
      total_loss: "누적 손실 한도에 닿음",
      halted: "긴급 정지 중",
      bad_settings: "위험 관리 설정을 읽지 못함",
      currency: "계좌와 다른 통화",
      no_price: "기준 가격이 없음",
      insufficient_cash: "주문할 현금이 모자람",
      oversell: "가진 것보다 많이 팔려 함",
    };
    expect(Object.keys(expected)).toHaveLength(13);
    for (const [code, label] of Object.entries(expected)) {
      expect(reasonLabel(code), code).toBe(label);
    }
    expect([...KNOWN_REASONS].sort()).toEqual(Object.keys(expected).sort());
    expect(reasonLabel("new_rule")).toBe("new_rule");
  });

  it("목표의 출처는 예측 모델과 강화학습 운용 번호로 보인다", () => {
    const targets = sampleDashboard().targets;
    expect(targetsLabel(targets)).toBe("2026-12-28 목표 · 예측 모델 33번 · 강화학습 운용 3번");
    expect(targetsLabel({ ...targets, allocation_trial: null })).toBe("2026-12-28 목표 · 예측 모델 33번");
    expect(targetsLabel({ ...targets, status: "empty" })).toBe("—");
  });

  it("안전 요약은 정상, 정지, 설정 깨짐을 나누고 사용액과 한도를 함께 보인다", () => {
    const data = sampleDashboard();
    expect(safetySummary(data.safety)).toMatchObject({
      state: "running",
      emergencyHalted: false,
      headline: "정상",
      usage: 0.02181,
      usageLine: "오늘 주문 2,181,000원 / 하루 한도 100,000,000원 (2.2%)",
    });
    const tight = { ...data.safety, limits: { ...data.safety.limits, max_daily_order_value: "10000000" } };
    expect(safetySummary(tight)?.usageLine).toBe("오늘 주문 2,181,000원 / 하루 한도 10,000,000원 (21.8%)");
    const halted = sampleDashboard({ halted_at: "2026-12-28T00:09:30+00:00", reason: "desktop: 화면에서 정지" }).safety;
    expect(safetySummary(halted)).toMatchObject({ state: "halted", emergencyHalted: true, headline: "긴급 정지 켜짐", detail: "desktop: 화면에서 정지 · 12월 28일 09:09" });
    const broken = { ...data.safety, status: "broken" as const, settings_ok: false, halted: true, halt: null, limits: null, used: null, problem: "risk.json이 없음" };
    expect(safetySummary(broken)).toMatchObject({ state: "settings_broken", headline: "위험 관리 설정 오류", emergencyHalted: false });
    expect(safetySummary(broken)?.headline).not.toContain("긴급 정지");
    expect(safetySummary(broken)?.detail).not.toContain("resume");
    expect(safetySummary({ ...data.safety, status: "empty" })).toBeNull();
  });
});

describe("applyResult", () => {
  const ok: DashboardResult = { source: "engine", fetchedAt: "2026-12-28T00:06:00Z", data: sampleDashboard(), failure: null };

  it("성공이면 자료를 바꾸고, 실패면 마지막 자료와 그 시각을 남긴다", () => {
    const first = applyResult(initialState(), ok);
    expect(first).toMatchObject({ loading: false, dataFetchedAt: "2026-12-28T00:06:00Z", failure: null });
    const failed = applyResult(first, { source: "engine", fetchedAt: "2026-12-28T00:07:00Z", data: null, failure: { kind: "unreachable", message: "닿지 못함" } });
    expect(failed.data).toBe(first.data);
    expect(failed.dataFetchedAt).toBe("2026-12-28T00:06:00Z");
    expect(failed.lastAttemptAt).toBe("2026-12-28T00:07:00Z");
    expect(failed.failure?.kind).toBe("unreachable");
    expect(applyResult(failed, ok).failure).toBeNull();
  });

  it("처음부터 실패면 자료 없이 실패만 둔다", () => {
    const state = applyResult(initialState(), { ...ok, data: null, failure: { kind: "timeout", message: "늦음" } });
    expect(state).toMatchObject({ loading: false, data: null, dataFetchedAt: null, failure: { kind: "timeout" } });
  });
});

describe("고친 점", () => {
  it("주문 기록만 깨졌으면 그 까닭과 실제 정지 여부를 보인다", () => {
    const data = sampleDashboard();
    const recordBroken = { ...data.safety, status: "broken" as const, problem: "journal.jsonl 3줄이 깨짐", used: null };
    expect(safetySummary(recordBroken)).toMatchObject({ state: "running", headline: "정상" });
    expect(safetySummary(recordBroken)?.detail).toContain("주문 기록을 읽을 수 없음: journal.jsonl 3줄이 깨짐");
    const haltedBroken = { ...recordBroken, halted: true, halt: { halted_at: "2026-12-28T00:09:30+00:00", reason: "desktop" } };
    expect(safetySummary(haltedBroken)).toMatchObject({ state: "halted", emergencyHalted: true });
    expect(safetySummary(haltedBroken)?.detail).toContain("주문 기록을 읽을 수 없음");
  });

  it("halted가 거짓이라고 온 때만 정상이고, 없으면 모름이다", () => {
    const data = sampleDashboard();
    const missing = { ...data.safety } as Partial<typeof data.safety>;
    delete missing.halted;
    expect(safetySummary(missing as typeof data.safety)).toMatchObject({ state: "unknown", headline: "정지 여부 모름", emergencyHalted: false });
    expect(safetySummary({ ...data.safety, halted: null })?.state).toBe("unknown");
    // API가 매매 쪽의 설정을 모르면 settings_ok가 거짓이고 halted가 null이다. 설정 오류가 아니라 모름이다.
    const unknownSettings = { ...data.safety, status: "broken" as const, settings_ok: false, halted: null, halt: null, limits: null, used: null, problem: "ROBOFRAMEWORK_RISK_SETTINGS가 없음" };
    expect(safetySummary(unknownSettings)).toMatchObject({ state: "unknown", headline: "정지 여부 모름", emergencyHalted: false });
    expect(safetySummary(unknownSettings)?.detail).toContain("ROBOFRAMEWORK_RISK_SETTINGS가 없음");
    expect(safetySummary(unknownSettings)?.detail).not.toContain("거부");
  });

  it("증권사가 거부하거나 취소한 주문은 접수로 보이지 않는다", () => {
    const base = sampleDashboard().orders.orders[3];
    const rows = orderRows([
      { ...base, broker_status: "rejected" },
      { ...base, broker_status: "cancelled" },
      { ...base, broker_status: "filled" },
    ]);
    expect(rows.map((row) => row.result)).toEqual(["증권사가 거부", "취소됨", "접수"]);
    expect(rows.map((row) => row.warn)).toEqual([true, true, false]);
  });

  it("계좌 조회가 오늘 것이 아니면 오늘 바뀐 금액이라 하지 않는다", () => {
    const data = sampleDashboard();
    const onDay = todayChange(data.account, data.history, new Date("2026-12-28T03:00:00Z"));
    expect(onDay?.isToday).toBe(true);
    expect(changeTitle(onDay)).toBe("오늘 바뀐 금액");
    const later = todayChange(data.account, data.history, new Date("2026-12-29T03:00:00Z"));
    expect(later?.isToday).toBe(false);
    expect(changeTitle(later)).toBe("12월 28일 계좌 조회의 바뀐 금액");
  });

  it("정지 결과의 글은 확실함에 따라 다르다", () => {
    expect(stopOutcomeLine({ outcome: "stopped", stopped: true, alreadyHalted: false, haltedAt: null, message: null })).toBe("정지했다.");
    expect(stopOutcomeLine({ outcome: "stopped", stopped: true, alreadyHalted: true, haltedAt: null, message: null })).toBe("이미 정지돼 있다.");
    expect(stopOutcomeLine({ outcome: "not_stopped", stopped: false, alreadyHalted: false, haltedAt: null, message: null })).toBe(
      "정지되지 않았다. 주문이 계속 나갈 수 있다.",
    );
    expect(stopOutcomeLine({ outcome: "maybe", stopped: false, alreadyHalted: false, haltedAt: null, message: null })).toContain(
      "정지되지 않았을 수 있다",
    );
  });
});
