// 진짜 Electron을 화면 없이 띄워 끝에서 끝까지 본다(M4-T1). 사용자의 화면에 창을 띄우지 않고(DISPLAY를 지우고
// headless), 샌드박스 도우미의 권한이 없는 컴퓨터에서도 돌도록 시험에서만 --no-sandbox를 준다.
// 임시 폴더와 가짜 값만 쓴다. 실제 계좌, 증권사, Gemini, 텔레그램, private/, .env는 쓰지 않는다.
// `npm test`와 따로 `npm run test:e2e`(빌드한 뒤)로 부른다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

import { afterEach, describe, expect, it } from "vitest";

const ROOT = resolve(process.cwd());
const ELECTRON = createRequire(join(ROOT, "package.json"))("electron") as string;
const PYTHON = process.env.ROBOFRAMEWORK_LIVE_PYTHON ?? (existsSync(join(ROOT, ".venv/bin/python")) ? join(ROOT, ".venv/bin/python") : "python3");
const CARD_ID = "c-1234567890abcdef";

// preload가 내놓기로 정한 함수(Desktop.md 4.5). 이 밖의 것이 보이면 안 된다.
const BRIDGE = [
  "loadDashboard",
  "stopTrading",
  "loadSession",
  "signIn",
  "signUp",
  "signOut",
  "loadKeys",
  "setKey",
  "deleteKey",
  "loadCurrentModels",
  "listAttempts",
  "showAttempt",
  "engineStatus",
  "startEngine",
  "recheckEngine",
  "checkSetup",
  "loadAutoTrading",
  "setAutoTrading",
  "loadDockerCleanup",
  "previewDockerCleanup",
  "setDockerCleanup",
  "runDockerCleanup",
  "loadAgentStatus",
  "listAgentCards",
  "showAgentCard",
  "decideAgentCard",
  "stopAgents",
  "resumeAgents",
  "openAgentLink",
  "loadFillDay",
  "loadFillMonth",
];

function sleep(ms: number): Promise<void> {
  return new Promise((done) => setTimeout(done, ms));
}

async function until<T>(read: () => T | Promise<T>, ms: number, what: string): Promise<NonNullable<T>> {
  const end = Date.now() + ms;
  for (;;) {
    const value = await read();
    if (value !== null && value !== undefined && value !== false) {
      return value as NonNullable<T>;
    }
    if (Date.now() > end) {
      throw new Error(`시간 안에 되지 않았다: ${what}`);
    }
    await sleep(150);
  }
}

function freePort(): Promise<number> {
  return new Promise((done, fail) => {
    const server = createServer();
    server.once("error", fail);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address !== null ? address.port : 0;
      server.close(() => done(port));
    });
  });
}

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

// Chrome DevTools Protocol의 한 페이지. 화면의 예외와 console.error를 모은다.
class Page {
  private next = 1;
  private readonly waiting = new Map<number, { done: (value: unknown) => void; fail: (error: Error) => void }>();
  readonly errors: string[] = [];

  private constructor(private readonly socket: WebSocket) {
    socket.addEventListener("message", (event) => {
      const message = JSON.parse(String(event.data)) as {
        id?: number;
        result?: unknown;
        error?: { message: string };
        method?: string;
        params?: Record<string, unknown>;
      };
      if (message.id !== undefined) {
        const pending = this.waiting.get(message.id);
        this.waiting.delete(message.id);
        if (message.error) {
          pending?.fail(new Error(message.error.message));
        } else {
          pending?.done(message.result);
        }
        return;
      }
      if (message.method === "Runtime.exceptionThrown") {
        const details = message.params?.exceptionDetails as { text?: string; exception?: { description?: string } } | undefined;
        this.errors.push(`예외: ${details?.exception?.description ?? details?.text ?? "?"}`);
      }
      if (message.method === "Runtime.consoleAPICalled" && message.params?.type === "error") {
        const args = (message.params.args as Array<{ value?: unknown; description?: string }>) ?? [];
        this.errors.push(`console.error: ${args.map((arg) => String(arg.value ?? arg.description ?? "")).join(" ")}`);
      }
    });
  }

  static async open(url: string): Promise<Page> {
    const socket = new WebSocket(url);
    await new Promise<void>((done, fail) => {
      socket.addEventListener("open", () => done(), { once: true });
      socket.addEventListener("error", () => fail(new Error("DevTools에 닿지 못했다")), { once: true });
    });
    const page = new Page(socket);
    await page.send("Runtime.enable");
    return page;
  }

  send(method: string, params: Record<string, unknown> = {}): Promise<unknown> {
    const id = this.next++;
    this.socket.send(JSON.stringify({ id, method, params }));
    return new Promise((done, fail) => this.waiting.set(id, { done, fail }));
  }

