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
  halted: boolean;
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
