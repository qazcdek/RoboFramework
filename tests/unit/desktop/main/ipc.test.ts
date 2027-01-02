// IPC 채널 등록과 preload가 내놓는 함수를 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";

import { describe, expect, it, vi } from "vitest";

import {
  AGENT_CHANNELS,
  AUTO_TRADING_CHANNELS,
  AUTH_CHANNELS,
  CHANNELS,
  DOCKER_CLEANUP_CHANNELS,
  FILL_COMPARE_CHANNELS,
  KEY_CHANNELS,
  KEY_NAMES,
  LAUNCH_CHANNELS,
  MODEL_CHANNELS,
} from "../../../../src/desktop/main/contract";
import type { AuthSource, DashboardSource, KeySource } from "../../../../src/desktop/main/contract";
import {
  isAppPage,
  registerAuthHandlers,
  registerAutoTradingHandlers,
  registerDashboardHandlers,
  registerKeyHandlers,
  registerLaunchHandlers,
  registerModelHandlers,
} from "../../../../src/desktop/main/ipc";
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
  it("계좌와 안전 채널을 등록하고 앱 화면의 요청에 자료를 준다", async () => {
    const handlers = register(createSampleSource());
    expect([...handlers.keys()].sort()).toEqual(Object.values(CHANNELS).sort());
    const result = (await handlers.get(CHANNELS.load)?.(APP)) as { source: string };
    expect(result.source).toBe("sample");
  });

  it("앱 밖에서 보낸 요청은 거절한다", async () => {
    const handlers = register(createSampleSource());
    await expect(handlers.get(CHANNELS.load)?.(OTHER)).rejects.toThrow("refused");
    await expect(handlers.get(CHANNELS.stop)?.(OTHER, "x")).rejects.toThrow("refused");
  });

  it("계좌는 고정된 이름만 전달하고 새 조회도 앱 페이지에만 허용한다", async () => {
    const source = createSampleSource();
    const loadDashboard = vi.fn(source.loadDashboard);
    const handlers = register({ ...source, loadDashboard });
    await handlers.get(CHANNELS.load)?.(APP, "live");
    expect(loadDashboard).toHaveBeenCalledExactlyOnceWith("live");
    await expect(handlers.get(CHANNELS.load)?.(APP, "live/../paper")).resolves.toMatchObject({ data: null });
    expect(loadDashboard).toHaveBeenCalledTimes(1);
    for (const name of [CHANNELS.accounts, CHANNELS.today, CHANNELS.reach]) {
      await expect(handlers.get(name)?.(OTHER)).rejects.toThrow("refused");
    }
  });

  it("정지 상태만 읽는 채널은 앱 페이지와 유효한 계좌만 받는다", async () => {
    const loadAccountHalted = vi.fn(async () => false);
    const handlers = register({ ...createSampleSource(), loadAccountHalted });
    const read = handlers.get(CHANNELS.accountHalted)!;
    await expect(read(OTHER, "live")).rejects.toThrow("refused");
    await expect(read(APP, "live/../paper")).rejects.toThrow("refused");
    expect(loadAccountHalted).not.toHaveBeenCalled();
    await expect(read(APP, "live")).resolves.toBe(false);
    expect(loadAccountHalted).toHaveBeenCalledExactlyOnceWith("live");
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

describe("입출금 기록 채널", () => {
  const recorded = { outcome: "recorded", account: "paper", amount: "1000", note: "", recordedAt: null, code: null, message: null } as const;

  it("앱 화면에서 맞는 계좌, 금액, 메모만 엔진에 넘긴다", async () => {
    const recordTransfer = vi.fn(async () => recorded);
    const handlers = register({ ...createSampleSource(), recordTransfer });
    const send = handlers.get(CHANNELS.transfer)!;
    await expect(send(OTHER, "paper", "1000", "")).rejects.toThrow("refused");
    const bad: unknown[][] = [
      ["live/../paper", "1000", ""],
      ["paper", 1000, ""],
      ["paper", "0", ""],
      ["paper", "1,000", ""],
      ["paper", "10.5", ""],
      ["paper", "+1000", ""],
      ["paper", "1".repeat(16), ""],
      ["paper", "1000", "줄\n바꿈"],
      ["paper", "1000", "가".repeat(201)],
      ["paper", "1000", " 앞 빈칸"],
      ["paper", "1000", "[자동보정] 흉내"],
      ["paper", "1000", null],
      ["paper", "1000", "", "a\nb"],
      ["paper", "1000", "", "a".repeat(65)],
    ];
    for (const args of bad) {
      await expect(send(APP, ...args)).resolves.toMatchObject({ outcome: "refused", code: "bad_request" });
    }
    expect(recordTransfer).not.toHaveBeenCalled();
    await expect(send(APP, "live", "-500000", "출금", "fixture-1")).resolves.toEqual(recorded);
    expect(recordTransfer).toHaveBeenCalledExactlyOnceWith("live", "-500000", "출금", "fixture-1");
  });

  it("기록 함수가 없는 연결은 보내지 않고, 예외는 모름으로 바꾸며 예외 글을 넘기지 않는다", async () => {
    const legacy = register({ loadDashboard: vi.fn(), stopTrading: vi.fn() } as never);
    await expect(legacy.get(CHANNELS.transfer)!(APP, "paper", "1000", "")).resolves.toMatchObject({ outcome: "refused", code: "not_found" });
    const handlers = register({
      ...createSampleSource(),
      recordTransfer: vi.fn(async () => {
        throw new Error("secret-token-in-error");
      }),
    });
    const result = await handlers.get(CHANNELS.transfer)!(APP, "paper", "1000", "");
    expect(result).toMatchObject({ outcome: "unknown", account: "paper", amount: "1000" });
    expect(JSON.stringify(result)).not.toContain("secret-token");
  });
});

describe("preload", () => {
  const preload = readFileSync(resolve(process.cwd(), "src/desktop/main/preload.cts"), "utf8");
  const [source, installed] = preload.split('if (process.argv.includes("--roboframework-installed")) {');

  it("화면에 허용한 40개 함수를 정해진 채널 이름으로 내놓고 토큰을 다루지 않는다", () => {
    expect(source).toContain('exposeInMainWorld("roboframework"');
    expect(source).toContain(`invoke("${CHANNELS.load}", account)`);
    expect(source).toContain(`invoke("${CHANNELS.accounts}")`);
    expect(source).toContain(`invoke("${CHANNELS.accountHalted}", account)`);
    expect(source).toContain(`invoke("${CHANNELS.today}")`);
    expect(source).toContain(`invoke("${CHANNELS.reach}", notBefore)`);
    expect(source).toContain(`invoke("${CHANNELS.stop}", reason)`);
    expect(source).toContain(`invoke("${CHANNELS.transfer}", account, amount, note, requestId)`);
    expect(source).toContain(`invoke("${AUTH_CHANNELS.session}")`);
    expect(source).toContain(`invoke("${AUTH_CHANNELS.signIn}", email, password)`);
    expect(source).toContain(`invoke("${AUTH_CHANNELS.signUp}", email, password)`);
    expect(source).toContain(`invoke("${AUTH_CHANNELS.signOut}")`);
    expect(source).toContain(`invoke("${KEY_CHANNELS.list}")`);
    expect(source).toContain(`invoke("${KEY_CHANNELS.set}", name, value)`);
    expect(source).toContain(`invoke("${KEY_CHANNELS.delete}", name)`);
    expect(source).toContain(`invoke("${MODEL_CHANNELS.current}")`);
    expect(source).toContain(`invoke("${MODEL_CHANNELS.candidates}")`);
    expect(source).toContain(`invoke("${MODEL_CHANNELS.list}", kind)`);
    expect(source).toContain(`invoke("${MODEL_CHANNELS.show}", kind, number)`);
    expect(source).toContain(`invoke("${MODEL_CHANNELS.list}", "portfolio")`);
    expect(source).toContain(`invoke("${MODEL_CHANNELS.show}", "portfolio", id)`);
    for (const channel of Object.values(LAUNCH_CHANNELS)) {
      // 시작 화면의 채널은 인자를 넘기지 않는다.
      expect(source).toContain(`invoke("${channel}")`);
    }
    expect(source).toContain(`invoke("${AUTO_TRADING_CHANNELS.load}", account)`);
    expect(source).toContain(`invoke("${AUTO_TRADING_CHANNELS.set}", enabled, reason)`);
    expect(source).toContain(`invoke("${DOCKER_CLEANUP_CHANNELS.load}")`);
    expect(source).toContain(`invoke("${DOCKER_CLEANUP_CHANNELS.preview}")`);
    expect(source).toContain(`invoke("${DOCKER_CLEANUP_CHANNELS.set}", patch)`);
    expect(source).toContain(`invoke("${DOCKER_CLEANUP_CHANNELS.run}")`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.status}")`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.scoreboard}")`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.cards}", status)`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.card}", cardId)`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.decide}", cardId, choice, note)`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.stop}")`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.resume}")`);
    expect(source).toContain(`invoke("${AGENT_CHANNELS.openLink}", url)`);
    expect(source).toContain(`invoke("${FILL_COMPARE_CHANNELS.day}", day, account)`);
    expect(source).toContain(`invoke("${FILL_COMPARE_CHANNELS.month}", month, account)`);
    expect(source.match(/invoke\(/g)).toHaveLength(40);
    // 비밀번호를 콘솔이나 저장소에 두지 않는다.
    expect(source).not.toMatch(/console|localStorage|sessionStorage/);
    const code = source.split("\n").filter((line) => !line.trim().startsWith("//")).join("\n");
    expect(code).not.toMatch(/token|fs|process|require\("(?!electron)/i);
  });

  it("설치 앱에 파일 선택과 연결 상태 채널만 더 내놓는다", () => {
    expect(installed).toContain('exposeInMainWorld("roboframeworkInstalled"');
    for (const channel of ["status", "endpoint", "token", "reconnect", "folders", "release", "open-release"]) {
      expect(installed).toContain(`invoke("installed:${channel}"`);
    }
    expect(installed.match(/invoke\(/g)).toHaveLength(7);
    expect(installed).not.toMatch(/readFile|Authorization|console|localStorage|sessionStorage/);
  });
});

describe("registerAuthHandlers", () => {
  const PASSWORD = "pw-should-never-leak-1234";

  function registerAuth(source: AuthSource): Map<string, Handler> {
    const handlers = new Map<string, Handler>();
    registerAuthHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source, APP_URL);
    return handlers;
  }

  function fakeAuth(): AuthSource & Record<keyof AuthSource, ReturnType<typeof vi.fn>> {
    const ok = { ok: true, code: null, signedIn: true, needsConfirmation: false, email: "a***@example.com" };
    return {
      loadSession: vi.fn(async () => ({ session: null, failure: null })),
      signIn: vi.fn(async () => ok),
      signUp: vi.fn(async () => ok),
      signOut: vi.fn(async () => ({ ...ok, signedIn: false, email: null })),
    } as never;
  }

  it("네 채널을 등록하고 이메일과 비밀번호를 그대로 넘긴다", async () => {
    const auth = fakeAuth();
    const handlers = registerAuth(auth);
    expect([...handlers.keys()].sort()).toEqual(Object.values(AUTH_CHANNELS).sort());
    await handlers.get(AUTH_CHANNELS.signIn)?.(APP, "a@example.com", PASSWORD);
    expect(auth.signIn).toHaveBeenCalledExactlyOnceWith("a@example.com", PASSWORD);
    await handlers.get(AUTH_CHANNELS.signUp)?.(APP, "a@example.com", PASSWORD);
    expect(auth.signUp).toHaveBeenCalledOnce();
    await handlers.get(AUTH_CHANNELS.signOut)?.(APP);
    expect(auth.signOut).toHaveBeenCalledOnce();
    await handlers.get(AUTH_CHANNELS.session)?.(APP);
    expect(auth.loadSession).toHaveBeenCalledOnce();
  });

  it("앱 밖에서 보낸 요청은 거절한다", async () => {
    const auth = fakeAuth();
    const handlers = registerAuth(auth);
    for (const channel of Object.values(AUTH_CHANNELS)) {
      await expect(handlers.get(channel)?.(OTHER_FILE, "a@example.com", PASSWORD)).rejects.toThrow("refused");
    }
    expect(auth.signIn).not.toHaveBeenCalled();
  });

  it("글이 아니거나 비었거나 1000자를 넘으면 엔진을 부르지 않고 bad_request다", async () => {
    const auth = fakeAuth();
    const handlers = registerAuth(auth);
    for (const [email, password] of [
      [1, PASSWORD],
      ["a@example.com", ""],
      ["a@example.com", "x".repeat(1001)],
      [undefined, undefined],
    ]) {
      const result = await handlers.get(AUTH_CHANNELS.signIn)?.(APP, email, password);
      expect(result).toMatchObject({ ok: false, code: "bad_request" });
      expect(JSON.stringify(result)).not.toContain(PASSWORD);
    }
    expect(auth.signIn).not.toHaveBeenCalled();
  });

  it("예외는 비밀번호 없이 실패로 바꾼다", async () => {
    const auth = fakeAuth();
    auth.signIn.mockRejectedValueOnce(new Error(`boom ${PASSWORD}`));
    auth.loadSession.mockRejectedValueOnce(new Error("boom"));
    const handlers = registerAuth(auth);
    const result = await handlers.get(AUTH_CHANNELS.signIn)?.(APP, "a@example.com", PASSWORD);
    expect(result).toMatchObject({ ok: false, code: "bad_response" });
    expect(JSON.stringify(result)).not.toContain(PASSWORD);
    expect(await handlers.get(AUTH_CHANNELS.session)?.(APP)).toMatchObject({ session: null, failure: { kind: "bad_response" } });
  });
});

describe("isAppPage와 설치 경로의 특수 글자", () => {
  it.each(["/home/u/my~apps/app", "/opt/[beta]/app", "/opt/a^b/app", "/opt/a|b/app", "/opt/한글 폴더/app", "/opt/100%/app"])(
    "%s에 설치해도 앱 자신의 화면을 받는다",
    (root) => {
      const appUrl = pathToFileURL(`${root}/out/desktop/renderer/index.html`).href;
      // Chromium이 이스케이프하지 않고 두는 글자를 그대로 둔 주소도 같은 파일로 본다.
      const raw = `file://${root.replace(/ /g, "%20").replace(/%(?!20)/g, "%25").replace(/한글/g, encodeURIComponent("한글"))}/out/desktop/renderer/index.html`;
      expect(isAppPage(appUrl, appUrl)).toBe(true);
      expect(isAppPage(raw, appUrl)).toBe(true);
      expect(isAppPage(`${appUrl}?sample=1#x`, appUrl)).toBe(true);
      expect(isAppPage(pathToFileURL(`${root}/out/desktop/renderer/other.html`).href, appUrl)).toBe(false);
    },
  );

  it("특수 글자 경로에 설치해도 IPC를 받는다", async () => {
    const appUrl = pathToFileURL("/opt/[beta]~x/out/desktop/renderer/index.html").href;
    const source = { loadDashboard: vi.fn(async () => ({ source: "sample", fetchedAt: "", data: null, failure: null })), stopTrading: vi.fn() };
    const handlers = new Map<string, Handler>();
    registerDashboardHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source as never, appUrl);
    await handlers.get(CHANNELS.load)?.({ senderFrame: { url: "file:///opt/[beta]~x/out/desktop/renderer/index.html" } });
    expect(source.loadDashboard).toHaveBeenCalledOnce();
  });
});

