// 화면 빌드 설정이다.
// @doc: knowledge/semantic/design/Desktop.md#6-빌드와-실행

import { fileURLToPath } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

export default defineConfig({
  root: fileURLToPath(new URL("./renderer", import.meta.url)),
  // 화면을 file://로 읽으므로 자원 경로가 상대 경로여야 한다.
  base: "./",
  plugins: [vue()],
  build: {
    outDir: fileURLToPath(new URL("../../out/desktop/renderer", import.meta.url)),
    emptyOutDir: true,
  },
});
