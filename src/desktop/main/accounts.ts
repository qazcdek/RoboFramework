// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌

import type { DataResponse } from "./contract.js";

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export type TradingAccount = "paper" | "live";

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export interface AccountEntry {
  account: TradingAccount;
  setup: "ready" | "partial" | "not_given";
  missing: string[];
}

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export type AccountsResult =
  | { kind: "supported"; accounts: AccountEntry[] }
  | { kind: "legacy" }
  | { kind: "unknown"; message: string };

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export interface LiveToday extends DataResponse {
  account: "live";
  day: string;
  question: { state: string | null; asked_at: string | null; expires_at: string | null };
  order: { state: string | null; detail: string | null };
  lock: { state: string | null; since: string | null; cause: string | null; message: string | null };
  permit: { state: string | null; level: string | null; from: string | null; until: string | null; max_account_value: string | null };
}

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export type AccountOutcomes<T> = Partial<Record<TradingAccount, T>>;

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export interface AccountStopOutcome {
  stopped: boolean | null;
  already_halted: boolean | null;
  code: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export interface AccountAutoOutcome {
  enabled: boolean | null;
  code: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export interface FileReach {
  status: "same" | "different" | "unknown";
  code: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export interface AccountReachReport {
  status: FileReach["status"];
  accounts: AccountOutcomes<{ halt: FileReach; auto_trading: FileReach }>;
}

// @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌
export function isTradingAccount(value: unknown): value is TradingAccount {
  return value === "paper" || value === "live";
}
