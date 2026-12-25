// Docker 정리 설정 바꾸기가 Node fetch의 응답 머리 한도(300초)를 넘어 기다리는지 진짜 로컬 서버로 본다.
// 5분 넘게 걸려 ROBOFRAMEWORK_LIVE_SLOW=1일 때만 돈다(`ROBOFRAMEWORK_LIVE_SLOW=1 npm run test:live`).
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";

import { afterAll, describe, expect, it } from "vitest";

import { createEngineSource } from "../../../../src/desktop/main/engine";

const DELAY_MS = 310_000;
let server: Server | null = null;

afterAll(async () => {
  await new Promise<void>((done) => (server === null ? done() : server.close(() => done())));
});

describe.runIf(process.env.ROBOFRAMEWORK_LIVE_SLOW === "1")("300초 넘게 늦는 엔진", () => {
  it(
    "설정 바꾸기가 310초 뒤의 답을 받는다(Node fetch라면 300초에 끊긴다)",
    async () => {
      const base = await new Promise<string>((done) => {
        server = createServer((req, res) => {
          req.resume();
          setTimeout(() => {
            res.writeHead(200, { "Content-Type": "application/json" });
            res.end(
              JSON.stringify({
                settings: { enabled: false, schedule: "weekly", weekday: "sun", time: "04:30", build_cache: { enabled: false, older_than_days: 14 } },
                settings_error: null,
                schedule: { installed: false },
                last: null,
                running: false,
                run_started_at: null,
                last_request: null,
                settings_file: null,
                log_file: null,
              }),
            );
          }, DELAY_MS);
        });
        server.requestTimeout = 0;
        server.headersTimeout = 0;
        server.listen(0, "127.0.0.1", () => done(`http://127.0.0.1:${(server?.address() as AddressInfo).port}`));
      });
      const source = createEngineSource({ ROBOFRAMEWORK_ENGINE_URL: base, ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/t" }, { readFile: async () => "tok" });
      const started = Date.now();
      const change = await source.setDockerCleanup({ enabled: false });
      expect(change.outcome).toBe("changed");
      expect(Date.now() - started).toBeGreaterThanOrEqual(DELAY_MS - 1000);
    },
    DELAY_MS + 60_000,
  );
});