describe("registerKeyHandlers", () => {
  const VALUE = "key-value-should-never-leak-9876";

  function registerKeys(source: KeySource): Map<string, Handler> {
    const handlers = new Map<string, Handler>();
    registerKeyHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source, APP_URL);
    return handlers;
  }

  function fakeKeys() {
    const ok = { ok: true, code: null, name: "GEMINI_API_KEY", created: true, existed: null, updatedAt: null, reaches: [] };
    return {
      loadKeys: vi.fn(async () => ({ keys: null, failure: null })),
      setKey: vi.fn(async () => ok),
      deleteKey: vi.fn(async () => ok),
    };
  }

  it("세 채널을 등록하고 이름과 값을 그대로 넘긴다", async () => {
    const keys = fakeKeys();
    const handlers = registerKeys(keys as never);
    expect([...handlers.keys()].sort()).toEqual(Object.values(KEY_CHANNELS).sort());
    await handlers.get(KEY_CHANNELS.set)?.(APP, "GEMINI_API_KEY", VALUE);
    expect(keys.setKey).toHaveBeenCalledExactlyOnceWith("GEMINI_API_KEY", VALUE);
    await handlers.get(KEY_CHANNELS.delete)?.(APP, "GEMINI_API_KEY");
    expect(keys.deleteKey).toHaveBeenCalledExactlyOnceWith("GEMINI_API_KEY");
    await handlers.get(KEY_CHANNELS.list)?.(APP);
    expect(keys.loadKeys).toHaveBeenCalledOnce();
  });

  it("앱 밖에서 보낸 요청은 거절한다", async () => {
    const keys = fakeKeys();
    const handlers = registerKeys(keys as never);
    for (const channel of Object.values(KEY_CHANNELS)) {
      await expect(handlers.get(channel)?.(OTHER_FILE, "GEMINI_API_KEY", VALUE)).rejects.toThrow("refused");
    }
    expect(keys.setKey).not.toHaveBeenCalled();
  });

  it("받는 키 이름은 엔진의 이름 표(api/keys.py의 KEYS)와 같다", async () => {
    const source = readFileSync(resolve(process.cwd(), "src/roboframework/api/keys.py"), "utf-8");
    const table = source.slice(source.indexOf("KEYS: dict[str, KeySpec] = {"), source.indexOf("\n}\n", source.indexOf("KEYS: dict[str, KeySpec] = {")));
    const engine = [...table.matchAll(/^ {4}"([A-Z0-9_]+)": KeySpec\(/gm)].map((match) => match[1]);
    expect(engine.length).toBeGreaterThan(0);
    expect([...KEY_NAMES]).toEqual(engine);
    const keys = fakeKeys();
    const handlers = registerKeys(keys as never);
    for (const name of ["SUPABASE_EMAIL", "SUPABASE_PASSWORD"]) {
      await handlers.get(KEY_CHANNELS.set)?.(APP, name, "member@example.com");
    }
    expect(keys.setKey).toHaveBeenCalledTimes(2);
  });

  it("모르는 이름과 틀린 값은 엔진을 부르지 않는다", async () => {
    const keys = fakeKeys();
    const handlers = registerKeys(keys as never);
    expect(await handlers.get(KEY_CHANNELS.set)?.(APP, "AWS_SECRET", VALUE)).toMatchObject({ ok: false, code: "unknown_key" });
    expect(await handlers.get(KEY_CHANNELS.delete)?.(APP, 42)).toMatchObject({ ok: false, code: "unknown_key" });
    for (const value of ["", 5, "x".repeat(4097), undefined]) {
      const result = await handlers.get(KEY_CHANNELS.set)?.(APP, "GEMINI_API_KEY", value);
      expect(result).toMatchObject({ ok: false, code: "bad_value" });
    }
    expect(keys.setKey).not.toHaveBeenCalled();
    expect(keys.deleteKey).not.toHaveBeenCalled();
  });

  it("예외는 값 없이 실패로 바꾼다", async () => {
    const keys = fakeKeys();
    keys.setKey.mockRejectedValueOnce(new Error(`boom ${VALUE}`));
    keys.loadKeys.mockRejectedValueOnce(new Error("boom"));
    const handlers = registerKeys(keys as never);
    const result = await handlers.get(KEY_CHANNELS.set)?.(APP, "GEMINI_API_KEY", VALUE);
    expect(result).toMatchObject({ ok: false, code: "bad_response" });
    expect(JSON.stringify(result)).not.toContain(VALUE);
    expect(await handlers.get(KEY_CHANNELS.list)?.(APP)).toMatchObject({ keys: null, failure: { kind: "bad_response" } });
  });
});

