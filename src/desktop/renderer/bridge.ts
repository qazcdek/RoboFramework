// 화면이 자료를 받는 쪽을 고른다: preload가 내놓은 window.roboframework, 브라우저의 ?sample=1, 없음.
// @doc: knowledge/semantic/design/Desktop.md#5-화면

import type {
  AgentLinkOpener,
  AgentSource,
  AuthSource,
  AutoTradingSource,
  DashboardSource,
  DockerCleanupSource,
  FillCompareSource,
  KeySource,
  LauncherSource,
  ModelSource,
} from "../main/contract";
import type { InstalledBridge } from "../main/installedTypes";
import { createSampleSource } from "../main/sample";

declare global {
  interface Window {
    roboframeworkInstalled?: InstalledBridge;
    roboframework?: DashboardSource &
      Partial<AuthSource> &
      Partial<KeySource> &
      Partial<ModelSource> &
      Partial<LauncherSource> &
      Partial<AutoTradingSource> &
      Partial<DockerCleanupSource> &
      Partial<AgentSource> &
      Partial<FillCompareSource> &
      Partial<AgentLinkOpener>;
  }
}

// @doc: knowledge/semantic/design/Desktop.md#5-화면
export function pickBridge(
  target: Pick<Window, "roboframework" | "location">,
):
  | (DashboardSource &
      Partial<AuthSource> &
      Partial<KeySource> &
      Partial<ModelSource> &
      Partial<LauncherSource> &
      Partial<AutoTradingSource> &
      Partial<DockerCleanupSource> &
      Partial<AgentSource> &
      Partial<FillCompareSource> &
      Partial<AgentLinkOpener>)
  | null {
  if (target.roboframework !== undefined) {
    return target.roboframework;
  }
  const params = new URLSearchParams(target.location.search);
  if (params.get("sample") === "1") {
    // `&engine=<장면>`으로 시작 화면의, `&auto=<장면>`으로 자동 투자의, `&cleanup=<장면>`으로 Docker 정리의,
    // `&agents=<장면>`으로 전략 카드의, `&fills=<장면>`으로 체결 견줌의, `&keys=recheck`로 키 화면의 예시 장면을 고른다(4.7~4.14).
    return createSampleSource(
      undefined,
      params.get("engine"),
      params.get("auto"),
      params.get("cleanup"),
      params.get("agents"),
      params.get("fills"),
      params.get("keys"),
      params.get("scoreboard"),
      params.get("candidates"),
      params.get("accounts"),
    );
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

// @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면
export function pickModels(bridge: (DashboardSource & Partial<ModelSource> & Partial<LauncherSource>) | null): ModelSource | null {
  // 모델 관리의 함수 셋이 모두 있을 때만 쓴다. 없으면 메뉴에 모델이 없다.
  if (
    bridge === null ||
    typeof bridge.loadCurrentModels !== "function" ||
    typeof bridge.listAttempts !== "function" ||
    typeof bridge.showAttempt !== "function"
  ) {
    return null;
  }
  return bridge as ModelSource;
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function pickLauncher(bridge: (DashboardSource & Partial<LauncherSource>) | null): LauncherSource | null {
  // 시작 화면의 함수 넷이 모두 있을 때만 쓴다. 없으면 메뉴에 시작이 없고 엔진 알림도 없다.
  if (
    bridge === null ||
    typeof bridge.engineStatus !== "function" ||
    typeof bridge.startEngine !== "function" ||
    typeof bridge.recheckEngine !== "function" ||
    typeof bridge.checkSetup !== "function"
  ) {
    return null;
  }
  return bridge as LauncherSource;
}

// @doc: knowledge/semantic/design/Desktop.md#59-자동-투자-칸
export function pickAutoTrading(bridge: (DashboardSource & Partial<AutoTradingSource>) | null): AutoTradingSource | null {
  // 자동 투자의 함수 둘이 모두 있을 때만 쓴다. 없으면 계좌 화면에 자동 투자 칸이 없다.
  if (bridge === null || typeof bridge.loadAutoTrading !== "function" || typeof bridge.setAutoTrading !== "function") {
    return null;
  }
  return bridge as AutoTradingSource;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function pickDockerCleanup(bridge: (DashboardSource & Partial<DockerCleanupSource>) | null): DockerCleanupSource | null {
  // Docker 정리의 함수 넷이 모두 있을 때만 쓴다. 없으면 메뉴에 Docker 정리가 없다.
  if (
    bridge === null ||
    typeof bridge.loadDockerCleanup !== "function" ||
    typeof bridge.previewDockerCleanup !== "function" ||
    typeof bridge.setDockerCleanup !== "function" ||
    typeof bridge.runDockerCleanup !== "function"
  ) {
    return null;
  }
  return bridge as DockerCleanupSource;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function pickAgents(bridge: (DashboardSource & Partial<AgentSource>) | null): AgentSource | null {
  // 에이전트의 함수 여섯이 모두 있을 때만 쓴다. 없으면 메뉴에 전략 카드가 없다. 링크 열기는 따로 고른다.
  if (
    bridge === null ||
    typeof bridge.loadAgentStatus !== "function" ||
    typeof bridge.listAgentCards !== "function" ||
    typeof bridge.showAgentCard !== "function" ||
    typeof bridge.decideAgentCard !== "function" ||
    typeof bridge.stopAgents !== "function" ||
    typeof bridge.resumeAgents !== "function"
  ) {
    return null;
  }
  return bridge as AgentSource;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function pickLinkOpener(bridge: Partial<AgentLinkOpener> | null): AgentLinkOpener | null {
  // 주 프로세스만 링크를 연다. 브라우저의 예시에는 없고, 그때 화면은 주소를 글로만 보인다.
  return bridge !== null && typeof bridge.openAgentLink === "function" ? (bridge as AgentLinkOpener) : null;
}

// @doc: knowledge/semantic/design/Desktop.md#512-체결-견줌-화면
export function pickFillCompare(bridge: (DashboardSource & Partial<FillCompareSource>) | null): FillCompareSource | null {
  // 체결 견줌의 함수 둘이 모두 있을 때만 쓴다. 없으면 메뉴에 체결 견줌이 없다.
  if (bridge === null || typeof bridge.loadFillDay !== "function" || typeof bridge.loadFillMonth !== "function") {
    return null;
  }
  return bridge as FillCompareSource;
}
