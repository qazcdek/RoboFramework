// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

import { execFileSync } from "node:child_process";
import { chmod, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

import { createEngineSource } from "../../../../src/desktop/main/engine";
import { createInstalledSettings } from "../../../../src/desktop/main/installed";
import { createPendingTracker, trackMoneySources } from "../../../../src/desktop/main/pending";
import { createReleaseChecker } from "../../../../src/desktop/main/releases";

const config = { endpoint: "http://127.0.0.1:8731", tokenFile: "/tmp/test-api-token" };
const healthy = { status: "ok", api_version: 1, engine_version: "0.1.0" };
const stopReply = { status: "ok", stopped: true, already_halted: false };
const sameFolder = { status: "same", reason: null, findings: [], checked_at: "2027-01-10T04:30:02+00:00" };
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
  it.each(["다시 연결", "토큰 교체", "기존 연결"])("%s의 정지 미확인 경고에는 같은 연결의 성공만 적용한다", async (scenario) => {
    const directory = await testDirectory();
    const tokenFile = join(directory, "token");
    await writeFile(tokenFile, "first-fake-token", { mode: 0o600 });
    const settings = await createInstalledSettings(directory);
    await settings.saveTokenFile(tokenFile);
    let stops = 0;
    let accountReads = 0;
    let arrive: () => void = () => undefined;
    let reply: (response: Response) => void = () => undefined;
    const arrived = new Promise<void>((done) => { arrive = done; });
    const lateResponse = new Promise<Response>((done) => { reply = done; });
    const engine = createEngineSource({}, {
      installedSettings: settings.get,
      fetch: async (input) => {
        const path = new URL(String(input)).pathname;
        if (path === "/v1/health") return Response.json(healthy);
        if (path === "/v1/accounts") {
          accountReads++;
          return new Response(null, { status: 404 });
        }
        if (path !== "/v1/safety/stop") throw new Error("unexpected fixture path");
        if (++stops === 1) return Response.json(stopReply);
        arrive();
        return lateResponse;
      },
    });
    const tracker = createPendingTracker();
    const source = trackMoneySources(engine, tracker, engine.getInstalledConnection);
    expect(await source.loadAccounts?.()).toEqual({ kind: "legacy" });
    expect(await source.stopTrading("이전 모의 정지")).toMatchObject({ outcome: "stopped" });
    if (scenario === "다시 연결") settings.reconnect();
    if (scenario === "토큰 교체") await writeFile(tokenFile, "second-fake-token");

    const stop = source.stopTrading("이번 정지");
    await arrived;
    const closing = tracker.settled(1000);
    reply(new Response(null, { status: 200 }));
    expect(await stop).toMatchObject({ outcome: "maybe" });
    expect(accountReads).toBe(1);
    expect(await closing).toEqual(scenario === "기존 연결" ? [] : [
      { kind: "stop", account: "paper", outcome: "unsure" },
      { kind: "stop", account: "live", outcome: "unsure" },
    ]);
  });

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
        ? Response.json(healthy) : Response.json({ ...sameFolder, status: value }, { status }));
      const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture" });
      const id = (await engine.loadInstalledHealth()).connectionId!;
      expect(await engine.loadEngineFolders(id)).toBe(expected);
    },
  );

  it("lets folder checks run for more than a minute without delaying stop", async () => {
    vi.useFakeTimers();
    const fetch = vi.fn(async (input: URL | RequestInfo) => {
      switch (new URL(String(input)).pathname) {
        case "/v1/health": return Response.json(healthy);
        case "/v1/safety/stop": return Response.json(stopReply);
        default: return new Promise<Response>((resolve) => setTimeout(() => resolve(Response.json(sameFolder)), 61000));
      }
    });
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture" });
    const id = (await engine.loadInstalledHealth()).connectionId!;
    const folders = engine.loadEngineFolders(id);
    await vi.advanceTimersByTimeAsync(0);
    expect(await engine.stopTrading("")).toMatchObject({ outcome: "stopped" });
    await vi.advanceTimersByTimeAsync(61000);
    expect(await folders).toBe("same");
  });

  it("rereads a replaced token and ignores a stale folder response on reconnect", async () => {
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
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => tokenContents });
    const first = await engine.loadInstalledHealth();
    const old = engine.loadEngineFolders(first.connectionId!);
    await oldRequestStarted;
    tokenContents = "new-fixture";
    const second = await engine.loadInstalledHealth();
    expect(second.connectionId).toBeGreaterThan(first.connectionId!);
    expect(second.credentialsId).not.toBe(first.credentialsId);
    expect(JSON.stringify(second)).not.toContain("new-fixture");
    expect(await engine.loadEngineFolders(second.connectionId!)).toBe("different");
    answerOld(Response.json(sameFolder));
    expect(await old).toBe("unknown");
    const healthTokens = fetch.mock.calls.filter(([input]) => String(input).endsWith("/v1/health"))
      .map(([, init]) => new Headers(init?.headers).get("Authorization"));
    expect(healthTokens).toEqual(["Bearer old-fixture", "Bearer new-fixture"]);
  });

  it.each([
    ["2027-01-10T04:30:02.123457+00:00", "same", 2],
    ["2027-01-10T04:30:02.123455+00:00", "unknown", 2],
    ["no timestamp", "unknown", 2],
  ] as const)("retries an earlier check and handles second checked_at %s", async (secondCheck, expected, count) => {
    let checks = 0;
    const fetch = vi.fn(async (input: URL | RequestInfo) => {
      switch (new URL(String(input)).pathname) {
        case "/v1/health": return Response.json(healthy);
        case "/v1/safety/stop": return Response.json({ ...stopReply, halt: { halted_at: "2027-01-10T04:30:02.123456+00:00" } });
        default: return Response.json({ ...sameFolder, checked_at: ++checks === 1 ? "2027-01-10T04:30:02.123455+00:00" : secondCheck });
      }
    });
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture" });
    const health = await engine.loadInstalledHealth();
    const id = health.connectionId!;
    const stop = await engine.stopTrading("");
    expect(stop.credentialsId).toBe(health.credentialsId);
    expect(await engine.loadEngineFolders(id, stop.folderCheckNotBefore)).toBe(expected);
    expect(checks).toBe(count);
  });

  it("identifies a stop by the token it actually sends without a health session", async () => {
    let settings = config;
    let contents = "old-fixture";
    const fetch = vi.fn(async (input: URL | RequestInfo) =>
      String(input).endsWith("/v1/health") ? Response.json(healthy) : Response.json(stopReply));
    const engine = createEngineSource({}, { installedSettings: () => settings, fetch, readFile: async () => contents });
    const firstStop = await engine.stopTrading("");
    expect(firstStop.credentialsId).toBeGreaterThan(0);
    expect(fetch.mock.calls.map(([input]) => new URL(String(input)).pathname)).toEqual(["/v1/safety/stop"]);
    const first = await engine.loadInstalledHealth();
    expect(first.credentialsId).toBe(firstStop.credentialsId);

    settings = { ...settings };
    const renewed = await engine.loadInstalledHealth();
    expect(renewed.connectionId).toBeGreaterThan(first.connectionId!);
    expect(renewed.credentialsId).toBe(first.credentialsId);

    contents = "new-fixture";
    const secondStop = await engine.stopTrading("");
    expect(secondStop.credentialsId).toBeGreaterThan(first.credentialsId!);
    expect((await engine.loadInstalledHealth()).credentialsId).toBe(secondStop.credentialsId);
  });

  it("keeps the credentials of a stop sent before a settings change", async () => {
    let settings = config;
    let finish: (response: Response) => void = () => undefined;
    let signalSent: () => void = () => undefined;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    const sent = new Promise<void>((resolve) => { signalSent = resolve; });
    const fetch = vi.fn(async (input: URL | RequestInfo) => {
      if (String(input).endsWith("/v1/health")) return Response.json(healthy);
      signalSent();
      return pending;
    });
    const engine = createEngineSource({}, { installedSettings: () => settings, fetch, readFile: async () => "fixture" });
    const first = await engine.loadInstalledHealth();
    const stop = engine.stopTrading("");
    await sent;
    settings = { ...settings, endpoint: "http://127.0.0.1:8740" };
    const next = await engine.loadInstalledHealth();
    finish(Response.json(stopReply));
    expect(await stop).toMatchObject({ outcome: "stopped", credentialsId: first.credentialsId });
    expect(next.credentialsId).toBeGreaterThan(first.credentialsId!);
  });

  it("uses the server Date for an already active stop rather than the app clock or the old stop file", async () => {
    let checks = 0;
    const fetch = vi.fn(async (input: URL | RequestInfo) => {
      switch (new URL(String(input)).pathname) {
        case "/v1/health": return Response.json(healthy);
        case "/v1/safety/stop": return Response.json({ ...stopReply, already_halted: true, halt: { halted_at: "2027-01-09T04:30:00Z" } }, {
          headers: { Date: new Date("2027-01-10T04:30:02Z").toUTCString() },
        });
        default: return Response.json({ ...sameFolder, checked_at: `2027-01-10T04:30:0${++checks + 1}Z` });
      }
    });
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture", now: () => new Date("2050-01-01") });
    const id = (await engine.loadInstalledHealth()).connectionId!;
    const stop = await engine.stopTrading("");
    expect(await engine.loadEngineFolders(id, stop.folderCheckNotBefore)).toBe("same");
    expect(checks).toBe(2);
    expect(await engine.loadEngineFolders(id, null)).toBe("unknown");
    expect(checks).toBe(2);
  });

  it.each([{ reason: "stale_settings" }, { findings: [{ code: "stale_settings" }] }, { findings: null }, { reason: undefined }])(
    "rejects contradictory same response %j",
    async (patch) => {
      const fetch = vi.fn(async (input: URL | RequestInfo) => Response.json(String(input).endsWith("/v1/health") ? healthy : { ...sameFolder, ...patch }));
      const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => "fixture" });
      expect(await engine.loadEngineFolders((await engine.loadInstalledHealth()).connectionId!)).toBe("unknown");
    },
  );

  it("does not send a stop when opening the token file times out", async () => {
    vi.useFakeTimers();
    const fetch = vi.fn<typeof globalThis.fetch>();
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: () => new Promise(() => undefined) });
    const stop = engine.stopTrading("");
    await vi.advanceTimersByTimeAsync(2000);
    expect(await stop).toMatchObject({ outcome: "not_stopped", message: expect.stringContaining("보내지 못했다") });
    expect(fetch).not.toHaveBeenCalled();
  });

  it.skipIf(process.platform === "win32")("bounds real token files and warns about group or other read access", async () => {
    const directory = await testDirectory();
    const tokenFile = join(directory, "token");
    await writeFile(tokenFile, "fixture", { mode: 0o600 });
    await chmod(tokenFile, 0o640);
    const fetch = vi.fn(async () => Response.json(healthy));
    let settings = { ...config, tokenFile };
    const selected = createEngineSource({}, { installedSettings: () => settings, fetch });
    expect((await selected.loadInstalledHealth()).tokenReadableByOthers).toBe(true);
    const pipe = join(directory, "pipe");
    execFileSync("mkfifo", [pipe]);
    settings = { ...config, tokenFile: pipe };
    expect(await selected.stopTrading("")).toMatchObject({ outcome: "not_stopped", message: expect.stringContaining("일반 파일") });
    const long = join(directory, "long");
    await writeFile(long, Buffer.alloc(4097));
    settings = { ...config, tokenFile: long };
    expect(await selected.stopTrading("")).toMatchObject({ outcome: "not_stopped", message: expect.stringContaining("일반 파일") });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it.each([false, true])("accepts an in-flight auto-on only with the same token after a failed read (rotate: %s)", async (rotate) => {
    let tokenContents = "fixture";
    let accept: (response: Response) => void = () => undefined;
    let started: () => void = () => undefined;
    const pending = new Promise<Response>((resolve) => { accept = resolve; });
    const putStarted = new Promise<void>((resolve) => { started = resolve; });
    const fetch = vi.fn(async (input: URL | RequestInfo) => {
      const path = new URL(String(input)).pathname;
      if (path === "/v1/health") return Response.json(healthy);
      if (path === "/v1/auto-trading") { started(); return pending; }
      throw new TypeError("fixture connection closed");
    });
    const engine = createEngineSource({}, { installedSettings: () => config, fetch, readFile: async () => tokenContents });
    await engine.loadInstalledHealth();
    const on = engine.setAutoTrading(true, "");
    await putStarted;
    await engine.loadSession();
    if (rotate) tokenContents = "different fixture";
    accept(Response.json({ enabled: true }));
    expect(await on).toMatchObject(rotate ? { outcome: "unknown" } : { outcome: "changed", state: { enabled: true } });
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
    const deps = { fetch, now: Date.now, platform: "darwin", arch: "arm64", enabled: true } as const;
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
      fetch, now: () => now, platform: "linux", arch: "x64", enabled: true,
    });
    expect(await checker.check(false)).toMatchObject({ state: "rate_limited" });
    now += 70000;
    await checker.check(true);
    expect(fetch).toHaveBeenCalledTimes(1);
    now += 12000;
    await checker.check(true);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("does not check or open releases before approval", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    const open = vi.fn(async () => undefined);
    const checker = await createReleaseChecker(await testDirectory(), "0.1.0", open, {
      fetch, now: Date.now, platform: "linux", arch: "x64",
    });
    expect(await checker.check(false)).toEqual({ state: "disabled" });
    expect(await checker.check(true)).toEqual({ state: "disabled" });
    await checker.open();
    expect(fetch).not.toHaveBeenCalled();
    expect(open).not.toHaveBeenCalled();
  });

  it.each(["retry-after", "x-ratelimit-reset"])("caps %s at one day", async (header) => {
    const dir = await testDirectory();
    let now = Date.parse("2027-01-01T00:00:00Z");
    const fetch = vi.fn(async () => new Response("", { status: 429, headers: { [header]: "9999999999" } }));
    const deps = { fetch, now: () => now, platform: "linux", arch: "x64", enabled: true } as const;
    await (await createReleaseChecker(dir, "0.1.0", async () => undefined, deps)).check(true);
    const restored = await createReleaseChecker(dir, "0.1.0", async () => undefined, deps);
    now += 86399000;
    await restored.check(true);
    expect(fetch).toHaveBeenCalledTimes(1);
    now += 1000;
    await restored.check(true);
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