describe("registerModelHandlers", () => {
  function registerModels(source: unknown): Map<string, Handler> {
    const handlers = new Map<string, Handler>();
    registerModelHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source as never, APP_URL);
    return handlers;
  }

  it("네 채널을 등록하고 앱 화면의 읽기만 넘긴다", async () => {
    const handlers = registerModels(createSampleSource());
    expect([...handlers.keys()].sort()).toEqual(Object.values(MODEL_CHANNELS).sort());
    const list = (await handlers.get(MODEL_CHANNELS.list)?.(APP, "prediction")) as { data: { kind: string } };
    expect(list.data.kind).toBe("prediction");
    const detail = (await handlers.get(MODEL_CHANNELS.show)?.(APP, "allocation", 3)) as { data: { number: number } };
    expect(detail.data.number).toBe(3);
    await expect(handlers.get(MODEL_CHANNELS.current)?.(OTHER)).rejects.toThrow("refused");
    await expect(handlers.get(MODEL_CHANNELS.candidates)?.(OTHER)).rejects.toThrow("refused");
    expect(await handlers.get(MODEL_CHANNELS.candidates)?.(APP)).toMatchObject({ data: { quarter: "2026Q4" }, failure: null });
  });

  it("틀린 종류나 번호는 보내지 않고 예외는 bad_response로 바꾼다", async () => {
    const source = {
      loadCurrentModels: vi.fn(async () => {
        throw new Error("boom");
      }),
      listAttempts: vi.fn(),
      showAttempt: vi.fn(),
      listPortfolios: vi.fn(async () => ({ data: { kind: "portfolio" }, failure: null })),
      showPortfolio: vi.fn(async (id: string) => ({ data: { id }, failure: null })),
    };
    const handlers = registerModels(source);
    for (const args of [["live"], [{}]]) {
      expect(await handlers.get(MODEL_CHANNELS.list)?.(APP, ...args)).toMatchObject({ failure: { code: "bad_request" } });
    }
    for (const args of [["prediction", 0], ["prediction", 1.5], ["prediction", "3"], ["x", 3]]) {
      expect(await handlers.get(MODEL_CHANNELS.show)?.(APP, ...args)).toMatchObject({ failure: { code: "bad_request" } });
    }
    expect(source.listAttempts).not.toHaveBeenCalled();
    expect(source.showAttempt).not.toHaveBeenCalled();
    for (const id of [3, "a".repeat(63), "A".repeat(64), `${"a".repeat(64)}\n`]) {
      expect(await handlers.get(MODEL_CHANNELS.show)?.(APP, "portfolio", id)).toMatchObject({ failure: { code: "bad_request" } });
    }
    expect(source.showPortfolio).not.toHaveBeenCalled();
    await expect(handlers.get(MODEL_CHANNELS.list)?.(OTHER, "portfolio")).rejects.toThrow("refused");
    expect(await handlers.get(MODEL_CHANNELS.list)?.(APP, "portfolio")).toMatchObject({ data: { kind: "portfolio" } });
    const id = "b".repeat(64);
    expect(await handlers.get(MODEL_CHANNELS.show)?.(APP, "portfolio", id)).toMatchObject({ data: { id } });
    expect(source.showPortfolio).toHaveBeenCalledExactlyOnceWith(id);
    expect(await handlers.get(MODEL_CHANNELS.current)?.(APP)).toMatchObject({ data: null, failure: { code: "bad_response" } });
  });
});

