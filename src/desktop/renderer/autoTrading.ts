// 자동 투자 칸의 글을 정한다. 긴급 정지와 다른 것이라 말과 색을 나눈다.
// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸

import type { AutoTradingChange, AutoTradingResult } from "../main/contract";
import { formatKst } from "./dashboard";

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export const AUTO_TRADING_NOTE = "긴급 정지와 다르다. 끄면 다음 매매 회차부터 새 주문을 내지 않을 뿐이다.";

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export const OFF_CONFIRM =
  "자동 투자를 끌까요? 가진 주식은 그대로 두고, 다음 매매 회차부터 새 주문만 쉰다. 이미 낸 주문은 취소되지 않는다(증권사 앱에서 확인한다). 급하면 위의 긴급 정지를 쓴다.";

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export const OLD_ENGINE = "엔진이 낡아 자동 투자를 모른다. 엔진을 새 판으로 바꾼다.";

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export const LATE_RECHECK = "엔진이 늦게 바꿀 수 있어 잠시 뒤 다시 읽는다.";

function oldEngine(code: string | null | undefined): boolean {
  // 이 경로가 없는 낡은 엔진은 404로 답한다(3.2 모양이면 not_found, 아니면 http_404).
  return code === "not_found" || code === "http_404";
}

const ON_CONFIRM = "자동 투자를 켤까요? 다음 매매 회차부터 새 주문이 나간다.";
const ON_HALTED =
  "긴급 정지가 켜져 있어 켜도 주문이 나가지 않는다. 정지를 풀려면 텔레그램에서 /resume을 보낸다. 풀어도 그날 주문은 다시 나가지 않는다(다음 회차부터 나간다).";
const ON_HALT_UNKNOWN = "긴급 정지가 켜져 있는지 모른다. 켜져 있으면 켜도 주문이 나가지 않는다.";

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export function onConfirmLines(halted: boolean | null): string[] {
  // 켜기의 확인 글. 긴급 정지가 켜져 있거나 모르면 그 말을 더한다.
  if (halted === true) {
    return [ON_CONFIRM, ON_HALTED];
  }
  if (halted === null) {
    return [ON_CONFIRM, ON_HALT_UNKNOWN];
  }
  return [ON_CONFIRM];
}

