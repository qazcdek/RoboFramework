// 주 프로세스의 창 만들기와 앱 수명 동작을 Electron 없이 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createMainWindow, startApp } from "../../../../src/desktop/main/app";

const electron = vi.hoisted(() => {
  const handlers = new Map<string, () => void>();
  const windows: Array<{ options: unknown; loadFile: ReturnType<typeof vi.fn> }> = [];
  const state = { loadFile: vi.fn(async (_path: string) => undefined) };
  const BrowserWindow = vi.fn(function (this: Record<string, unknown>, options: unknown) {
    this.options = options;
    this.loadFile = state.loadFile;
    windows.push(this as never);
  }) as unknown as ReturnType<typeof vi.fn> & { getAllWindows: () => unknown[] };
  BrowserWindow.getAllWindows = () => windows;
  const app = {
    on: vi.fn((event: string, handler: () => void) => {
      handlers.set(event, handler);
    }),
    whenReady: vi.fn(() => Promise.resolve()),
    quit: vi.fn(),
    exit: vi.fn(),
  };
  return { app, BrowserWindow, handlers, windows, state };
});

// vi.mock은 파일 맨 위로 끌어올려져 위의 import보다 먼저 적용된다.
vi.mock("electron", () => ({ app: electron.app, BrowserWindow: electron.BrowserWindow }));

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
  electron.windows.length = 0;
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
