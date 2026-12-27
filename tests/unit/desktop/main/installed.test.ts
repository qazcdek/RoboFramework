// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

import { createEngineSource } from "../../../../src/desktop/main/engine";
import { createInstalledSettings } from "../../../../src/desktop/main/installed";
import { createReleaseChecker } from "../../../../src/desktop/main/releases";

const config = { endpoint: "http://127.0.0.1:8731", tokenFile: "/tmp/test-api-token" };
const healthy = { status: "ok", api_version: 1, engine_version: "0.1.0" };
const stopReply = { status: "ok", stopped: true, already_halted: false };
const directories: string[] = [];

async function testDirectory(): Promise<string> {
  const directory = await mkdtemp(join(tmpdir(), "robo-desktop-test-"));
  directories.push(directory);
  return directory;
}

afterEach(async () => {
  vi.useRealTimers();
  await Promise.all(directories.splice(0).map((directory) => rm(directory, { recursive: true, force: true })));
});

describe("installed engine", () => {
  it("keeps ordinary changes locked and sends stop before the health probe returns", async () => {
    let answer: (result: Response) => void = () => undefined;
    const waitForHealth = new Promise<Response>((resolve) => { answer = resolve; });
    const fetch = vi.fn(async (input: URL | RequestInfo) => {
      const path = new URL(String(input)).pathname;
      return path === "/v1/health" ? waitForHealth : Response.json(stopReply);
    });
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture" });
    const changing = engine.setAutoTrading(true, "");
    const health = engine.loadInstalledHealth();
    expect(await engine.stopTrading("")).toMatchObject({ outcome: "stopped" });
    answer(Response.json({ ...healthy, api_version: 9 }));
    expect(await changing).toMatchObject({ outcome: "refused" });
    expect(await health).toMatchObject({ state: "mismatch", apiVersion: 9 });
    expect(fetch.mock.calls.map(([input]) => new URL(String(input)).pathname)).toEqual(["/v1/health", "/v1/safety/stop"]);
  });

  it.each([[200, "same", "same"], [200, "different", "different"], [200, "unknown", "unknown"], [404, "same", "unknown"], [200, "ok", "unknown"]])(
    "interprets folder check HTTP %i and %s as %s",
    async (status, value, expected) => {
      const fetch = vi.fn(async (input: URL | RequestInfo) => new URL(String(input)).pathname === "/v1/health"
        ? Response.json(healthy) : Response.json({ status: value }, { status }));
      const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture" });
      expect(await engine.loadEngineFolders()).toBe(expected);
    },
  );

  it("lets folder checks run for more than a minute without delaying stop", async () => {
    vi.useFakeTimers();
    const fetch = vi.fn(async (input: URL | RequestInfo) => {
      switch (new URL(String(input)).pathname) {
        case "/v1/health": return Response.json(healthy);
        case "/v1/safety/stop": return Response.json(stopReply);
        default: return new Promise<Response>((resolve) => setTimeout(() => resolve(Response.json({ status: "same" })), 61000));
      }
    });
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture" });
    const folders = engine.loadEngineFolders();
    await vi.advanceTimersByTimeAsync(0);
    expect(await engine.stopTrading("")).toMatchObject({ outcome: "stopped" });
    await vi.advanceTimersByTimeAsync(61000);
    expect(await folders).toBe("same");
  });

  it("rereads a replaced token and ignores a stale folder response on reconnect", async () => {
    let settings = config;
    let tokenContents = "old-fixture";
    let answerOld: (result: Response) => void = () => undefined;
    let started: () => void = () => undefined;
    const oldRequestStarted = new Promise<void>((resolve) => { started = resolve; });
    const oldReply = new Promise<Response>((resolve) => { answerOld = resolve; });
    const fetch = vi.fn(async (input: URL | RequestInfo, init?: RequestInit) => {
      if (new URL(String(input)).pathname === "/v1/health") return Response.json(healthy);
      if (new Headers(init?.headers).get("Authorization") === "Bearer old-fixture") {
        started();
        return oldReply;
      }
      return Response.json({ status: "different" });
    });
    const engine = createEngineSource({}, { installedSettings: () => settings, fetch, readFile: async () => tokenContents });
    const old = engine.loadEngineFolders();
    await oldRequestStarted;
    tokenContents = "new-fixture";
    settings = { ...settings };
    expect(await engine.loadEngineFolders()).toBe("different");
    answerOld(Response.json({ status: "same" }));
    expect(await old).toBe("unknown");
    const healthTokens = fetch.mock.calls.filter(([input]) => String(input).endsWith("/v1/health"))
      .map(([, init]) => new Headers(init?.headers).get("Authorization"));
    expect(healthTokens).toEqual(["Bearer old-fixture", "Bearer new-fixture"]);
  });
});

