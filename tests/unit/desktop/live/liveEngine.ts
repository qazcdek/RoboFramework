// 진짜 엔진 API(`python -m roboframework.api`)를 임시 폴더에 띄우고 끄는 도움 함수다. live 검사들이 함께 쓴다.
// 환경을 비우고 필요한 것만 준다. HOME, XDG_CONFIG_HOME, XDG_DATA_HOME, 키 보관소와 열쇠 파일, 세션 파일이 모두 임시 폴더 안이라
// 사용자의 ~/.config/roboframework와 ~/.local/share/roboframework, .env, 실제 계좌 폴더에 닿지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { spawn, type ChildProcess } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

import { createEngineSource } from "../../../../src/desktop/main/engine";

export const ROOT = resolve(process.cwd());
export const PYTHON =
  process.env.ROBOFRAMEWORK_LIVE_PYTHON ?? (existsSync(join(ROOT, ".venv/bin/python")) ? join(ROOT, ".venv/bin/python") : "python3");

// @doc: knowledge/semantic/design/Desktop.md#7-테스트
export function freePort(): Promise<number> {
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

// @doc: knowledge/semantic/design/Desktop.md#7-테스트
export async function waitFor(check: () => boolean, ms: number): Promise<void> {
  const until = Date.now() + ms;
  while (!check()) {
    if (Date.now() > until) {
      throw new Error("엔진 API가 시간 안에 뜨지 않았다");
    }
    await new Promise((done) => setTimeout(done, 100));
  }
}

// @doc: knowledge/semantic/design/Desktop.md#7-테스트
export interface Launched {
  dir: string;
  tokenFile: string;
  child: ChildProcess;
  engine: ReturnType<typeof createEngineSource>;
}

// @doc: knowledge/semantic/design/Desktop.md#7-테스트
// 임시 폴더를 만들고 엔진 API를 빈 포트에 띄운다. extra는 임시 폴더 안의 다른 설정(위험 관리 설정, PATH 등)이다.
export async function launch(extra: (dir: string) => Record<string, string> = () => ({})): Promise<Launched> {
  const dir = mkdtempSync(join(tmpdir(), "rf-desktop-live-"));
  for (const name of ["home", "config", "data", "account", "journal", "targets", "secrets"]) {
    mkdirSync(join(dir, name));
  }
  const tokenFile = join(dir, "token");
  const port = await freePort();
  const env: Record<string, string> = {
    PATH: process.env.PATH ?? "/usr/bin:/bin",
    HOME: join(dir, "home"),
    XDG_CONFIG_HOME: join(dir, "config"),
    XDG_DATA_HOME: join(dir, "data"),
    LANG: "C.UTF-8",
    ROBOFRAMEWORK_TRADING_DIR: join(dir, "account"),
    ROBOFRAMEWORK_JOURNAL_DIR: join(dir, "journal"),
    ROBOFRAMEWORK_TARGETS_DIR: join(dir, "targets"),
    ROBOFRAMEWORK_SUPABASE_SESSION: join(dir, "account", "session.json"),
    // 가짜 키 보관소. 사용자의 키 보관소 자리를 쓰지 않게 둘 다 임시 폴더로 옮긴다.
    ROBOFRAMEWORK_SECRETS_FILE: join(dir, "secrets", "secrets.enc"),
    ROBOFRAMEWORK_SECRETS_KEY_FILE: join(dir, "secrets", "secrets.key"),
    ...extra(dir),
  };
  let stderr = "";
  const child = spawn(PYTHON, ["-m", "roboframework.api", "--port", String(port), "--token-file", tokenFile], {
    cwd: ROOT,
    env,
    stdio: ["ignore", "ignore", "pipe"],
  });
  child.stderr?.on("data", (chunk: Buffer) => {
    stderr += chunk.toString();
  });
  await waitFor(() => existsSync(tokenFile) || child.exitCode !== null, 20000);
  if (child.exitCode !== null) {
    throw new Error(`엔진 API가 바로 끝났다(종료 코드 ${child.exitCode}): ${stderr.slice(0, 500)}`);
  }
  const engine = createEngineSource(
    { ROBOFRAMEWORK_ENGINE_URL: `http://127.0.0.1:${port}`, ROBOFRAMEWORK_ENGINE_TOKEN_FILE: tokenFile },
    { timeoutMs: 10000, modelTimeoutMs: 75000 },
  );
  // 엔진은 토큰 파일을 만든 뒤에 주소에 묶는다. 닿을 때까지 기다린다.
  const until = Date.now() + 20000;
  while ((await engine.loadSession()).failure?.kind === "unreachable") {
    if (Date.now() > until || child.exitCode !== null) {
      throw new Error(`엔진 API에 시간 안에 닿지 못했다: ${stderr.slice(0, 500)}`);
    }
    await new Promise((done) => setTimeout(done, 100));
  }
  return { dir, tokenFile, child, engine };
}

// @doc: knowledge/semantic/design/Desktop.md#7-테스트
// 자기가 띄운 엔진만 끄고 임시 폴더를 지운다.
export async function shutdown(launched: Launched | null): Promise<void> {
  if (launched === null) {
    return;
  }
  const { child, dir } = launched;
  if (child.exitCode === null) {
    child.kill("SIGTERM");
    await waitFor(() => child.exitCode !== null, 10000).catch(() => child.kill("SIGKILL"));
  }
  rmSync(dir, { recursive: true, force: true });
}
