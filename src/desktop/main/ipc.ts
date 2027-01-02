// 화면이 부르는 IPC 채널을 등록한다. 화면에는 자료만 가고 토큰은 가지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기

import { normalize } from "node:path";
import { fileURLToPath } from "node:url";

import type { IpcMain, IpcMainInvokeEvent } from "electron";

import { isTradingAccount } from "./accounts.js";
import { isPortfolioId } from "./portfolioModels.js";

import {
  AGENT_CHANNELS,
  AGENT_STATUSES,
  AUTO_TRADING_CHANNELS,
  AUTH_CHANNELS,
  CHANNELS,
  DOCKER_CLEANUP_CHANNELS,
  FILL_COMPARE_CHANNELS,
  KEY_CHANNELS,
  KEY_NAMES,
  MODEL_CHANNELS,
  LAUNCH_CHANNELS,
  MAX_CREDENTIAL_LENGTH,
  MAX_KEY_VALUE_LENGTH,
  MAX_AGENT_NOTE_LENGTH,
  MAX_REASON_LENGTH,
  isAllowedLink,
  isTransferAmount,
  isTransferNote,
  isTransferRequestId,
} from "./contract.js";
import type {
  AgentCardList,
  AgentChange,
  AgentJournal,
  AgentResult,
  AgentScoreboardSource,
  AgentSource,
  AgentStatus,
  AutoTradingChange,
  AutoTradingResult,
  AutoTradingSource,
  AuthResult,
  AuthSessionResult,
  AuthSource,
  DashboardResult,
  DashboardSource,
  TransferResult,
  DockerCleanupChange,
  DockerCleanupPatch,
  DockerCleanupPreview,
  DockerCleanupResult,
  DockerCleanupRun,
  DockerCleanupSource,
  DockerCleanupStatus,
  FillCompareResult,
  FillCompareSource,
  KeyChangeResult,
  KeySource,
  KeysResult,
  ModelResult,
  ModelSource,
  EngineStatus,
  LauncherSource,
  SetupResult,
  StopResult,
} from "./contract.js";

// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기
export function isAppPage(url: string, appUrl: string): boolean {
  // 앱의 index.html 그 파일만 받는다. 쿼리와 조각(#)은 떼고, 두 주소를 파일 경로로 바꾸어 견준다.
  // 주소의 글자 이스케이프(`~`, `[`, `^`, `|` 등)는 만드는 쪽마다 달라서 주소 글 그대로 견주면 앱 자신을 거절한다.
  // `file:`로 시작한다고 받으면 같은 컴퓨터의 다른 HTML 파일이 정지를 부를 수 있다.
  const page = filePath(url);
  const app = filePath(appUrl);
  return page !== null && app !== null && page === app;
}

function filePath(text: string): string | null {
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== "file:") {
    return null;
  }
  url.search = "";
  url.hash = "";
  try {
    return normalize(fileURLToPath(url));
  } catch {
    return null;
  }
}

