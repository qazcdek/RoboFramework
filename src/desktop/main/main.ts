// Electron 주 프로세스의 진입점이다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명

import { fileURLToPath } from "node:url";

import { parseLaunchOptions, startApp } from "./app.js";
import { createEngineSource } from "./engine.js";
import { createSampleSource } from "./sample.js";

const options = parseLaunchOptions(process.argv, process.env);
// 계좌 화면, 회원 계정, 키 관리는 같은 쪽(엔진이나 예시 자료)이 맡는다.
const source = options.sample ? createSampleSource() : createEngineSource(process.env);

startApp(fileURLToPath(new URL("../renderer/index.html", import.meta.url)), {
  preloadPath: fileURLToPath(new URL("./preload.cjs", import.meta.url)),
  source,
  auth: source,
  keys: source,
  ...(options.screenshotPath === null ? {} : { screenshotPath: options.screenshotPath }),
});
