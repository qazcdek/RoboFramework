// Electron 주 프로세스의 진입점이다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명

import { fileURLToPath } from "node:url";

import { parseLaunchOptions, startApp } from "./app.js";
import { createEngineSource } from "./engine.js";
import { createSampleSource } from "./sample.js";

const options = parseLaunchOptions(process.argv, process.env);

startApp(fileURLToPath(new URL("../renderer/index.html", import.meta.url)), {
  preloadPath: fileURLToPath(new URL("./preload.cjs", import.meta.url)),
  source: options.sample ? createSampleSource() : createEngineSource(process.env),
  ...(options.screenshotPath === null ? {} : { screenshotPath: options.screenshotPath }),
});
