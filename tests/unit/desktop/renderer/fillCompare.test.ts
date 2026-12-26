// 체결 견줌 화면의 글과 셈을 검사한다: 종목 이름, 상태, 시가와의 차이, 까닭, 비운 날과 0, 한 달의 결론과 표.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { FillCompareMonth, FillCompareRow, FillCompareSummary } from "../../../../src/desktop/main/contract";
import { sampleFillRows } from "../../../../src/desktop/main/sampleFillCompare";
import {
  dayCounts,
  dayView,
  enoughText,
  estimateRows,
  fillFailureText,
  fillStockLabel,
  isAbsentFeature,
  longDay,
  longMonth,
  missingDays,
  hasUnknownMissing,
  monthConclusion,
  monthView,
  pendingData,
  priceGap,
  reasonText,
  rowView,
  versionNote,
} from "../../../../src/desktop/renderer/fillCompare";

function row(extra: Partial<FillCompareRow>): FillCompareRow {
  return { symbol: "005930", side: "buy", ordered_quantity: 10, status: "filled", filled_quantity: 10, ...extra };
}

function summary(extra: Partial<FillCompareSummary>): FillCompareSummary {
  return { reasons: [], recommend: [], ...extra };
}

describe("fillCompare", () => {
  it("종목은 '회사 이름(코드)'이고 이름이 없거나 비면 코드만", () => {
    expect(fillStockLabel("005930", "삼성전자")).toBe("삼성전자(005930)");
    expect(fillStockLabel("091990", null)).toBe("091990");
    expect(fillStockLabel("091990", "  ")).toBe("091990");
    expect(fillStockLabel("091990")).toBe("091990");
  });

  it("엔진이 경로를 모르면 '아직 없는 기능'이고 다른 실패는 저마다의 글", () => {
    for (const code of ["not_found", "http_404", "method_not_allowed"]) {
      expect(isAbsentFeature(code)).toBe(true);
      expect(fillFailureText(code)).toContain("아직 없는 기능");
    }
    expect(isAbsentFeature("unreachable")).toBe(false);
    expect(fillFailureText("unreachable")).toBe("엔진에 닿지 못했다.");
    expect(fillFailureText("bad_request")).toContain("날짜나 달");
    expect(fillFailureText("fill_compare_unreadable")).toContain("주문 기록");
    expect(fillFailureText("daily_bars_unreadable")).toContain("일봉");
    expect(fillFailureText("fill_compare_timeout")).toContain("30초");
    expect(fillFailureText("not_configured")).toContain("설정");
    expect(fillFailureText("fill_compare_failed")).toBe("엔진이 견줌을 마치지 못했다.");
    expect(fillFailureText("shutting_down")).toBe("엔진이 꺼지는 중이다.");
    expect(fillFailureText("http_500")).toBe("체결 견줌을 읽지 못했다(http_500).");
  });

  it("날과 달의 제목", () => {
    expect(longDay("2026-12-28")).toBe("2026년 12월 28일");
    expect(longDay("bad")).toBe("bad");
    expect(longMonth("2026-03")).toBe("2026년 3월");
  });

  it("시가와의 차이: 사고 파는 쪽에 맞춘 원과 %, 나쁨·좋음·같음", () => {
    expect(priceGap(row({ average_price: "72300", open: "72000" }))).toEqual({
      text: "시가보다 300원(0.42%) 비싸게 삼",
      tone: "bad",
      word: "나쁨",
    });
    expect(priceGap(row({ average_price: "71700", open: "72000" })).word).toBe("좋음");
    const sold = priceGap(row({ side: "sell", average_price: "181000", open: "181500" }));
    expect(sold.text).toBe("시가보다 500원(0.28%) 싸게 팖");
    expect(sold.word).toBe("나쁨");
    expect(priceGap(row({ side: "sell", average_price: "182000", open: "181500" })).word).toBe("좋음");
    // 0은 자료 없음과 다르다.
    expect(priceGap(row({ average_price: "210000", open: "210000" }))).toEqual({ text: "시가와 같음(0원, 0.00%)", tone: "same", word: "같음" });
    // 소수의 평균 체결가.
    expect(priceGap(row({ average_price: "10160.5", open: "10100" })).text).toBe("시가보다 60.5원(0.60%) 비싸게 삼");
    // 쪽을 모르면 높음·낮음만.
    expect(priceGap(row({ side: null, average_price: "10100", open: "10000" }))).toEqual({ text: "시가보다 100원(1.00%) 높음", tone: null, word: null });
  });

  it("시가와의 차이를 셀 수 없으면 까닭: 체결 없음, 일봉 없음", () => {
    expect(priceGap(row({ filled_quantity: 0, average_price: null, open: "100" }))).toEqual({ text: "—", tone: null, word: "체결 없음" });
    expect(priceGap(row({ average_price: "5010", open: null, missing: "no_bar" }))).toEqual({ text: "—", tone: null, word: "일봉 없음" });
  });

  it("체결되지 않았거나 내지 않은 주문의 까닭을 쉬운 말로", () => {
    expect(reasonText(row({}))).toBeNull();
    expect(reasonText(row({ status: "partial", reason: "partial_fill" }))).toContain("일부만");
    expect(reasonText(row({ status: "unfilled", reason: "locked_up" }))).toContain("상한가");
    expect(reasonText(row({ status: "unfilled", reason: "locked_down" }))).toContain("하한가");
    expect(reasonText(row({ status: "unfilled", reason: "no_fill_record" }))).toContain("체결 기록이 없다");
    expect(reasonText(row({ status: "rejected", reason: "position_weight,daily_order_value" }))).toBe(
      "위험 관리가 막았다: 한 종목 비중 한도를 넘음 · 하루 주문 금액 한도를 넘음",
    );
    expect(reasonText(row({ status: "rejected", reason: "" }))).toBe("위험 관리가 막았다.");
    expect(reasonText(row({ status: "not_placed", reason: "not_submitted:halted" }))).toContain("긴급 정지");
    expect(reasonText(row({ status: "not_placed", reason: "not_submitted:auto_off" }))).toContain("자동 투자가 꺼져");
    expect(reasonText(row({ status: "not_placed", reason: "not_submitted:place_failed" }))).toContain("앞 주문이 실패해");
    expect(reasonText(row({ status: "not_placed", reason: "not_submitted:crashed" }))).toContain("도중에 멈춰");
    expect(reasonText(row({ status: "not_placed", reason: "not_submitted:broker_error" }))).toContain("증권사 연결 오류");
    expect(reasonText(row({ status: "not_placed", reason: "not_submitted" }))).toContain("앞에서 끝나");
    expect(reasonText(row({ status: "not_placed", reason: "not_submitted:done" }))).toContain("앞에서 끝나");
    expect(reasonText(row({ status: "not_placed", reason: "unknown_result" }))).toContain("결과를 모른다");
    expect(reasonText(row({ status: "place_failed", reason: "BrokerError" }))).toBe("증권사에 주문을 내지 못했다.");
    expect(reasonText(row({ status: "unfilled", reason: "something_new" }))).toBe("까닭: something_new");
  });

  it("줄의 칸: 주문, 상태, 시가와 체결가의 자료 없음", () => {
    const rows = sampleFillRows("2026-12-28").map((item, index) => rowView(item, index));
    expect(rows[0].stock).toBe("삼성전자(005930)");
    expect(rows[0].order).toBe("매수 10주");
    expect(rows[0].status).toBe("체결");
    expect(rows[0].open).toBe("72,000원");
    expect(rows[0].price).toBe("72,300원");
    expect(rows[0].backtest).toBe("체결됨");
    expect(rows[1].order).toBe("매도 3주");
    expect(rows[2].status).toBe("일부 체결(2/5주)");
    expect(rows[3].backtest).toBe("체결 안 됨(상·하한가로 잠김)");
    expect(rows[4].stock).toBe("091990");
    expect(rows[4].price).toBe("체결 없음");
    expect(rows[8].open).toBe("일봉 없음");
    expect(rows[8].backtest).toBe("—");
    expect(rows[8].details.find(([label]) => label === "고가 · 저가")?.[1]).toBe("일봉 없음");
    expect(rows[0].details.find(([label]) => label === "주문 ID")?.[1]).toBe("2026-12-28-daily-001");
    expect(rowView(row({ status: "weird" })).status).toBe("알 수 없는 상태");
  });

  it("하루의 셈과 비운 날, 주문이 없던 날, 뺀 줄", () => {
    const rows = sampleFillRows("2026-12-28");
    expect(dayCounts(rows)).toBe("주문 9개: 체결 3, 일부 체결 1, 체결 안 됨 2, 위험 관리가 막음 1, 내지 않음 1, 주문 실패 1");
    const full = dayView({ day: "2026-12-28", missing: null, rows, skipped: 2 });
    expect(full.rows).toHaveLength(9);
    expect(full.missing).toBeNull();
    expect(full.empty).toBeNull();
    expect(full.skipped).toBe("읽을 수 없는 줄 2개를 뺐다.");
    for (const [code, word] of [["no_run", "회차가 없었다"], ["no_bars", "일봉이 아직 없어"], ["no_fills", "체결 기록이 아직 없어"], ["no_orders", "낸 주문이 없었다"]]) {
      const view = dayView({ day: "2026-12-28", missing: code, rows: [] });
      expect(view.missing).toContain(word);
      expect(view.empty).toBeNull();
      expect(view.counts).toBeNull();
    }
    expect(dayView({ day: "2026-12-28", missing: "no_orders", rows: [] }).missing).toBe("그날 회차는 돌았지만 낸 주문이 없었다.");
    // 모르는 까닭도 까닭 이름만 두지 않고 알기 쉬운 글로 답한다.
    expect(dayView({ day: "2026-12-28", missing: "new_reason", rows: [] }).missing).toBe(
      "그날은 견줄 수 없다. 이 앱이 모르는 까닭(new_reason)이다. 앱을 새 판으로 바꾸면 뜻을 보인다.",
    );
    const empty = dayView({ day: "2026-12-28", missing: null, rows: [] });
    expect(empty.missing).toBeNull();
    expect(empty.empty).toBe("그날 회차는 돌았지만 낸 주문이 없었다.");
  });

  it("한 달의 한 줄 결론: 나쁨, 좋음, 오차 안, 하루치, 체결 없음, 모자람", () => {
    const est = (mean: number | null, error: number | null) => ({ mean, error, orders: 260, days: 18 });
    expect(monthConclusion(summary({ excess_over_triangular: est(0.00123, 0.00041) }))).toBe(
      "실제 체결이 백테스트의 가정보다 나쁘다(백테스트가 후하다): +0.12% ± 0.04%, 18일, 주문 260개.",
    );
    expect(monthConclusion(summary({ excess_over_triangular: est(-0.00123, 0.00041) }))).toContain("좋다(백테스트가 박하다): −0.12%");
    expect(monthConclusion(summary({ excess_over_triangular: est(0.0008, 0.00041) }))).toContain("오차 안에서 맞는다: +0.08%");
    expect(monthConclusion(summary({ excess_over_triangular: est(0, 0) }))).toContain("오차 안에서 맞는다: 0.00% ± 0.00%");
    expect(monthConclusion(summary({ excess_over_triangular: est(0.0012, null) }))).toBe(
      "하루치뿐이라 오차를 잴 수 없다. 그날은 실제 체결이 백테스트의 가정보다 0.12% 나빴다.",
    );
    expect(monthConclusion(summary({ excess_over_triangular: est(-0.0012, null) }))).toContain("0.12% 좋았다");
    expect(monthConclusion(summary({ excess_over_triangular: est(0, null) }))).toContain("백테스트의 가정과 같았다.");
    expect(monthConclusion(summary({ excess_over_triangular: est(null, null) }))).toBe("이달은 체결된 주문이 없어 견줄 수 없다.");
    expect(monthConclusion(summary({ excess_over_triangular: est(0.0008, 0.0004), reasons: ["days 7 < 15"] }))).toMatch(/ 아직 판단하기에 모자라다\.$/);
  });

  it("아직 판단하기에 모자란지와 권함", () => {
    const few = enoughText(summary({ reasons: ["filled orders 23 < 200", "days 7 < 15", "other thing"] }));
    expect(few.enough).toBe(false);
    expect(few.title).toBe("아직 판단하기에 모자라다");
    expect(few.lines).toEqual(["견줄 수 있는 체결 주문이 23개로, 200개는 있어야 한다.", "견준 날이 7일로, 15일은 있어야 한다.", "other thing"]);
    expect(few.recommend).toBeNull();
    const enough = enoughText(summary({ recommend: ["add fill_offset_bp 12.3 (worse)"] }));
    expect(enough.enough).toBe(true);
    expect(enough.title).toContain("판단할 만큼 모였다");
    expect(enough.recommend).toContain("1가지");
    expect(enough.recommend).toContain("사람이 정한다");
  });

  it("값의 표: 자료 없음, 잴 수 없음, 0은 0.00%", () => {
    const rows = estimateRows(
      summary({
        slippage: { mean: 0, error: 0.0004, orders: 3, days: 2 },
        excess_over_triangular: { mean: 0.0012, error: null, orders: 3, days: 1 },
        quantile: { mean: 0.58, error: 0.04, orders: 3, days: 2 },
        shortfall: { mean: null, error: null, orders: 0, days: 0 },
      }),
    );
    expect(rows.map((item) => item.label)).toEqual(["시가와의 차이", "삼각 모델과의 차이", "저가~고가 안의 자리(0 좋음 ~ 1 나쁨)", "체결되지 않은 몫"]);
    expect(rows[0]).toMatchObject({ assumed: "0.00%", mean: "0.00%", error: "± 0.04%", days: "2", orders: "3" });
    expect(rows[1]).toMatchObject({ mean: "+0.12%", error: "잴 수 없음(날이 하나)" });
    expect(rows[2]).toMatchObject({ assumed: "0.50", mean: "0.58", error: "± 0.04" });
    expect(rows[3]).toMatchObject({ mean: "자료 없음", error: "—", orders: "0" });
    expect(estimateRows(summary({}))[0]).toMatchObject({ mean: "자료 없음", days: "?" });
  });

  it("비운 날은 날짜 차례로, 요약과 하루 문서를 합친다", () => {
    const month: FillCompareMonth = {
      month: "2026-12",
      days: [
        { day: "2026-12-10", missing: "no_fills", rows: [] },
        { day: "2026-12-03", missing: "no_bars", rows: [] },
        { day: "2026-12-04", missing: null, rows: [] },
        { day: "2026-12-25", missing: "no_orders", rows: [] },
        { day: "2026-12-26", missing: "new_reason", rows: [] },
      ],
      summary: summary({ missing_days: { "2026-12-01": "no_run", "2026-12-03": "no_bars" } }),
    };
    expect(missingDays(month)).toEqual([
      "12월 1일: 회차 없음",
      "12월 3일: 일봉 없음",
      "12월 10일: 체결 기록 없음",
      "12월 25일: 낸 주문 없음",
      "12월 26일: 알 수 없는 까닭(new_reason)",
    ]);
  });

  it("한 달의 모습: 회차 없는 달, 요약 없음, 덧붙임", () => {
    expect(monthView({ month: "2026-11", days: [], summary: null, missing: "no_run" }).missing).toContain("회차가 없었다");
    expect(monthView({ month: "2026-11", days: [], summary: null }).missing).toContain("회차가 없었다");
    const nosum = monthView({ month: "2026-11", days: [{ day: "2026-11-02", rows: [] }], summary: null });
    expect(nosum.missing).toBe("그달의 요약을 만들지 못했다.");
    const view = monthView({
      month: "2026-12",
      days: [{ day: "2026-12-02", rows: [] }],
      summary: summary({
        quantile_spread: 0.24,
        statuses: { filled: 21, partial: 2, rejected: 1, odd: 2, place_failed: 0 },
        no_fills_days: 1,
        verdict: "backtest fills match within error",
        excess_over_triangular: { mean: 0.0009, error: 0.0007, orders: 23, days: 7 },
      }),
    });
    expect(view.title).toBe("2026년 12월");
    expect(view.missing).toBeNull();
    expect(view.extra).toEqual([
      "자리의 퍼짐: 0.24(백테스트가 맞아 고르게 퍼지면 약 0.29)",
      "주문의 상태: 체결 21, 일부 체결 2, 위험 관리가 막음 1, 알 수 없는 상태 2",
      "체결 기록이 없어 뺀 날 1일",
    ]);
    expect(view.details[0]).toEqual(["엔진의 한 줄 말", "backtest fills match within error"]);
    expect(view.details[1]).toEqual(["권함(원래 글)", "없음"]);
  });

  it("일봉이나 체결 기록이 아직 없는 달은 '체결된 주문이 없다'나 '0개'로 쓰지 않는다", () => {
    const nothing = { mean: null, error: null, orders: 0, days: 0 };
    const pending = summary({
      excess_over_triangular: nothing,
      reasons: ["filled orders 0 < 200", "days 0 < 15"],
      missing_days: { "2026-12-28": "no_bars" },
    });
    expect(pendingData(pending)).toBe(true);
    const text = monthConclusion(pending);
    expect(text).toContain("일봉이나 체결 기록이 아직 없어 견줄 수 없다");
    expect(text).not.toContain("체결된 주문이 없어");
    expect(enoughText(pending).lines[0]).toBe("견줄 수 있는 체결 주문이 0개로, 200개는 있어야 한다.");
    // 까닭마다: 하루 문서의 no_fills, no_fills_days, 체결·일부 체결된 주문이 있는데 값이 없음.
    expect(pendingData(summary({}), [{ day: "2026-12-28", missing: "no_fills", rows: [] }])).toBe(true);
    expect(pendingData(summary({ no_fills_days: 1 }))).toBe(true);
    expect(pendingData(summary({ statuses: { filled: 3 } }))).toBe(true);
    expect(pendingData(summary({ statuses: { partial: 1 } }))).toBe(true);
    expect(monthConclusion(summary({ excess_over_triangular: nothing }), [{ day: "2026-12-28", missing: "no_bars", rows: [] }])).toContain("아직 없어");
    // 회차 없음과 거부·내지 않음만 있는 달은 그대로 "체결된 주문이 없다".
    const none = summary({ excess_over_triangular: nothing, statuses: { rejected: 2, not_placed: 1 }, missing_days: { "2026-12-01": "no_run" } });
    expect(pendingData(none)).toBe(false);
    // 낸 주문 없음(no_orders)과 모르는 까닭은 기다릴 자료가 아니다.
    const noOrders = summary({ excess_over_triangular: nothing, missing_days: { "2026-12-25": "no_orders" } });
    expect(pendingData(noOrders, [{ day: "2026-12-25", missing: "no_orders", rows: [] }, { day: "2026-12-26", missing: "new_reason", rows: [] }])).toBe(false);
    expect(monthConclusion(noOrders, [{ day: "2026-12-25", missing: "no_orders", rows: [] }])).not.toContain("아직 없어");
    expect(monthConclusion(none)).toBe("이달은 체결된 주문이 없어 견줄 수 없다.");
    // 모르는 까닭만 있는 달은 "체결된 주문이 없다"가 아니라 모르는 까닭이라고 가른다.
    const unknown = summary({ excess_over_triangular: nothing, missing_days: { "2026-12-26": "new_reason" } });
    expect(hasUnknownMissing(unknown)).toBe(true);
    expect(hasUnknownMissing(none)).toBe(false);
    expect(hasUnknownMissing(noOrders, [{ day: "2026-12-25", missing: "no_orders", rows: [] }])).toBe(false);
    expect(monthConclusion(unknown)).toBe("이 앱이 모르는 까닭으로 비운 날이 있어 견줄 수 없다. 앱을 새 판으로 바꾸면 뜻을 보인다.");
    expect(monthConclusion(summary({ excess_over_triangular: nothing }), [{ day: "2026-12-26", missing: "toString", rows: [] }])).toContain("모르는 까닭");
    expect(monthConclusion(noOrders, [{ day: "2026-12-25", missing: "no_orders", rows: [] }])).toBe("이달은 체결된 주문이 없어 견줄 수 없다.");
    // monthView도 하루 문서를 본다.
    const view = monthView({
      month: "2026-12",
      days: [{ day: "2026-12-28", missing: "no_bars", rows: [] }],
      summary: summary({ excess_over_triangular: nothing }),
    });
    expect(view.conclusion).toContain("아직 없어");
  });

  it("모르는 판은 알리고 아는 판은 조용하다", () => {
    expect(versionNote(1)).toBeNull();
    expect(versionNote(undefined)).toBeNull();
    expect(versionNote(null)).toBeNull();
    expect(versionNote(2)).toContain("모르는 판(2)");
    expect(dayView({ day: "2026-12-28", format_version: 2, rows: [] }).version).toContain("모르는 판(2)");
    expect(dayView({ day: "2026-12-28", format_version: 1, rows: [] }).version).toBeNull();
    const month = monthView({
      month: "2026-12",
      days: [{ day: "2026-12-28", format_version: 3, rows: [] }],
      summary: summary({ format_version: 1 }),
    });
    expect(month.version).toContain("모르는 판(3)");
    expect(monthView({ month: "2026-12", days: [], summary: null, missing: "no_run" }).version).toBeNull();
  });
});