function refused(message: string): StopResult {
  return {
    outcome: "not_stopped",
    stopped: false,
    alreadyHalted: false,
    haltedAt: null,
    message: `정지되지 않았다. 주문이 계속 나갈 수 있다. ${message}`,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기
export function registerDashboardHandlers(
  ipcMain: Pick<IpcMain, "handle">,
  source: DashboardSource,
  appUrl: string,
  now: () => Date = () => new Date(),
): void {
  const fromApp = (event: IpcMainInvokeEvent): boolean => isAppPage(event.senderFrame?.url ?? "", appUrl);

  ipcMain.handle(CHANNELS.load, async (event, account: unknown): Promise<DashboardResult> => {
    if (!fromApp(event)) {
      throw new Error("refused: not the app page");
    }
    try {
      if (account !== undefined && !isTradingAccount(account)) throw new Error("refused: invalid trading account");
      return await (account === undefined ? source.loadDashboard() : source.loadDashboard(account));
    } catch {
      return {
        source: "engine",
        fetchedAt: now().toISOString(),
        data: null,
        failure: { kind: "bad_response", message: "자료를 읽다가 앱 안에서 오류가 났다." },
      };
    }
  });

  ipcMain.handle(CHANNELS.accounts, async (event) => {
    if (!fromApp(event)) throw new Error("refused: not the app page");
    return source.loadAccounts?.() ?? { kind: "legacy" };
  });
  ipcMain.handle(CHANNELS.accountHalted, async (event, account: unknown) => {
    if (!fromApp(event)) throw new Error("refused: not the app page");
    if (!isTradingAccount(account)) throw new Error("refused: invalid trading account");
    return source.loadAccountHalted?.(account) ?? null;
  });
  ipcMain.handle(CHANNELS.today, async (event) => {
    if (!fromApp(event)) throw new Error("refused: not the app page");
    return source.loadLiveToday?.() ?? null;
  });
  ipcMain.handle(CHANNELS.reach, async (event, notBefore: unknown) => {
    if (!fromApp(event)) throw new Error("refused: not the app page");
    if (notBefore !== undefined && notBefore !== null && (typeof notBefore !== "number" || !Number.isSafeInteger(notBefore))) {
      throw new Error("refused: invalid check time");
    }
    return source.loadAccountReach?.(notBefore) ?? { status: "unknown", accounts: {} };
  });

  ipcMain.handle(CHANNELS.transfer, async (event, account: unknown, amount: unknown, note: unknown, requestId: unknown): Promise<TransferResult> => {
    if (!fromApp(event)) throw new Error("refused: not the app page");
    if (!isTradingAccount(account) || !isTransferAmount(amount) || !isTransferNote(note) ||
        (requestId !== undefined && !isTransferRequestId(requestId))) {
      // 보내지 않는다. 계좌를 모르면 모의로 적지 않고 글로만 알린다.
      return {
        outcome: "refused",
        account: isTradingAccount(account) ? account : "paper",
        amount: typeof amount === "string" ? amount : "",
        note: typeof note === "string" ? note : "",
        recordedAt: null,
        code: "bad_request",
        message: "계좌, 금액, 메모 또는 입출금 요청 번호가 올바르지 않습니다.",
      };
    }
    if (source.recordTransfer === undefined) {
      return { outcome: "refused", account, amount, note, recordedAt: null, code: "not_found", message: "이 연결은 입출금 기록을 모른다." };
    }
    try {
      return await source.recordTransfer(account, amount, note, requestId);
    } catch {
      return { outcome: "unknown", account, amount, note, recordedAt: null, code: "bad_response", message: "입출금을 보내다가 앱 안에서 오류가 났다." };
    }
  });

  ipcMain.handle(CHANNELS.stop, async (event, reason: unknown): Promise<StopResult> => {
    if (!fromApp(event)) {
      throw new Error("refused: not the app page");
    }
    if (typeof reason !== "string" || reason.length > MAX_REASON_LENGTH) {
      return refused(`정지 까닭은 ${MAX_REASON_LENGTH}자 이하의 글이어야 한다.`);
    }
    try {
      return await source.stopTrading(reason);
    } catch {
      return {
        outcome: "maybe",
        stopped: false,
        alreadyHalted: false,
        haltedAt: null,
        message: "정지되지 않았을 수 있다. 정지를 보내다가 앱 안에서 오류가 났다. 증권사 앱과 엔진 상태를 확인한다.",
      };
    }
  });
}

function authRefused(code: string): AuthResult {
  return { ok: false, code, signedIn: false, needsConfirmation: false, email: null };
}

function credential(value: unknown): value is string {
  return typeof value === "string" && value !== "" && value.length <= MAX_CREDENTIAL_LENGTH;
}

// @doc: knowledge/semantic/design/Desktop.md#46-회원-계정
export function registerAuthHandlers(ipcMain: Pick<IpcMain, "handle">, source: AuthSource, appUrl: string): void {
  const fromApp = (event: IpcMainInvokeEvent): boolean => isAppPage(event.senderFrame?.url ?? "", appUrl);
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!fromApp(event)) {
      throw new Error("refused: not the app page");
    }
  };

  ipcMain.handle(AUTH_CHANNELS.session, async (event): Promise<AuthSessionResult> => {
    guard(event);
    try {
      return await source.loadSession();
    } catch {
      return { session: null, failure: { kind: "bad_response", message: "로그인 상태를 읽다가 앱 안에서 오류가 났다." } };
    }
  });

  // 비밀번호는 이 처리기 안에서 엔진에 넘기기만 하고, 거절하거나 예외가 나도 글에 넣지 않는다.
  const credentialHandler =
    (send: (email: string, password: string) => Promise<AuthResult>) =>
    async (event: IpcMainInvokeEvent, email: unknown, password: unknown): Promise<AuthResult> => {
      guard(event);
      if (!credential(email) || !credential(password)) {
        return authRefused("bad_request");
      }
      try {
        return await send(email, password);
      } catch {
        return authRefused("bad_response");
      }
    };
  ipcMain.handle(AUTH_CHANNELS.signIn, credentialHandler((email, password) => source.signIn(email, password)));
  ipcMain.handle(AUTH_CHANNELS.signUp, credentialHandler((email, password) => source.signUp(email, password)));

  ipcMain.handle(AUTH_CHANNELS.signOut, async (event): Promise<AuthResult> => {
    guard(event);
    try {
      return await source.signOut();
    } catch {
      return authRefused("bad_response");
    }
  });
}