  async eval<T>(expression: string): Promise<T> {
    const result = (await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true })) as {
      result: { value?: T };
      exceptionDetails?: { text?: string; exception?: { description?: string } };
    };
    if (result.exceptionDetails) {
      throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text ?? "evaluate failed");
    }
    return result.result.value as T;
  }

  close(): void {
    this.socket.close();
  }
}

interface Running {
  dir: string;
  app: ChildProcess;
  page: Page | null;
  enginePidFile: string | null;
}

let running: Running | null = null;
// 띄우기 전에 실패해도 지울 임시 폴더.
const made: string[] = [];

// 시험이 띄운 Electron과 엔진만 그 번호로 끄고 임시 폴더를 지운다.
async function cleanUp(): Promise<void> {
  const current = running;
  running = null;
  if (current === null) {
    for (const dir of made.splice(0)) {
      rmSync(dir, { recursive: true, force: true });
    }
    return;
  }
  current.page?.close();
  const pid = current.app.pid;
  if (pid !== undefined && current.app.exitCode === null && current.app.signalCode === null) {
    current.app.kill("SIGTERM");
    await until(() => current.app.exitCode !== null || current.app.signalCode !== null, 10000, "앱 끝남").catch(() => current.app.kill("SIGKILL"));
  }
  if (current.enginePidFile !== null && existsSync(current.enginePidFile)) {
    const enginePid = Number(readFileSync(current.enginePidFile, "utf8").trim());
    if (Number.isInteger(enginePid) && enginePid > 0 && alive(enginePid)) {
      process.kill(enginePid, "SIGTERM");
      await until(() => !alive(enginePid), 10000, "엔진 끝남").catch(() => process.kill(enginePid, "SIGKILL"));
    }
  }
  for (const dir of made.splice(0)) {
    rmSync(dir, { recursive: true, force: true });
  }
}

afterEach(cleanUp);

function baseEnv(dir: string): Record<string, string> {
  // 사용자의 화면(DISPLAY, WAYLAND_DISPLAY)과 실제 폴더를 넘기지 않는다.
  return {
    PATH: process.env.PATH ?? "/usr/bin:/bin",
    HOME: join(dir, "home"),
    XDG_CONFIG_HOME: join(dir, "config"),
    XDG_DATA_HOME: join(dir, "data"),
    XDG_RUNTIME_DIR: join(dir, "runtime"),
    LANG: "C.UTF-8",
    ROBOFRAMEWORK_TRADING_DIR: join(dir, "account"),
    ROBOFRAMEWORK_JOURNAL_DIR: join(dir, "journal"),
    ROBOFRAMEWORK_TARGETS_DIR: join(dir, "targets"),
    ROBOFRAMEWORK_SUPABASE_SESSION: join(dir, "account", "session.json"),
  };
}

function tempDir(): string {
  const dir = mkdtempSync(join(tmpdir(), "rf-desktop-e2e-"));
  made.push(dir);
  for (const name of ["home", "config", "data", "runtime", "account", "journal", "targets", "agents", "bin", "profile"]) {
    mkdirSync(join(dir, name), { mode: 0o700 });
  }
  return dir;
}

// 앱을 화면 없이 띄우고 앱 페이지의 DevTools에 붙는다.
async function launchApp(dir: string, env: Record<string, string>, extra: string[], enginePidFile: string | null): Promise<Running> {
  const profile = join(dir, "profile");
  const app = spawn(
    ELECTRON,
    ["--no-sandbox", "--ozone-platform=headless", "--disable-gpu", "--remote-debugging-port=0", `--user-data-dir=${profile}`, ".", ...extra],
    { cwd: ROOT, env, stdio: ["ignore", "ignore", "pipe"] },
  );
  let stderr = "";
  app.stderr?.on("data", (chunk: Buffer) => {
    stderr = (stderr + chunk.toString()).slice(-4000);
  });
  running = { dir, app, page: null, enginePidFile };
  const portFile = join(profile, "DevToolsActivePort");
  const port = await until(
    () => {
      if (app.exitCode !== null || app.signalCode !== null) {
        throw new Error(`Electron이 바로 끝났다: ${stderr}`);
      }
      return existsSync(portFile) ? Number(readFileSync(portFile, "utf8").split("\n")[0]) || null : null;
    },
    30000,
    "DevTools 번호",
  );
  const target = await until(
    async () => {
      const list = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()) as Array<{
        type: string;
        url: string;
        title: string;
        webSocketDebuggerUrl: string;
      }>;
      return list.find((item) => item.type === "page" && item.url.endsWith("/out/desktop/renderer/index.html")) ?? null;
    },
    30000,
    "앱 페이지",
  );
  running.page = await Page.open(target.webSocketDebuggerUrl);
  await until(() => running?.page?.eval<boolean>("document.readyState === 'complete' && !!document.querySelector('[data-test=menu]')"), 30000, "메뉴");
  return running;
}

