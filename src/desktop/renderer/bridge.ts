// 화면이 자료를 받는 쪽을 고른다: preload가 내놓은 window.roboframework, 브라우저의 ?sample=1, 없음.
// @doc: knowledge/semantic/design/Desktop.md#5-화면

import type { DashboardSource } from "../main/contract";
import { createSampleSource } from "../main/sample";

declare global {
  interface Window {
    roboframework?: DashboardSource;
  }
}

// @doc: knowledge/semantic/design/Desktop.md#5-화면
export function pickBridge(target: Pick<Window, "roboframework" | "location">): DashboardSource | null {
  if (target.roboframework !== undefined) {
    return target.roboframework;
  }
  const params = new URLSearchParams(target.location.search);
  if (params.get("sample") === "1") {
    return createSampleSource();
  }
  return null;
}