function keyRefused(name: unknown, code: string): KeyChangeResult {
  return {
    ok: false,
    code,
    name: typeof name === "string" ? name.slice(0, 64) : "",
    created: null,
    existed: null,
    updatedAt: null,
    reaches: [],
  };
}

function knownKey(name: unknown): name is string {
  return typeof name === "string" && (KEY_NAMES as readonly string[]).includes(name);
}

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export function registerKeyHandlers(ipcMain: Pick<IpcMain, "handle">, source: KeySource, appUrl: string): void {
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!isAppPage(event.senderFrame?.url ?? "", appUrl)) {
      throw new Error("refused: not the app page");
    }
  };

  ipcMain.handle(KEY_CHANNELS.list, async (event): Promise<KeysResult> => {
    guard(event);
    try {
      return await source.loadKeys();
    } catch {
      return { keys: null, failure: { kind: "bad_response", message: "키 목록을 읽다가 앱 안에서 오류가 났다." } };
    }
  });

  // 키 값은 이 처리기 안에서 엔진에 넘기기만 하고, 거절하거나 예외가 나도 글에 넣지 않는다.
  ipcMain.handle(KEY_CHANNELS.set, async (event, name: unknown, value: unknown): Promise<KeyChangeResult> => {
    guard(event);
    if (!knownKey(name)) {
      return keyRefused(name, "unknown_key");
    }
    if (typeof value !== "string" || value === "" || value.length > MAX_KEY_VALUE_LENGTH) {
      return keyRefused(name, "bad_value");
    }
    try {
      return await source.setKey(name, value);
    } catch {
      return keyRefused(name, "bad_response");
    }
  });

  ipcMain.handle(KEY_CHANNELS.delete, async (event, name: unknown): Promise<KeyChangeResult> => {
    guard(event);
    if (!knownKey(name)) {
      return keyRefused(name, "unknown_key");
    }
    try {
      return await source.deleteKey(name);
    } catch {
      return keyRefused(name, "bad_response");
    }
  });
}

function modelRefused<T>(code: string, message: string): ModelResult<T> {
  return { data: null, failure: { code, message } };
}

function modelKind(kind: unknown): kind is "prediction" | "allocation" {
  return kind === "prediction" || kind === "allocation";
}

