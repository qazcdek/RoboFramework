// 단위 테스트 설정이다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { fileURLToPath } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vitest/config";

export default defineConfig({
  root: fileURLToPath(new URL("../..", import.meta.url)),
  plugins: [vue()],
  test: {
    include: ["tests/unit/desktop/**/*.test.ts"],
    environment: "happy-dom",
  },
});
