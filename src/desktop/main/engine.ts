// 엔진 API(EngineApi.md)를 부르는 쪽이다. 토큰은 이 파일 안에서만 다루고 결과에 넣지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#43-엔진-api-부르기

import { readFile as readFileAsync } from "node:fs/promises";

import type {
  DashboardData,
  DashboardResult,
  DashboardSource,
  LoadFailure,
  LoadFailureKind,
  StopResponse,
  StopResult,
} from "./contract.js";

const DEFAULT_URL = "http://127.0.0.1:8731";
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "[::1]", "localhost"]);
const PATHS: Record<keyof DashboardData, string> = {
  account: "/v1/account",
  targets: "/v1/targets/latest",
  orders: "/v1/orders",
  history: "/v1/history",
  safety: "/v1/safety",
};
const STATUSES = new Set(["ok", "empty", "broken"]);

// 정지가 켜지지 않은 것이 확실한 오류 코드와 덧붙일 안내(EngineApi.md 2.7, 3.2).
// 여기 없는 코드(예전 `stop_failed`, `internal` 포함)는 정지되지 않았을 수 있다고 본다.
const NOT_STOPPED_CODES: Record<string, string | null> = {
  // 엔진이 거부 상태라고 답하는 것은 이 코드뿐이다.
  stop_failed_settings_broken:
    "지금은 위험 관리 설정이 망가져 엔진이 주문을 거부하고 있지만 정지는 걸리지 않았다. 설정을 고치는 순간 주문이 다시 나갈 수 있다.",
  stop_not_applied:
    "엔진이 정지 파일을 쓰지 못했다. 매매 서비스 쪽에서 `python -m roboframework.risk halt`나 `touch <정지 파일>`로 멈추거나 증권사 앱을 쓴다.",
  bad_request: "엔진이 요청을 받지 않았다.",
  bad_host: "엔진이 요청을 받지 않았다.",
  not_found: "엔진에 정지 경로가 없다. 엔진의 판을 본다.",
  method_not_allowed: "엔진에 정지 경로가 없다. 엔진의 판을 본다.",
};

const NOT_STOPPED = "정지되지 않았다. 주문이 계속 나갈 수 있다.";
const MAYBE = "정지되지 않았을 수 있다. 주문이 계속 나갈 수 있으니 증권사 앱과 엔진 상태를 확인한다.";

// @doc: knowledge/semantic/design/Desktop.md#43-엔진-api-부르기
export interface EngineDeps {
  fetch: typeof fetch;
  readFile: (path: string) => Promise<string>;
  now: () => Date;
  timeoutMs: number;
}

class Failure extends Error {
  constructor(
    readonly kind: LoadFailureKind,
    message: string,
    // 요청을 보냈는지. 보내기 전 실패면 엔진은 아무것도 하지 않았다.
    readonly sent: boolean,
  ) {
    super(message);
  }
}

const MESSAGES: Record<LoadFailureKind, string> = {
  not_configured: "엔진 연결 설정이 없다. ROBOFRAMEWORK_ENGINE_TOKEN_FILE을 정하고 다시 켠다.",
  unreachable: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다.",
  timeout: "엔진이 5초 안에 답하지 않았다.",
  unauthorized: "엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 새로 고친다.",
  bad_response: "엔진의 답을 읽을 수 없다.",
};