// @doc: knowledge/semantic/design/Desktop.md#48-모델-관리
export function registerModelHandlers(ipcMain: Pick<IpcMain, "handle">, source: ModelSource, appUrl: string): void {
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!isAppPage(event.senderFrame?.url ?? "", appUrl)) {
      throw new Error("refused: not the app page");
    }
  };
  const safely = async <T>(read: () => Promise<ModelResult<T>>): Promise<ModelResult<T>> => {
    try {
      return await read();
    } catch {
      return modelRefused<T>("bad_response", "모델 기록을 읽다가 앱 안에서 오류가 났다.");
    }
  };

  ipcMain.handle(MODEL_CHANNELS.current, async (event) => {
    guard(event);
    return safely(() => source.loadCurrentModels());
  });

  ipcMain.handle(MODEL_CHANNELS.candidates, async (event) => {
    guard(event);
    return safely(() => source.loadModelCandidates?.() ?? Promise.resolve(modelRefused("not_found", "모델 후보를 읽을 수 없다.")));
  });

  ipcMain.handle(MODEL_CHANNELS.list, async (event, kind: unknown) => {
    guard(event);
    if (kind === "portfolio") {
      return safely(async () => source.listPortfolios?.() ?? modelRefused("not_found", "2층 목록을 읽을 수 없다."));
    }
    if (!modelKind(kind)) {
      return modelRefused("bad_request", "시도의 종류는 prediction, portfolio, allocation 중 하나다.");
    }
    return safely(() => source.listAttempts(kind));
  });

  ipcMain.handle(MODEL_CHANNELS.show, async (event, kind: unknown, number: unknown) => {
    guard(event);
    if (kind === "portfolio") {
      if (!isPortfolioId(number)) return modelRefused("bad_request", "2층 전략 ID 형식이 틀렸다.");
      return safely(async () => source.showPortfolio?.(number) ?? modelRefused("not_found", "2층 전략을 읽을 수 없다."));
    }
    if (!modelKind(kind) || typeof number !== "number" || !Number.isSafeInteger(number) || number < 1) {
      return modelRefused("bad_request", "시도의 종류와 1 이상의 번호가 필요하다.");
    }
    return safely(() => source.showAttempt(kind, number));
  });
}

function fillRefused<T>(code: string, message: string): FillCompareResult<T> {
  return { source: "app", data: null, failure: { code, message } };
}

// 있는 날의 YYYY-MM-DD인지(4.14). 2026-02-30 같은 날은 아니다.
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function isFillDay(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return false;
  }
  const time = Date.parse(`${value}T00:00:00Z`);
  return !Number.isNaN(time) && new Date(time).toISOString().slice(0, 10) === value;
}

// YYYY-MM(달은 01~12)인지(4.14).
// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function isFillMonth(value: unknown): value is string {
  return typeof value === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(value);
}

// @doc: knowledge/semantic/design/Desktop.md#414-체결-견줌
export function registerFillCompareHandlers(ipcMain: Pick<IpcMain, "handle">, source: FillCompareSource, appUrl: string): void {
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!isAppPage(event.senderFrame?.url ?? "", appUrl)) {
      throw new Error("refused: not the app page");
    }
  };
  const safely = async <T>(read: () => Promise<FillCompareResult<T>>): Promise<FillCompareResult<T>> => {
    try {
      return await read();
    } catch {
      return fillRefused<T>("bad_response", "체결 견줌을 읽다가 앱 안에서 오류가 났다.");
    }
  };

  ipcMain.handle(FILL_COMPARE_CHANNELS.day, async (event, day: unknown, account: unknown) => {
    guard(event);
    if (account !== undefined && !isTradingAccount(account)) return fillRefused("bad_request", "계좌를 확인해 주세요.");
    if (day !== null && !isFillDay(day)) {
      return fillRefused("bad_request", "날짜는 YYYY-MM-DD 모양의 있는 날이어야 한다.");
    }
    return safely(() => account === undefined ? source.loadFillDay(day) : source.loadFillDay(day, account));
  });

  ipcMain.handle(FILL_COMPARE_CHANNELS.month, async (event, month: unknown, account: unknown) => {
    guard(event);
    if (account !== undefined && !isTradingAccount(account)) return fillRefused("bad_request", "계좌를 확인해 주세요.");
    if (month !== null && !isFillMonth(month)) {
      return fillRefused("bad_request", "달은 YYYY-MM 모양이어야 한다.");
    }
    return safely(() => account === undefined ? source.loadFillMonth(month) : source.loadFillMonth(month, account));
  });
}

