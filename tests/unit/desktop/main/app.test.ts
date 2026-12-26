// 주 프로세스의 창 만들기와 앱 수명 동작을 Electron 없이 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { captureWindow, createMainWindow, parseLaunchOptions, QUIT_SIGNALS, startApp, warnBeforeClose } from "../../../../src/desktop/main/app";
import type { BrowserWindow } from "electron";
import { AGENT_CHANNELS, AUTH_CHANNELS, CHANNELS, KEY_CHANNELS, LAUNCH_CHANNELS, MODEL_CHANNELS } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";

const electron = vi.hoisted(() => {
  const handlers = new Map<string, () => void>();
  const windows: Array<{ options: unknown; loadFile: ReturnType<typeof vi.fn> }> = [];
  const state = { loadFile: vi.fn(async (_path: string) => undefined) };
  const capturePage = vi.fn(async () => ({ toPNG: () => Buffer.from("png") }));
  const BrowserWindow = vi.fn(function (this: Record<string, unknown>, options: unknown) {
    this.options = options;
    this.loadFile = state.loadFile;
    // 보내는 중 닫기(4.1)가 close를 잡는다.
    this.on = vi.fn();
    this.close = vi.fn();
    const webContents = {
      capturePage,
      setWindowOpenHandler: vi.fn(),
      listeners: new Map<string, (event: { preventDefault: () => void }, url: string) => void>(),
      on: vi.fn((event: string, listener: (event: { preventDefault: () => void }, url: string) => void) => {
        webContents.listeners.set(event, listener);
      }),
    };
    this.webContents = webContents;
    windows.push(this as never);
  }) as unknown as ReturnType<typeof vi.fn> & { getAllWindows: () => unknown[] };
  const ipcHandlers = new Map<string, unknown>();
  const ipcMain = { handle: vi.fn((channel: string, handler: unknown) => ipcHandlers.set(channel, handler)) };
  BrowserWindow.getAllWindows = () => windows;
  const app = {
    on: vi.fn((event: string, handler: () => void) => {
      handlers.set(event, handler);
    }),
    whenReady: vi.fn(() => Promise.resolve()),
    quit: vi.fn(),
    exit: vi.fn(),
    // 화면 없이 띄웠는지(4.1의 알림 창).
    switches: new Map<string, string>(),
    commandLine: {
      getSwitchValue: (name: string): string => app.switches.get(name) ?? "",
      hasSwitch: (name: string): boolean => app.switches.has(name),
    },
  };
  const shell = { openExternal: vi.fn(async (_url: string) => undefined) };
  const dialog = { showMessageBoxSync: vi.fn() };
  return { app, BrowserWindow, handlers, windows, state, ipcMain, ipcHandlers, capturePage, shell, dialog };
});

const fsMock = vi.hoisted(() => ({ writeFile: vi.fn(async (_path: string, _data: unknown) => undefined) }));
vi.mock("node:fs/promises", () => ({ writeFile: fsMock.writeFile, readFile: vi.fn() }));

// vi.mock은 파일 맨 위로 끌어올려져 위의 import보다 먼저 적용된다.
vi.mock("electron", () => ({
  app: electron.app,
  BrowserWindow: electron.BrowserWindow,
  ipcMain: electron.ipcMain,
  shell: electron.shell,
  dialog: electron.dialog,
}));

const originalPlatform = process.platform;

function setPlatform(platform: NodeJS.Platform): void {
  Object.defineProperty(process, "platform", { value: platform });
}