describe("registerLaunchHandlers", () => {
  function registerLaunch(source: unknown): Map<string, Handler> {
    const handlers = new Map<string, Handler>();
    registerLaunchHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source as never, APP_URL);
    return handlers;
  }

  it("네 채널을 등록하고 화면이 보낸 인자는 넘기지 않는다", async () => {
    const source = createSampleSource();
    const spies = {
      engineStatus: vi.fn(source.engineStatus),
      startEngine: vi.fn(source.startEngine),
      recheckEngine: vi.fn(source.recheckEngine),
      checkSetup: vi.fn(source.checkSetup),
    };
    const handlers = registerLaunch(spies);
    expect([...handlers.keys()].sort()).toEqual(Object.values(LAUNCH_CHANNELS).sort());
    const evil = ["rm -rf /", { command: "sh", args: ["-c", "x"] }];
    await handlers.get(LAUNCH_CHANNELS.start)?.(APP, ...evil);
    await handlers.get(LAUNCH_CHANNELS.setup)?.(APP, ...evil);
    await handlers.get(LAUNCH_CHANNELS.recheck)?.(APP, ...evil);
    await handlers.get(LAUNCH_CHANNELS.status)?.(APP, ...evil);
    for (const spy of Object.values(spies)) {
      expect(spy).toHaveBeenCalledExactlyOnceWith();
    }
    await expect(handlers.get(LAUNCH_CHANNELS.start)?.(OTHER)).rejects.toThrow("refused");
    expect(spies.startEngine).toHaveBeenCalledOnce();
  });

  it("예외는 failed와 bad_response로 바꾼다", async () => {
    const boom = async () => {
      throw new Error("boom");
    };
    const handlers = registerLaunch({ engineStatus: boom, startEngine: boom, recheckEngine: boom, checkSetup: boom });
    expect(await handlers.get(LAUNCH_CHANNELS.status)?.(APP)).toMatchObject({ phase: "failed" });
    expect(await handlers.get(LAUNCH_CHANNELS.recheck)?.(APP)).toMatchObject({ phase: "failed" });
    expect(await handlers.get(LAUNCH_CHANNELS.setup)?.(APP)).toMatchObject({ report: null, failure: { code: "bad_response" } });
  });
});