// @doc: knowledge/semantic/design/Desktop.md#410-자동-투자
export function registerAutoTradingHandlers(ipcMain: Pick<IpcMain, "handle">, source: AutoTradingSource, appUrl: string): void {
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!isAppPage(event.senderFrame?.url ?? "", appUrl)) {
      throw new Error("refused: not the app page");
    }
  };

  ipcMain.handle(AUTO_TRADING_CHANNELS.load, async (event, account: unknown): Promise<AutoTradingResult> => {
    guard(event);
    if (account !== undefined && !isTradingAccount(account)) {
      return { state: null, failure: { code: "bad_request", message: "계좌를 확인해 주세요." } };
    }
    try {
      return await (account === undefined ? source.loadAutoTrading() : source.loadAutoTrading(account));
    } catch {
      return { state: null, failure: { code: "bad_response", message: "자동 투자 상태를 읽다가 앱 안에서 오류가 났다." } };
    }
  });

  ipcMain.handle(AUTO_TRADING_CHANNELS.set, async (event, enabled: unknown, reason: unknown): Promise<AutoTradingChange> => {
    guard(event);
    if (typeof enabled !== "boolean" || typeof reason !== "string" || reason.length > MAX_REASON_LENGTH) {
      return { outcome: "refused", state: null, code: "bad_request", message: `켜기·끄기와 ${MAX_REASON_LENGTH}자 이하의 까닭이 필요하다.` };
    }
    try {
      return await source.setAutoTrading(enabled, reason);
    } catch {
      return { outcome: "unknown", state: null, code: "bad_response", message: "자동 투자를 바꾸다가 앱 안에서 오류가 났다." };
    }
  });
}

const PATCH_KEYS = new Set(["enabled", "schedule", "weekday", "time", "build_cache"]);
const CACHE_KEYS = new Set(["enabled", "older_than_days"]);

function shortText(value: unknown): boolean {
  return typeof value === "string" && value.length <= 20;
}

// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export function isCleanupPatch(value: unknown): value is DockerCleanupPatch {
  // 모양만 본다. 주기 이름, 요일, 시각의 뜻은 엔진이 도구의 검사로 본다.
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const patch = value as Record<string, unknown>;
  if (!Object.keys(patch).every((key) => PATCH_KEYS.has(key))) {
    return false;
  }
  if ("enabled" in patch && typeof patch.enabled !== "boolean") {
    return false;
  }
  for (const key of ["schedule", "weekday", "time"]) {
    if (key in patch && !shortText(patch[key])) {
      return false;
    }
  }
  if ("build_cache" in patch) {
    const cache = patch.build_cache;
    if (typeof cache !== "object" || cache === null || Array.isArray(cache)) {
      return false;
    }
    const fields = cache as Record<string, unknown>;
    if (!Object.keys(fields).every((key) => CACHE_KEYS.has(key))) {
      return false;
    }
    if ("enabled" in fields && typeof fields.enabled !== "boolean") {
      return false;
    }
    if ("older_than_days" in fields) {
      const days = fields.older_than_days;
      if (typeof days !== "number" || !Number.isInteger(days) || days < 0 || days > 3650) {
        return false;
      }
    }
  }
  return true;
}

// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export function registerDockerCleanupHandlers(ipcMain: Pick<IpcMain, "handle">, source: DockerCleanupSource, appUrl: string): void {
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!isAppPage(event.senderFrame?.url ?? "", appUrl)) {
      throw new Error("refused: not the app page");
    }
  };
  const readFailed = <T>(what: string): DockerCleanupResult<T> => ({
    data: null,
    failure: { code: "bad_response", message: `Docker 정리 ${what}을 읽다가 앱 안에서 오류가 났다.` },
  });

  ipcMain.handle(DOCKER_CLEANUP_CHANNELS.load, async (event): Promise<DockerCleanupResult<DockerCleanupStatus>> => {
    guard(event);
    try {
      return await source.loadDockerCleanup();
    } catch {
      return readFailed("상태");
    }
  });

  ipcMain.handle(DOCKER_CLEANUP_CHANNELS.preview, async (event): Promise<DockerCleanupResult<DockerCleanupPreview>> => {
    guard(event);
    try {
      return await source.previewDockerCleanup();
    } catch {
      return readFailed("미리 보기");
    }
  });

  ipcMain.handle(DOCKER_CLEANUP_CHANNELS.set, async (event, patch: unknown): Promise<DockerCleanupChange> => {
    guard(event);
    if (!isCleanupPatch(patch)) {
      return { outcome: "refused", status: null, state: null, code: "bad_request", message: "바꿀 설정의 모양이 틀렸다." };
    }
    try {
      return await source.setDockerCleanup(patch);
    } catch {
      return { outcome: "unknown", status: null, state: null, code: "bad_response", message: "Docker 정리 설정을 바꾸다가 앱 안에서 오류가 났다." };
    }
  });

  ipcMain.handle(DOCKER_CLEANUP_CHANNELS.run, async (event): Promise<DockerCleanupRun> => {
    guard(event);
    try {
      return await source.runDockerCleanup();
    } catch {
      return { outcome: "unknown", startedAt: null, code: "bad_response", message: "Docker 정리를 시작하다가 앱 안에서 오류가 났다." };
    }
  });
}

// 카드 ID의 모양(EngineApi.md 2.27): c-와 16진수 16자.
// @doc: knowledge/semantic/design/Desktop.md#412-에이전트
export function isAgentCardId(value: unknown): value is string {
  return typeof value === "string" && /^c-[0-9a-f]{16}$/.test(value);
}