async function flushPromises(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

beforeEach(() => {
  vi.clearAllMocks();
  electron.handlers.clear();
  electron.ipcHandlers.clear();
  electron.windows.length = 0;
  electron.app.switches.clear();
  electron.state.loadFile = vi.fn(async (_path: string) => undefined);
});

afterEach(() => {
  setPlatform(originalPlatform);
  vi.restoreAllMocks();
});

describe("createMainWindow", () => {
  it("격리한 창을 만들고 화면 파일을 읽어 들인다", async () => {
    const window = await createMainWindow("/app/renderer/index.html");

    expect(electron.BrowserWindow).toHaveBeenCalledWith({
      width: 1200,
      height: 800,
      title: "RoboFramework",
      webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
    });
    expect(electron.state.loadFile).toHaveBeenCalledWith("/app/renderer/index.html");
    expect(window).toBe(electron.windows[0]);
  });

  it("화면 파일을 읽지 못하면 그 오류로 거부한다", async () => {
    const failure = new Error("파일 없음");
    electron.state.loadFile = vi.fn(async () => {
      throw failure;
    });

    await expect(createMainWindow("/없는/index.html")).rejects.toBe(failure);
  });
});

describe("startApp", () => {
  it("앱이 준비되면 주 창을 연다", async () => {
    startApp("/app/renderer/index.html");
    await flushPromises();

    expect(electron.windows).toHaveLength(1);
    expect(electron.state.loadFile).toHaveBeenCalledWith("/app/renderer/index.html");
    expect(electron.app.exit).not.toHaveBeenCalled();
  });

  it("macOS가 아니면 창이 모두 닫힐 때 앱을 끝낸다", () => {
    setPlatform("linux");
    startApp("/app/renderer/index.html");

    electron.handlers.get("window-all-closed")?.();

    expect(electron.app.quit).toHaveBeenCalledOnce();
  });

  it("macOS에서는 창이 모두 닫혀도 앱을 끝내지 않는다", () => {
    setPlatform("darwin");
    startApp("/app/renderer/index.html");

    electron.handlers.get("window-all-closed")?.();

    expect(electron.app.quit).not.toHaveBeenCalled();
  });

  it("다시 활성화되었는데 열린 창이 없으면 주 창을 다시 연다", async () => {
    startApp("/app/renderer/index.html");
    await flushPromises();
    electron.windows.length = 0;

    electron.handlers.get("activate")?.();
    await flushPromises();

    expect(electron.windows).toHaveLength(1);
  });

  it("다시 활성화되었을 때 열린 창이 있으면 새 창을 열지 않는다", async () => {
    startApp("/app/renderer/index.html");
    await flushPromises();

    electron.handlers.get("activate")?.();
    await flushPromises();

    expect(electron.windows).toHaveLength(1);
  });

  it("주 창을 열지 못하면 오류를 출력하고 종료 코드 1로 끝낸다", async () => {
    const failure = new Error("파일 없음");
    electron.state.loadFile = vi.fn(async () => {
      throw failure;
    });
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);

    startApp("/없는/index.html");
    await flushPromises();

    expect(consoleError).toHaveBeenCalledWith("주 창을 열지 못했다:", failure);
    expect(electron.app.exit).toHaveBeenCalledWith(1);
  });
});

describe("보내는 중 닫기의 알림과 끝내라는 신호", () => {
  it("글을 표준 오류에 적고 알림 창으로 보인다", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const window = {} as BrowserWindow;
    warnBeforeClose(window, "정지가 걸리지 않았을 수 있다.");
    expect(error).toHaveBeenCalledWith("정지가 걸리지 않았을 수 있다.");
    expect(electron.dialog.showMessageBoxSync).toHaveBeenCalledWith(window, { type: "warning", title: "RoboFramework", message: "정지가 걸리지 않았을 수 있다." });
  });

  it("화면 없이 띄웠으면 알림 창을 띄우지 않고 표준 오류에만 적는다", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
    electron.app.switches.set("ozone-platform", "headless");
    warnBeforeClose({} as BrowserWindow, "글");
    electron.app.switches.clear();
    electron.app.switches.set("headless", "");
    warnBeforeClose({} as BrowserWindow, "글");
    expect(error).toHaveBeenCalledTimes(2);
    expect(electron.dialog.showMessageBoxSync).not.toHaveBeenCalled();
  });

  it("끝내라는 신호는 몇 번을 받아도 앱을 끝내는 길(app.quit)로 보내고, 다시 시작해도 한 번만 건다", async () => {
    expect(QUIT_SIGNALS).toEqual(["SIGTERM", "SIGINT", "SIGHUP"]);
    startApp("/app/index.html");
    await flushPromises();
    const once = QUIT_SIGNALS.map((signal) => process.listenerCount(signal));
    startApp("/app/index.html");
    await flushPromises();
    expect(QUIT_SIGNALS.map((signal) => process.listenerCount(signal))).toEqual(once);
    expect(Math.min(...once)).toBeGreaterThanOrEqual(1);
    const added = process.listeners("SIGTERM").at(-1) as () => void;
    added();
    added();
    expect(electron.app.quit).toHaveBeenCalledTimes(2);
  });
});

