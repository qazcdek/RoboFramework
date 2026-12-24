// 화면이 부르는 IPC 채널 둘을 등록한다. 화면에는 자료만 가고 토큰은 가지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기

import type { IpcMain, IpcMainInvokeEvent } from "electron";

import { CHANNELS, MAX_REASON_LENGTH } from "./contract.js";
import type { DashboardResult, DashboardSource, StopResult } from "./contract.js";

// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기
export function isAppPage(url: string, appUrl: string): boolean {
  // 앱의 index.html 그 주소만 받는다. 쿼리와 조각(#)은 떼고 견준다.
  // `file:`로 시작한다고 받으면 같은 컴퓨터의 다른 HTML 파일이 정지를 부를 수 있다.
  let page: URL;
  let app: URL;
  try {
    page = new URL(url);
    app = new URL(appUrl);
  } catch {
    return false;
  }
  return page.protocol === "file:" && page.protocol === app.protocol && page.host === app.host && page.pathname === app.pathname;
}

function refused(message: string): StopResult {
  return {
    outcome: "not_stopped",
    stopped: false,
    alreadyHalted: false,
    haltedAt: null,
    message: `정지되지 않았다. 주문이 계속 나갈 수 있다. ${message}`,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기
export function registerDashboardHandlers(
  ipcMain: Pick<IpcMain, "handle">,
  source: DashboardSource,
  appUrl: string,
  now: () => Date = () => new Date(),
): void {
  const fromApp = (event: IpcMainInvokeEvent): boolean => isAppPage(event.senderFrame?.url ?? "", appUrl);

  ipcMain.handle(CHANNELS.load, async (event): Promise<DashboardResult> => {
    if (!fromApp(event)) {
      throw new Error("refused: not the app page");
    }
    try {
      return await source.loadDashboard();
    } catch {
      return {
        source: "engine",
        fetchedAt: now().toISOString(),
        data: null,
        failure: { kind: "bad_response", message: "자료를 읽다가 앱 안에서 오류가 났다." },
      };
    }
  });

  ipcMain.handle(CHANNELS.stop, async (event, reason: unknown): Promise<StopResult> => {
    if (!fromApp(event)) {
      throw new Error("refused: not the app page");
    }
    if (typeof reason !== "string" || reason.length > MAX_REASON_LENGTH) {
      return refused(`정지 까닭은 ${MAX_REASON_LENGTH}자 이하의 글이어야 한다.`);
    }
    try {
      return await source.stopTrading(reason);
    } catch {
      return {
        outcome: "maybe",
        stopped: false,
        alreadyHalted: false,
        haltedAt: null,
        message: "정지되지 않았을 수 있다. 정지를 보내다가 앱 안에서 오류가 났다. 증권사 앱과 엔진 상태를 확인한다.",
      };
    }
  });
}
