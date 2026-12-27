// 엔진 API를 띄우고 끄며 컴퓨터 준비를 확인한다. 정해진 세 명령만 셸 없이 돌린다(Deploy.md 17절, 9.3).
// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기

import { spawn as nodeSpawn } from "node:child_process";
import { stat } from "node:fs/promises";
import { join } from "node:path";

import type {
  DashboardResult,
  DashboardSource,
  EngineCheck,
  EngineRecheck,
  EngineStatus,
  LauncherSource,
  SetupReport,
  SetupResult,
} from "./contract.js";

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export const ENGINE_COMMAND: { readonly command: string; readonly args: readonly string[] } = Object.freeze({
  command: "uv",
  args: Object.freeze(["run", "--extra", "api", "python", "-m", "roboframework.services", "engine-api", "run", "--json"]),
});

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export const CHECK_COMMAND: { readonly command: string; readonly args: readonly string[] } = Object.freeze({
  command: "uv",
  args: Object.freeze(["run", "--extra", "api", "python", "-m", "roboframework.services", "engine-api", "check", "--json"]),
});

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export function setupCommand(repoRoot: string): { command: string; args: string[] } {
  return { command: "bash", args: [join(repoRoot, "deploy", "setup.sh"), "--json"] };
}

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export interface ChildLike {
  readonly stdout: { on(event: "data", listener: (chunk: Buffer | string) => void): unknown } | null;
  readonly exitCode: number | null;
  on(event: "exit", listener: (code: number | null, signal: string | null) => void): unknown;
  on(event: "error", listener: (error: Error) => void): unknown;
  kill(signal?: NodeJS.Signals): boolean;
}

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export type SpawnFn = (
  command: string,
  args: readonly string[],
  options: { cwd: string; env: Record<string, string | undefined>; shell: false; stdio: ["ignore", "pipe", "ignore"] },
) => ChildLike;

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export interface LauncherDeps {
  spawn: SpawnFn;
  // 파일을 마지막으로 쓴 시각(ms). 없으면 null. 띄우기 전부터 있던 토큰 파일을 가려낸다.
  modifiedAt: (path: string) => Promise<number | null>;
  // 띄운 시각을 재는 시계(ms). 파일 시각과 같은 시계여야 한다.
  clock: () => number;
  pollMs: number;
  tokenWaitMs: number;
  setupTimeoutMs: number;
  recheckTimeoutMs: number;
  recheckEveryMs: number;
  now: () => Date;
}

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export interface Launcher extends LauncherSource {
  // 화면이 엔진을 부를 때 쓸 토큰 파일. 붙을 곳이 없으면 null.
  tokenFile(): string | null;
  // 앱이 띄운 엔진에만 SIGTERM을 보내고 다시 확인하는 타이머를 멈춘다.
  stop(): void;
}

const ENGINE_OUTPUT_LIMIT = 64 * 1024;
const SETUP_OUTPUT_LIMIT = 1024 * 1024;

function parseCheck(line: string): EngineCheck | null {
  try {
    const value: unknown = JSON.parse(line);
    if (value === null || typeof value !== "object" || Array.isArray(value)) {
      return null;
    }
    const record = value as Record<string, unknown>;
    const strings = (key: string): string[] =>
      Array.isArray(record[key]) ? (record[key] as unknown[]).filter((item): item is string => typeof item === "string") : [];
    return {
      state: typeof record.state === "string" ? record.state : null,
      port: typeof record.port === "number" ? record.port : null,
      token_file: typeof record.token_file === "string" && record.token_file !== "" ? record.token_file : null,
      settings:
        record.settings !== null && typeof record.settings === "object" ? (record.settings as Record<string, string | null>) : null,
      container: typeof record.container === "string" ? record.container : null,
      problems: strings("problems"),
      warnings: strings("warnings"),
    };
  } catch {
    return null;
  }
}

