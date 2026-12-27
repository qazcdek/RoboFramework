// Docker 정리의 엔진 쪽과 IPC를 가짜 fetch로 검사한다. 진짜 엔진과 docker는 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it, vi } from "vitest";

import { DOCKER_CLEANUP_CHANNELS } from "../../../../src/desktop/main/contract";
import { cleanupState, cleanupStatus, createEngineSource } from "../../../../src/desktop/main/engine";
import { isCleanupPatch, registerDockerCleanupHandlers } from "../../../../src/desktop/main/ipc";

const TOKEN = "tok_abcdefghijklmnopqrstuvwxyz0123456789ABCD";
const ENV = { ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/acct/api/token" };

const STATUS = {
  settings: { enabled: true, schedule: "weekly", weekday: "sun", time: "04:30", build_cache: { enabled: false, older_than_days: 14 } },
  settings_error: null,
  schedule: { kind: "systemd-user", installed: true, unit: "roboframework-docker-cleanup.timer" },
  last: { at: "2027-01-10T04:30:02+09:00", status: "done", images: [{ id: "sha256:1", size: 6200000000 }], image_bytes: 6200000000, failures: [] },
  running: false,
  run_started_at: null,
  last_request: null,
  settings_file: "/example/config/docker-cleanup.json",
  log_file: "/example/state/docker-cleanup.jsonl",
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function engine(handler: (path: string, init?: RequestInit) => Response | Promise<Response>, deps: Record<string, number> = {}) {
  const fetchImpl = vi.fn(async (input: string | URL | Request, init?: RequestInit) => handler(new URL(String(input)).pathname, init));
  const source = createEngineSource(ENV, {
    fetch: fetchImpl as unknown as typeof fetch,
    readFile: async () => `${TOKEN}\n`,
    timeoutMs: 50,
    ...deps,
  });
  return { fetchImpl, source };
}

describe("Docker 정리의 엔진 쪽", () => {
  it("네 경로를 토큰과 함께 부르고 결과에 토큰이 없다", async () => {
    const { fetchImpl, source } = engine((path, init) => {
      if (path === "/v1/docker-cleanup") return json(STATUS);
      if (path === "/v1/docker-cleanup/preview")
        return json({ enabled: true, images: [{ id: "sha256:2", size: 1000 }], image_bytes: 1000, skipped_in_use: 2, build_cache: { enabled: false, older_than_days: 14, total: "15.2GB", reclaimable: "12.3GB" } });
      if (path === "/v1/docker-cleanup/settings") {
        expect(init?.method).toBe("PUT");
        expect(JSON.parse(String(init?.body))).toEqual({ schedule: "daily", time: "03:00" });
        return json({ ...STATUS, settings: { ...STATUS.settings, schedule: "daily", time: "03:00" } });
      }
      if (path === "/v1/docker-cleanup/run") {
        expect(init?.method).toBe("POST");
        expect(init?.body).toBeUndefined();
        return json({ started: true, started_at: "2027-01-10T13:00:00+09:00" }, 202);
      }
      return json({ error: { code: "not_found", message: "no" } }, 404);
    });
    const status = await source.loadDockerCleanup();
    expect(status.data?.settings?.enabled).toBe(true);
    expect(status.data?.schedule?.installed).toBe(true);
    const preview = await source.previewDockerCleanup();
    expect(preview.data).toMatchObject({ image_bytes: 1000, skipped_in_use: 2 });
    const change = await source.setDockerCleanup({ schedule: "daily", time: "03:00" });
    expect(change).toMatchObject({ outcome: "changed", state: null });
    expect(change.status?.settings?.schedule).toBe("daily");
    const run = await source.runDockerCleanup();
    expect(run).toEqual({ outcome: "started", startedAt: "2027-01-10T13:00:00+09:00", code: null, message: null });
    for (const [, init] of fetchImpl.mock.calls) {
      expect((init?.headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    }
    expect(JSON.stringify([status, preview, change, run])).not.toContain(TOKEN);
  });

  it("설정이 깨진 상태는 200이고 settings가 null이다. 모양이 틀린 답은 bad_response다", async () => {
    expect(cleanupStatus({ ...STATUS, settings: null, settings_error: "unknown key" })?.settings).toBeNull();
    expect(cleanupStatus({ ...STATUS, settings: "x" })).toBeNull();
    expect(cleanupStatus({ ...STATUS, running: "no" })).toBeNull();
    expect(cleanupStatus({ ...STATUS, settings: { ...STATUS.settings, build_cache: null } })).toBeNull();
    const { source } = engine(() => json({ ...STATUS, running: null }));
    expect((await source.loadDockerCleanup()).failure?.code).toBe("bad_response");
    const changed = engine(() => json({ nope: true }));
    expect(await changed.source.setDockerCleanup({ enabled: true })).toMatchObject({ outcome: "unknown", code: "bad_response" });
  });

  it("설정 바꾸기는 6분을 넘게 기다리고, 미리 보기는 130초, 나머지는 짧게 기다린다", async () => {
    const limits: number[] = [];
    const realSetTimeout = globalThis.setTimeout;
    const spy = vi.spyOn(globalThis, "setTimeout").mockImplementation(((fn: () => void, ms?: number) => {
      limits.push(ms ?? 0);
      // 제한 시간만 적어 두고 실제로는 끝나지 않게 한다(요청이 먼저 끝난다).
      return realSetTimeout(fn, 1_000_000);
    }) as typeof setTimeout);
    try {
      const source = createEngineSource(ENV, { fetch: (async () => json(STATUS)) as unknown as typeof fetch, readFile: async () => TOKEN });
      await source.loadDockerCleanup();
      await source.previewDockerCleanup().catch(() => undefined);
      await source.setDockerCleanup({ enabled: false });
      await source.runDockerCleanup();
    } finally {
      spy.mockRestore();
    }
    const requestLimits = limits.filter((limit) => limit !== 2000);
    expect(requestLimits).toHaveLength(4);
    expect(requestLimits[0]).toBe(5000);
    expect(requestLimits[1]).toBe(130000);
    expect(requestLimits[2]).toBeGreaterThanOrEqual(360000);
    expect(requestLimits[3]).toBe(5000);
  });

  it("설정 바꾸기의 실패는 state의 enabled(참·거짓·null)를 읽고, 틀린 state는 null이다", async () => {
    for (const enabled of [true, false, null]) {
      const { source } = engine(() =>
        json({ error: { code: "schedule_failed", message: "cleanup that was on is now off", state: { outcome: "left_on", enabled, schedule_installed: true } } }, 502),
      );
      const change = await source.setDockerCleanup({ enabled: true });
      expect(change).toMatchObject({ outcome: "refused", code: "schedule_failed", state: { outcome: "left_on", enabled, schedule_installed: true } });
    }
    expect(cleanupState({ error: { code: "x", state: { outcome: "turned_off", enabled: "no" } } })).toBeNull();
    expect(cleanupState({ error: { code: "x", state: { outcome: "turned_off" } } })).toBeNull();
    expect(cleanupState({ error: { code: "x" } })).toBeNull();
    expect(cleanupState({ error: { code: "x", state: { outcome: 5, enabled: false } } })).toEqual({ outcome: null, enabled: false, schedule_installed: null });
    const plain = engine(() => json({ error: { code: "cleanup_busy", message: "busy" } }, 409));
    expect(await plain.source.setDockerCleanup({ enabled: true })).toMatchObject({ outcome: "refused", code: "cleanup_busy", state: null });
    const html = engine(() => new Response("bad gateway", { status: 502 }));
    expect((await html.source.setDockerCleanup({ enabled: true })).outcome).toBe("unknown");
  });

  it("보낸 뒤 시간 초과와 끊김은 모름, 보내기 전 실패와 토큰 거절은 거부다", async () => {
    const slow = engine(() => new Promise<Response>(() => undefined), { cleanupSettingsTimeoutMs: 20 });
    const timedOut = await slow.source.setDockerCleanup({ enabled: false });
    expect(timedOut).toMatchObject({ outcome: "unknown", code: "timeout" });
    expect(timedOut.message).not.toContain("5초");
    const dropped = engine(() => {
      throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNRESET" } });
    });
    expect((await dropped.source.setDockerCleanup({ enabled: false })).outcome).toBe("unknown");
    expect((await dropped.source.runDockerCleanup()).outcome).toBe("unknown");
    const refused = engine(() => {
      throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
    });
    expect(await refused.source.setDockerCleanup({ enabled: false })).toMatchObject({ outcome: "refused", code: "unreachable" });
    expect((await refused.source.loadDockerCleanup()).failure?.code).toBe("unreachable");
    const denied = engine(() => json({ error: { code: "unauthorized", message: "no" } }, 401));
    expect((await denied.source.runDockerCleanup()).outcome).toBe("refused");
  });

  it("지금 정리의 거부와 미리 보기의 docker 없음", async () => {
    const off = engine(() => json({ error: { code: "cleanup_disabled", message: "cleanup is off" } }, 409));
    expect(await off.source.runDockerCleanup()).toMatchObject({ outcome: "refused", code: "cleanup_disabled" });
    const nodocker = engine(() => json({ error: { code: "docker_unavailable", message: "docker is not running" } }, 503));
    expect((await nodocker.source.previewDockerCleanup()).failure).toEqual({ code: "docker_unavailable", message: "docker is not running" });
    const weird = engine(() => json({ started: false }, 202));
    expect((await weird.source.runDockerCleanup()).outcome).toBe("unknown");
  });
});

type Handler = (event: unknown, ...args: unknown[]) => Promise<unknown>;
const APP_URL = "file:///app/out/desktop/renderer/index.html";
const APP = { senderFrame: { url: APP_URL } };
const OTHER = { senderFrame: { url: "file:///home/user/Downloads/evil.html" } };

describe("registerDockerCleanupHandlers", () => {
  function register(source: unknown): Map<string, Handler> {
    const handlers = new Map<string, Handler>();
    registerDockerCleanupHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source as never, APP_URL);
    return handlers;
  }

  it("네 채널을 등록하고 앱의 화면이 아니면 거절한다", async () => {
    const source = {
      loadDockerCleanup: vi.fn(async () => ({ data: STATUS, failure: null })),
      previewDockerCleanup: vi.fn(),
      setDockerCleanup: vi.fn(),
      runDockerCleanup: vi.fn(),
    };
    const handlers = register(source);
    expect([...handlers.keys()].sort()).toEqual(Object.values(DOCKER_CLEANUP_CHANNELS).sort());
    expect(await handlers.get(DOCKER_CLEANUP_CHANNELS.load)?.(APP)).toEqual({ data: STATUS, failure: null });
    await expect(handlers.get(DOCKER_CLEANUP_CHANNELS.run)?.(OTHER)).rejects.toThrow("refused");
    await expect(handlers.get(DOCKER_CLEANUP_CHANNELS.set)?.(OTHER, { enabled: true })).rejects.toThrow("refused");
    expect(source.runDockerCleanup).not.toHaveBeenCalled();
    expect(source.setDockerCleanup).not.toHaveBeenCalled();
  });

  it("틀린 패치는 엔진을 부르지 않고 맞는 패치는 그대로 넘긴다", async () => {
    const source = { loadDockerCleanup: vi.fn(), previewDockerCleanup: vi.fn(), setDockerCleanup: vi.fn(async () => ({ outcome: "changed" })), runDockerCleanup: vi.fn() };
    const handlers = register(source);
    const wrong = [
      null,
      "enabled",
      [],
      { enabled: "true" },
      { unknown: 1 },
      { time: 330 },
      { schedule: "x".repeat(21) },
      { build_cache: true },
      { build_cache: { enabled: 1 } },
      { build_cache: { older_than_days: 1.5 } },
      { build_cache: { older_than_days: -1 } },
      { build_cache: { other: true } },
    ];
    for (const patch of wrong) {
      expect(isCleanupPatch(patch)).toBe(false);
      expect(await handlers.get(DOCKER_CLEANUP_CHANNELS.set)?.(APP, patch)).toMatchObject({ outcome: "refused", code: "bad_request" });
    }
    expect(source.setDockerCleanup).not.toHaveBeenCalled();
    const good = { enabled: false, schedule: "weekly", weekday: "sun", time: "04:30", build_cache: { enabled: false, older_than_days: 14 } };
    expect(isCleanupPatch(good)).toBe(true);
    await handlers.get(DOCKER_CLEANUP_CHANNELS.set)?.(APP, good);
    expect(source.setDockerCleanup).toHaveBeenCalledWith(good);
  });

  it("예외를 읽기는 bad_response, 바꾸기와 정리는 모름으로 바꾼다", async () => {
    const boom = vi.fn(async () => {
      throw new Error("secret detail");
    });
    const handlers = register({ loadDockerCleanup: boom, previewDockerCleanup: boom, setDockerCleanup: boom, runDockerCleanup: boom });
    expect(await handlers.get(DOCKER_CLEANUP_CHANNELS.load)?.(APP)).toMatchObject({ data: null, failure: { code: "bad_response" } });
    expect(await handlers.get(DOCKER_CLEANUP_CHANNELS.preview)?.(APP)).toMatchObject({ data: null, failure: { code: "bad_response" } });
    expect(await handlers.get(DOCKER_CLEANUP_CHANNELS.set)?.(APP, { enabled: true })).toMatchObject({ outcome: "unknown" });
    const run = await handlers.get(DOCKER_CLEANUP_CHANNELS.run)?.(APP);
    expect(run).toMatchObject({ outcome: "unknown" });
    expect(JSON.stringify(run)).not.toContain("secret detail");
  });
});
