// 자동 투자 칸의 글을 검사한다. 읽지 못하면 모름, 끄기·켜기 확인 글, 긴급 정지와 함께 켜진 때, 거부와 모름의 글.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { AutoTradingResponse } from "../../../../src/desktop/main/contract";
import {
  afterUnknownLine,
  autoTradingLabel,
  autoTradingMessage,
  autoTradingView,
  changeLine,
  LATE_RECHECK,
  OFF_CONFIRM,
  OLD_ENGINE,
  onConfirmLines,
} from "../../../../src/desktop/renderer/autoTrading";

const ON: AutoTradingResponse = { enabled: true, changed_at: null, changed_by: null, reason: null, problem: null };
const OFF: AutoTradingResponse = { enabled: false, changed_at: "2026-12-27T23:40:00+00:00", changed_by: "telegram", reason: "연휴", problem: null };

describe("autoTradingView", () => {
  it("켜짐, 꺼짐과 바꾼 시각·곳·까닭", () => {
    expect(autoTradingView({ state: ON, failure: null }, false)).toEqual({
      tone: "on",
      headline: "자동 투자: 켜짐",
      lines: ["바꾼 기록 없음(처음부터 켜짐)"],
      warnings: [],
      canTurnOff: true,
      canTurnOn: false,
    });
    const off = autoTradingView({ state: OFF, failure: null }, false);
    expect(off.headline).toBe("자동 투자: 꺼짐");
    expect(off.lines).toEqual(["12월 28일 08:40에 텔레그램에서 끔", "까닭: 연휴"]);
    expect(off).toMatchObject({ canTurnOff: false, canTurnOn: true });
    expect(autoTradingView({ state: { ...OFF, changed_by: "command" }, failure: null }, false).lines[0]).toContain("명령줄에서");
    expect(autoTradingView({ state: { ...OFF, changed_by: "robot" }, failure: null }, false).lines[0]).toContain("robot에서");
  });

  it("읽지 못했으면 켜짐이나 꺼짐이 아니라 모름이고, 끄기만 쓸 수 있다", () => {
    const view = autoTradingView({ state: null, failure: { code: "unreachable", message: "엔진에 닿지 못했다." } }, false);
    expect(view).toMatchObject({ tone: "unknown", headline: "자동 투자: 모름", lines: ["엔진에 닿지 못했다."], canTurnOff: true, canTurnOn: false });
    expect(autoTradingView(null, false)).toMatchObject({ headline: "자동 투자: 모름", canTurnOff: true, canTurnOn: false });
    expect(autoTradingLabel(null)).toBe("자동 투자: 모름 (아래 칸에서 바꾼다)");
    expect(autoTradingLabel({ state: OFF, failure: null })).toBe("자동 투자: 꺼짐 (아래 칸에서 바꾼다)");
  });

  it("낡은 엔진(404)은 그 까닭을 보이고 바꾸는 단추가 없다", () => {
    for (const code of ["not_found", "http_404"]) {
      const view = autoTradingView({ state: null, failure: { code, message: "Not Found" } }, false);
      expect(view).toMatchObject({ headline: "자동 투자: 모름", lines: [OLD_ENGINE], canTurnOff: false, canTurnOn: false });
      expect(autoTradingMessage(code)).toBe("엔진이 낡아 자동 투자를 모른다. 엔진을 새 판으로 바꾼다.");
    }
  });

  it("파일이 망가지면 꺼짐과 그 까닭, 켜짐인데 긴급 정지 중이면 알린다", () => {
    const broken = autoTradingView({ state: { ...ON, enabled: false, problem: "JSON이 틀렸다" }, failure: null }, false);
    expect(broken.headline).toBe("자동 투자: 꺼짐");
    expect(broken.warnings).toEqual(["자동 투자 파일을 읽지 못해 꺼짐으로 본다: JSON이 틀렸다"]);
    expect(autoTradingView({ state: ON, failure: null }, true).warnings).toEqual(["긴급 정지가 켜져 있어 지금은 주문이 나가지 않는다."]);
  });
});

describe("확인 글", () => {
  it("끄기는 가진 주식은 그대로, 새 주문만 쉼, 이미 낸 주문은 취소되지 않음", () => {
    expect(OFF_CONFIRM).toContain("가진 주식은 그대로");
    expect(OFF_CONFIRM).toContain("새 주문만 쉰다");
    expect(OFF_CONFIRM).toContain("이미 낸 주문은 취소되지 않는다");
    expect(OFF_CONFIRM).toContain("급하면 위의 긴급 정지를 쓴다");
  });

  it("켜기는 긴급 정지가 켜져 있으면 주문이 나가지 않음, /resume, 그날 주문은 다시 나가지 않음", () => {
    expect(onConfirmLines(false)).toEqual(["자동 투자를 켤까요? 다음 매매 회차부터 새 주문이 나간다."]);
    const halted = onConfirmLines(true).join(" ");
    expect(halted).toContain("켜도 주문이 나가지 않는다");
    expect(halted).toContain("/resume");
    expect(halted).toContain("그날 주문은 다시 나가지 않는다");
    expect(onConfirmLines(null).join(" ")).toContain("긴급 정지가 켜져 있는지 모른다");
  });
});

describe("결과 글", () => {
  it("바뀜, 이미 그 상태, 거부, 모름", () => {
    expect(changeLine({ outcome: "changed", state: OFF, code: null, message: null }, false, true)).toEqual({ text: "자동 투자를 껐다.", failed: false, claims: false });
    expect(changeLine({ outcome: "changed", state: ON, code: null, message: null }, true, false).text).toBe("자동 투자를 켰다.");
    expect(changeLine({ outcome: "changed", state: OFF, code: null, message: null }, false, false).text).toBe("이미 꺼져 있다.");
    expect(changeLine({ outcome: "refused", state: null, code: "live_account", message: "x" }, true, false)).toEqual({
      text: "실계좌에서는 앱이 자동 투자를 켜지 않는다. 상태는 그대로다.",
      failed: true,
      claims: null,
    });
    expect(changeLine({ outcome: "unknown", state: null, code: "timeout", message: "x" }, false, true).text).toContain("바뀌었는지 모른다");
    for (const code of ["auto_trading_unwritable", "not_configured", "bad_request", "unauthorized", "unreachable", "timeout"]) {
      expect(autoTradingMessage(code)).not.toContain(code);
    }
    expect(autoTradingMessage("weird")).toBe("자동 투자를 바꾸지 못했다(weird).");
  });

  it("답을 받지 못한 뒤 다시 읽은 결과", () => {
    expect(afterUnknownLine({ state: OFF, failure: null }, false, false)).toEqual({ text: "다시 읽어 보니 꺼져 있다.", failed: false, claims: false });
    // 처음 다시 읽어 그대로면 엔진이 늦게 바꿀 수 있어 한 번 더 읽는다.
    expect(afterUnknownLine({ state: ON, failure: null }, false, false)).toEqual({
      text: `자동 투자가 아직 켜져 있다. ${LATE_RECHECK}`, failed: true, claims: true,
    });
    expect(afterUnknownLine({ state: ON, failure: null }, false, true)).toEqual({ text: "자동 투자가 아직 켜져 있다.", failed: true, claims: true });
    expect(afterUnknownLine({ state: null, failure: { code: "timeout", message: "" } }, false, true).text).toContain("상태를 모른다");
  });
});
