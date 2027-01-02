// 주 프로세스의 창과 앱 수명 동작이다. Electron 없이 테스트하려고 진입점과 나눈다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명

import { writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

import { app, BrowserWindow, dialog, ipcMain, shell } from "electron";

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
import { registerInstalledHandlers } from "./installed.js";
import type { InstalledBridge, InstalledConnection } from "./installedTypes.js";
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
import { CLOSE_WAIT_MS, createPendingTracker, holdClose, trackMoneySources } from "./pending.js";

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export interface StartOptions {
  preloadPath?: string;
  source?: DashboardSource;
  // 회원 계정(4.6). 주면 그 채널 넷을 등록한다.
  auth?: AuthSource;
  // 키 관리(4.7). 주면 그 채널 셋을 등록한다.
  keys?: KeySource;
  // 모델 관리(4.8). 주면 그 채널 넷을 등록한다.
  models?: ModelSource;
  // 자동 투자 켜기·끄기(4.10). 주면 그 채널 둘을 등록한다.
  autoTrading?: AutoTradingSource;
  // Docker 정리(4.11). 주면 그 채널 넷을 등록한다.
  dockerCleanup?: DockerCleanupSource;
  // 에이전트의 전략 카드, 성적표, 멈춤(4.12). 주면 그 채널 여덟을 등록한다(링크는 shell.openExternal).
  agents?: AgentSource;
  // 모의 체결과 백테스트의 견줌(4.14). 주면 그 채널 둘을 등록한다.
  fillCompare?: FillCompareSource;
  // 엔진 띄우기와 시작 화면(4.9). 주면 준비되었을 때 엔진을 띄우고 끝낼 때 끈다.
  launcher?: LauncherSource & { stop?: () => void };
  installed?: InstalledBridge;
  installedConnection?: () => InstalledConnection | null;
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
  installed = false,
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
      ...(installed ? { additionalArguments: ["--roboframework-installed"] } : {}),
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

// 보내는 중 닫기의 글(4.1)을 알린다. 표준 오류에 늘 적고, 알림 창을 띄워 사용자가 확인할 때까지 기다린다.
// 화면 없이 띄운 때(`--ozone-platform=headless`, `--headless`)는 알림 창이 앱을 죽이므로 띄우지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function warnBeforeClose(window: BrowserWindow, message: string): void {
  console.error(message);
  if (app.commandLine.getSwitchValue("ozone-platform") === "headless" || app.commandLine.hasSwitch("headless")) {
    return;
  }
  dialog.showMessageBoxSync(window, { type: "warning", title: "RoboFramework", message });
}

// 끝내라는 신호. Electron의 기본 처리는 첫 신호만 받아, 닫기를 미루는 동안의 둘째 신호가 앱을 바로 죽인다(4.1).
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export const QUIT_SIGNALS: readonly NodeJS.Signals[] = Object.freeze(["SIGTERM", "SIGINT", "SIGHUP"] as const);

function quitOnSignal(): void {
  app.quit();
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function startApp(indexHtmlPath: string, options: StartOptions = {}): void {
  // 긴급 정지, 자동 투자, 키의 바꾸는 요청을 세어, 답을 기다리는 동안의 창 닫기를 미룬다(4.1).
  const pending = createPendingTracker();
  const source = options.source === undefined ? undefined : trackMoneySources(options.source, pending, options.installedConnection);
  const keys = options.keys === undefined ? undefined : trackMoneySources(options.keys, pending);
  const autoTrading = options.autoTrading === undefined ? undefined : trackMoneySources(options.autoTrading, pending);
  let quitRequested = false;
  const openMainWindow = async (): Promise<BrowserWindow | null> => {
    try {
      const window = await createMainWindow(indexHtmlPath, options.preloadPath, options.installed !== undefined);
      holdClose(window, pending, (message) => warnBeforeClose(window, message), CLOSE_WAIT_MS, () => {
        if (quitRequested) {
          app.quit();
        } else {
          window.close();
        }
      });
      return window;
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

  app.on("before-quit", () => {
    quitRequested = true;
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
    // 신호는 몇 번을 받아도 창 닫기와 같은 길(app.quit → 창의 close)을 탄다. 그래서 보내는 중 닫기가 한 번만 기다린다.
    // 준비된 뒤에 건다. 그 전에 걸면 Electron이 자기 처리기(첫 신호만 받음)로 덮는다.
    for (const signal of QUIT_SIGNALS) {
      process.off(signal, quitOnSignal);
      process.on(signal, quitOnSignal);
    }
    if (source !== undefined) {
      registerDashboardHandlers(ipcMain, source, pathToFileURL(indexHtmlPath).href);
    }
    if (options.auth !== undefined) {
      registerAuthHandlers(ipcMain, options.auth, pathToFileURL(indexHtmlPath).href);
    }
    if (keys !== undefined) {
      registerKeyHandlers(ipcMain, keys, pathToFileURL(indexHtmlPath).href);
    }
    if (options.models !== undefined) {
      registerModelHandlers(ipcMain, options.models, pathToFileURL(indexHtmlPath).href);
    }
    if (autoTrading !== undefined) {
      registerAutoTradingHandlers(ipcMain, autoTrading, pathToFileURL(indexHtmlPath).href);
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
    if (options.installed !== undefined) {
      registerInstalledHandlers(ipcMain, pathToFileURL(indexHtmlPath).href, options.installed);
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
