// 진짜 엔진 API에 이어 보는 검사의 설정이다. 엔진을 띄우느라 느려서 `npm test`와 따로 `npm run test:live`로 부른다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

export default defineConfig({
  root: fileURLToPath(new URL("../..", import.meta.url)),
  test: {
    include: ["tests/unit/desktop/live/**/*.live.ts"],
    environment: "node",
    testTimeout: 90000,
    hookTimeout: 40000,
    // 한 엔진을 차례로 부른다.
    sequence: { concurrent: false },
  },
});