describe("registerAutoTradingHandlers", () => {
  function registerAuto(source: unknown): Map<string, Handler> {
    const handlers = new Map<string, Handler>();
    registerAutoTradingHandlers({ handle: (channel: string, handler: Handler) => handlers.set(channel, handler) } as never, source as never, APP_URL);
    return handlers;
  }
  const ON = { enabled: true, changed_at: null, changed_by: null, reason: null, problem: null };

  it("두 채널을 등록하고 앱의 화면이 아니면 거절한다", async () => {
    const source = { loadAutoTrading: vi.fn(async () => ({ state: ON, failure: null })), setAutoTrading: vi.fn() };
    const handlers = registerAuto(source);
    expect([...handlers.keys()].sort()).toEqual(Object.values(AUTO_TRADING_CHANNELS).sort());
    expect(await handlers.get(AUTO_TRADING_CHANNELS.load)?.(APP)).toEqual({ state: ON, failure: null });
    await expect(handlers.get(AUTO_TRADING_CHANNELS.set)?.(OTHER_FILE, false, "")).rejects.toThrow("refused");
    expect(source.setAutoTrading).not.toHaveBeenCalled();
  });

  it("켜기·끄기가 참·거짓이 아니거나 까닭이 200자를 넘으면 엔진을 부르지 않는다", async () => {
    const source = { loadAutoTrading: vi.fn(), setAutoTrading: vi.fn() };
    const handlers = registerAuto(source);
    for (const args of [["yes", ""], [1, ""], [true, 5], [false, "x".repeat(201)], [undefined, undefined]]) {
      expect(await handlers.get(AUTO_TRADING_CHANNELS.set)?.(APP, ...args)).toMatchObject({ outcome: "refused", code: "bad_request" });
    }
    expect(source.setAutoTrading).not.toHaveBeenCalled();
  });

  it("예외는 읽기는 bad_response, 바꾸기는 모름으로 바꾼다", async () => {
    const source = {
      loadAutoTrading: vi.fn(async () => {
        throw new Error("secret-ish detail");
      }),
      setAutoTrading: vi.fn(async () => {
        throw new Error("secret-ish detail");
      }),
    };
    const handlers = registerAuto(source);
    expect(await handlers.get(AUTO_TRADING_CHANNELS.load)?.(APP)).toMatchObject({ state: null, failure: { code: "bad_response" } });
    const change = await handlers.get(AUTO_TRADING_CHANNELS.set)?.(APP, false, "쉰다");
    expect(change).toMatchObject({ outcome: "unknown" });
    expect(JSON.stringify(change)).not.toContain("secret-ish");
    expect(source.setAutoTrading).toHaveBeenCalledWith(false, "쉰다");
  });
});
