// Electron 주 프로세스의 진입점이다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명

import { fileURLToPath } from "node:url";

import { parseLaunchOptions, startApp } from "./app.js";
import { createEngineSource } from "./engine.js";
import { createLauncher, watchDashboard } from "./launcher.js";
import { createSampleSource } from "./sample.js";

const options = parseLaunchOptions(process.argv, process.env);
// 빌드한 주 프로세스(out/desktop/main/)의 세 단계 위가 저장소 루트다.
const repoRoot = fileURLToPath(new URL("../../../", import.meta.url));
// 예시 자료는 명령을 돌리지 않는다. 엔진은 앱이 띄운다(4.9).
const launcher = options.sample ? null : createLauncher({ repoRoot, env: process.env });
// 계좌 화면, 회원 계정, 키 관리, 모델 관리, 체결 견줌, 자동 투자, Docker 정리, 전략 카드, 시작 화면은 같은 쪽(엔진이나 예시 자료)이 맡는다.
const sample = options.sample
  ? createSampleSource(
    undefined, null, null, null, null, null, null,
    process.env.ROBOFRAMEWORK_DESKTOP_SAMPLE_SCOREBOARD,
    process.env.ROBOFRAMEWORK_DESKTOP_SAMPLE_CANDIDATES,
  )
  : null;
const engine =
  launcher === null ? null : watchDashboard(createEngineSource(process.env, { tokenFile: () => launcher.tokenFile() }), launcher);
const source = sample ?? engine;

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
    ...(options.screenshotPath === null ? {} : { screenshotPath: options.screenshotPath }),
  });
}
