// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

import { mkdir, mkdtemp, readFile, rename, rm, writeFile } from "node:fs/promises";
import { isAbsolute, join } from "node:path";

import type { IpcMain, IpcMainInvokeEvent } from "electron";

import { isAppPage } from "./ipc.js";
import type { InstalledBridge, InstalledSettings } from "./installedTypes.js";

const DEFAULT_ENDPOINT = "http://127.0.0.1:8731";

function validEndpoint(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 250) {
    return null;
  }
  try {
    const url = new URL(value.trim());
    if (url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname) &&
        !url.username && !url.password && url.pathname === "/" && !url.search && !url.hash) {
      return url.origin;
    }
  } catch {
    // Keep the previous connection if the supplied address is invalid.
  }
  return null;
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export async function writeInstalledJson(directory: string, file: string, data: unknown): Promise<void> {
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const temp = await mkdtemp(join(directory, ".write-"));
  try {
    await writeFile(join(temp, file), JSON.stringify(data), { mode: 0o600 });
    await rename(join(temp, file), join(directory, file));
  } finally {
    await rm(temp, { recursive: true, force: true });
  }
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export async function createInstalledSettings(directory: string) {
  const file = "engine-connection.json";
  let settings: InstalledSettings = { endpoint: DEFAULT_ENDPOINT, tokenFile: null };
  try {
    const parsed: unknown = JSON.parse(await readFile(join(directory, file), "utf8"));
    if (parsed !== null && typeof parsed === "object" && "endpoint" in parsed) {
      const endpoint = validEndpoint(parsed.endpoint);
      if (endpoint !== null) {
        const path = "tokenFile" in parsed ? parsed.tokenFile : null;
        settings = { endpoint, tokenFile: typeof path === "string" && isAbsolute(path) ? path : null };
      }
    }
  } catch {
    // Starting without a configuration is equivalent to a first installation.
  }

  let waiting: Promise<unknown> = Promise.resolve();
  function change(patch: Partial<InstalledSettings>): Promise<boolean> {
    const result = waiting.then(async () => {
      const next = { ...settings, ...patch };
      try {
        await writeInstalledJson(directory, file, next);
        settings = next;
        return true;
      } catch {
        return false;
      }
    });
    waiting = result;
    return result;
  }

  return {
    get: () => settings,
    saveEndpoint(value: unknown): Promise<boolean> {
      const endpoint = validEndpoint(value);
      return endpoint === null ? Promise.resolve(false) : change({ endpoint });
    },
    saveTokenFile(path: string): Promise<boolean> {
      return isAbsolute(path) ? change({ tokenFile: path }) : Promise.resolve(false);
    },
    reconnect(): void {
      settings = { ...settings };
    },
  };
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export function registerInstalledHandlers(ipc: Pick<IpcMain, "handle">, appUrl: string, installed: InstalledBridge): void {
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!event.senderFrame || event.senderFrame.parent !== null || !isAppPage(event.senderFrame.url, appUrl)) {
      throw new Error("refused: not the app page");
    }
  };
  ipc.handle("installed:status", (event) => { guard(event); return installed.status(); });
  ipc.handle("installed:endpoint", (event, endpoint: unknown) => {
    guard(event);
    return typeof endpoint === "string" && installed.saveEndpoint(endpoint);
  });
  ipc.handle("installed:token", (event) => { guard(event); return installed.chooseTokenFile(); });
  ipc.handle("installed:reconnect", (event) => { guard(event); return installed.reconnect(); });
  ipc.handle("installed:folders", (event, connectionId: unknown, notBefore: unknown) => {
    guard(event);
    if (typeof connectionId !== "number" || !Number.isSafeInteger(connectionId) || connectionId <= 0) return "unknown";
    if (notBefore !== undefined && notBefore !== null && (typeof notBefore !== "number" || !Number.isSafeInteger(notBefore))) return "unknown";
    return installed.folders(connectionId, notBefore);
  });
  ipc.handle("installed:release", (event, manual: unknown) => { guard(event); return installed.release(manual === true); });
  ipc.handle("installed:open-release", (event) => { guard(event); return installed.openRelease(); });
}
