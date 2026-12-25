// 주 프로세스와 화면이 함께 쓰는 자료의 모양이다. Electron을 가져오지 않는다.
// 엔진 응답의 타입은 EngineApi.md 2절의 응답 예시 그대로다.
// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export type DataStatus = "ok" | "empty" | "broken";

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface DataResponse {
  status: DataStatus;
  as_of: string | null;
  problem: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface PositionRow {
  symbol: string;
  // 종목 이름. 엔진이 아직 주지 않으면 없다(화면은 코드만 보인다).
  name?: string | null;
  asset_class: string;
  quantity: string;
  average_price: string;
  price: string | null;
  value: string | null;
  profit: string | null;
  profit_rate: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface AccountResponse extends DataResponse {
  mode: "paper" | "live" | null;
  equity: string | null;
  cash: string | null;
  available_cash: string | null;
  holdings_value: string | null;
  prices_as_of: string | null;
  positions: PositionRow[];
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface TargetWeight {
  symbol: string;
  name?: string | null;
  asset_class: string;
  weight: string;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface TargetsResponse extends DataResponse {
  day: string | null;
  close_day: string | null;
  attempt: number | null;
  weights: TargetWeight[];
  cash: string | null;
  portfolios: Array<{ name: string; weight: string }>;
  portfolio_cash: string | null;
  allocation_trial: number | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface OrderRow {
  client_order_id: string;
  run_id: string;
  day: string;
  symbol: string;
  name?: string | null;
  side: "buy" | "sell";
  quantity: string;
  order_type: string;
  limit_price: string | null;
  order_value: string | null;
  result: "placed" | "place_failed" | "unknown" | "rejected";
  broker_status: string | null;
  submitted_at: string | null;
  reasons: string[];
  filled_quantity: string;
  average_price: string | null;
  filled_as_of: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface OrdersResponse extends DataResponse {
  from?: string;
  to?: string;
  orders: OrderRow[];
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface HistoryDay {
  day: string;
  equity: string;
  cash: string;
  holdings_value: string;
  taken_at: string;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface Transfer {
  day: string;
  amount: string;
  note: string;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface HistoryResponse extends DataResponse {
  from?: string;
  to?: string;
  baseline_equity: string | null;
  days: HistoryDay[];
  transfers: Transfer[];
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface HaltInfo {
  halted_at: string | null;
  reason: string | null;
  note?: string;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface SafetyResponse extends DataResponse {
  // 참: 정지됨, 거짓: 정지 안 됨, null: 모름(API가 매매 쪽의 위험 관리 설정을 모를 때, EngineApi 2.6).
  halted: boolean | null;
  halt: HaltInfo | null;
  settings_ok: boolean;
  today: string | null;
  limits: Record<string, string | number> | null;
  used: {
    ordered_value_today: string;
    order_count_today: number;
    day_start_equity: string | null;
    baseline_equity: string | null;
  } | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface StopResponse {
  status: string;
  stopped: boolean;
  already_halted: boolean;
  halt: HaltInfo | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface DashboardData {
  account: AccountResponse;
  targets: TargetsResponse;
  orders: OrdersResponse;
  history: HistoryResponse;
  safety: SafetyResponse;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export type LoadFailureKind =
  | "not_configured"
  | "unreachable"
  | "timeout"
  | "unauthorized"
  | "bad_response";

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface LoadFailure {
  kind: LoadFailureKind;
  message: string;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface DashboardResult {
  source: "engine" | "sample";
  fetchedAt: string;
  data: DashboardData | null;
  failure: LoadFailure | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface StopResult {
  // stopped: 엔진이 정지를 켰다고 답함. not_stopped: 정지되지 않은 것이 확실함.
  // maybe: 요청이 닿았는지, 엔진이 무엇을 했는지 모름(정지되지 않았을 수 있다).
  outcome: "stopped" | "not_stopped" | "maybe";
  stopped: boolean;
  alreadyHalted: boolean;
  haltedAt: string | null;
  message: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#42-자료의-모양
export interface DashboardSource {
  loadDashboard(): Promise<DashboardResult>;
  stopTrading(reason: string): Promise<StopResult>;
}

// preload(preload.cts)는 이 파일을 가져올 수 없어 같은 글을 적는다. 테스트가 둘이 같은지 본다.
// @doc: knowledge/semantic/design/Desktop.md#3-주-프로세스와-화면의-나눔
export const CHANNELS = {
  load: "dashboard:load",
  stop: "safety:stop",
} as const;

// 정지 까닭의 최대 길이(EngineApi.md 2.7).
// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기
export const MAX_REASON_LENGTH = 200;

// 회원 계정(M4-T2). 엔진 API 2.8~2.12의 모양이다. 비밀번호는 요청에만 있고 어디에도 담지 않는다.

// @doc: knowledge/semantic/design/Desktop.md#46-회원-계정
export type AuthStatus = "signed_in" | "signed_out" | "not_configured" | "broken";

// @doc: knowledge/semantic/design/Desktop.md#46-회원-계정
export interface AuthSessionResponse {
  status: AuthStatus;
  problem: string | null;
  // 가린 이메일(`a***@example.com`). 사용자 ID와 토큰은 오지 않는다.
  email: string | null;
  email_confirmed: boolean | null;
  owner_bound: boolean | null;
  owner_matches: boolean | null;
  uploads: "on" | "off" | null;
}

// @doc: knowledge/semantic/design/Desktop.md#46-회원-계정
export interface AuthSessionResult {
  session: AuthSessionResponse | null;
  failure: LoadFailure | null;
}

// @doc: knowledge/semantic/design/Desktop.md#46-회원-계정
export interface AuthResult {
  ok: boolean;
  // 실패의 까닭: 엔진 API 2.12의 `code`이거나 연결 실패의 `LoadFailureKind`. 성공이면 null.
  code: string | null;
  signedIn: boolean;
  needsConfirmation: boolean;
  email: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#46-회원-계정
export interface AuthSource {
  loadSession(): Promise<AuthSessionResult>;
  signIn(email: string, password: string): Promise<AuthResult>;
  signUp(email: string, password: string): Promise<AuthResult>;
  signOut(): Promise<AuthResult>;
}

export const AUTH_CHANNELS = {
  session: "auth:session",
  signIn: "auth:sign-in",
  signUp: "auth:sign-up",
  signOut: "auth:sign-out",
} as const;

// 엔진 API 2.12의 bad_request 기준과 같다.
export const MAX_CREDENTIAL_LENGTH = 1000;

// 키 관리(M4-T3). 엔진 API 2.13~2.16의 모양이다. 키 값은 넣기·바꾸기 요청에만 있고 어떤 응답에도 없다.

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export type KeyGroup = "broker" | "data" | "llm" | "notify" | "account";

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export interface KeyRow {
  name: string;
  group: KeyGroup;
  purpose: string;
  // live: 실전 계좌의 키(늘 시세에만 씀). paper: 모의투자. null: 계좌와 상관없음.
  mode: "live" | "paper" | null;
  use: "market_data_only" | "paper_orders" | "data" | "llm" | "notify" | "account";
  // 보관소에 있는지. 보관소가 깨졌으면 null(모름).
  stored: boolean | null;
  updated_at: string | null;
  services: string[];
}

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export interface KeysResponse {
  status: "ok" | "broken";
  problem: string | null;
  store_exists: boolean;
  live_keys: "market_data_only";
  keys: KeyRow[];
}

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export interface KeysResult {
  keys: KeysResponse | null;
  failure: LoadFailure | null;
}

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export interface KeyReach {
  service: string;
  key_file: string;
  when: string;
  command: string;
}

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export interface KeyChangeResult {
  ok: boolean;
  // 실패의 까닭: 엔진 API 2.16의 `code`이거나 연결 실패의 `LoadFailureKind`. 성공이면 null.
  code: string | null;
  name: string;
  // 넣기면 새로 만들었는지, 지우기면 있었는지. 모르면 null.
  created: boolean | null;
  existed: boolean | null;
  updatedAt: string | null;
  reaches: KeyReach[];
}

// @doc: knowledge/semantic/design/Desktop.md#47-키-관리
export interface KeySource {
  loadKeys(): Promise<KeysResult>;
  setKey(name: string, value: string): Promise<KeyChangeResult>;
  deleteKey(name: string): Promise<KeyChangeResult>;
}

export const KEY_CHANNELS = {
  list: "keys:list",
  set: "keys:set",
  delete: "keys:delete",
} as const;

// 엔진 API 2.13의 표의 이름과 차례. 주 프로세스는 이 밖의 이름을 엔진에 보내지 않는다.
export const KEY_NAMES = [
  "KIS_APP_KEY",
  "KIS_APP_SECRET",
  "KIS_PAPER_APP_KEY",
  "KIS_PAPER_APP_SECRET",
  "KIS_PAPER_ACCOUNT_NO",
  "DATA_GO_KR_API_KEY",
  "DART_API_KEY",
  "GEMINI_API_KEY",
  "TELEGRAM_BOT_TOKEN",
  "SUPABASE_PUBLISHABLE_KEY",
] as const;

// 엔진 API 2.14의 값 길이 한도.
export const MAX_KEY_VALUE_LENGTH = 4096;