function parseReport(text: string): SetupReport | null {
  try {
    const value: unknown = JSON.parse(text);
    if (value === null || typeof value !== "object" || Array.isArray(value)) {
      return null;
    }
    const record = value as Record<string, unknown>;
    if (typeof record.ready !== "boolean" || !Array.isArray(record.checks)) {
      return null;
    }
    return {
      ...(record as unknown as SetupReport),
      steps: Array.isArray(record.steps) ? (record.steps as SetupReport["steps"]) : [],
      manual_steps: Array.isArray(record.manual_steps) ? (record.manual_steps as SetupReport["manual_steps"]) : [],
    };
  } catch {
    return null;
  }
}

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export function createLauncher(
  options: { repoRoot: string; env: Record<string, string | undefined> },
  deps: Partial<LauncherDeps> = {},
): Launcher {
  const spawn: SpawnFn = deps.spawn ?? ((command, args, spawnOptions) => nodeSpawn(command, [...args], spawnOptions) as ChildLike);
  const modifiedAt =
    deps.modifiedAt ??
    (async (path: string) => {
      try {
        return (await stat(path)).mtimeMs;
      } catch {
        return null;
      }
    });
  const clock = deps.clock ?? (() => Date.now());
  const pollMs = deps.pollMs ?? 500;
  const tokenWaitMs = deps.tokenWaitMs ?? 60000;
  const setupTimeoutMs = deps.setupTimeoutMs ?? 180000;
  const recheckTimeoutMs = deps.recheckTimeoutMs ?? 60000;
  const recheckEveryMs = deps.recheckEveryMs ?? 5 * 60 * 1000;
  const now = deps.now ?? (() => new Date());
  const external = options.env.ROBOFRAMEWORK_ENGINE_TOKEN_FILE?.trim() || null;

  let status: EngineStatus = {
    phase: external === null ? "failed" : "external",
    exitCode: null,
    reason: null,
    startedByApp: false,
    check: null,
    recheck: null,
  };
  let started = false;
  let recheckRun: Promise<EngineStatus> | null = null;
  let recheckTimer: ReturnType<typeof setInterval> | null = null;
  let child: ChildLike | null = null;
  let stopping = false;
  let setupRun: Promise<SetupResult> | null = null;

  const snapshot = (): EngineStatus => structuredClone(status);

  function launch(): void {
    started = true;
    stopping = false;
    status = { phase: "starting", exitCode: null, reason: null, startedByApp: true, check: null, recheck: null };
    let current: ChildLike;
    try {
      current = spawn(ENGINE_COMMAND.command, ENGINE_COMMAND.args, {
        cwd: options.repoRoot,
        env: { ...options.env },
        shell: false,
        stdio: ["ignore", "pipe", "ignore"],
      });
    } catch {
      status = { ...status, phase: "failed", reason: "spawn_failed", startedByApp: false };
      return;
    }
    child = current;
    // 파일 시스템의 시각이 거칠 수 있어 1초를 너그럽게 본다. 그보다 앞서 쓰인 토큰 파일은 옛 엔진의 것이다.
    const launchedAt = clock() - 1000;
    let buffer = "";
    let lineRead = false;
    let ready = false;
    let waiting: ReturnType<typeof setTimeout> | null = null;

    const alive = (): boolean => child === current && current.exitCode === null && status.phase === "starting";

    async function waitForToken(tokenFile: string): Promise<void> {
      const deadline = Date.now() + tokenWaitMs;
      while (alive()) {
        const written = await modifiedAt(tokenFile);
        if (written !== null && written >= launchedAt) {
          if (alive()) {
            ready = true;
            status = { ...status, phase: "ready" };
          }
          return;
        }
        if (Date.now() >= deadline) {
          status = { ...status, phase: "failed", reason: "no_token" };
          stopping = true;
          current.kill("SIGTERM");
          return;
        }
        await new Promise<void>((resolve) => {
          waiting = setTimeout(resolve, pollMs);
        });
      }
    }

    current.stdout?.on("data", (chunk) => {
      if (lineRead) {
        return;
      }
      buffer += chunk.toString();
      const end = buffer.indexOf("\n");
      if (end < 0 && buffer.length < ENGINE_OUTPUT_LIMIT) {
        return;
      }
      lineRead = true;
      const check = parseCheck(end < 0 ? buffer : buffer.slice(0, end));
      buffer = "";
      status = { ...status, check };
      if (check?.state === "ready" && check.token_file) {
        void waitForToken(check.token_file);
      }
    });

    current.on("error", () => {
      if (child !== current) {
        return;
      }
      status = { ...status, phase: "failed", reason: "spawn_failed", startedByApp: false };
    });

    current.on("exit", (code) => {
      if (waiting !== null) {
        clearTimeout(waiting);
      }
      if (child !== current) {
        return;
      }
      child = null;
      const exitCode = typeof code === "number" ? code : null;
      if (status.phase === "failed") {
        // 토큰을 기다리다 끈 것이나 띄우지 못한 것. 까닭을 그대로 둔다.
        status = { ...status, exitCode: status.exitCode ?? exitCode, startedByApp: false };
        return;
      }
      if (stopping) {
        status = { ...status, phase: "exited", exitCode };
        return;
      }
      if (exitCode === 3) {
        // 이미 떠 있다. 그 엔진에 붙고 앱이 띄운 것이 아니므로 끄지 않는다.
        const tokenFile = status.check?.token_file ?? null;
        status =
          tokenFile === null
            ? { ...status, phase: "failed", exitCode, reason: "bad_output", startedByApp: false }
            : { ...status, phase: "attached", exitCode, startedByApp: false };
        return;
      }
      status = { ...status, phase: ready ? "exited" : "failed", exitCode, startedByApp: false };
    });
  }

  // 엔진이 떠 있는 동안만 의미가 있다(폴더가 같은지는 띄울 때만 확인되므로 다시 본다).
  const running = (): boolean => status.phase === "ready" || status.phase === "attached" || status.phase === "external";

  function runRecheck(): Promise<EngineRecheck> {
    return new Promise<EngineRecheck>((resolve) => {
      let done = false;
      let buffer = "";
      const finish = (result: Omit<EngineRecheck, "at">): void => {
        if (!done) {
          done = true;
          clearTimeout(timer);
          resolve({ ...result, at: now().toISOString() });
        }
      };
      let current: ChildLike;
      try {
        current = spawn(CHECK_COMMAND.command, CHECK_COMMAND.args, {
          cwd: options.repoRoot,
          env: { ...options.env },
          shell: false,
          stdio: ["ignore", "pipe", "ignore"],
        });
      } catch {
        resolve({ exitCode: null, check: null, reason: "spawn_failed", at: now().toISOString() });
        return;
      }
      const timer = setTimeout(() => {
        current.kill("SIGTERM");
        finish({ exitCode: null, check: null, reason: "timeout" });
      }, recheckTimeoutMs);
      current.stdout?.on("data", (chunk) => {
        if (buffer.length < ENGINE_OUTPUT_LIMIT) {
          buffer += chunk.toString();
        }
      });
      current.on("error", () => finish({ exitCode: null, check: null, reason: "spawn_failed" }));
      current.on("exit", (code) => {
        const end = buffer.indexOf("\n");
        finish({ exitCode: typeof code === "number" ? code : null, check: parseCheck(end < 0 ? buffer : buffer.slice(0, end)), reason: null });
      });
    });
  }

  function recheck(): Promise<EngineStatus> {
    if (!running()) {
      // 떠 있지 않으면 확인하지 않는다. 확인하지 못했다는 것을 남긴다(정지 뒤 "같다"로 보이지 않게).
      status = { ...status, recheck: { exitCode: null, check: null, at: now().toISOString(), reason: "not_running" } };
      return Promise.resolve(snapshot());
    }
    if (recheckRun === null) {
      recheckRun = runRecheck()
        .then((result) => {
          status = { ...status, recheck: result };
          // 붙은 엔진이 죽었다: check가 "띄울 수 있음"(ready)이면 떠 있는 엔진이 없다. 다시 띄울 수 있게 한다.
          if (status.phase === "attached" && result.exitCode === 0 && result.check?.state === "ready") {
            status = { ...status, phase: "exited", exitCode: null, startedByApp: false };
          }
          return snapshot();
        })
        .finally(() => {
          recheckRun = null;
        });
    }
    return recheckRun;
  }

  function startTimer(): void {
    if (recheckTimer === null && recheckEveryMs > 0) {
      recheckTimer = setInterval(() => {
        void recheck();
      }, recheckEveryMs);
      (recheckTimer as { unref?: () => void }).unref?.();
    }
  }

  function runSetup(): Promise<SetupResult> {
    return new Promise<SetupResult>((resolve) => {
      const { command, args } = setupCommand(options.repoRoot);
      let done = false;
      let output = "";
      let tooLong = false;
      const finish = (result: SetupResult): void => {
        if (!done) {
          done = true;
          clearTimeout(timer);
          resolve(result);
        }
      };
      let current: ChildLike;
      try {
        current = spawn(command, args, { cwd: options.repoRoot, env: { ...options.env }, shell: false, stdio: ["ignore", "pipe", "ignore"] });
      } catch {
        resolve({ report: null, failure: { code: "spawn_failed", message: "준비 확인 명령을 띄우지 못했다." } });
        return;
      }
      const timer = setTimeout(() => {
        current.kill("SIGTERM");
        finish({ report: null, failure: { code: "timeout", message: "준비 확인이 제한 시간 안에 끝나지 않았다." } });
      }, setupTimeoutMs);
      current.stdout?.on("data", (chunk) => {
        if (output.length + chunk.length > SETUP_OUTPUT_LIMIT) {
          tooLong = true;
          return;
        }
        output += chunk.toString();
      });
      current.on("error", () => finish({ report: null, failure: { code: "spawn_failed", message: "준비 확인 명령을 찾지 못했다." } }));
      current.on("exit", (code) => {
        const report = tooLong ? null : parseReport(output.trim());
        if (report !== null && (code === 0 || code === 1 || code === 3)) {
          finish({ report, failure: null });
          return;
        }
        if (code !== 0 && code !== 1 && code !== 3) {
          finish({ report: null, failure: { code: `exit_${code ?? "signal"}`, message: "준비 확인 명령이 실패했다." } });
          return;
        }
        finish({ report: null, failure: { code: "bad_output", message: "준비 확인의 출력을 읽지 못했다." } });
      });
    });
  }

  return {
    async engineStatus(): Promise<EngineStatus> {
      return snapshot();
    },

    async startEngine(): Promise<EngineStatus> {
      startTimer();
      if (status.phase === "external") {
        return snapshot();
      }
      if (started && (status.phase === "starting" || status.phase === "ready" || status.phase === "attached")) {
        return snapshot();
      }
      launch();
      return snapshot();
    },

    recheckEngine(): Promise<EngineStatus> {
      return recheck();
    },

    checkSetup(): Promise<SetupResult> {
      if (setupRun === null) {
        setupRun = runSetup().finally(() => {
          setupRun = null;
        });
      }
      return setupRun;
    },

    tokenFile(): string | null {
      if (status.phase === "external") {
        return external;
      }
      if (status.phase === "ready" || status.phase === "attached") {
        return status.check?.token_file ?? null;
      }
      return null;
    },

    stop(): void {
      if (recheckTimer !== null) {
        clearInterval(recheckTimer);
        recheckTimer = null;
      }
      if (child !== null && status.startedByApp && child.exitCode === null) {
        stopping = true;
        child.kill("SIGTERM");
      }
    },
  };
}

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export function watchDashboard<T extends DashboardSource>(source: T, launcher: Pick<LauncherSource, "engineStatus" | "recheckEngine">): T {
  // 계좌 읽기가 엔진에 닿지 않으면 붙은 엔진이 죽었는지 바로 다시 확인한다(기다리지 않는다).
  const loadDashboard: T["loadDashboard"] = async (...args): Promise<DashboardResult> => {
    const result = await source.loadDashboard(...args);
    if (result.failure?.kind === "unreachable") {
      void launcher
        .engineStatus()
        .then((status) => (status.phase === "attached" ? launcher.recheckEngine() : status))
        .catch(() => undefined);
    }
    return result;
  };
  return { ...source, loadDashboard };
}
