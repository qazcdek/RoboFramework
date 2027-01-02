// 엔진 띄우기와 준비 확인을 가짜 프로세스로 검사한다. 실제 명령을 돌리지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { EventEmitter } from "node:events";

import { afterEach, describe, expect, it, vi } from "vitest";

import type { DashboardSource } from "../../../../src/desktop/main/contract";
import { CHECK_COMMAND, createLauncher, ENGINE_COMMAND, setupCommand, watchDashboard } from "../../../../src/desktop/main/launcher";

class FakeChild extends EventEmitter {
  readonly stdout = new EventEmitter();
  exitCode: number | null = null;
  readonly kill = vi.fn((signal?: string) => {
    this.signals.push(signal ?? "SIGTERM");
    return true;
  });
  readonly signals: string[] = [];

  print(text: string): void {
    this.stdout.emit("data", Buffer.from(text));
  }

  exit(code: number | null): void {
    this.exitCode = code;
    this.emit("exit", code, null);
  }
}

const REPO = "/repo";
const TOKEN = "/repo/private/trading/api/token";

function line(state: string, extra: Record<string, unknown> = {}): string {
  return `${JSON.stringify({ state, port: 8731, token_file: TOKEN, container: "not_running", problems: [], warnings: [], ...extra })}\n`;
}

function harness(options: { env?: Record<string, string | undefined> } = {}) {
  const children: FakeChild[] = [];
  const spawn = vi.fn((_command: string, _args: readonly string[], _options: unknown) => {
    const child = new FakeChild();
    children.push(child);
    return child;
  });
  // 토큰 파일을 쓴 시각. null이면 없다. 시계는 10초에 멈춰 있다.
  let tokenWritten: number | null = null;
  const launcher = createLauncher(
    { repoRoot: REPO, env: options.env ?? { PATH: "/usr/bin" } },
    {
      spawn,
      modifiedAt: async () => tokenWritten,
      clock: () => 10_000,
      pollMs: 1,
      tokenWaitMs: 50,
      setupTimeoutMs: 50,
      recheckTimeoutMs: 50,
      recheckEveryMs: 0,
      now: () => new Date("2026-12-28T00:00:00Z"),
    },
  );
  return {
    launcher,
    spawn,
    children,
    setToken(value: boolean | number) {
      tokenWritten = value === true ? 10_000 : value === false ? null : value;
    },
  };
}