const CHANGERS: Record<string, string> = {
  app: "앱",
  telegram: "텔레그램",
  command: "명령줄",
};

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export interface AutoTradingView {
  tone: "on" | "off" | "unknown";
  headline: string;
  // 바꾼 시각·곳·까닭, 실패 글 등 작은 줄.
  lines: string[];
  // 주황으로 보일 줄(파일이 망가짐, 켜졌지만 긴급 정지 중).
  warnings: string[];
  canTurnOff: boolean;
  canTurnOn: boolean;
}

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export function autoTradingView(result: AutoTradingResult | null, halted: boolean | null, live = false): AutoTradingView {
  // 읽지 못했으면 켜짐이나 꺼짐으로 보이지 않는다. 끄기는 모를 때도 쓸 수 있다(끄는 쪽은 주문을 늘리지 않는다).
  const state = result?.state ?? null;
  if (state === null || state.enabled === null) {
    if (oldEngine(result?.failure?.code)) {
      return { tone: "unknown", headline: "자동 투자: 모름", lines: [OLD_ENGINE], warnings: [], canTurnOff: false, canTurnOn: false };
    }
    const why = result === null ? "읽는 중" : (result.failure?.message ?? "자동 투자 상태를 읽지 못했다.");
    return { tone: "unknown", headline: "자동 투자: 모름", lines: [why], warnings: [], canTurnOff: true, canTurnOn: false };
  }
  const lines: string[] = [];
  const warnings: string[] = [];
  if (state.changed_at === null) {
    lines.push(state.problem === null && (!live || state.enabled) ? "바꾼 기록 없음(처음부터 켜짐)" : "바꾼 기록 없음");
  } else {
    const by = state.changed_by === null ? "모름" : (CHANGERS[state.changed_by] ?? state.changed_by);
    lines.push(`${formatKst(state.changed_at)}에 ${by}에서 ${state.enabled ? "켬" : "끔"}`);
  }
  if (state.reason !== null && state.reason !== "") {
    lines.push(`까닭: ${state.reason}`);
  }
  if (state.problem !== null) {
    warnings.push(`자동 투자 파일을 읽지 못해 꺼짐으로 본다: ${state.problem}`);
  }
  if (state.enabled && halted === true) {
    warnings.push("긴급 정지가 켜져 있어 지금은 주문이 나가지 않는다.");
  }
  return {
    tone: state.enabled ? "on" : "off",
    headline: state.enabled ? "자동 투자: 켜짐" : "자동 투자: 꺼짐",
    lines,
    warnings,
    canTurnOff: state.enabled,
    canTurnOn: !state.enabled,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export function autoTradingLabel(result: AutoTradingResult | null, scoped = false): string {
  // 안전 상태 칸에 두는 한 줄.
  const state = result?.state ?? null;
  return `자동 투자: ${state?.enabled == null ? "모름" : state.enabled ? "켜짐" : "꺼짐"}${scoped ? "" : " (아래 칸에서 바꾼다)"}`;
}

const MESSAGES: Record<string, string> = {
  live_account: "실계좌에서는 앱이 자동 투자를 켜지 않는다. 상태는 그대로다.",
  auto_trading_unwritable:
    "엔진이 자동 투자 파일을 쓰지 못했거나, 실계좌인지 보려고 읽은 주문 기록이 깨져 켜지 않았다. 상태는 그대로다.",
  not_configured: "엔진에 자동 투자 설정(계좌 폴더)이 없다.",
  bad_request: "요청이 틀렸다(까닭은 200자 이하).",
  unauthorized: "엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 다시 한다.",
  unreachable: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다.",
  timeout: "엔진이 시간 안에 답하지 않았다.",
  bad_response: "엔진의 답을 읽을 수 없다.",
};

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export function autoTradingMessage(code: string | null): string {
  if (oldEngine(code)) {
    return OLD_ENGINE;
  }
  return code === null ? "자동 투자를 바꾸지 못했다." : (MESSAGES[code] ?? `자동 투자를 바꾸지 못했다(${code}).`);
}

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export interface ResultLine {
  text: string;
  failed: boolean;
  // 이 글이 말하는 상태(참 켜짐, 거짓 꺼짐). 나중에 읽은 상태가 다르면 화면이 글을 지운다. null이면 상태를 말하지 않는다.
  claims: boolean | null;
}

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export function changeLine(change: AutoTradingChange, wanted: boolean, before: boolean | null): ResultLine {
  // 바꾸기의 답. unknown이면 화면이 다시 읽은 뒤 afterUnknownLine으로 고친다.
  if (change.outcome === "changed") {
    const same = before === wanted;
    if (wanted) {
      return { text: same ? "이미 켜져 있다." : "자동 투자를 켰다.", failed: false, claims: true };
    }
    return { text: same ? "이미 꺼져 있다." : "자동 투자를 껐다.", failed: false, claims: false };
  }
  if (change.outcome === "refused") {
    return { text: autoTradingMessage(change.code), failed: true, claims: null };
  }
  return { text: "답을 받지 못해 바뀌었는지 모른다. 다시 읽어 확인한다.", failed: true, claims: null };
}

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export function afterUnknownLine(result: AutoTradingResult, wanted: boolean, late: boolean): ResultLine {
  // 답을 받지 못한 뒤 다시 읽은 결과. 처음 다시 읽어 그대로면 엔진이 늦게 바꿀 수 있어 한 번 더 읽는다(late는 그 두 번째).
  if (result.state?.enabled == null) {
    return { text: "답을 받지 못했고 다시 읽지도 못했다. 자동 투자 상태를 모른다.", failed: true, claims: null };
  }
  if (result.state.enabled === wanted) {
    return { text: `다시 읽어 보니 ${wanted ? "켜져" : "꺼져"} 있다.`, failed: false, claims: wanted };
  }
  if (!wanted) {
    const stillOn = "자동 투자가 아직 켜져 있다.";
    return { text: late ? stillOn : `${stillOn} ${LATE_RECHECK}`, failed: true, claims: true };
  }
  if (!late) {
    return { text: LATE_RECHECK, failed: true, claims: null };
  }
  return { text: `다시 읽어 보니 ${result.state.enabled ? "켜져" : "꺼져"} 있다.`, failed: false, claims: result.state.enabled };
}
