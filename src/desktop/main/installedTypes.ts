// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export interface InstalledSettings {
  readonly endpoint: string;
  readonly tokenFile: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export interface InstalledHealth {
  state: "compatible" | "mismatch" | "not_configured" | "unreachable" | "token" | "unknown";
  apiVersion: number | null;
  engineVersion: string | null;
}

export const SUPPORTED_API_VERSION = 1;

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export type EngineFolders = "same" | "different" | "unknown";

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export interface InstalledStatus {
  endpoint: string;
  hasTokenFile: boolean;
  appVersion: string;
  health: InstalledHealth;
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export type ReleaseStatus =
  | { state: "available"; version: string; page: string }
  | { state: "current" | "none" | "unavailable" | "rate_limited" };

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export interface InstalledBridge {
  status(): Promise<InstalledStatus>;
  saveEndpoint(endpoint: string): Promise<boolean>;
  chooseTokenFile(): Promise<boolean>;
  reconnect(): Promise<void>;
  folders(): Promise<EngineFolders>;
  release(manual: boolean): Promise<ReleaseStatus>;
  openRelease(): Promise<void>;
}