describe("installed settings and updates", () => {
  it("persists a local endpoint and token path without accepting remote URLs", async () => {
    const directory = await testDirectory();
    const settings = await createInstalledSettings(directory);
    expect(await settings.saveEndpoint("http://127.0.0.1@example.org")).toBe(false);
    expect(await settings.saveEndpoint("http://127.0.0.1:8741/path")).toBe(false);
    await Promise.all([settings.saveEndpoint("http://127.0.0.1:8741"), settings.saveTokenFile(config.tokenFile)]);
    const restored = await createInstalledSettings(directory);
    expect(restored.get()).toEqual({ endpoint: "http://127.0.0.1:8741", tokenFile: config.tokenFile });
    const contents = await readFile(join(directory, "engine-connection.json"), "utf8");
    expect(Object.keys(JSON.parse(contents))).toEqual(["endpoint", "tokenFile"]);
    const old = restored.get();
    restored.reconnect();
    expect(restored.get()).not.toBe(old);
  });

  it("uses the matching stable release, caches automatic checks and opens only the official page", async () => {
    const directory = await testDirectory();
    const entries = [
      { tag_name: "desktop-v0.4.0", name: "roboframework-desktop_0.4.0_amd64.deb" },
      { tag_name: "desktop-v0.3.0-rc.1", name: "RoboFramework-0.3.0-rc.1-macos-arm64.dmg" },
      { tag_name: "desktop-v0.2.0", name: "RoboFramework-0.2.0-macos-arm64.dmg" },
    ];
    const fetch = vi.fn(async () => Response.json(entries.map(({ tag_name, name }) => ({
      draft: false, prerelease: false, tag_name, assets: [{ name }], html_url: "https://invalid.example/",
    }))));
    const open = vi.fn(async () => undefined);
    const deps = { fetch, now: Date.now, platform: "darwin", arch: "arm64" } as const;
    const checker = await createReleaseChecker(directory, "0.1.0", open, deps);
    expect(await checker.check(false)).toMatchObject({ state: "available", version: "0.2.0" });
    expect(await (await createReleaseChecker(directory, "0.1.0", open, deps)).check(false)).toMatchObject({ state: "available" });
    expect(fetch).toHaveBeenCalledTimes(1);
    await checker.open();
    expect(open).toHaveBeenCalledWith("https://github.com/qazcdek/RoboFramework/releases/tag/desktop-v0.2.0");
  });

  it("distinguishes a rate limit and delays even a manual retry", async () => {
    const directory = await testDirectory();
    let now = Date.now();
    const fetch = vi.fn(async () => new Response("", { status: 429, headers: { "retry-after": "80" } }));
    const checker = await createReleaseChecker(directory, "0.1.0", async () => undefined, {
      fetch, now: () => now, platform: "linux", arch: "x64",
    });
    expect(await checker.check(false)).toMatchObject({ state: "rate_limited" });
    now += 70000;
    await checker.check(true);
    expect(fetch).toHaveBeenCalledTimes(1);
    now += 12000;
    await checker.check(true);
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
