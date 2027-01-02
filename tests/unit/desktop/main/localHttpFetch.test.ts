// @vitest-environment node
// 오래 걸리는 요청에 쓰는 localHttpFetch를 이 컴퓨터의 작은 서버로 검사한다. 엔진과 바깥 네트워크는 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";

import { afterEach, describe, expect, it } from "vitest";

import { connectionNotMade, createEngineSource, localHttpFetch } from "../../../../src/desktop/main/engine";

let server: Server | null = null;

function serve(handler: Parameters<typeof createServer>[1]): Promise<string> {
  return new Promise((done) => {
    server = createServer(handler);
    server.listen(0, "127.0.0.1", () => done(`http://127.0.0.1:${(server?.address() as AddressInfo).port}`));
  });
}

afterEach(async () => {
  await new Promise<void>((done) => (server === null ? done() : server.close(() => done())));
  server = null;
});

describe("localHttpFetch", () => {
  it("방법, 머리, 본문을 보내고 상태와 JSON을 받는다", async () => {
    const base = await serve((req, res) => {
      let body = "";
      req.on("data", (chunk) => (body += chunk));
      req.on("end", () => {
        res.writeHead(502, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ method: req.method, auth: req.headers.authorization, body: JSON.parse(body) }));
      });
    });
    const response = await localHttpFetch(`${base}/v1/docker-cleanup/settings`, {
      method: "PUT",
      headers: { Authorization: "Bearer t", "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: true, time: "한글" }),
    });
    expect(response.status).toBe(502);
    expect(await response.json()).toEqual({ method: "PUT", auth: "Bearer t", body: { enabled: true, time: "한글" } });
  });

  it("signal로 끊고, 닫힌 포트는 연결이 맺어지지 않은 실패다", async () => {
    const base = await serve(() => undefined);
    const controller = new AbortController();
    const pending = localHttpFetch(`${base}/slow`, { signal: controller.signal });
    setTimeout(() => controller.abort(), 20);
    await expect(pending).rejects.toThrow();
    const closed = await localHttpFetch("http://127.0.0.1:1/").catch((error: unknown) => error);
    expect(connectionNotMade(closed)).toBe(true);
  });

  it("createEngineSource의 설정 바꾸기가 기본으로 이것을 쓰고 제한 시간을 지킨다", async () => {
    const base = await serve(() => undefined);
    const source = createEngineSource(
      { ROBOFRAMEWORK_ENGINE_URL: base, ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/t" },
      { readFile: async () => "tok", cleanupSettingsTimeoutMs: 50 },
    );
    expect(await source.setDockerCleanup({ enabled: false })).toMatchObject({ outcome: "unknown", code: "timeout" });
  });
});
