// 예시 자료의 모양과 합, 정지 흉내를 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import { createSampleSource, sampleDashboard } from "../../../../src/desktop/main/sample";

describe("sample", () => {
  it("모의 계좌이고 총액은 현금과 보유의 합, 보유는 종목 평가 금액의 합이다", () => {
    const data = sampleDashboard();
    const account = data.account;
    expect(account.mode).toBe("paper");
    expect(Number(account.equity)).toBe(Number(account.cash) + Number(account.holdings_value));
    const sum = account.positions.reduce((total, row) => total + Number(row.value), 0);
    expect(Number(account.holdings_value)).toBe(sum);
    expect(data.history.days.length).toBeGreaterThanOrEqual(20);
    expect(data.history.days[data.history.days.length - 1].equity).toBe(account.equity);
    const weights = data.targets.weights.reduce((total, row) => total + Number(row.weight), 0) + Number(data.targets.cash);
    expect(weights).toBeCloseTo(1, 10);
    expect(new Set(data.orders.orders.map((order) => order.result))).toEqual(new Set(["placed", "rejected", "unknown"]));
    expect(data.safety.halted).toBe(false);
  });

  it("예시 자료라고 밝히고, 정지를 누르면 그 실행 동안 정지가 켜진다", async () => {
    const source = createSampleSource(() => new Date("2026-12-28T00:09:30Z"));
    const first = await source.loadDashboard();
    expect(first.source).toBe("sample");
    expect(first.data?.safety.halted).toBe(false);

    const stop = await source.stopTrading("화면에서 정지");
    expect(stop).toMatchObject({ outcome: "stopped", stopped: true, alreadyHalted: false, haltedAt: "2026-12-28T00:09:30.000Z" });
    const after = await source.loadDashboard();
    expect(after.data?.safety.halted).toBe(true);
    expect(after.data?.safety.halt?.reason).toBe("desktop: 화면에서 정지");
    expect((await source.stopTrading("")).alreadyHalted).toBe(true);
  });
});
