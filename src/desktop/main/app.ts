// 주 프로세스의 창과 앱 수명 동작이다. Electron 없이 테스트하려고 진입점과 나눈다.
// @doc: knowledge/semantic/design/Desktop.md#4-주-프로세스

import { app, BrowserWindow } from "electron";

// @doc: knowledge/semantic/design/Desktop.md#4-주-프로세스
export async function createMainWindow(indexHtmlPath: string): Promise<BrowserWindow> {
  const window = new BrowserWindow({
    width: 1200,
    height: 800,
    title: "RoboFramework",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  await window.loadFile(indexHtmlPath);
  return window;
}

// @doc: knowledge/semantic/design/Desktop.md#4-주-프로세스
export function startApp(indexHtmlPath: string): void {
  const openMainWindow = async (): Promise<void> => {
    try {
      await createMainWindow(indexHtmlPath);
    } catch (error) {
      // 창 없이 앱만 떠 있으면 사용자가 끝낼 방법이 없다.
      console.error("주 창을 열지 못했다:", error);
      app.exit(1);
    }
  };

  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") {
      app.quit();
    }
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      void openMainWindow();
    }
  });

  void app.whenReady().then(openMainWindow);
}
