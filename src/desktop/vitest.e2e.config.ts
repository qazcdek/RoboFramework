// 진짜 Electron을 화면 없이 띄워 끝에서 끝까지 보는 시험의 설정이다. 느리고 Electron 실행 파일이 필요해
// `npm test`와 따로 `npm run test:e2e`(빌드한 뒤)로 부른다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

export default defineConfig({
  root: fileURLToPath(new URL("../..", import.meta.url)),
  test: {
    include: ["tests/unit/desktop/e2e/**/*.e2e.ts"],
    environment: "node",
    testTimeout: 120000,
    hookTimeout: 60000,
    // 한 번에 앱 하나만 띄운다.
    fileParallelism: false,
    sequence: { concurrent: false },
  },
});