async function until(check: () => boolean | Promise<boolean>): Promise<void> {
  for (let i = 0; i < 200; i += 1) {
    if (await check()) {
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  throw new Error("timed out waiting");
}

afterEach(() => {
  vi.useRealTimers();
});

describe("엔진 띄우기", () => {
  it("정해진 명령을 셸 없이 저장소 루트에서 띄우고 토큰 파일이 생기면 ready", async () => {
    const h = harness();
    expect((await h.launcher.startEngine()).phase).toBe("starting");
    const [command, args, options] = h.spawn.mock.calls[0];
    expect([command, args]).toEqual([ENGINE_COMMAND.command, ENGINE_COMMAND.args]);
    expect(args).toEqual(["run", "--extra", "api", "python", "-m", "roboframework.services", "engine-api", "run", "--json"]);
    expect(options).toMatchObject({ cwd: REPO, shell: false });
    expect(h.launcher.tokenFile()).toBeNull();
    h.children[0].print(line("ready"));
    h.setToken(true);
    await until(async () => (await h.launcher.engineStatus()).phase === "ready");
    expect(h.launcher.tokenFile()).toBe(TOKEN);
    expect((await h.launcher.engineStatus()).startedByApp).toBe(true);
    // 이미 떠 있으면 다시 띄우지 않는다.
    await h.launcher.startEngine();
    expect(h.spawn).toHaveBeenCalledTimes(1);
  });

  it("종료 코드 3이면 이미 떠 있는 엔진에 붙고 끄지 않는다", async () => {
    const h = harness();
    await h.launcher.startEngine();
    h.children[0].print(line("running"));
    h.children[0].exit(3);
    const status = await h.launcher.engineStatus();
    expect(status).toMatchObject({ phase: "attached", exitCode: 3, startedByApp: false });
    expect(h.launcher.tokenFile()).toBe(TOKEN);
    h.launcher.stop();
    expect(h.children[0].kill).not.toHaveBeenCalled();
  });

  it.each([
    [2, "bad_settings"],
    [4, "port_in_use"],
    [5, "mismatch"],
    [1, "ready"],
  ])("띄우기 전에 종료 코드 %i로 끝나면 failed와 그 코드", async (code, state) => {
    const h = harness();
    await h.launcher.startEngine();
    h.children[0].print(line(state, { problems: ["까닭"] }));
    h.children[0].exit(code);
    const status = await h.launcher.engineStatus();
    expect(status).toMatchObject({ phase: "failed", exitCode: code, reason: null, startedByApp: false });
    expect(status.check?.problems).toEqual(["까닭"]);
    expect(h.launcher.tokenFile()).toBeNull();
  });

  it("명령을 찾지 못하면 spawn_failed, 다시 띄우기는 같은 명령", async () => {
    const h = harness();
    await h.launcher.startEngine();
    h.children[0].emit("error", Object.assign(new Error("spawn uv ENOENT"), { code: "ENOENT" }));
    expect(await h.launcher.engineStatus()).toMatchObject({ phase: "failed", reason: "spawn_failed" });
    await h.launcher.startEngine();
    expect(h.spawn).toHaveBeenCalledTimes(2);
    expect(h.spawn.mock.calls[1].slice(0, 2)).toEqual([ENGINE_COMMAND.command, ENGINE_COMMAND.args]);
  });

  it("토큰 파일이 제한 시간 안에 생기지 않으면 끄고 no_token", async () => {
    const h = harness();
    await h.launcher.startEngine();
    h.children[0].print(line("ready"));
    await until(async () => (await h.launcher.engineStatus()).phase === "failed");
    expect((await h.launcher.engineStatus()).reason).toBe("no_token");
    expect(h.children[0].signals).toEqual(["SIGTERM"]);
    h.children[0].exit(0);
    expect((await h.launcher.engineStatus()).reason).toBe("no_token");
  });

  it("띄우기 전부터 있던 토큰 파일로는 ready가 되지 않는다", async () => {
    const h = harness();
    h.setToken(5_000);
    await h.launcher.startEngine();
    h.children[0].print(line("ready"));
    await until(async () => (await h.launcher.engineStatus()).phase === "failed");
    expect((await h.launcher.engineStatus()).reason).toBe("no_token");
    // 시각의 거친 정도(1초)만큼은 받는다.
    const fresh = harness();
    fresh.setToken(9_500);
    await fresh.launcher.startEngine();
    fresh.children[0].print(line("ready"));
    await until(async () => (await fresh.launcher.engineStatus()).phase === "ready");
  });

  it("3인데 JSON이 없으면 붙을 곳을 몰라 bad_output", async () => {
    const h = harness();
    await h.launcher.startEngine();
    h.children[0].print("not json\n");
    h.children[0].exit(3);
    expect(await h.launcher.engineStatus()).toMatchObject({ phase: "failed", reason: "bad_output" });
  });

  it("ready 뒤 앱이 끄지 않았는데 끝나면 exited(도중에 죽음)", async () => {
    const h = harness();
    h.setToken(true);
    await h.launcher.startEngine();
    h.children[0].print(line("ready"));
    await until(async () => (await h.launcher.engineStatus()).phase === "ready");
    h.children[0].exit(1);
    expect(await h.launcher.engineStatus()).toMatchObject({ phase: "exited", exitCode: 1 });
    expect(h.launcher.tokenFile()).toBeNull();
  });

  it("앱을 닫으면 앱이 띄운 것에만 SIGTERM", async () => {
    const h = harness();
    h.setToken(true);
    await h.launcher.startEngine();
    h.children[0].print(line("ready"));
    await until(async () => (await h.launcher.engineStatus()).phase === "ready");
    h.launcher.stop();
    expect(h.children[0].signals).toEqual(["SIGTERM"]);
    h.children[0].exit(0);
    expect((await h.launcher.engineStatus()).phase).toBe("exited");
    // 이미 끝난 자식에는 다시 보내지 않는다.
    h.launcher.stop();
    expect(h.children[0].signals).toEqual(["SIGTERM"]);
  });

  it("토큰 파일 설정이 있으면 띄우지 않고 그것을 쓴다", async () => {
    const h = harness({ env: { ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/elsewhere/token" } });
    expect((await h.launcher.startEngine()).phase).toBe("external");
    expect(h.spawn).not.toHaveBeenCalled();
    expect(h.launcher.tokenFile()).toBe("/elsewhere/token");
    h.launcher.stop();
  });

  it("출력의 첫 줄만 읽고 키 같은 다른 줄은 상태에 넣지 않는다", async () => {
    const h = harness();
    await h.launcher.startEngine();
    h.children[0].print(line("ready").slice(0, 10));
    h.children[0].print(`${line("ready").slice(10)}SECRET-LINE\n`);
    expect(JSON.stringify(await h.launcher.engineStatus())).not.toContain("SECRET-LINE");
  });
});

describe("다시 확인(engine-api check)", () => {
  async function readyHarness() {
    const h = harness();
    h.setToken(true);
    await h.launcher.startEngine();
    h.children[0].print(line("ready"));
    await until(async () => (await h.launcher.engineStatus()).phase === "ready");
    return h;
  }

  it("정해진 check 명령을 돌려 폴더가 다르면(5) recheck에 남긴다", async () => {
    const h = await readyHarness();
    const pending = h.launcher.recheckEngine();
    const again = h.launcher.recheckEngine();
    expect(h.spawn).toHaveBeenCalledTimes(2);
    expect(h.spawn.mock.calls[1].slice(0, 2)).toEqual([CHECK_COMMAND.command, CHECK_COMMAND.args]);
    expect(CHECK_COMMAND.args).toContain("check");
    h.children[1].print(line("mismatch", { problems: ["/risk가 다르다"] }));
    h.children[1].exit(5);
    const status = await pending;
    expect(await again).toEqual(status);
    expect(status.recheck).toMatchObject({ exitCode: 5, reason: null, at: "2026-12-28T00:00:00.000Z" });
    expect(status.recheck?.check?.problems).toEqual(["/risk가 다르다"]);
    // 다시 확인은 엔진의 상태를 바꾸지 않는다.
    expect(status.phase).toBe("ready");
  });

  it("엔진이 떠 있지 않으면 돌리지 않고, 시간이 넘으면 timeout", async () => {
    const idle = harness();
    expect((await idle.launcher.recheckEngine()).recheck).toMatchObject({ exitCode: null, reason: "not_running" });
    expect(idle.spawn).not.toHaveBeenCalled();
    const h = await readyHarness();
    const status = await h.launcher.recheckEngine();
    expect(status.recheck).toMatchObject({ exitCode: null, reason: "timeout" });
    expect(h.children[1].signals).toEqual(["SIGTERM"]);
  });

  it("5분마다 다시 확인하고 앱을 닫으면 멈춘다", async () => {
    vi.useFakeTimers();
    const spawn = vi.fn(() => {
      const child = new FakeChild();
      queueMicrotask(() => {
        child.print(line("ready"));
      });
      return child;
    });
    const launcher = createLauncher({ repoRoot: REPO, env: { ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/t" } }, { spawn, recheckTimeoutMs: 1000 });
    await launcher.startEngine();
    expect(spawn).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(5 * 60 * 1000);
    expect(spawn).toHaveBeenCalledTimes(1);
    expect((spawn.mock.calls[0] as unknown[]).slice(0, 2)).toEqual([CHECK_COMMAND.command, CHECK_COMMAND.args]);
    launcher.stop();
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(spawn).toHaveBeenCalledTimes(1);
  });
});

describe("붙은 엔진이 죽음", () => {
  async function attached() {
    const h = harness();
    await h.launcher.startEngine();
    h.children[0].print(line("running"));
    h.children[0].exit(3);
    expect((await h.launcher.engineStatus()).phase).toBe("attached");
    return h;
  }

  it("다시 확인의 state가 ready면 exited로 바꾸고 다시 띄울 수 있다", async () => {
    const h = await attached();
    const pending = h.launcher.recheckEngine();
    h.children[1].print(line("ready"));
    h.children[1].exit(0);
    const status = await pending;
    expect(status).toMatchObject({ phase: "exited", startedByApp: false });
    expect(h.launcher.tokenFile()).toBeNull();
    await h.launcher.startEngine();
    expect(h.spawn).toHaveBeenCalledTimes(3);
    expect(h.spawn.mock.calls[2].slice(0, 2)).toEqual([ENGINE_COMMAND.command, ENGINE_COMMAND.args]);
  });

  it("다시 확인이 running이면 붙은 채로 둔다", async () => {
    const h = await attached();
    const pending = h.launcher.recheckEngine();
    h.children[1].print(line("running", { container: "running" }));
    h.children[1].exit(0);
    expect((await pending).phase).toBe("attached");
  });

  it("계좌 읽기가 닿지 않으면 붙은 엔진을 바로 다시 확인한다", async () => {
    const h = await attached();
    const failing = {
      loadDashboard: vi.fn(async () => ({ source: "engine" as const, fetchedAt: "x", data: null, failure: { kind: "unreachable" as const, message: "m" } })),
      stopTrading: vi.fn(),
    };
    const watched = watchDashboard(failing as unknown as DashboardSource, h.launcher);
    const result = await watched.loadDashboard();
    expect(result.failure?.kind).toBe("unreachable");
    await until(() => h.spawn.mock.calls.length === 2);
    expect(h.spawn.mock.calls[1].slice(0, 2)).toEqual([CHECK_COMMAND.command, CHECK_COMMAND.args]);
    // 닿으면 확인하지 않는다.
    failing.loadDashboard.mockResolvedValueOnce({ source: "engine", fetchedAt: "x", data: null, failure: null } as never);
    h.children[1].exit(0);
    await watched.loadDashboard();
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(h.spawn).toHaveBeenCalledTimes(2);
  });
});

describe("준비 확인(setup.sh --json)", () => {
  const REPORT = { version: 1, ready: false, restart: "none", checks: [{ id: "uv", status: "missing" }], steps: [], manual_steps: [] };

  it("정해진 명령을 돌려 JSON을 읽고, 도는 중이면 함께 기다린다", async () => {
    const h = harness();
    const first = h.launcher.checkSetup();
    const second = h.launcher.checkSetup();
    expect(h.spawn).toHaveBeenCalledTimes(1);
    expect(h.spawn.mock.calls[0].slice(0, 2)).toEqual(["bash", ["/repo/deploy/setup.sh", "--json"]]);
    expect(setupCommand(REPO)).toEqual({ command: "bash", args: ["/repo/deploy/setup.sh", "--json"] });
    const text = JSON.stringify(REPORT);
    h.children[0].print(text.slice(0, 20));
    h.children[0].print(text.slice(20));
    h.children[0].exit(1);
    const result = await first;
    expect(await second).toBe(result);
    expect(result.report?.checks[0].id).toBe("uv");
    expect(result.failure).toBeNull();
  });

  it("종료 코드 2, JSON 아님, 명령 없음, 시간 초과", async () => {
    const cases: Array<[(child: FakeChild) => void, string]> = [
      [(child) => child.exit(2), "exit_2"],
      [
        (child) => {
          child.print("hello");
          child.exit(0);
        },
        "bad_output",
      ],
      [(child) => child.emit("error", new Error("ENOENT")), "spawn_failed"],
      [() => undefined, "timeout"],
    ];
    for (const [act, code] of cases) {
      const h = harness();
      const pending = h.launcher.checkSetup();
      act(h.children[0]);
      expect((await pending).failure?.code).toBe(code);
    }
  });
});
