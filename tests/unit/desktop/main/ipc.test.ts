// IPC 채널 등록과 preload가 내놓는 함수를 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it, vi } from "vitest";

import { CHANNELS } from "../../../../src/desktop/main/contract";
import type { DashboardSource } from "../../../../src/desktop/main/contract";
import { isAppPage, registerDashboardHandlers } from "../../../../src/desktop/main/ipc";
import { createSampleSource } from "../../../../src/desktop/main/sample";

type Handler = (event: unknown, ...args: unknown[]) => Promise<unknown>;

function register(source: DashboardSource): Map<string, Handler> {
  const handlers = new Map<string, Handler>();
  registerDashboardHandlers(
    { handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never,
    source,
    APP_URL,
    () => new Date("2026-12-28T00:00:00Z"),
  );
  return handlers;
}

const APP_URL = "file:///app/out/desktop/renderer/index.html";
const APP = { senderFrame: { url: APP_URL } };
const OTHER = { senderFrame: { url: "https://example.com/" } };
const OTHER_FILE = { senderFrame: { url: "file:///home/user/Downloads/evil.html" } };

describe("registerDashboardHandlers", () => {
  it("채널 둘을 등록하고 앱 화면의 요청에 자료를 준다", async () => {
    const handlers = register(createSampleSource());
    expect([...handlers.keys()].sort()).toEqual([CHANNELS.load, CHANNELS.stop].sort());
    const result = (await handlers.get(CHANNELS.load)?.(APP)) as { source: string };
    expect(result.source).toBe("sample");
  });

  it("앱 밖에서 보낸 요청은 거절한다", async () => {
    const handlers = register(createSampleSource());
    await expect(handlers.get(CHANNELS.load)?.(OTHER)).rejects.toThrow("refused");
    await expect(handlers.get(CHANNELS.stop)?.(OTHER, "x")).rejects.toThrow("refused");
  });

  it("같은 컴퓨터의 다른 HTML 파일은 정지를 부를 수 없다", async () => {
    const source = { loadDashboard: vi.fn(), stopTrading: vi.fn() };
    const handlers = register(source as never);
    await expect(handlers.get(CHANNELS.stop)?.(OTHER_FILE, "x")).rejects.toThrow("refused");
    await expect(handlers.get(CHANNELS.stop)?.({ senderFrame: null }, "x")).rejects.toThrow("refused");
    expect(source.stopTrading).not.toHaveBeenCalled();
  });

  it("앱 주소는 쿼리와 조각만 달라도 받고, 경로가 다르면 받지 않는다", () => {
    expect(isAppPage(`${APP_URL}?sample=1#top`, APP_URL)).toBe(true);
    expect(isAppPage("file:///app/out/desktop/renderer/other.html", APP_URL)).toBe(false);
    expect(isAppPage("file:///app/out/desktop/renderer/index.html/../x.html", APP_URL)).toBe(false);
    expect(isAppPage("http://localhost/app/out/desktop/renderer/index.html", APP_URL)).toBe(false);
    expect(isAppPage("not a url", APP_URL)).toBe(false);
  });

  it("까닭이 글이 아니거나 200자를 넘으면 엔진을 부르지 않는다", async () => {
    const source = { loadDashboard: vi.fn(), stopTrading: vi.fn() };
    const handlers = register(source as never);
    for (const reason of [5, "가".repeat(201), null]) {
      const result = (await handlers.get(CHANNELS.stop)?.(APP, reason)) as { stopped: boolean };
      expect(result.stopped).toBe(false);
    }
    expect(source.stopTrading).not.toHaveBeenCalled();
  });

  it("자료를 주는 쪽의 예외는 실패로 바꾸고 예외 글을 넘기지 않는다", async () => {
    const source = {
      loadDashboard: vi.fn(async () => {
        throw new Error("secret-token-in-error");
      }),
      stopTrading: vi.fn(async () => {
        throw new Error("secret-token-in-error");
      }),
    };
    const handlers = register(source);
    const loaded = await handlers.get(CHANNELS.load)?.(APP);
    expect(loaded).toMatchObject({ data: null, failure: { kind: "bad_response" } });
    const stopped = await handlers.get(CHANNELS.stop)?.(APP, "x");
    expect(stopped).toMatchObject({ outcome: "maybe", stopped: false });
    expect(JSON.stringify([loaded, stopped])).not.toContain("secret-token");
  });
});

describe("preload", () => {
  const source = readFileSync(resolve(process.cwd(), "src/desktop/main/preload.cts"), "utf8");

  it("두 함수만 같은 채널 이름으로 내놓고 토큰을 다루지 않는다", () => {
    expect(source).toContain('exposeInMainWorld("roboframework"');
    expect(source).toContain(`invoke("${CHANNELS.load}")`);
    expect(source).toContain(`invoke("${CHANNELS.stop}", reason)`);
    expect(source.match(/invoke\(/g)).toHaveLength(2);
    const code = source.split("\n").filter((line) => !line.trim().startsWith("//")).join("\n");
    expect(code).not.toMatch(/token|fs|process|require\("(?!electron)/i);
  });
});