// @doc: knowledge/semantic/design/Desktop.md#412-에이전트
export function registerAgentHandlers(
  ipcMain: Pick<IpcMain, "handle">,
  source: AgentSource,
  appUrl: string,
  openExternal: (url: string) => Promise<void>,
): void {
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!isAppPage(event.senderFrame?.url ?? "", appUrl)) {
      throw new Error("refused: not the app page");
    }
  };
  const badRequest = { code: "bad_request", message: "요청의 모양이 틀려 보내지 않았다.", from: "app" as const };
  const readFailed = <T>(): AgentResult<T> => ({
    data: null,
    failure: { code: "bad_response", message: "에이전트 기록을 읽다가 앱 안에서 오류가 났다.", from: "app" },
  });
  const changeFailed = (): AgentChange => ({
    outcome: "unknown",
    data: null,
    failure: { code: "bad_response", message: "요청을 보내다가 앱 안에서 오류가 났다.", from: "app" },
  });
  const statuses: readonly string[] = AGENT_STATUSES;

  ipcMain.handle(AGENT_CHANNELS.status, async (event): Promise<AgentResult<AgentStatus>> => {
    guard(event);
    try {
      return await source.loadAgentStatus();
    } catch {
      return readFailed();
    }
  });

  ipcMain.handle(AGENT_CHANNELS.scoreboard, async (event): ReturnType<AgentScoreboardSource["loadAgentScoreboard"]> => {
    guard(event);
    try {
      return (await source.loadAgentScoreboard?.()) ?? readFailed();
    } catch {
      return readFailed();
    }
  });

  ipcMain.handle(AGENT_CHANNELS.cards, async (event, status: unknown): Promise<AgentResult<AgentCardList>> => {
    guard(event);
    if (status !== null && (typeof status !== "string" || !statuses.includes(status))) {
      return { data: null, failure: badRequest };
    }
    try {
      return await source.listAgentCards(status);
    } catch {
      return readFailed();
    }
  });

  ipcMain.handle(AGENT_CHANNELS.card, async (event, cardId: unknown): Promise<AgentResult<AgentJournal>> => {
    guard(event);
    if (!isAgentCardId(cardId)) {
      return { data: null, failure: badRequest };
    }
    try {
      return await source.showAgentCard(cardId);
    } catch {
      return readFailed();
    }
  });

  ipcMain.handle(AGENT_CHANNELS.decide, async (event, cardId: unknown, choice: unknown, note: unknown): Promise<AgentChange> => {
    guard(event);
    if (
      !isAgentCardId(cardId) ||
      (choice !== "approve" && choice !== "hold" && choice !== "reject") ||
      typeof note !== "string" ||
      note.length > MAX_AGENT_NOTE_LENGTH
    ) {
      return { outcome: "refused", data: null, failure: badRequest };
    }
    try {
      return await source.decideAgentCard(cardId, choice, note);
    } catch {
      return changeFailed();
    }
  });

  ipcMain.handle(AGENT_CHANNELS.stop, async (event): Promise<AgentChange> => {
    guard(event);
    try {
      return await source.stopAgents();
    } catch {
      return changeFailed();
    }
  });

  ipcMain.handle(AGENT_CHANNELS.resume, async (event): Promise<AgentChange> => {
    guard(event);
    try {
      return await source.resumeAgents();
    } catch {
      return changeFailed();
    }
  });

  ipcMain.handle(AGENT_CHANNELS.openLink, async (event, url: unknown): Promise<boolean> => {
    guard(event);
    // 카드의 주소는 밖에서 왔다. 정해진 곳의 http·https만 바깥 브라우저로 연다.
    if (!isAllowedLink(url)) {
      return false;
    }
    try {
      // 다듬은 주소를 연다(isAllowedLink가 이미 URL로 읽었다).
      await openExternal(new URL(url).href);
      return true;
    } catch {
      return false;
    }
  });
}

function launchFailed(): EngineStatus {
  return { phase: "failed", exitCode: null, reason: "bad_output", startedByApp: false, check: null, recheck: null };
}

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export function registerLaunchHandlers(ipcMain: Pick<IpcMain, "handle">, source: LauncherSource, appUrl: string): void {
  // 화면이 보낸 인자는 받지 않는다. 앱이 돌리는 명령은 주 프로세스가 정한 것뿐이다.
  const guard = (event: IpcMainInvokeEvent): void => {
    if (!isAppPage(event.senderFrame?.url ?? "", appUrl)) {
      throw new Error("refused: not the app page");
    }
  };
  const engine = async (run: () => Promise<EngineStatus>): Promise<EngineStatus> => {
    try {
      return await run();
    } catch {
      return launchFailed();
    }
  };
  ipcMain.handle(LAUNCH_CHANNELS.status, async (event) => {
    guard(event);
    return engine(() => source.engineStatus());
  });
  ipcMain.handle(LAUNCH_CHANNELS.start, async (event) => {
    guard(event);
    return engine(() => source.startEngine());
  });
  ipcMain.handle(LAUNCH_CHANNELS.recheck, async (event) => {
    guard(event);
    return engine(() => source.recheckEngine());
  });
  ipcMain.handle(LAUNCH_CHANNELS.setup, async (event): Promise<SetupResult> => {
    guard(event);
    try {
      return await source.checkSetup();
    } catch {
      return { report: null, failure: { code: "bad_response", message: "준비 확인을 읽다가 앱 안에서 오류가 났다." } };
    }
  });
}