describe("preload와 IPC, 그림 남기기", () => {
  it("preload 경로를 주면 격리 설정에 더한다", async () => {
    await createMainWindow("/app/renderer/index.html", "/app/main/preload.cjs");
    expect(electron.BrowserWindow).toHaveBeenCalledWith(
      expect.objectContaining({
        webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, preload: "/app/main/preload.cjs" },
      }),
    );
  });

  it("자료를 주는 쪽이 있으면 준비될 때 IPC 채널 둘을 등록한다", async () => {
    startApp("/app/renderer/index.html", { source: createSampleSource() });
    await flushPromises();
    expect([...electron.ipcHandlers.keys()].sort()).toEqual([CHANNELS.load, CHANNELS.stop].sort());
  });

  it("키 관리를 주면 그 채널 셋도 등록한다", async () => {
    const source = createSampleSource();
    startApp("/app/renderer/index.html", { source, keys: source });
    await flushPromises();
    expect([...electron.ipcHandlers.keys()].sort()).toEqual([CHANNELS.load, CHANNELS.stop, ...Object.values(KEY_CHANNELS)].sort());
  });

  it("엔진 띄우기를 주면 채널을 등록하고 엔진을 띄우며 끝날 때 끈다", async () => {
    const source = createSampleSource();
    const launcher = { ...source, startEngine: vi.fn(source.startEngine), stop: vi.fn() };
    startApp("/app/renderer/index.html", { source, launcher });
    await flushPromises();
    expect([...electron.ipcHandlers.keys()].sort()).toEqual([CHANNELS.load, CHANNELS.stop, ...Object.values(LAUNCH_CHANNELS)].sort());
    expect(launcher.startEngine).toHaveBeenCalledOnce();
    expect(launcher.stop).not.toHaveBeenCalled();
    electron.handlers.get("will-quit")?.();
    expect(launcher.stop).toHaveBeenCalledOnce();
  });

  it("모델 관리를 주면 그 채널 셋도 등록한다", async () => {
    const source = createSampleSource();
    startApp("/app/renderer/index.html", { source, models: source });
    await flushPromises();
    expect([...electron.ipcHandlers.keys()].sort()).toEqual([CHANNELS.load, CHANNELS.stop, ...Object.values(MODEL_CHANNELS)].sort());
  });

  it("회원 계정을 주면 그 채널 넷도 등록한다", async () => {
    const source = createSampleSource();
    startApp("/app/renderer/index.html", { source, auth: source });
    await flushPromises();
    expect([...electron.ipcHandlers.keys()].sort()).toEqual([CHANNELS.load, CHANNELS.stop, ...Object.values(AUTH_CHANNELS)].sort());
  });

  it("에이전트를 주면 그 채널 일곱을 등록하고 정해진 곳의 링크만 바깥 브라우저로 연다", async () => {
    const source = createSampleSource();
    startApp("/app/renderer/index.html", { source, agents: source });
    await flushPromises();
    expect([...electron.ipcHandlers.keys()].sort()).toEqual([CHANNELS.load, CHANNELS.stop, ...Object.values(AGENT_CHANNELS)].sort());
    const open = electron.ipcHandlers.get(AGENT_CHANNELS.openLink) as (event: unknown, url: unknown) => Promise<boolean>;
    const app = { senderFrame: { url: "file:///app/renderer/index.html" } };
    expect(await open(app, "https://arxiv.org/abs/2701.00001")).toBe(true);
    expect(electron.shell.openExternal).toHaveBeenCalledWith("https://arxiv.org/abs/2701.00001");
    expect(await open(app, "https://evil.example.com/")).toBe(false);
    expect(electron.shell.openExternal).toHaveBeenCalledTimes(1);
  });

  it("그림 경로를 주면 창을 연 뒤 PNG를 쓰고 끝낸다", async () => {
    vi.useFakeTimers();
    vi.spyOn(console, "log").mockImplementation(() => undefined);
    startApp("/app/renderer/index.html", { screenshotPath: "/tmp/shot.png" });
    await vi.advanceTimersByTimeAsync(2000);
    vi.useRealTimers();
    expect(electron.capturePage).toHaveBeenCalledOnce();
    expect(fsMock.writeFile).toHaveBeenCalledWith("/tmp/shot.png", Buffer.from("png"));
    expect(electron.app.quit).toHaveBeenCalledOnce();
  });

  it("그림을 쓰지 못하면 종료 코드 1로 끝낸다", async () => {
    fsMock.writeFile.mockRejectedValueOnce(new Error("디스크 가득"));
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const window = { webContents: { capturePage: electron.capturePage } };
    await expect(captureWindow(window as never, "/tmp/x.png", 0)).rejects.toThrow("디스크 가득");
    vi.useFakeTimers();
    fsMock.writeFile.mockRejectedValueOnce(new Error("디스크 가득"));
    startApp("/app/renderer/index.html", { screenshotPath: "/tmp/shot.png" });
    await vi.advanceTimersByTimeAsync(2000);
    vi.useRealTimers();
    expect(electron.app.exit).toHaveBeenCalledWith(1);
  });

  it("명령 인자와 환경 변수로 예시 자료와 그림 경로를 고른다", () => {
    expect(parseLaunchOptions(["electron", "."], {})).toEqual({ sample: false, screenshotPath: null });
    expect(parseLaunchOptions(["electron", ".", "--sample", "--screenshot=out/a.png"], {})).toEqual({
      sample: true,
      screenshotPath: "out/a.png",
    });
    expect(parseLaunchOptions([], { ROBOFRAMEWORK_DESKTOP_SAMPLE: "1" }).sample).toBe(true);
    expect(parseLaunchOptions(["--screenshot="], {}).screenshotPath).toBeNull();
  });
});

describe("창의 이동 막기", () => {
  it("다른 주소로 옮기기와 새 창 열기를 막고 앱의 화면 주소는 둔다", async () => {
    const window = (await createMainWindow("/app/renderer/index.html")) as unknown as BrowserWindow & {
      webContents: {
        setWindowOpenHandler: ReturnType<typeof vi.fn>;
        listeners: Map<string, (event: { preventDefault: () => void }, url: string) => void>;
      };
    };
    const opener = window.webContents.setWindowOpenHandler.mock.calls[0][0] as () => { action: string };
    expect(opener()).toEqual({ action: "deny" });
    for (const name of ["will-navigate", "will-redirect"]) {
      const listener = window.webContents.listeners.get(name);
      const blocked = { preventDefault: vi.fn() };
      listener?.(blocked, "https://example.com/");
      expect(blocked.preventDefault).toHaveBeenCalledOnce();
      const other = { preventDefault: vi.fn() };
      listener?.(other, "file:///home/user/evil.html");
      expect(other.preventDefault).toHaveBeenCalledOnce();
      const allowed = { preventDefault: vi.fn() };
      listener?.(allowed, "file:///app/renderer/index.html?sample=1");
      expect(allowed.preventDefault).not.toHaveBeenCalled();
    }
  });
});
