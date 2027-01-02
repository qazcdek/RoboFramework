// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export interface InstalledSettings {
  readonly endpoint: string;
  readonly tokenFile: string | null;
}

// 주 프로세스에서만 쓴다. 설정의 객체는 명시적으로 다시 연결해도 바뀐다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export interface InstalledConnection {
  readonly settings: InstalledSettings;
  readonly credentialsId: number | null;
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export interface InstalledHealth {
  state: "compatible" | "mismatch" | "not_configured" | "unreachable" | "token" | "unknown";
  apiVersion: number | null;
  engineVersion: string | null;
  connectionId: number | null;
  credentialsId: number | null;
  tokenReadableByOthers: boolean;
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
  | { state: "current" | "none" | "unavailable" | "rate_limited" | "disabled" };

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export interface InstalledBridge {
  status(): Promise<InstalledStatus>;
  saveEndpoint(endpoint: string): Promise<boolean>;
  chooseTokenFile(): Promise<"saved" | "cancelled" | "failed">;
  reconnect(): Promise<void>;
  folders(connectionId: number, notBefore?: number | null): Promise<EngineFolders>;
  release(manual: boolean): Promise<ReleaseStatus>;
  openRelease(): Promise<void>;
}