function stopFailure(outcome: "not_stopped" | "maybe", detail: string | null): StopResult {
  const head = outcome === "not_stopped" ? NOT_STOPPED : MAYBE;
  return {
    outcome,
    stopped: false,
    alreadyHalted: false,
    haltedAt: null,
    message: detail === null || detail === "" ? head : `${head} ${detail}`,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#43-엔진-api-부르기
export function createEngineSource(
  env: Record<string, string | undefined>,
  deps: Partial<EngineDeps> = {},
): DashboardSource {
  const fetchImpl = deps.fetch ?? fetch;
  const readFile = deps.readFile ?? ((path: string) => readFileAsync(path, "utf8"));
  const now = deps.now ?? (() => new Date());
  const timeoutMs = deps.timeoutMs ?? 5000;
  const tokenFile = env.ROBOFRAMEWORK_ENGINE_TOKEN_FILE?.trim() || null;
  const base = parseBase(env.ROBOFRAMEWORK_ENGINE_URL?.trim() || DEFAULT_URL);

  async function token(): Promise<string> {
    if (tokenFile === null || base === null) {
      throw new Failure("not_configured", MESSAGES.not_configured, false);
    }
    let text: string;
    try {
      text = await readFile(tokenFile);
    } catch {
      // 엔진이 꺼지면 토큰 파일을 지운다(EngineApi.md 4절).
      throw new Failure("unreachable", "엔진의 토큰 파일이 없다. 엔진 API가 켜져 있는지 본다.", false);
    }
    const value = text.trim();
    if (value === "") {
      throw new Failure("unreachable", "엔진의 토큰 파일이 비어 있다.", false);
    }
    return value;
  }

  async function call(path: string, init: RequestInit = {}): Promise<{ status: number; body: unknown }> {
    const secret = await token();
    const controller = new AbortController();
    // 제한 시간은 응답 머리부터 본문을 다 읽을 때까지 건다.
    const expired = new Promise<never>((_resolve, reject) => {
      controller.signal.addEventListener("abort", () => reject(new Failure("timeout", MESSAGES.timeout, true)));
    });
    expired.catch(() => undefined);
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      let response: Response;
      try {
        response = await Promise.race([
          fetchImpl(new URL(path, base as URL), {
            ...init,
            headers: { ...(init.headers as Record<string, string>), Authorization: `Bearer ${secret}` },
            signal: controller.signal,
          }),
          expired,
        ]);
      } catch (error) {
        // 오류 글에 요청 헤더가 섞일 수 있으므로 그대로 넘기지 않는다.
        if (error instanceof Failure) {
          throw error;
        }
        throw controller.signal.aborted
          ? new Failure("timeout", MESSAGES.timeout, true)
          : new Failure("unreachable", MESSAGES.unreachable, false);
      }
      if (response.status === 401) {
        throw new Failure("unauthorized", MESSAGES.unauthorized, true);
      }
      let body: unknown;
      try {
        body = await Promise.race([response.json() as Promise<unknown>, expired]);
      } catch (error) {
        if (error instanceof Failure) {
          throw error;
        }
        throw new Failure("bad_response", MESSAGES.bad_response, true);
      }
      return { status: response.status, body };
    } finally {
      clearTimeout(timer);
    }
  }

  async function read(path: string): Promise<unknown> {
    const { status, body } = await call(path);
    if (status !== 200 || !isRecord(body) || !STATUSES.has(String(body.status))) {
      throw new Failure("bad_response", `${MESSAGES.bad_response} (${path}, HTTP ${status})`, true);
    }
    return body;
  }

  return {
    async loadDashboard(): Promise<DashboardResult> {
      const fetchedAt = now().toISOString();
      try {
        const keys = Object.keys(PATHS) as Array<keyof DashboardData>;
        const bodies = await Promise.all(keys.map((key) => read(PATHS[key])));
        const data = Object.fromEntries(keys.map((key, i) => [key, bodies[i]])) as unknown as DashboardData;
        return { source: "engine", fetchedAt, data, failure: null };
      } catch (error) {
        return { source: "engine", fetchedAt, data: null, failure: toFailure(error) };
      }
    },

    async stopTrading(reason: string): Promise<StopResult> {
      const trimmed = reason.trim();
      let status: number;
      let body: unknown;
      try {
        ({ status, body } = await call("/v1/safety/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: trimmed === "" ? undefined : JSON.stringify({ reason: trimmed }),
        }));
      } catch (error) {
        const failure = toFailure(error);
        // 보내기 전에 실패했거나 엔진이 토큰을 거절했으면 정지되지 않은 것이 확실하다.
        const certain = !(error instanceof Failure) ? false : !error.sent || error.kind === "unauthorized";
        return stopFailure(certain ? "not_stopped" : "maybe", failure.message);
      }
      if (status === 200 && isRecord(body) && body.stopped === true) {
        const stop = body as unknown as StopResponse;
        return {
          outcome: "stopped",
          stopped: true,
          alreadyHalted: stop.already_halted === true,
          haltedAt: stop.halt?.halted_at ?? null,
          message: null,
        };
      }
      const error = isRecord(body) && isRecord(body.error) ? body.error : null;
      const code = typeof error?.code === "string" ? error.code : null;
      if (code !== null && Object.hasOwn(NOT_STOPPED_CODES, code)) {
        return stopFailure("not_stopped", NOT_STOPPED_CODES[code]);
      }
      // 엔진의 오류 글(3.2)에는 키·토큰이 없다. 모를 때만 덧붙인다.
      const engineText = typeof error?.message === "string" ? error.message.slice(0, 300) : null;
      return stopFailure("maybe", `(HTTP ${status}${code === null ? "" : `, ${code}`}${engineText === null ? "" : `: ${engineText}`})`);
    },
  };
}

function parseBase(text: string): URL | null {
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== "http:" || !LOOPBACK_HOSTS.has(url.hostname)) {
    return null;
  }
  return url;
}

function toFailure(error: unknown): LoadFailure {
  if (error instanceof Failure) {
    return { kind: error.kind, message: error.message };
  }
  return { kind: "bad_response", message: MESSAGES.bad_response };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
