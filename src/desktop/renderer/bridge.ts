// 화면이 자료를 받는 쪽을 고른다: preload가 내놓은 window.roboframework, 브라우저의 ?sample=1, 없음.
// @doc: knowledge/semantic/design/Desktop.md#5-화면

import type { AuthSource, DashboardSource, KeySource } from "../main/contract";
import { createSampleSource } from "../main/sample";

declare global {
  interface Window {
    roboframework?: DashboardSource & Partial<AuthSource> & Partial<KeySource>;
  }
}

// @doc: knowledge/semantic/design/Desktop.md#5-화면
export function pickBridge(
  target: Pick<Window, "roboframework" | "location">,
): (DashboardSource & Partial<AuthSource> & Partial<KeySource>) | null {
  if (target.roboframework !== undefined) {
    return target.roboframework;
  }
  const params = new URLSearchParams(target.location.search);
  if (params.get("sample") === "1") {
    return createSampleSource();
  }
  return null;
}

// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면
export function pickAuth(bridge: (DashboardSource & Partial<AuthSource>) | null): AuthSource | null {
  // 회원 계정의 함수 넷이 모두 있을 때만 쓴다. 없으면 화면은 계정 칸을 그리지 않는다.
  if (
    bridge === null ||
    typeof bridge.loadSession !== "function" ||
    typeof bridge.signIn !== "function" ||
    typeof bridge.signUp !== "function" ||
    typeof bridge.signOut !== "function"
  ) {
    return null;
  }
  return bridge as AuthSource;
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function pickKeys(bridge: (DashboardSource & Partial<KeySource>) | null): KeySource | null {
  // 키 관리의 함수 셋이 모두 있을 때만 쓴다. 없으면 메뉴에 키가 없다.
  if (
    bridge === null ||
    typeof bridge.loadKeys !== "function" ||
    typeof bridge.setKey !== "function" ||
    typeof bridge.deleteKey !== "function"
  ) {
    return null;
  }
  return bridge as KeySource;
}
