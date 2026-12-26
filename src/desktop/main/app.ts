// 주 프로세스의 창과 앱 수명 동작이다. Electron 없이 테스트하려고 진입점과 나눈다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명

import { writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

import { app, BrowserWindow, ipcMain, shell } from "electron";

import type {
  AgentSource,
  AuthSource,
  AutoTradingSource,
  DashboardSource,
  DockerCleanupSource,
  FillCompareSource,
  KeySource,
  LauncherSource,
  ModelSource,
} from "./contract.js";
import {
  isAppPage,
  registerAgentHandlers,
  registerAuthHandlers,
  registerAutoTradingHandlers,
  registerDockerCleanupHandlers,
  registerDashboardHandlers,
  registerFillCompareHandlers,
  registerKeyHandlers,
  registerLaunchHandlers,
  registerModelHandlers,
} from "./ipc.js";

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export interface StartOptions {
  preloadPath?: string;
  source?: DashboardSource;
  // 회원 계정(4.6). 주면 그 채널 넷을 등록한다.
  auth?: AuthSource;
  // 키 관리(4.7). 주면 그 채널 셋을 등록한다.
  keys?: KeySource;
  // 모델 관리(4.8). 주면 그 채널 셋을 등록한다.
  models?: ModelSource;
  // 자동 투자 켜기·끄기(4.10). 주면 그 채널 둘을 등록한다.
  autoTrading?: AutoTradingSource;
  // Docker 정리(4.11). 주면 그 채널 넷을 등록한다.
  dockerCleanup?: DockerCleanupSource;
  // 에이전트의 전략 카드와 멈춤(4.12). 주면 그 채널 일곱을 등록한다(링크는 shell.openExternal).
  agents?: AgentSource;
  // 모의 체결과 백테스트의 견줌(4.14). 주면 그 채널 둘을 등록한다.
  fillCompare?: FillCompareSource;
  // 엔진 띄우기와 시작 화면(4.9). 주면 준비되었을 때 엔진을 띄우고 끝낼 때 끈다.
  launcher?: LauncherSource & { stop?: () => void };
  screenshotPath?: string;
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export interface LaunchOptions {
  sample: boolean;
  screenshotPath: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function parseLaunchOptions(
  argv: readonly string[],
  env: Record<string, string | undefined>,
): LaunchOptions {
  let screenshotPath: string | null = null;
  for (const arg of argv) {
    if (arg.startsWith("--screenshot=")) {
      screenshotPath = arg.slice("--screenshot=".length) || null;
    }
  }
  return {
    sample: argv.includes("--sample") || env.ROBOFRAMEWORK_DESKTOP_SAMPLE === "1",
    screenshotPath,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export async function createMainWindow(
  indexHtmlPath: string,
  preloadPath?: string,
): Promise<BrowserWindow> {
  const window = new BrowserWindow({
    width: 1200,
    height: 800,
    title: "RoboFramework",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      ...(preloadPath === undefined ? {} : { preload: preloadPath }),
    },
  });
  guardNavigation(window, pathToFileURL(indexHtmlPath).href);
  await window.loadFile(indexHtmlPath);
  return window;
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function guardNavigation(window: Pick<BrowserWindow, "webContents">, appUrl: string): void {
  // 창은 앱의 화면만 보인다. 다른 주소로 옮기거나 새 창을 여는 것은 막는다.
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  const block = (event: { preventDefault: () => void }, url: string): void => {
    if (!isAppPage(url, appUrl)) {
      event.preventDefault();
    }
  };
  window.webContents.on("will-navigate", block);
  window.webContents.on("will-redirect", block);
}

// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기
export async function captureWindow(
  window: Pick<BrowserWindow, "webContents">,
  path: string,
  delayMs = 1500,
): Promise<void> {
  // 화면이 자료를 받아 그릴 때까지 기다린다.
  await new Promise((resolve) => setTimeout(resolve, delayMs));
  const image = await window.webContents.capturePage();
  await writeFile(path, image.toPNG());
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function startApp(indexHtmlPath: string, options: StartOptions = {}): void {
  const openMainWindow = async (): Promise<BrowserWindow | null> => {
    try {
      return await createMainWindow(indexHtmlPath, options.preloadPath);
    } catch (error) {
      // 창 없이 앱만 떠 있으면 사용자가 끝낼 방법이 없다.
      console.error("주 창을 열지 못했다:", error);
      app.exit(1);
      return null;
    }
  };

  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") {
      app.quit();
    }
  });

  app.on("will-quit", () => {
    // 앱이 띄운 엔진에만 SIGTERM을 보낸다(이미 떠 있던 것은 두고).
    options.launcher?.stop?.();
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      void openMainWindow();
    }
  });

  void app.whenReady().then(async () => {
    if (options.source !== undefined) {
      registerDashboardHandlers(ipcMain, options.source, pathToFileURL(indexHtmlPath).href);
    }
    if (options.auth !== undefined) {
      registerAuthHandlers(ipcMain, options.auth, pathToFileURL(indexHtmlPath).href);
    }
    if (options.keys !== undefined) {
      registerKeyHandlers(ipcMain, options.keys, pathToFileURL(indexHtmlPath).href);
    }
    if (options.models !== undefined) {
      registerModelHandlers(ipcMain, options.models, pathToFileURL(indexHtmlPath).href);
    }
    if (options.autoTrading !== undefined) {
      registerAutoTradingHandlers(ipcMain, options.autoTrading, pathToFileURL(indexHtmlPath).href);
    }
    if (options.dockerCleanup !== undefined) {
      registerDockerCleanupHandlers(ipcMain, options.dockerCleanup, pathToFileURL(indexHtmlPath).href);
    }
    if (options.agents !== undefined) {
      registerAgentHandlers(ipcMain, options.agents, pathToFileURL(indexHtmlPath).href, (url) => shell.openExternal(url));
    }
    if (options.fillCompare !== undefined) {
      registerFillCompareHandlers(ipcMain, options.fillCompare, pathToFileURL(indexHtmlPath).href);
    }
    if (options.launcher !== undefined) {
      registerLaunchHandlers(ipcMain, options.launcher, pathToFileURL(indexHtmlPath).href);
      void options.launcher.startEngine().catch(() => undefined);
    }
    const window = await openMainWindow();
    if (window === null || options.screenshotPath === undefined) {
      return;
    }
    try {
      await captureWindow(window, options.screenshotPath);
      console.log(`화면을 남겼다: ${options.screenshotPath}`);
      app.quit();
    } catch (error) {
      console.error("화면을 남기지 못했다:", error);
      app.exit(1);
    }
  });
}
