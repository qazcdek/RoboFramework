// Electron 주 프로세스의 진입점이다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명

import { fileURLToPath } from "node:url";

import { app, dialog, shell } from "electron";

import { parseLaunchOptions, startApp } from "./app.js";
import { createEngineSource } from "./engine.js";
import { createInstalledSettings } from "./installed.js";
import type { InstalledBridge } from "./installedTypes.js";
import { createLauncher, watchDashboard } from "./launcher.js";
import { createReleaseChecker } from "./releases.js";
import { createSampleSource } from "./sample.js";

const options = parseLaunchOptions(process.argv, process.env);
const installed = app.isPackaged && !options.sample;
// 빌드한 주 프로세스(out/desktop/main/)의 세 단계 위가 저장소 루트다.
const repoRoot = fileURLToPath(new URL("../../../", import.meta.url));
const launcher = options.sample || installed ? null : createLauncher({ repoRoot, env: process.env });
// 계좌 화면, 회원 계정, 키 관리, 모델 관리, 체결 견줌, 자동 투자, Docker 정리, 전략 카드, 시작 화면은 같은 쪽(엔진이나 예시 자료)이 맡는다.
const sample = options.sample
  ? createSampleSource(
    undefined, null, null, null, null, null, null,
    process.env.ROBOFRAMEWORK_DESKTOP_SAMPLE_SCOREBOARD,
    process.env.ROBOFRAMEWORK_DESKTOP_SAMPLE_CANDIDATES,
    process.env.ROBOFRAMEWORK_DESKTOP_SAMPLE_ACCOUNTS,
  )
  : null;
const engine =
  launcher === null ? null : watchDashboard(createEngineSource(process.env, { tokenFile: () => launcher.tokenFile() }), launcher);
const directory = app.getPath("userData");
const settings = installed ? await createInstalledSettings(directory) : null;
const connected = settings === null ? null : createEngineSource({}, { installedSettings: settings.get });
let installBridge: InstalledBridge | undefined;
if (settings !== null && connected !== null) {
  const releases = await createReleaseChecker(directory, app.getVersion(), (url) => shell.openExternal(url));
  installBridge = {
    async status() {
      const current = settings.get();
      return {
        endpoint: current.endpoint,
        hasTokenFile: current.tokenFile !== null,
        appVersion: app.getVersion(),
        health: await connected.loadInstalledHealth(),
      };
    },
    saveEndpoint: settings.saveEndpoint,
    async chooseTokenFile() {
      const result = await dialog.showOpenDialog({ title: "엔진 토큰 파일 선택", properties: ["openFile", "showHiddenFiles"] });
      if (result.canceled) return "cancelled";
      const path = result.filePaths[0];
      return path !== undefined && await settings.saveTokenFile(path) ? "saved" : "failed";
    },
    async reconnect() { settings.reconnect(); },
    folders: connected.loadEngineFolders,
    release: releases.check,
    openRelease: releases.open,
  };
}
const source = sample ?? connected ?? engine;

if (source !== null) {
  startApp(fileURLToPath(new URL("../renderer/index.html", import.meta.url)), {
    preloadPath: fileURLToPath(new URL("./preload.cjs", import.meta.url)),
    source,
    auth: source,
    keys: source,
    models: source,
    autoTrading: source,
    dockerCleanup: source,
    agents: source,
    fillCompare: source,
    launcher: sample ?? launcher ?? undefined,
    installed: installBridge,
    installedConnection: connected?.getInstalledConnection,
    ...(options.screenshotPath === null ? {} : { screenshotPath: options.screenshotPath }),
  });
}