async function click(page: Page, test: string): Promise<void> {
  await until(() => page.eval<boolean>(`!!document.querySelector('[data-test="${test}"]')`), 15000, test);
  await page.eval<void>(`document.querySelector('[data-test="${test}"]').click()`);
}

describe("진짜 Electron", () => {
  it("예시 자료로 창이 뜨고, 메뉴마다 오류 없이 그려지며, 다리는 정한 함수만 준다", async () => {
    const dir = tempDir();
    const { page } = await launchApp(dir, baseEnv(dir), ["--sample"], null);
    if (page === null) {
      throw new Error("페이지가 없다");
    }
    expect(await page.eval<string>("document.title")).toBe("RoboFramework");
    const keys = await page.eval<string[]>("Object.keys(window.roboframework).sort()");
    expect(keys).toEqual([...BRIDGE].sort());
    expect(await page.eval<boolean>("Object.values(window.roboframework).every((value) => typeof value === 'function')")).toBe(true);
    expect(await page.eval<string>("typeof window.require + ' ' + typeof window.process")).toBe("undefined undefined");
    const menus = await page.eval<string[]>("[...document.querySelectorAll('[data-test^=menu-]')].map((node) => node.dataset.test)");
    expect(menus).toEqual(["menu-account", "menu-auth", "menu-keys", "menu-models", "menu-fills", "menu-agents", "menu-cleanup", "menu-setup"]);
    for (const menu of menus) {
      await click(page, menu);
      await until(() => page.eval<boolean>(`document.querySelector('[data-test="${menu}"]').getAttribute('aria-current') === 'page'`), 5000, menu);
      await sleep(600);
      const text = await page.eval<string>("document.body.innerText");
      expect(text.length, menu).toBeGreaterThan(50);
      expect(await page.eval<boolean>("!!document.querySelector('[data-test=no-bridge]')"), menu).toBe(false);
    }
    expect(page.errors).toEqual([]);
  });

  it("임시 폴더와 가짜 키의 진짜 엔진을 찾아 시작하고, 상태를 보고, 카드를 결정하며, 앱을 닫으면 엔진도 끝난다", async () => {
    const dir = tempDir();
    const port = await freePort();
    const tokenFile = join(dir, "token");
    const pidFile = join(dir, "engine.pid");
    const agentsDir = join(dir, "agents");
    const shim = join(dir, "bin", "uv");
    // 시험 전용 uv: 앱의 엔진 명령만 임시 폴더의 엔진으로 바꾼다(저장소의 .env를 읽는 engine-api run을 돌리지 않는다).
    writeFileSync(
      shim,
      [
        "#!/bin/sh",
        "# 시험 전용(Desktop.md 7절). engine-api run만 받는다.",
        'case " $* " in',
        '  *" engine-api run "*) ;;',
        "  *) exit 64 ;;",
        "esac",
        'echo $$ > "$RF_E2E_PID"',
        'printf \'{"state":"ready","port":%s,"token_file":"%s"}\\n\' "$RF_E2E_PORT" "$RF_E2E_TOKEN"',
        'exec "$RF_E2E_PYTHON" -m roboframework.api --port "$RF_E2E_PORT" --token-file "$RF_E2E_TOKEN"',
        "",
      ].join("\n"),
    );
    chmodSync(shim, 0o700);
    const env = {
      ...baseEnv(dir),
      PATH: `${join(dir, "bin")}:${process.env.PATH ?? "/usr/bin:/bin"}`,
      ROBOFRAMEWORK_AGENTS_DIR: agentsDir,
      ROBOFRAMEWORK_ENGINE_URL: `http://127.0.0.1:${port}`,
      GEMINI_API_KEY: "fake-e2e-key-not-real",
      RF_E2E_PORT: String(port),
      RF_E2E_TOKEN: tokenFile,
      RF_E2E_PID: pidFile,
      RF_E2E_PYTHON: PYTHON,
    };
    // 임시 에이전트 폴더에 카드 하나를 넣는다.
    const card = spawnSync(
      PYTHON,
      [
        "-c",
        [
          "import datetime as dt, sys",
          "from pathlib import Path",
          "from roboframework.agents.paths import AgentPaths, prepare_folders",
          "from roboframework.agents.cards import CardStatus, CardStore, new_card_record",
          "paths = AgentPaths(Path(sys.argv[1]))",
          "prepare_folders(paths)",
          "now = dt.datetime.now(dt.UTC)",
          "CardStore(paths).create(new_card_record(sys.argv[2], CardStatus.READY, now, 'collect', {'title': '시험 카드'}))",
        ].join("\n"),
        agentsDir,
        CARD_ID,
      ],
      { cwd: ROOT, env: { ...baseEnv(dir), PYTHONPATH: join(ROOT, "src") }, encoding: "utf8" },
    );
    expect(card.status, card.stderr).toBe(0);

    const { page, app } = await launchApp(dir, env, [], pidFile);
    if (page === null) {
      throw new Error("페이지가 없다");
    }
    // 앱이 엔진을 찾아 시작한다.
    const phase = await until(
      async () => {
        const status = await page.eval<{ phase: string }>("window.roboframework.engineStatus()");
        return status.phase === "ready" ? status.phase : status.phase === "failed" ? Promise.reject(new Error(JSON.stringify(status))) : null;
      },
      60000,
      "엔진 ready",
    );
    expect(phase).toBe("ready");
    const enginePid = Number(readFileSync(pidFile, "utf8").trim());
    expect(alive(enginePid)).toBe(true);
    // 상태 보기: 계좌와 에이전트를 엔진에서 읽는다.
    const dashboard = await page.eval<{ failure: { kind?: string; code?: string } | null }>("window.roboframework.loadDashboard()");
    expect(dashboard.failure?.kind ?? null).not.toBe("unreachable");
    const agents = await until(
      async () => {
        const result = await page.eval<{ data: unknown; failure: unknown }>("window.roboframework.loadAgentStatus()");
        return result.data !== null ? result : null;
      },
      30000,
      "에이전트 상태",
    );
    expect(agents.failure).toBeNull();
    // 전략 카드 화면에서 카드를 열어 보류를 누른다.
    await click(page, "menu-agents");
    await click(page, `agents-row-${CARD_ID}`);
    await until(() => page.eval<boolean>("!!document.querySelector('[data-test=agents-journal-title]')"), 15000, "카드 일지");
    await click(page, "agents-hold");
    const result = await until(() => page.eval<string | null>("document.querySelector('[data-test=agents-result]')?.textContent ?? null"), 15000, "결과 줄");
    expect(result).toContain("보류했다");
    const journal = await page.eval<{ data: { decision?: { choice?: string } | null } | null }>(`window.roboframework.showAgentCard("${CARD_ID}")`);
    expect(journal.data?.decision?.choice).toBe("hold");
    // 체결 견줌: 시험의 엔진은 데이터 폴더가 없어 설정 없음으로 답하고(경로가 없는 옛 엔진이면 아직 없는 기능), 예시 띠는 없다(4.14).
    await click(page, "menu-fills");
    const fills = await until(() => page.eval<string | null>("document.querySelector('[data-test=fills-day-failure]')?.textContent ?? null"), 15000, "체결 견줌");
    expect(["엔진의 데이터 폴더 설정이 없어 견줄 수 없다.", "아직 없는 기능이다. 엔진이 체결 견줌을 아직 주지 않는다."]).toContain(fills);
    expect(await page.eval<boolean>("!!document.querySelector('[data-test=fills-sample]')")).toBe(false);
    expect(await page.eval<string>("document.querySelector('[data-test=fills-mock-note]').textContent")).toContain("모의투자 서버의 체결은");
    expect(page.errors).toEqual([]);
    // 앱을 닫으면 앱이 띄운 엔진도 끝나고 토큰 파일이 지워진다.
    await page.eval<void>("window.close()");
    await until(() => app.exitCode !== null || app.signalCode !== null, 20000, "앱 끝남");
    await until(() => !alive(enginePid), 20000, "엔진 끝남");
    await until(() => !existsSync(tokenFile), 10000, "토큰 파일 지워짐");
  });

  it("샌드박스 도우미의 권한이 없으면 띄우기 전에 쉬운 말과 두 명령을 보인다", () => {
    const helper = join(ROOT, "node_modules/electron/dist/chrome-sandbox");
    const info = statSync(helper);
    const configured = info.uid === 0 && (info.mode & 0o7777) === 0o4755;
    const run = spawnSync(process.execPath, [join(ROOT, "src/desktop/scripts/check-sandbox.mjs")], { cwd: ROOT, encoding: "utf8", timeout: 30000 });
    if (configured || run.status === 0) {
      // 도우미가 맞거나, 이 컴퓨터가 도우미 없이 가둘 수 있으면(사용자 이름공간) 그대로 띄운다.
      expect(run.status).toBe(0);
      expect(run.stderr).not.toContain("앱을 띄울 수 없다");
      return;
    }
    expect(run.status).toBe(1);
    expect(run.stderr).toContain("앱을 띄울 수 없다");
    expect(run.stderr).toContain("sudo chown root:root node_modules/electron/dist/chrome-sandbox");
    expect(run.stderr).toContain("sudo chmod 4755 node_modules/electron/dist/chrome-sandbox");
  });
});
