// 엔진 API(EngineApi.md)를 부르는 쪽이다. 토큰은 이 파일 안에서만 다루고 결과에 넣지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#43-엔진-api-부르기

import { randomUUID } from "node:crypto";
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import { request as httpRequest } from "node:http";

import { isTradingAccount, type AccountEntry, type AccountOutcomes, type AccountReachReport, type AccountsResult, type FileReach, type LiveToday, type TradingAccount } from "./accounts.js";
import { parseAgentScoreboard } from "./agentScoreboard.js";
import { SUPPORTED_API_VERSION, type EngineFolders, type InstalledConnection, type InstalledHealth, type InstalledSettings } from "./installedTypes.js";
import { parseModelCandidates } from "./modelCandidates.js";
import { isPortfolioId, type PortfolioAttempt, type PortfolioList } from "./portfolioModels.js";
import type {
  AgentCardItem,
  AgentCardList,
  AgentChange,
  AgentChoice,
  AgentJournal,
  AgentResult,
  AgentScoreboardSource,
  AgentSource,
  AgentStatus,
  AutoTradingChange,
  AutoTradingResponse,
  AutoTradingResult,
  AutoTradingSource,
  AuthResult,
  AuthSessionResponse,
  AuthSessionResult,
  AuthSource,
  DashboardData,
  DashboardResult,
  TransferResult,
  KeyChangeResult,
  KeyReach,
  KeysResponse,
  KeysResult,
  KeySource,
  ModelKind,
  ModelCandidatesSource,
  ModelResult,
  ModelSource,
  AttemptDetail,
  AttemptList,
  CurrentModels,
  DashboardSource,
  DockerCleanupChange,
  DockerCleanupPatch,
  DockerCleanupPreview,
  DockerCleanupResult,
  DockerCleanupRun,
  DockerCleanupSettings,
  DockerCleanupSource,
  DockerCleanupState,
  DockerCleanupStatus,
  FillCompareDay,
  FillCompareMonth,
  FillCompareResult,
  FillCompareRow,
  FillCompareSource,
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

function accountPath(account: TradingAccount | undefined, path: string): string {
  return account === undefined ? `/v1/${path}` : `/v1/accounts/${account}/${path}`;
}

function matchesAccount(body: unknown, status: number, account?: TradingAccount): boolean {
  if (account === undefined) return true;
  if (isRecord(body) && Object.hasOwn(body, "account")) return body.account === account;
  if (status === 500 && isRecord(body) && isRecord(body.error) && body.error.code === "internal") return true;
  return status !== 200 && status !== 409 && status !== 500 && status !== 503;
}

function accountOutcomes<T>(body: unknown, parse: (row: Record<string, unknown>) => T): AccountOutcomes<T> | undefined {
  if (!isRecord(body) || !Object.hasOwn(body, "accounts")) return undefined;
  const result: AccountOutcomes<T> = {};
  if (isRecord(body.accounts)) {
    for (const account of ["paper", "live"] as const) {
      const row = body.accounts[account];
      if (isRecord(row)) result[account] = parse(row);
    }
  }
  return result;
}

function booleanOrNull(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function fileReach(value: unknown): FileReach {
  const status = isRecord(value) ? value.status : null;
  return {
    status: status === "same" || status === "different" ? status : "unknown",
    code: isRecord(value) ? textOrNull(value.code) : null,
  };
}

function unavailableDashboard(): DashboardData {
  const missing = { status: "broken", as_of: null, problem: "계좌 자료를 읽을 수 없습니다." } as const;
  return {
    account: { ...missing, mode: null, equity: null, cash: null, available_cash: null, holdings_value: null, prices_as_of: null, positions: [] },
    targets: { ...missing, day: null, close_day: null, attempt: null, weights: [], cash: null, portfolios: [], portfolio_cash: null, allocation_trial: null },
    orders: { ...missing, orders: [] },
    history: { ...missing, baseline_equity: null, days: [], transfers: [] },
    safety: { ...missing, halted: null, halt: null, settings_ok: false, today: null, limits: null, used: null },
  };
}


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
  readFile: (path: string) => Promise<string | { text: string; readableByOthers: boolean }>;
  now: () => Date;
  timeoutMs: number;
  // 회원 계정 요청의 제한 시간. 엔진이 Supabase를 거치므로 읽기보다 길다.
  authTimeoutMs: number;
  // 모델 관리 읽기의 제한 시간.
  modelTimeoutMs: number;
  // Docker 정리 미리 보기의 제한 시간. 엔진이 도구를 120초까지 기다리므로 그보다 길다.
  cleanupPreviewTimeoutMs: number;
  // Docker 정리 설정 바꾸기의 제한 시간. 엔진이 도구 명령을 셋까지(각 120초) 차례로 부를 수 있어 6분을 견딘다.
  cleanupSettingsTimeoutMs: number;
  // 에이전트 경로의 제한 시간. 엔진이 자식 프로세스를 30초까지 기다리므로 그보다 길다.
  agentTimeoutMs: number;
  // 체결 견줌 읽기의 제한 시간(4.14). 엔진이 30초에 fill_compare_timeout으로 답하도록 제안했으므로 그보다 길다.
  fillCompareTimeoutMs: number;
  // 오래 걸리는 요청(Docker 정리 설정 바꾸기)에 쓰는 fetch. Node의 fetch는 응답 머리를 300초까지만 기다리므로
  // 기본은 node:http로 부르는 localHttpFetch다(제한 시간은 call의 것만 쓴다). fetch를 주고 이것을 주지 않으면 그 fetch를 쓴다.
  longFetch: typeof fetch;
  // 앱이 띄운 엔진의 토큰 파일(4.9). 주면 환경 변수 대신 부를 때마다 이것을 쓴다. null이면 아직 붙을 곳이 없다.
  tokenFile: () => string | null;
  installedSettings: () => InstalledSettings;
  engineCheckTimeoutMs: number;
  tokenTimeoutMs: number;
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

const DROPPED = "엔진과의 연결이 답을 받기 전에 끊겼다. 엔진 API가 켜져 있는지 본다.";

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

const TOKEN_FILE_LIMIT = 4096;

async function readTokenFile(path: string): Promise<{ text: string; readableByOthers: boolean }> {
  const file = await open(path, constants.O_RDONLY | constants.O_NONBLOCK);
  try {
    const stat = await file.stat();
    if (!stat.isFile() || stat.size > TOKEN_FILE_LIMIT) {
      throw new Failure("unauthorized", "토큰 파일은 4 KiB 이하의 일반 파일이어야 한다.", false);
    }
    const buffer = Buffer.alloc(TOKEN_FILE_LIMIT + 1);
    const { bytesRead } = await file.read(buffer, 0, buffer.length, 0);
    if (bytesRead > TOKEN_FILE_LIMIT) {
      throw new Failure("unauthorized", "토큰 파일은 4 KiB 이하의 일반 파일이어야 한다.", false);
    }
    return { text: buffer.toString("utf8", 0, bytesRead), readableByOthers: (stat.mode & 0o044) !== 0 };
  } finally {
    await file.close();
  }
}

function engineTimestamp(value: unknown): number | null {
  if (typeof value !== "string") return null;
  const match = /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(Z|[+-]\d\d:\d\d)$/.exec(value);
  if (match === null) return null;
  const calendar = new Date(`${match[1]}Z`);
  if (!Number.isFinite(calendar.getTime()) || calendar.toISOString().slice(0, 19) !== match[1]) return null;
  const whole = Date.parse(`${match[1]}${match[3]}`) * 1000;
  const time = whole + Number((match[2] ?? "").padEnd(6, "0"));
  return Number.isSafeInteger(time) ? time : null;
}

function pastDateSecond(header: string | null): number | null {
  if (header === null) return null;
  const parsed = new Date(header);
  if (parsed.toUTCString() !== header) return null;
  const time = (parsed.getTime() + 1000) * 1000;
  // The response Date has no subsecond precision, so it cannot order requests within that second.
  return Number.isSafeInteger(time) ? time : null;
}

// @doc: knowledge/semantic/design/Desktop.md#43-엔진-api-부르기
export function createEngineSource(
  env: Record<string, string | undefined>,
  deps: Partial<EngineDeps> = {},
): DashboardSource & AuthSource & KeySource & ModelSource & ModelCandidatesSource & AutoTradingSource & DockerCleanupSource & AgentSource & AgentScoreboardSource & FillCompareSource & {
  getInstalledConnection(): InstalledConnection | null;
  loadInstalledHealth(): Promise<InstalledHealth>;
  loadEngineFolders(connectionId: number, notBefore?: number | null): Promise<EngineFolders>;
} {
  const fetchImpl = deps.fetch ?? fetch;
  const longFetchImpl = deps.longFetch ?? deps.fetch ?? (localHttpFetch as unknown as typeof fetch);
  const readFile = deps.readFile ?? readTokenFile;
  const now = deps.now ?? (() => new Date());
  const timeoutMs = deps.timeoutMs ?? 5000;
  let beginSafetyRead: Parameters<NonNullable<DashboardSource["watchSafety"]>>[0] | null = null;
  // 엔진은 로그인 때 Supabase를 최대 30초 기다린다. 그보다 길게 기다려 엔진의 답(supabase_unreachable)을 받는다.
  const authTimeoutMs = deps.authTimeoutMs ?? 40000;
  // 시도 기록이 많으면 읽는 데 오래 걸릴 수 있다. 엔진은 이 읽기를 따로 돌린다(계좌·긴급 정지를 막지 않음).
  // 엔진이 60초에 models_timeout으로 답하므로 그보다 길게 기다린다(EngineApi.md 2.18).
  const modelTimeoutMs = deps.modelTimeoutMs ?? 75000;
  const cleanupPreviewTimeoutMs = deps.cleanupPreviewTimeoutMs ?? 130000;
  const cleanupSettingsTimeoutMs = deps.cleanupSettingsTimeoutMs ?? 400000;
  const agentTimeoutMs = deps.agentTimeoutMs ?? 40000;
  const fillCompareTimeoutMs = deps.fillCompareTimeoutMs ?? 40000;
  const fixedTokenFile = env.ROBOFRAMEWORK_ENGINE_TOKEN_FILE?.trim() || null;
  const base = parseBase(env.ROBOFRAMEWORK_ENGINE_URL?.trim() || DEFAULT_URL);
  const installedSettings = deps.installedSettings;
  const engineCheckTimeoutMs = deps.engineCheckTimeoutMs ?? 65000;
  const tokenTimeoutMs = deps.tokenTimeoutMs ?? 2000;
  let connectionId = 0;
  let nextCredentialsId = 0;
  let credentials: { settings: InstalledSettings; token: string; id: number } | null = null;
  let session: { id: number; settings: InstalledSettings; token: string; health: Promise<InstalledHealth>; confirmed: boolean } | null = null;

  async function token(settings?: InstalledSettings): Promise<{ secret: string; readableByOthers: boolean }> {
    if (settings === undefined && base === null) {
      throw new Failure("not_configured", MESSAGES.not_configured, false);
    }
    let tokenFile = settings === undefined ? fixedTokenFile : settings.tokenFile;
    if (settings === undefined && deps.tokenFile !== undefined) {
      tokenFile = deps.tokenFile();
      if (tokenFile === null) {
        // 앱이 엔진을 띄우는 중이거나 띄우지 못했다. 시작 화면이 까닭을 보인다.
        throw new Failure("unreachable", "엔진 API가 떠 있지 않다. 시작 화면을 본다.", false);
      }
    }
    if (tokenFile === null) {
      throw new Failure("not_configured", settings === undefined ? MESSAGES.not_configured : "시작 화면에서 엔진 토큰 파일을 선택한다.", false);
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    let file: Awaited<ReturnType<EngineDeps["readFile"]>>;
    try {
      const deadline = new Promise<never>((_resolve, reject) => {
        timer = setTimeout(() => reject(new Failure("unreachable", "토큰 파일을 제때 읽지 못해 요청을 보내지 못했다.", false)), tokenTimeoutMs);
      });
      file = await Promise.race([deadline, readFile(tokenFile)]);
    } catch (error) {
      if (error instanceof Failure) throw error;
      // 엔진이 꺼지면 토큰 파일을 지운다(EngineApi.md 4절).
      if (settings !== undefined) {
        throw new Failure("unauthorized", "엔진의 토큰 파일을 읽지 못했다.", false);
      }
      throw new Failure("unreachable", "엔진의 토큰 파일이 없다. 엔진 API가 켜져 있는지 본다.", false);
    } finally {
      clearTimeout(timer);
    }
    const secret = (typeof file === "string" ? file : file.text).trim();
    if (secret === "") {
      throw new Failure(settings === undefined ? "unreachable" : "unauthorized", "엔진의 토큰 파일이 비어 있다.", false);
    }
    return { secret, readableByOthers: typeof file !== "string" && file.readableByOthers };
  }

  async function request(path: string, target: URL, secret: string, init: RequestInit, limitMs: number, impl: typeof fetch) {
    const controller = new AbortController();
    // 제한 시간은 응답 머리부터 본문을 다 읽을 때까지 건다.
    const expired = new Promise<never>((_resolve, reject) => {
      controller.signal.addEventListener("abort", () => reject(new Failure("timeout", MESSAGES.timeout, true)));
    });
    expired.catch(() => undefined);
    const timer = setTimeout(() => controller.abort(), limitMs);
    try {
      let response: Response;
      try {
        response = await Promise.race([
          impl(new URL(path, target), {
            ...init,
            headers: { ...(init.headers as Record<string, string>), Authorization: `Bearer ${secret}` },
            redirect: "error",
            signal: controller.signal,
          }),
          expired,
        ]);
      } catch (error) {
        // 오류 글에 요청 헤더가 섞일 수 있으므로 그대로 넘기지 않는다.
        if (error instanceof Failure) {
          throw error;
        }
        if (controller.signal.aborted) {
          throw new Failure("timeout", MESSAGES.timeout, true);
        }
        // 연결이 맺어지지 않았다고 확실한 때만 요청이 가지 않았다고 본다.
        // 보낸 뒤 끊긴 것(ECONNRESET 등)과 까닭을 모르는 실패는 엔진이 받았을 수 있다.
        const notMade = connectionNotMade(error);
        throw new Failure("unreachable", notMade ? MESSAGES.unreachable : DROPPED, !notMade);
      }
      if (response.status === 401) {
        throw new Failure("unauthorized", MESSAGES.unauthorized, true);
      }
      if (response.status === 404 && path === "/v1/accounts") {
        void response.body?.cancel().catch(() => undefined);
        return { status: 404, body: null, date: null };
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
      return { status: response.status, body, date: response.headers.get("date") };
    } finally {
      clearTimeout(timer);
    }
  }

  function healthFailure(error: unknown): InstalledHealth {
    const kind = error instanceof Failure ? error.kind : "bad_response";
    const state = kind === "unauthorized" ? "token" : kind === "not_configured" || kind === "unreachable" ? kind : "unknown";
    return { state, apiVersion: null, engineVersion: null, connectionId: null, credentialsId: null, tokenReadableByOthers: false };
  }

  function identifyCredentials(settings: InstalledSettings, secret: string): number {
    if (credentials === null || credentials.settings.endpoint !== settings.endpoint || credentials.settings.tokenFile !== settings.tokenFile || credentials.token !== secret) {
      credentials = { settings, token: secret, id: ++nextCredentialsId };
    }
    return credentials.id;
  }

  function checkHealth(target: URL, settings: InstalledSettings, secret: string): NonNullable<typeof session> {
    if (session?.settings === settings && session.token === secret) {
      return session;
    }
    const id = ++connectionId;
    const credentialsId = identifyCredentials(settings, secret);
    const failed = (error: unknown): InstalledHealth => ({ ...healthFailure(error), credentialsId });
    const health = request("/v1/health", target, secret, {}, timeoutMs, fetchImpl).then(({ status, body }): InstalledHealth => {
      if (status !== 200 || !isRecord(body) || body.status !== "ok" || typeof body.api_version !== "number" || !Number.isSafeInteger(body.api_version)) {
        return failed(null);
      }
      return {
        state: body.api_version === SUPPORTED_API_VERSION ? "compatible" : "mismatch",
        apiVersion: body.api_version,
        engineVersion: typeof body.engine_version === "string" ? body.engine_version.slice(0, 80) : null,
        connectionId: id,
        credentialsId,
        tokenReadableByOthers: false,
      };
    }, failed);
    const current = { id, settings, token: secret, health, confirmed: false };
    session = current;
    // A failed probe is shared by pending callers, then the next refresh may retry.
    void health.then(({ state }) => {
      current.confirmed = state === "compatible";
      if (session === current && state !== "compatible" && state !== "mismatch") {
        session = null;
      }
    });
    return current;
  }

  async function call(
    path: string,
    init: RequestInit = {},
    limitMs = timeoutMs,
    impl: typeof fetch = fetchImpl,
    observeCredentials?: (id: number) => void,
  ) {
    const settings = installedSettings?.();
    const target = settings === undefined ? base : parseBase(settings.endpoint);
    if (target === null) {
      throw new Failure("not_configured", MESSAGES.not_configured, false);
    }
    const previous = session;
    let current: typeof session = null;
    const isStop = path === "/v1/safety/stop";
    let sent = false;
    try {
      const { secret } = await token(settings);
      if (installedSettings?.() !== settings) {
        throw new Failure("unreachable", DROPPED, false);
      }
      if (settings !== undefined && !isStop) {
        current = checkHealth(target, settings, secret);
        observeCredentials?.(identifyCredentials(settings, secret));
        if (init.method !== undefined && init.method !== "GET" && !current.confirmed) {
          throw new Failure("not_configured", "시작 화면에서 엔진 API 연결과 호환 여부를 확인한다.", false);
        }
        const { state } = await current.health;
        if (state !== "compatible") {
          throw new Failure("not_configured", "시작 화면에서 엔진 API 연결과 호환 여부를 확인한다.", false);
        }
      }
      if (installedSettings?.() !== settings || (current !== null && current !== session)) {
        throw new Failure("unreachable", DROPPED, false);
      }
      if (settings !== undefined && isStop) {
        observeCredentials?.(identifyCredentials(settings, secret));
        if (session !== null && (session.settings !== settings || session.token !== secret)) session = null;
      }
      const requestConnectionId = session !== null && session.settings === settings && session.token === secret ? session.id : null;
      sent = true;
      const result = await request(path, target, secret, init, limitMs, impl);
      const autoOn = settings !== undefined && path === "/v1/auto-trading" && init.method === "PUT" &&
        result.status === 200 && autoTradingState(result.body)?.enabled === true;
      const validAutoOn = autoOn && await token(settings).then((read) => read.secret === secret, () => false);
      if (!isStop && (installedSettings?.() !== settings || (autoOn ? !validAutoOn : current !== null && current !== session))) {
        throw new Failure("unreachable", DROPPED, true);
      }
      return { ...result, connectionId: requestConnectionId };
    } catch (error) {
      if (settings !== undefined && session !== null && session.settings === settings && (session === previous || session === current) &&
          error instanceof Failure && (error.kind === "unauthorized" || (error.kind === "unreachable" && (sent || !isStop)))) {
        session = null;
      }
      throw error;
    }
  }

  async function read(path: string, account?: TradingAccount): Promise<unknown> {
    const { status, body } = await call(path);
    if (status !== 200 || !isRecord(body) || !matchesAccount(body, status, account) || !STATUSES.has(String(body.status))) {
      throw new Failure("bad_response", `${MESSAGES.bad_response} (${path}, HTTP ${status})`, true);
    }
    return body;
  }

  // 로그인·가입·로그아웃을 보낸다. 비밀번호는 이 함수의 요청 본문에만 있고 결과와 오류에 넣지 않는다.
  async function authCall(path: string, credentials: { email: string; password: string } | null): Promise<AuthResult> {
    let status: number;
    let body: unknown;
    try {
      ({ status, body } = await call(
        path,
        {
          method: "POST",
          headers: credentials === null ? {} : { "Content-Type": "application/json" },
          body: credentials === null ? undefined : JSON.stringify(credentials),
        },
        authTimeoutMs,
      ));
    } catch (error) {
      return authFailure(sentCode(error));
    }
    if (status === 200 && isRecord(body) && body.status === "ok") {
      // sign-in은 signed_in이 없다(성공이면 로그인됨). sign-up·sign-out은 signed_in을 준다.
      const signedIn = typeof body.signed_in === "boolean" ? body.signed_in : path === "/v1/auth/sign-in";
      return {
        ok: true,
        code: null,
        signedIn,
        needsConfirmation: body.needs_confirmation === true,
        email: typeof body.email === "string" ? body.email : null,
      };
    }
    const error = isRecord(body) && isRecord(body.error) ? body.error : null;
    const code = typeof error?.code === "string" ? error.code : `http_${status}`;
    return authFailure(code);
  }

  // 키를 넣거나 지운다. 값은 이 함수의 요청 본문에만 있고 결과와 오류에 넣지 않는다.
  async function keyCall(name: string, value: string | null): Promise<KeyChangeResult> {
    let status: number;
    let body: unknown;
    try {
      ({ status, body } = await call(`/v1/keys/${encodeURIComponent(name)}`, {
        method: value === null ? "DELETE" : "PUT",
        headers: value === null ? {} : { "Content-Type": "application/json" },
        body: value === null ? undefined : JSON.stringify({ value }),
      }));
    } catch (error) {
      return keyFailure(name, sentCode(error));
    }
    if (status === 200 && isRecord(body) && body.status === "ok") {
      return {
        ok: true,
        code: null,
        name,
        created: typeof body.created === "boolean" ? body.created : null,
        existed: typeof body.existed === "boolean" ? body.existed : null,
        updatedAt: typeof body.updated_at === "string" ? body.updated_at : null,
        reaches: Array.isArray(body.reaches) ? body.reaches.filter(isReach) : [],
      };
    }
    const error = isRecord(body) && isRecord(body.error) ? body.error : null;
    return keyFailure(name, typeof error?.code === "string" ? error.code : `http_${status}`);
  }

  // 모델 관리의 읽기. 200이면 실험 목록의 JSON 그대로, 아니면 엔진의 code나 연결 실패의 종류.
  async function modelCall<T>(path: string, parse?: (value: unknown) => T | null): Promise<ModelResult<T>> {
    let status: number;
    let body: unknown;
    try {
      ({ status, body } = await call(path, {}, modelTimeoutMs));
    } catch (error) {
      const failure = toFailure(error);
      return { data: null, failure: { code: failure.kind, message: failure.message } };
    }
    if (status === 200 && parse !== undefined) {
      const data = parse(body);
      return data === null ? { data, failure: { code: "bad_response", message: MESSAGES.bad_response } } : { data, failure: null };
    }
    if (status === 200 && isRecord(body)) {
      return { data: body as unknown as T, failure: null };
    }
    const error = isRecord(body) && isRecord(body.error) ? body.error : null;
    const code = typeof error?.code === "string" ? error.code : `http_${status}`;
    // 엔진의 오류 글(3.2)에는 키·토큰이 없다.
    const message = typeof error?.message === "string" ? error.message.slice(0, 300) : `HTTP ${status}`;
    return { data: null, failure: { code, message } };
  }

  async function cleanupRead<T>(path: string, limitMs: number, shape: (body: unknown) => T | null): Promise<DockerCleanupResult<T>> {
    let status: number;
    let body: unknown;
    try {
      ({ status, body } = await call(path, {}, limitMs));
    } catch (error) {
      const failure = toFailure(error);
      return { data: null, failure: { code: failure.kind, message: cleanupFailureText(failure) } };
    }
    if (status === 200) {
      const data = shape(body);
      return data === null ? { data: null, failure: { code: "bad_response", message: MESSAGES.bad_response } } : { data, failure: null };
    }
    return { data: null, failure: engineError(body, status) };
  }

  // 체결 견줌의 읽기(4.14). 200이면 모양을 보고, 아니면 엔진의 code나 연결 실패의 종류.
  async function fillRead<T>(path: string, shape: (body: unknown) => T | null, account?: TradingAccount): Promise<FillCompareResult<T>> {
    let status: number;
    let body: unknown;
    try {
      ({ status, body } = await call(path, {}, fillCompareTimeoutMs));
    } catch (error) {
      const failure = toFailure(error);
      return { source: "engine", data: null, failure: { code: failure.kind, message: failure.message } };
    }
    if (!matchesAccount(body, status, account)) {
      return { source: "engine", data: null, failure: { code: "bad_response", message: MESSAGES.bad_response } };
    }
    if (status === 200) {
      const data = shape(body);
      return data === null
        ? { source: "engine", data: null, failure: { code: "bad_response", message: MESSAGES.bad_response } }
        : { source: "engine", data, failure: null };
    }
    return { source: "engine", data: null, failure: engineError(body, status) };
  }

  async function agentRead<T>(path: string, shape: (body: unknown) => T | null): Promise<AgentResult<T>> {
    let status: number;
    let body: unknown;
    try {
      ({ status, body } = await call(path, {}, agentTimeoutMs));
    } catch (error) {
      const failure = toFailure(error);
      return { data: null, failure: { code: failure.kind, message: cleanupFailureText(failure), from: "app" } };
    }
    if (status === 200) {
      const data = shape(body);
      return data === null
        ? { data: null, failure: { code: "bad_response", message: MESSAGES.bad_response, from: "app" } }
        : { data, failure: null };
    }
    const { code, message } = engineError(body, status);
    return { data: null, failure: { code, message, from: code.startsWith("http_") ? "app" : "engine" } };
  }

  async function agentChange(path: string, body: unknown, shape: (value: unknown) => boolean): Promise<AgentChange> {
    let status: number;
    let reply: unknown;
    try {
      ({ status, body: reply } = await call(
        path,
        body === undefined
          ? { method: "POST" }
          : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
        agentTimeoutMs,
      ));
    } catch (error) {
      const failure = toFailure(error);
      // 보내기 전에 실패했거나 토큰을 거절당했으면 바뀌지 않은 것이 확실하다. 보낸 뒤의 실패는 모른다.
      const certain = error instanceof Failure && (!error.sent || error.kind === "unauthorized");
      return {
        outcome: certain ? "refused" : "unknown",
        data: null,
        failure: { code: failure.kind, message: cleanupFailureText(failure), from: "app" },
      };
    }
    if (status === 200) {
      return isRecord(reply) && shape(reply)
        ? { outcome: "done", data: reply, failure: null }
        : { outcome: "unknown", data: null, failure: { code: "bad_response", message: MESSAGES.bad_response, from: "app" } };
    }
    const { code, message } = engineError(reply, status);
    // 3.2 모양이 아닌 HTTP 오류는 엔진이 무엇을 했는지 모른다.
    if (code.startsWith("http_")) {
      return { outcome: "unknown", data: null, failure: { code, message, from: "app" } };
    }
    // 엔진이 일을 시작하기 전에 거절하는 코드만 바뀌지 않은 것이 확실하다. 그 밖(자식 프로세스가 도중에 끝남, 30초를
    // 넘김, 꺼지는 중, 내부 오류, 모르는 코드)은 그 사이에 썼을 수 있다.
    return {
      outcome: AGENT_CERTAIN_REFUSALS.has(code) ? "refused" : "unknown",
      data: null,
      failure: { code, message, from: "engine" },
    };
  }

  async function checkFolders(expected?: number, notBefore?: number | null): Promise<AccountReachReport> {
    const unknown = { status: "unknown", accounts: {} } as const;
    if (notBefore === null || (expected !== undefined && session?.id !== expected)) return unknown;
    try {
      for (let attempt = 0; attempt < 2; attempt += 1) {
        const { status, body, connectionId } = await call("/v1/engine-check", {}, engineCheckTimeoutMs);
        if ((expected !== undefined && connectionId !== expected) || status !== 200 || !isRecord(body)) return unknown;
        if (notBefore !== undefined) {
          const checkedAt = engineTimestamp(body.checked_at);
          if (checkedAt === null) return unknown;
          if (checkedAt < notBefore) continue;
        }
        const statusValue = body.status === "different" ? "different"
          : body.status === "same" && body.reason === null && Array.isArray(body.findings) && body.findings.length === 0
            ? "same" : "unknown";
        const accounts = accountOutcomes(body, (row) => ({ halt: fileReach(row.halt), auto_trading: fileReach(row.auto_trading) }));
        if (accounts !== undefined) return { status: statusValue, accounts };
        // 계좌별 칸이 없는 응답은 모의의 정지 파일만 확인한다. 실전 설정 누락은 모의의 근거가 아니다.
        const paperStatus = body.reason === "live_not_given" ? "unknown" : statusValue;
        return { status: statusValue, accounts: { paper: { halt: { status: paperStatus, code: null }, auto_trading: fileReach(null) } } };
      }
    } catch {
      // 확인 경로가 닿지 않아도 정지 요청의 결과는 따로 남는다.
    }
    return unknown;
  }

  return {
    getInstalledConnection(): InstalledConnection | null {
      const settings = installedSettings?.();
      return settings === undefined ? null : { settings, credentialsId: credentials?.id ?? null };
    },

    async loadAccounts(observeCredentials?: (id: number) => void): Promise<AccountsResult> {
      try {
        const { status, body } = await call("/v1/accounts", {}, timeoutMs, fetchImpl, observeCredentials);
        if (status === 404) return { kind: "legacy" };
        if (status === 200 && isRecord(body) && Array.isArray(body.accounts)) {
          const accounts: AccountEntry[] = [];
          for (const row of body.accounts) {
            if (isRecord(row) && isTradingAccount(row.account) &&
                (row.setup === "ready" || row.setup === "partial" || row.setup === "not_given") &&
                Array.isArray(row.missing) && !accounts.some((item) => item.account === row.account)) {
              accounts.push({
                account: row.account, setup: row.setup,
                missing: row.missing.filter((value): value is string => typeof value === "string" && /^ROBOFRAMEWORK_[A-Z_]+$/.test(value)),
              });
            }
          }
          if (accounts.length === 2) return { kind: "supported", accounts };
        }
      } catch {
        // 연결의 다른 조회와 계좌 목록의 결과를 합치지 않는다.
      }
      return { kind: "unknown", message: "계좌 목록을 확인하지 못했습니다." };
    },

    async loadAccountHalted(account: TradingAccount): Promise<boolean | null> {
      try {
        const safety = await read(accountPath(account, "safety"), account) as DashboardData["safety"];
        if (safety.status === "empty" || (account === "paper" && safety.settings_ok !== true)) return null;
        return booleanOrNull(safety.halted);
      } catch {
        return null;
      }
    },

    async loadLiveToday(): Promise<LiveToday | null> {
      try {
        const { status, body } = await call("/v1/accounts/live/today");
        return status === 200 && isRecord(body) && body.account === "live" && STATUSES.has(String(body.status)) &&
          typeof body.day === "string" && isRecord(body.question) && isRecord(body.order) && isRecord(body.lock) && isRecord(body.permit)
          ? body as unknown as LiveToday : null;
      } catch {
        return null;
      }
    },

    async recordTransfer(account: TradingAccount, amount: string, note: string, requestId: string = randomUUID()): Promise<TransferResult> {
      const result = (outcome: TransferResult["outcome"], code: string | null, message: string | null, recordedAt: string | null = null): TransferResult =>
        ({ outcome, account, amount, note, recordedAt, code, message });
      let status: number;
      let body: unknown;
      try {
        ({ status, body } = await call(accountPath(account, "transfers"), {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": requestId },
          body: JSON.stringify(note === "" ? { amount } : { amount, note }),
        }));
      } catch (error) {
        const failure = toFailure(error);
        // 보내기 전에 실패했거나 토큰을 거절당했으면 기록하지 않은 것이 확실하다. 보낸 뒤의 실패는 모른다.
        const certain = error instanceof Failure && (!error.sent || error.kind === "unauthorized");
        return result(certain ? "refused" : "unknown", failure.kind, failure.message);
      }
      if (status === 201 || status === 200) {
        // 다른 계좌나 다른 금액의 답은 무엇을 기록했는지 모른다.
        if (!isRecord(body) || body.status !== "ok" || body.account !== account || body.amount !== amount) {
          return result("unknown", "bad_response", MESSAGES.bad_response);
        }
        const recorded = result("recorded", null, null, textOrNull(body.recorded_at));
        if (status === 200 && body.duplicate === true && body.request_id === requestId && body.note === note) {
          return { ...recorded, duplicate: true };
        }
        if (status === 201 && (!Object.hasOwn(body, "request_id") || body.request_id === requestId)) return recorded;
        return result("unknown", "bad_response", MESSAGES.bad_response);
      }
      const { code, message } = engineError(body, status);
      const refused = status === 401 || (status === 400 && code === "invalid_request") || (status === 404 && code === "not_found") ||
        (status === 409 && (code === "wrong_account" || code === "journal_locked" || code === "idempotency_conflict" || code === "not_adopted")) ||
        (status === 503 && (code === "not_configured" || code === "account_not_configured"));
      // 계좌가 적힌 거절이 다른 계좌의 것이면 그 거절을 믿지 않는다.
      const foreign = isRecord(body) && Object.hasOwn(body, "account") && body.account !== account;
      return result(refused && !foreign ? "refused" : "unknown", code, message);
    },

    loadAccountReach(notBefore?: number | null): Promise<AccountReachReport> {
      return checkFolders(session?.id, notBefore);
    },

    loadFillDay(day: string | null, account?: TradingAccount): Promise<FillCompareResult<FillCompareDay>> {
      const query = day === null ? "" : `?date=${encodeURIComponent(day)}`;
      return fillRead(accountPath(account, `fill-compare/day${query}`), fillCompareDay, account);
    },

    loadFillMonth(month: string | null, account?: TradingAccount): Promise<FillCompareResult<FillCompareMonth>> {
      const query = month === null ? "" : `?month=${encodeURIComponent(month)}`;
      return fillRead(accountPath(account, `fill-compare/month${query}`), fillCompareMonth, account);
    },

    loadAgentStatus(): Promise<AgentResult<AgentStatus>> {
      return agentRead("/v1/agents/status", agentStatus);
    },

    loadAgentScoreboard() {
      return agentRead("/v1/agents/scoreboard", parseAgentScoreboard);
    },

    listAgentCards(status: string | null): Promise<AgentResult<AgentCardList>> {
      const query = status === null ? "" : `?status=${encodeURIComponent(status)}`;
      return agentRead(`/v1/agents/cards${query}`, agentCardList);
    },

    showAgentCard(cardId: string): Promise<AgentResult<AgentJournal>> {
      return agentRead(`/v1/agents/cards/${encodeURIComponent(cardId)}`, agentJournal);
    },

    decideAgentCard(cardId: string, choice: AgentChoice, note: string): Promise<AgentChange> {
      return agentChange(`/v1/agents/cards/${encodeURIComponent(cardId)}/decision`, { choice, note }, (reply) => isRecord(reply) && reply.choice === choice);
    },

    stopAgents(): Promise<AgentChange> {
      // 멈춤은 stopped가 참일 때만 된 것이다.
      return agentChange("/v1/agents/stop", undefined, (reply) => isRecord(reply) && reply.stopped === true);
    },

    resumeAgents(): Promise<AgentChange> {
      // 다시 돎은 stopped가 거짓일 때만 된 것이다.
      return agentChange("/v1/agents/resume", undefined, (reply) => isRecord(reply) && reply.stopped === false);
    },

    loadCurrentModels(): Promise<ModelResult<CurrentModels>> {
      return modelCall<CurrentModels>("/v1/models/current");
    },

    loadModelCandidates() {
      return modelCall("/v1/models/candidates", parseModelCandidates);
    },

    listAttempts(kind: ModelKind): Promise<ModelResult<AttemptList>> {
      return modelCall<AttemptList>(`/v1/models/attempts?kind=${encodeURIComponent(kind)}`);
    },

    showAttempt(kind: ModelKind, number: number): Promise<ModelResult<AttemptDetail>> {
      return modelCall<AttemptDetail>(`/v1/models/attempts/${encodeURIComponent(kind)}/${number}`);
    },

    listPortfolios(): Promise<ModelResult<PortfolioList>> {
      return modelCall("/v1/models/attempts?kind=portfolio", (body) =>
        isRecord(body) && body.kind === "portfolio" && Array.isArray(body.attempts) ? body as unknown as PortfolioList : null);
    },

    showPortfolio(id: string): Promise<ModelResult<PortfolioAttempt>> {
      if (!isPortfolioId(id)) {
        return Promise.resolve({ data: null, failure: { code: "bad_request", message: "2층 전략 ID 형식이 틀렸다." } });
      }
      return modelCall(`/v1/models/attempts/portfolio/${id}`, (body) =>
        isRecord(body) && body.id === id && typeof body.status === "string" ? body as unknown as PortfolioAttempt : null);
    },

    async loadKeys(): Promise<KeysResult> {
      try {
        const { status, body } = await call("/v1/keys");
        if (status !== 200 || !isRecord(body) || !KEY_STATUSES.has(String(body.status)) || !Array.isArray(body.keys)) {
          throw new Failure("bad_response", `${MESSAGES.bad_response} (/v1/keys, HTTP ${status})`, true);
        }
        return { keys: body as unknown as KeysResponse, failure: null };
      } catch (error) {
        return { keys: null, failure: toFailure(error) };
      }
    },

    setKey(name: string, value: string): Promise<KeyChangeResult> {
      return keyCall(name, value);
    },

    deleteKey(name: string): Promise<KeyChangeResult> {
      return keyCall(name, null);
    },

    async loadInstalledHealth(): Promise<InstalledHealth> {
      const settings = installedSettings?.();
      const target = settings === undefined ? null : parseBase(settings.endpoint);
      if (settings === undefined || target === null) {
        return healthFailure(new Failure("not_configured", MESSAGES.not_configured, false));
      }
      const previous = session;
      try {
        const { secret, readableByOthers } = await token(settings);
        if (installedSettings?.() !== settings) {
          return healthFailure(null);
        }
        const checked = checkHealth(target, settings, secret);
        const health = await checked.health;
        const lostSession = session === null && health.state !== "compatible" && health.state !== "mismatch";
        return installedSettings?.() === settings && (session === checked || lostSession)
          ? { ...health, tokenReadableByOthers: readableByOthers }
          : healthFailure(null);
      } catch (error) {
        if (session === previous && previous?.settings === settings) {
          session = null;
        }
        return healthFailure(error);
      }
    },

    async loadEngineFolders(expected: number, notBefore?: number | null): Promise<EngineFolders> {
      return (await checkFolders(expected, notBefore)).status;
    },

    async loadSession(): Promise<AuthSessionResult> {
      try {
        const { status, body } = await call("/v1/auth/session");
        if (status !== 200 || !isRecord(body) || !AUTH_STATUSES.has(String(body.status))) {
          throw new Failure("bad_response", `${MESSAGES.bad_response} (/v1/auth/session, HTTP ${status})`, true);
        }
        return { session: body as unknown as AuthSessionResponse, failure: null };
      } catch (error) {
        return { session: null, failure: toFailure(error) };
      }
    },

    signIn(email: string, password: string): Promise<AuthResult> {
      return authCall("/v1/auth/sign-in", { email, password });
    },

    signUp(email: string, password: string): Promise<AuthResult> {
      return authCall("/v1/auth/sign-up", { email, password });
    },

    signOut(): Promise<AuthResult> {
      return authCall("/v1/auth/sign-out", null);
    },

    watchSafety(begin: () => (halted: boolean | null) => void): void {
      beginSafetyRead = begin;
    },

    async loadDashboard(account?: TradingAccount): Promise<DashboardResult> {
      const fetchedAt = now().toISOString();
      const heard = beginSafetyRead?.();
      try {
        const keys = Object.keys(PATHS) as Array<keyof DashboardData>;
        const missing = unavailableDashboard();
        const bodies = await Promise.all(keys.map(async (key) => {
          const path = accountPath(account, key === "account" ? "balance" : PATHS[key].slice(4));
          let body;
          try {
            body = await read(account === undefined ? PATHS[key] : path, account);
          } catch (error) {
            const kind = toFailure(error).kind;
            if (account === undefined || (kind !== "bad_response" && kind !== "timeout")) throw error;
            return missing[key];
          }
          if (key === "safety") {
            // 다른 읽기가 실패해도 안전 상태는 오는 대로 알린다(4.1).
            const safety = body as DashboardData["safety"];
            heard?.(account === "live" || safety.settings_ok === true ? safety.halted : null);
          }
          return body;
        }));
        const data = Object.fromEntries(keys.map((key, i) => [key, bodies[i]])) as unknown as DashboardData;
        return { source: "engine", fetchedAt, data, failure: null };
      } catch (error) {
        return { source: "engine", fetchedAt, data: null, failure: toFailure(error) };
      }
    },

    async loadAutoTrading(account?: TradingAccount): Promise<AutoTradingResult> {
      let status: number;
      let body: unknown;
      try {
        ({ status, body } = await call(accountPath(account, "auto-trading")));
      } catch (error) {
        const failure = toFailure(error);
        return { state: null, failure: { code: failure.kind, message: failure.message } };
      }
      if (!matchesAccount(body, status, account)) {
        return { state: null, failure: { code: "bad_response", message: MESSAGES.bad_response } };
      }
      if (status === 200) {
        const state = autoTradingState(body, account === "live");
        return state === null
          ? { state: null, failure: { code: "bad_response", message: MESSAGES.bad_response } }
          : { state, failure: null };
      }
      const { code, message } = engineError(body, status);
      return { state: null, failure: { code, message } };
    },

    async setAutoTrading(enabled: boolean, reason: string): Promise<AutoTradingChange> {
      const trimmed = reason.trim();
      let status: number;
      let body: unknown;
      try {
        ({ status, body } = await call("/v1/auto-trading", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(trimmed === "" ? { enabled } : { enabled, reason: trimmed }),
        }));
      } catch (error) {
        const failure = toFailure(error);
        // 보내기 전에 실패했거나 토큰을 거절당했으면 바뀌지 않은 것이 확실하다. 보낸 뒤의 실패는 모른다.
        const certain = error instanceof Failure && (!error.sent || error.kind === "unauthorized");
        return { outcome: certain ? "refused" : "unknown", state: null, code: failure.kind, message: failure.message };
      }
      const accounts = accountOutcomes(body, (row) => ({ enabled: booleanOrNull(row.enabled), code: textOrNull(row.code) }));
      const scoped = accounts === undefined ? {} : { accounts };
      if (status === 200) {
        const state = autoTradingState(body);
        const confirmed = state?.enabled === enabled &&
          (enabled || accounts === undefined || (accounts.paper?.enabled === false && accounts.live?.enabled === false));
        return confirmed
          ? { outcome: "changed", state, code: null, message: null, ...scoped }
          : { outcome: "unknown", state: null, code: "bad_response", message: MESSAGES.bad_response, ...scoped };
      }
      const { code, message } = engineError(body, status);
      if (accounts !== undefined) {
        const known = accounts.paper?.enabled != null && accounts.live?.enabled != null;
        return { outcome: known ? "refused" : "unknown", state: null, code, message, accounts };
      }
      // 엔진이 3.2 모양의 오류로 답하면 바꾸지 않았다. 모양이 아닌 HTTP 오류와 엔진 안의 오류(바꾸는 도중일 수 있음)는
      // 무엇을 했는지 모른다.
      return { outcome: code.startsWith("http_") || code === "internal" ? "unknown" : "refused", state: null, code, message };
    },

    async loadDockerCleanup(): Promise<DockerCleanupResult<DockerCleanupStatus>> {
      return cleanupRead("/v1/docker-cleanup", timeoutMs, cleanupStatus);
    },

    async previewDockerCleanup(): Promise<DockerCleanupResult<DockerCleanupPreview>> {
      return cleanupRead("/v1/docker-cleanup/preview", cleanupPreviewTimeoutMs, cleanupPreview);
    },

    async setDockerCleanup(patch: DockerCleanupPatch): Promise<DockerCleanupChange> {
      let status: number;
      let body: unknown;
      try {
        ({ status, body } = await call(
          "/v1/docker-cleanup/settings",
          { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch) },
          cleanupSettingsTimeoutMs,
          longFetchImpl,
        ));
      } catch (error) {
        const failure = toFailure(error);
        // 보내기 전에 실패했거나 토큰을 거절당했으면 바뀌지 않은 것이 확실하다. 보낸 뒤의 실패는 모른다.
        const certain = error instanceof Failure && (!error.sent || error.kind === "unauthorized");
        return { outcome: certain ? "refused" : "unknown", status: null, state: null, code: failure.kind, message: cleanupFailureText(failure) };
      }
      if (status === 200) {
        const next = cleanupStatus(body);
        return next === null
          ? { outcome: "unknown", status: null, state: null, code: "bad_response", message: MESSAGES.bad_response }
          : { outcome: "changed", status: next, state: null, code: null, message: null };
      }
      const { code, message } = engineError(body, status);
      // 3.2 모양이 아닌 HTTP 오류는 엔진이 무엇을 했는지 모른다.
      if (code.startsWith("http_")) {
        return { outcome: "unknown", status: null, state: null, code, message };
      }
      return { outcome: "refused", status: null, state: cleanupState(body), code, message };
    },

    async runDockerCleanup(): Promise<DockerCleanupRun> {
      let status: number;
      let body: unknown;
      try {
        ({ status, body } = await call("/v1/docker-cleanup/run", { method: "POST" }));
      } catch (error) {
        const failure = toFailure(error);
        const certain = error instanceof Failure && (!error.sent || error.kind === "unauthorized");
        return { outcome: certain ? "refused" : "unknown", startedAt: null, code: failure.kind, message: failure.message };
      }
      if (status === 202 && isRecord(body) && body.started === true) {
        return { outcome: "started", startedAt: textOrNull(body.started_at), code: null, message: null };
      }
      if (status === 202 || status === 200) {
        return { outcome: "unknown", startedAt: null, code: "bad_response", message: MESSAGES.bad_response };
      }
      const { code, message } = engineError(body, status);
      return { outcome: code.startsWith("http_") ? "unknown" : "refused", startedAt: null, code, message };
    },

    async stopTrading(reason: string, observeCredentials?: (id: number) => void): Promise<StopResult> {
      const trimmed = reason.trim();
      let status: number;
      let body: unknown;
      let date: string | null;
      const stopRequest: { credentialsId: number | null } = { credentialsId: null };
      try {
        ({ status, body, date } = await call("/v1/safety/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: trimmed === "" ? undefined : JSON.stringify({ reason: trimmed }),
        }, timeoutMs, fetchImpl, (id) => {
          stopRequest.credentialsId = id;
          observeCredentials?.(id);
        }));
      } catch (error) {
        const failure = toFailure(error);
        // 보내기 전에 실패했거나 엔진이 토큰을 거절했으면 정지되지 않은 것이 확실하다.
        const certain = !(error instanceof Failure) ? false : !error.sent || error.kind === "unauthorized";
        return {
          ...stopFailure(certain ? "not_stopped" : "maybe", failure.message),
          ...(installedSettings === undefined ? {} : stopRequest),
        };
      }
      const installedFields = installedSettings === undefined ? {} : {
        folderCheckNotBefore: pastDateSecond(date),
        ...stopRequest,
      };
      const accounts = accountOutcomes(body, (row) => ({
        stopped: booleanOrNull(row.stopped), already_halted: booleanOrNull(row.already_halted), code: textOrNull(row.code),
      }));
      const bothStopped = accounts?.paper?.stopped === true && accounts.live?.stopped === true;
      if (accounts !== undefined && (status !== 200 || !bothStopped)) {
        const known = accounts.paper?.stopped != null && accounts.live?.stopped != null;
        return {
          ...stopFailure(known && !bothStopped ? "not_stopped" : "maybe", null), ...installedFields,
          accounts, folderCheckNotBefore: pastDateSecond(date),
        };
      }
      if (status === 200 && isRecord(body) && body.stopped === true) {
        const stop = body as unknown as StopResponse;
        const haltTime = stop.already_halted === false ? engineTimestamp(stop.halt?.halted_at) : null;
        return {
          outcome: "stopped",
          stopped: true,
          alreadyHalted: stop.already_halted === true,
          haltedAt: stop.halt?.halted_at ?? null,
          message: null,
          ...installedFields,
          ...(installedSettings !== undefined && haltTime !== null ? { folderCheckNotBefore: haltTime } : {}),
          ...(accounts === undefined ? {} : { accounts, folderCheckNotBefore: pastDateSecond(date) }),
        };
      }
      const error = isRecord(body) && isRecord(body.error) ? body.error : null;
      const code = typeof error?.code === "string" ? error.code : null;
      if (code !== null && Object.hasOwn(NOT_STOPPED_CODES, code)) {
        return { ...stopFailure("not_stopped", NOT_STOPPED_CODES[code]), ...installedFields };
      }
      // 엔진의 오류 글(3.2)에는 키·토큰이 없다. 모를 때만 덧붙인다.
      const engineText = installedSettings === undefined && typeof error?.message === "string" ? error.message.slice(0, 300) : null;
      return { ...stopFailure("maybe", `(HTTP ${status}${code === null ? "" : `, ${code}`}${engineText === null ? "" : `: ${engineText}`})`), ...installedFields };
    },
  };
}

// 연결을 맺기 전에 실패했음을 뜻하는 오류 코드(Node.js의 시스템 오류, undici의 연결 오류).
const NOT_CONNECTED_CODES = new Set([
  "ECONNREFUSED",
  "ENOTFOUND",
  "EAI_AGAIN",
  "EHOSTUNREACH",
  "ENETUNREACH",
  "EADDRNOTAVAIL",
  "UND_ERR_CONNECT_TIMEOUT",
]);

// @doc: knowledge/semantic/design/Desktop.md#43-엔진-api-부르기
export function connectionNotMade(error: unknown): boolean {
  // fetch는 TypeError("fetch failed")를 내고 까닭을 cause에 둔다. cause가 여러 겹이거나 AggregateError일 수 있다.
  const seen = new Set<unknown>();
  const queue: unknown[] = [error];
  while (queue.length > 0) {
    const item = queue.shift();
    if (typeof item !== "object" || item === null || seen.has(item)) {
      continue;
    }
    seen.add(item);
    const code = (item as { code?: unknown }).code;
    if (typeof code === "string" && NOT_CONNECTED_CODES.has(code)) {
      return true;
    }
    queue.push((item as { cause?: unknown }).cause);
    const errors = (item as { errors?: unknown }).errors;
    if (Array.isArray(errors)) {
      queue.push(...errors);
    }
  }
  return false;
}

const KEY_STATUSES = new Set(["ok", "broken"]);

// 바꾸는 요청의 연결 실패를 code로. 보낸 뒤 끊겼으면(엔진이 받아 바꿨을 수 있음) `dropped`, 그 밖은 실패의 종류다.
function sentCode(error: unknown): string {
  const failure = toFailure(error);
  return failure.kind === "unreachable" && error instanceof Failure && error.sent ? "dropped" : failure.kind;
}

function keyFailure(name: string, code: string): KeyChangeResult {
  return { ok: false, code, name, created: null, existed: null, updatedAt: null, reaches: [] };
}

function isReach(value: unknown): value is KeyReach {
  return (
    isRecord(value) &&
    typeof value.service === "string" &&
    typeof value.key_file === "string" &&
    typeof value.when === "string" &&
    typeof value.command === "string"
  );
}

const AUTH_STATUSES = new Set(["signed_in", "signed_out", "not_configured", "broken"]);

function authFailure(code: string): AuthResult {
  return { ok: false, code, signedIn: false, needsConfirmation: false, email: null };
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

function engineError(body: unknown, status: number): { code: string; message: string } {
  const error = isRecord(body) && isRecord(body.error) ? body.error : null;
  const code = typeof error?.code === "string" ? error.code : `http_${status}`;
  // 엔진의 오류 글(3.2)에는 키·토큰이 없다.
  const message = typeof error?.message === "string" ? error.message.slice(0, 300) : `HTTP ${status}`;
  return { code, message };
}

function textOrNull(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

// @doc: knowledge/semantic/design/Desktop.md#410-자동-투자
export function autoTradingState(body: unknown, allowUnknown = false): AutoTradingResponse | null {
  // enabled가 참·거짓이 아니면 읽을 수 없는 답이다. 나머지 칸은 글이 아니면 null로 둔다.
  if (!isRecord(body) || (typeof body.enabled !== "boolean" && !(allowUnknown && body.enabled === null))) {
    return null;
  }
  return {
    enabled: booleanOrNull(body.enabled),
    changed_at: textOrNull(body.changed_at),
    changed_by: textOrNull(body.changed_by),
    reason: textOrNull(body.reason),
    problem: textOrNull(body.problem),
  };
}

// 하루 문서의 모양을 본다(4.14). format이 roboframework.fill-compare이고 day가 글, rows가 배열이어야 한다.
// symbol이 글이 아닌 줄은 빼고 그 수를 skipped에 담는다. 맞지 않으면 null.
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function fillCompareDay(body: unknown): FillCompareDay | null {
  if (!isRecord(body) || body.format !== "roboframework.fill-compare" || typeof body.day !== "string" || !Array.isArray(body.rows)) {
    return null;
  }
  if (!textOrAbsent(body.missing)) {
    return null;
  }
  const rows = body.rows.filter((row): row is FillCompareRow => isRecord(row) && typeof row.symbol === "string");
  // 글이어야 할 칸(이름, 상태, 까닭, 가격의 글)이 글이 아니면 화면이 틀린 글을 보이지 않게 답 전체를 읽지 않는다.
  if (rows.some((row) => FILL_ROW_TEXTS.some((name) => !textOrAbsent(row[name])))) {
    return null;
  }
  return {
    ...(body as unknown as FillCompareDay),
    missing: textOrNull(body.missing),
    rows,
    skipped: body.rows.length - rows.length,
  };
}

// 한 달 문서의 모양을 본다(4.14). month가 글, days가 배열이고 모두 하루 문서, summary가 null이거나 객체여야 한다.
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function fillCompareMonth(body: unknown): FillCompareMonth | null {
  if (!isRecord(body) || typeof body.month !== "string" || !Array.isArray(body.days)) {
    return null;
  }
  const summary = body.summary ?? null;
  if (summary !== null && !fillSummaryShape(summary)) {
    return null;
  }
  if (!textOrAbsent(body.missing)) {
    return null;
  }
  const days: FillCompareDay[] = [];
  for (const item of body.days) {
    const day = fillCompareDay(item);
    if (day === null) {
      return null;
    }
    days.push(day);
  }
  return { month: body.month, days, summary: summary as FillCompareMonth["summary"], missing: textOrNull(body.missing) };
}

// 하루 문서의 줄에서 글이거나 없어야(null) 하는 칸.
const FILL_ROW_TEXTS = [
  "day",
  "client_order_id",
  "name",
  "side",
  "status",
  "reason",
  "average_price",
  "open",
  "high",
  "low",
  "backtest_cost",
  "estimated_cost",
  "fee",
  "tax",
  "missing",
] as const;

function textOrAbsent(value: unknown): boolean {
  return value === undefined || value === null || typeof value === "string";
}

function textList(value: unknown): boolean {
  return value === undefined || value === null || (Array.isArray(value) && value.every((item) => typeof item === "string"));
}

// 한 달 요약의 모양: 객체이고, reasons·recommend는 글의 배열, verdict·첫날·끝날은 글, missing_days는 글의 사전,
// statuses는 수의 사전, 값 넷은 객체여야 한다(없거나 null은 됨).
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function fillSummaryShape(value: unknown): boolean {
  if (!isRecord(value)) {
    return false;
  }
  if (!textList(value.reasons) || !textList(value.recommend)) {
    return false;
  }
  if (![value.verdict, value.first_day, value.last_day, value.format].every(textOrAbsent)) {
    return false;
  }
  const dict = (item: unknown, kind: "string" | "number"): boolean =>
    item === undefined || item === null || (isRecord(item) && Object.values(item).every((entry) => typeof entry === kind));
  if (!dict(value.missing_days, "string") || !dict(value.statuses, "number")) {
    return false;
  }
  return ["slippage", "excess_over_triangular", "quantile", "shortfall"].every(
    (name) => value[name] === undefined || value[name] === null || isRecord(value[name]),
  );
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

function cleanupFailureText(failure: LoadFailure): string {
  // 긴 요청의 시간 초과에 "5초"라고 쓰지 않는다.
  return failure.kind === "timeout" ? "엔진이 제한 시간 안에 답하지 않았다." : failure.message;
}

function cleanupSettings(value: unknown): DockerCleanupSettings | null | undefined {
  // null은 설정이 깨진 것, undefined는 모양이 틀린 것이다.
  if (value === null) {
    return null;
  }
  if (!isRecord(value) || typeof value.enabled !== "boolean" || !isRecord(value.build_cache)) {
    return undefined;
  }
  const cache = value.build_cache;
  if (typeof cache.enabled !== "boolean" || typeof cache.older_than_days !== "number") {
    return undefined;
  }
  if (typeof value.schedule !== "string" || typeof value.weekday !== "string" || typeof value.time !== "string") {
    return undefined;
  }
  return {
    enabled: value.enabled,
    schedule: value.schedule,
    weekday: value.weekday,
    time: value.time,
    build_cache: { enabled: cache.enabled, older_than_days: cache.older_than_days },
  };
}

// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export function cleanupStatus(body: unknown): DockerCleanupStatus | null {
  // settings(객체나 null)와 running(참·거짓)이 맞지 않으면 읽을 수 없는 답이다. 나머지는 모양이 틀리면 null로 둔다.
  if (!isRecord(body) || typeof body.running !== "boolean") {
    return null;
  }
  const settings = cleanupSettings(body.settings);
  if (settings === undefined) {
    return null;
  }
  const schedule = isRecord(body.schedule) && typeof body.schedule.installed === "boolean" ? (body.schedule as DockerCleanupStatus["schedule"]) : null;
  return {
    settings,
    settings_error: textOrNull(body.settings_error),
    schedule,
    last: isRecord(body.last) ? (body.last as DockerCleanupStatus["last"]) : null,
    running: body.running,
    run_started_at: textOrNull(body.run_started_at),
    last_request: isRecord(body.last_request) ? (body.last_request as DockerCleanupStatus["last_request"]) : null,
    settings_file: textOrNull(body.settings_file),
    log_file: textOrNull(body.log_file),
  };
}

// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export function cleanupPreview(body: unknown): DockerCleanupPreview | null {
  if (
    !isRecord(body) ||
    typeof body.enabled !== "boolean" ||
    !Array.isArray(body.images) ||
    typeof body.image_bytes !== "number" ||
    typeof body.skipped_in_use !== "number"
  ) {
    return null;
  }
  return {
    enabled: body.enabled,
    images: body.images.filter(isRecord) as DockerCleanupPreview["images"],
    image_bytes: body.image_bytes,
    skipped_in_use: body.skipped_in_use,
    build_cache: isRecord(body.build_cache) ? (body.build_cache as DockerCleanupPreview["build_cache"]) : null,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#412-에이전트
export function agentStatus(body: unknown): AgentStatus | null {
  // stopped가 참·거짓이 아니면 읽을 수 없는 답이다. 나머지 칸은 화면이 모양을 보며 쓴다.
  if (!isRecord(body) || typeof body.stopped !== "boolean") {
    return null;
  }
  return body as unknown as AgentStatus;
}

// @doc: knowledge/semantic/design/Desktop.md#412-에이전트
export function agentCardList(body: unknown): AgentCardList | null {
  // cards가 배열이 아니면 읽을 수 없는 답이다. 객체가 아니거나 card_id가 글이 아닌 줄은 빼고 센다.
  if (!isRecord(body) || !Array.isArray(body.cards)) {
    return null;
  }
  const cards = body.cards.filter((row): row is AgentCardItem => isRecord(row) && typeof row.card_id === "string");
  const names = (value: unknown): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : []);
  return {
    count: cards.length,
    cards,
    broken: names(body.broken),
    broken_decisions: names(body.broken_decisions),
    dropped: body.cards.length - cards.length,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#412-에이전트
export function agentJournal(body: unknown): AgentJournal | null {
  if (!isRecord(body) || typeof body.card_id !== "string") {
    return null;
  }
  // 있으면 배열이어야 하는 칸과 객체여야 하는 칸. 모양이 틀리면 읽지 못한 것으로 본다.
  for (const key of ["history", "decision_log", "proposals", "runs"]) {
    if (body[key] !== undefined && body[key] !== null && !Array.isArray(body[key])) {
      return null;
    }
  }
  for (const key of ["source", "calculation", "cost", "decision", "raw"]) {
    if (body[key] !== undefined && body[key] !== null && !isRecord(body[key])) {
      return null;
    }
  }
  return body as AgentJournal;
}

// 바꾸기에서 바뀌지 않은 것이 확실한 엔진의 오류 코드(EngineApi.md 2.27). 일을 시작하기 전에 거절한다.
const AGENT_CERTAIN_REFUSALS = new Set(["bad_request", "card_not_found", "not_configured", "agents_refused"]);

// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export function cleanupState(body: unknown): DockerCleanupState | null {
  // 오류 본문의 error.state. enabled가 참·거짓·null 중 하나일 때만 읽는다. 아니면 상태를 모른다(null).
  const error = isRecord(body) && isRecord(body.error) ? body.error : null;
  const state = error !== null && isRecord(error.state) ? error.state : null;
  if (state === null || !("enabled" in state) || (typeof state.enabled !== "boolean" && state.enabled !== null)) {
    return null;
  }
  return {
    outcome: textOrNull(state.outcome),
    enabled: state.enabled,
    schedule_installed: typeof state.schedule_installed === "boolean" ? state.schedule_installed : null,
  };
}

// 이 컴퓨터의 엔진(http, 루프백)만 부르는 작은 fetch. Node의 fetch(undici)는 응답 머리를 300초까지만 기다려
// 6분이 걸릴 수 있는 요청을 302초에 끊으므로, 그 요청은 이것으로 부른다. 제한 시간은 부르는 쪽의 signal만 따른다.
// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export function localHttpFetch(input: string | URL, init: RequestInit = {}): Promise<Response> {
  return new Promise((resolve, reject) => {
    const url = new URL(String(input));
    const signal = init.signal ?? undefined;
    if (signal?.aborted) {
      reject(new DOMException("aborted", "AbortError"));
      return;
    }
    const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
    const body = typeof init.body === "string" ? init.body : undefined;
    if (body !== undefined) {
      headers["Content-Length"] = String(Buffer.byteLength(body));
    }
    const req = httpRequest(url, { method: init.method ?? "GET", headers }, (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (chunk: Buffer) => chunks.push(chunk));
      res.on("error", reject);
      res.on("end", () => {
        const status = res.statusCode ?? 0;
        const responseHeaders = new Headers();
        for (const [name, value] of Object.entries(res.headers)) {
          if (typeof value === "string") {
            responseHeaders.set(name, value);
          }
        }
        const noBody = status === 204 || status === 304;
        resolve(new Response(noBody ? null : Buffer.concat(chunks), { status, headers: responseHeaders }));
      });
    });
    req.on("error", reject);
    signal?.addEventListener("abort", () => req.destroy(new DOMException("aborted", "AbortError")), { once: true });
    if (body !== undefined) {
      req.write(body);
    }
    req.end();
  });
}
