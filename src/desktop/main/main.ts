// Electron 주 프로세스의 진입점이다.
// @doc: knowledge/semantic/design/Desktop.md#4-주-프로세스

import { fileURLToPath } from "node:url";

import { startApp } from "./app.js";

startApp(fileURLToPath(new URL("../renderer/index.html", import.meta.url)));
