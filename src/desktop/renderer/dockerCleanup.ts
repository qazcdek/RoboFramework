// Docker 정리 화면의 글과 셈(Desktop.md 5.10). 켜짐·꺼짐은 엔진의 글이 아니라 enabled로 정한다.
// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면

import type {
  DockerCleanupChange,
  DockerCleanupLast,
  DockerCleanupPreview,
  DockerCleanupResult,
  DockerCleanupRun,
  DockerCleanupSettings,
  DockerCleanupStatus,
} from "../main/contract";
import { formatKst } from "./dashboard";

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export const CLEANUP_NOTE =
  "RoboFramework가 만든 이미지 가운데 이름이 없고 어느 컨테이너도 쓰지 않는 것만 지운다. 쓰는 이미지(멈춘 컨테이너 포함), 이름이 붙은 이미지, 다른 프로젝트의 이미지는 지우지 않는다. 빌드 캐시는 따로 켰을 때만 지운다.";

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export const TURNED_OFF_ALERT =
  "켜져 있던 Docker 정리가 꺼졌다. 설정을 바꾸다 실패해 엔진이 정리를 껐다. 정리를 다시 켜려면 설정을 확인하고 다시 켠다.";

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export const OFF_CONFIRM = "Docker 정리를 끌까요? 예약을 지우고 더 지우지 않는다. 이미 지운 것은 돌아오지 않는다.";

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function ON_CONFIRM(cacheOn: boolean): string[] {
  const lines = ["Docker 정리를 켤까요? 정한 주기마다 쓰지 않는 RoboFramework 이미지를 지운다. 쓰는 이미지와 다른 프로젝트의 이미지는 지우지 않는다."];
  if (cacheOn) {
    lines.push("빌드 캐시도 지운다(다른 프로젝트의 것도).");
  }
  return lines;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function CACHE_CONFIRM(days: number): string {
  return `빌드 캐시도 지울까요? 빌드 캐시는 컴퓨터 전체가 함께 쓰는 것이라 다른 프로젝트의 빌드 캐시도 ${days}일보다 오래되면 지워진다. 지운 뒤 처음 빌드는 오래 걸린다.`;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function RUN_CONFIRM(cache: { enabled: boolean; older_than_days: number } | null): string[] {
  const lines = [
    "지금 정리할까요? 쓰지 않는 RoboFramework 이미지를 지운다(미리 보기로 먼저 볼 수 있다). 쓰는 이미지와 다른 프로젝트의 이미지는 지우지 않는다. 30분까지 걸릴 수 있고, 지운 것은 돌아오지 않는다.",
  ];
  if (cache?.enabled) {
    lines.push(`빌드 캐시도 ${cache.older_than_days}일보다 오래된 것을 지운다(다른 프로젝트의 것도).`);
  }
  return lines;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export const REWRITE_CONFIRM = "깨진 설정 파일을 이 값으로 새로 쓴다. 정리는 꺼진 채다. 켜려면 그 뒤에 켠다.";

// 깨진 설정을 새로 쓸 때의 처음 값.
// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export const DEFAULT_SETTINGS: DockerCleanupSettings = {
  enabled: false,
  schedule: "weekly",
  weekday: "sun",
  time: "04:30",
  build_cache: { enabled: false, older_than_days: 14 },
};

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function formatBytes(value: unknown): string {
  // docker처럼 1000 단위다. 글(docker의 표기)이면 그대로 쓴다.
  if (typeof value === "string" && value.trim() !== "") {
    return value;
  }
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    return "—";
  }
  const units: Array<[number, string]> = [
    [1e12, "TB"],
    [1e9, "GB"],
    [1e6, "MB"],
    [1e3, "kB"],
  ];
  for (const [size, unit] of units) {
    if (value >= size) {
      const scaled = value / size;
      return `${scaled >= 100 ? Math.round(scaled) : Math.round(scaled * 10) / 10}${unit}`;
    }
  }
  return `${Math.round(value)}B`;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export const WEEKDAYS: Array<[string, string]> = [
  ["mon", "월요일"],
  ["tue", "화요일"],
  ["wed", "수요일"],
  ["thu", "목요일"],
  ["fri", "금요일"],
  ["sat", "토요일"],
  ["sun", "일요일"],
];

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function scheduleLabel(settings: Pick<DockerCleanupSettings, "schedule" | "weekday" | "time">): string {
  if (settings.schedule === "daily") {
    return `매일 ${settings.time}`;
  }
  if (settings.schedule === "weekly") {
    const day = WEEKDAYS.find(([code]) => code === settings.weekday)?.[1] ?? settings.weekday;
    return `매주 ${day} ${settings.time}`;
  }
  return `${settings.schedule} ${settings.time}`;
}

const MESSAGES: Record<string, string> = {
  internal: "엔진 안에서 오류가 났다.",
  cleanup_busy: "정리나 설정 바꾸기가 이미 도는 중이다. 끝난 뒤 다시 한다.",
  cleanup_disabled: "정리가 꺼져 있어 지금 정리할 수 없다. 먼저 켠다.",
  cleanup_settings_broken: "설정 파일이 깨져 있다. 끄거나 다섯 칸을 모두 정해 새로 쓴다.",
  cleanup_settings_unwritable: "설정 파일을 쓰지 못했다.",
  cleanup_failed: "정리 도구가 답 없이 끝났다.",
  schedule_failed: "예약을 걸거나 지우지 못했다.",
  docker_unavailable: "Docker가 없거나 멈춰 있다. Docker를 켠 뒤 다시 한다.",
  cleanup_timeout: "정리 도구가 120초 안에 끝나지 않았다.",
  not_configured: "엔진 연결 설정이 없다.",
  unreachable: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다.",
  timeout: "엔진이 제한 시간 안에 답하지 않았다.",
  unauthorized: "엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 다시 한다.",
  bad_response: "엔진의 답을 읽을 수 없다.",
  not_found: "엔진이 낡아 Docker 정리를 모른다. 엔진을 새 판으로 바꾼다.",
  http_404: "엔진이 낡아 Docker 정리를 모른다. 엔진을 새 판으로 바꾼다.",
};

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function cleanupMessage(code: string, message?: string | null): string {
  if (code === "bad_request") {
    return message ? `값이 틀렸다(엔진의 글: ${message}).` : "값이 틀렸다.";
  }
  return MESSAGES[code] ?? `Docker 정리를 하지 못했다(${code}).`;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function failureText(item: unknown): string {
  if (typeof item === "string") {
    return item;
  }
  if (typeof item === "object" && item !== null && !Array.isArray(item)) {
    const record = item as Record<string, unknown>;
    // 도구는 무엇이 실패했는지를 what("image <ID>", "build cache", "docker", "lock")에, 까닭을 detail에 담는다(Deploy.md 16.4).
    const what = typeof record.what === "string" && record.what !== "" ? record.what : null;
    if (typeof record.detail === "string") {
      return what === null ? record.detail : `${what}: ${record.detail}`;
    }
  }
  let text: string;
  try {
    text = JSON.stringify(item) ?? String(item);
  } catch {
    text = String(item);
  }
  return text.length > 200 ? `${text.slice(0, 200)}…` : text;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function lastLines(last: DockerCleanupLast | null): { lines: string[]; warnings: string[] } {
  if (last === null) {
    return { lines: ["정리한 적이 없다."], warnings: [] };
  }
  const when = last.at ? formatKst(last.at) : "때 모름";
  const images = Array.isArray(last.images) ? last.images.length : 0;
  const imageLine = images === 0 ? "지울 이미지가 없었다" : `이미지 ${images}개, ${formatBytes(last.image_bytes)}를 되찾음`;
  const lines: string[] = [];
  const warnings: string[] = [];
  const failures = Array.isArray(last.failures) ? last.failures : [];
  const isLock = (item: unknown): boolean => typeof item === "object" && item !== null && (item as Record<string, unknown>).what === "lock";
  if (failures.length > 0 && failures.every(isLock)) {
    // 예약된 정리와 앱의 정리가 겹친 것이다. 고장이 아니다.
    lines.push(`마지막 정리: ${when} · 다른 정리가 돌고 있어 이번에는 하지 않았다.`);
    return { lines, warnings };
  }
  if (last.status === "done") {
    lines.push(`마지막 정리: ${when} · 끝남 · ${imageLine}`);
  } else if (last.status === "partial") {
    warnings.push(`마지막 정리: ${when} · 일부 실패 · ${imageLine}`);
  } else if (last.status === "failed") {
    warnings.push(`마지막 정리: ${when} · 실패(지우지 못했다)`);
  } else if (last.status === "disabled") {
    lines.push(`마지막 정리: ${when} · 꺼져 있어 정리하지 않았다.`);
  } else if (last.status === "unreadable") {
    warnings.push(`정리 기록을 읽지 못했다(${last.error ?? "까닭 모름"}).`);
  } else {
    lines.push(`마지막 정리: ${when} · 결과: ${last.status ?? "모름"} · ${imageLine}`);
  }
  const reclaimed = last.build_cache?.reclaimed;
  if (reclaimed !== null && reclaimed !== undefined) {
    lines.push(`빌드 캐시 ${formatBytes(reclaimed)}를 되찾음`);
  }
  if (failures.length > 0) {
    warnings.push(`실패 ${failures.length}건:`, ...failures.map(failureText));
  }
  return { lines, warnings };
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export interface CleanupView {
  tone: "on" | "off" | "broken" | "unknown";
  headline: string;
  lines: string[];
  warnings: string[];
  // 켜짐 참, 꺼짐 거짓, 깨짐·모름은 null.
  enabled: boolean | null;
  running: boolean;
  failure: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function cleanupView(result: DockerCleanupResult<DockerCleanupStatus> | null): CleanupView {
  if (result === null) {
    return { tone: "unknown", headline: "Docker 정리 상태를 읽는 중", lines: [], warnings: [], enabled: null, running: false, failure: null };
  }
  if (result.data === null) {
    const code = result.failure?.code ?? "bad_response";
    return { tone: "unknown", headline: "Docker 정리: 모름", lines: [], warnings: [], enabled: null, running: false, failure: cleanupMessage(code, result.failure?.message) };
  }
  const status = result.data;
  const lines: string[] = [];
  const warnings: string[] = [];
  const settings = status.settings;
  let tone: CleanupView["tone"];
  let headline: string;
  if (settings === null) {
    tone = "broken";
    headline = "Docker 정리: 설정이 깨짐";
    warnings.push(`설정 파일이 깨져 정리가 돌지 않는다: ${status.settings_error ?? "까닭 모름"}`);
    lines.push("끄기는 할 수 있다. 아래의 다섯 칸을 모두 정해 새로 쓰면 꺼진 채로 고쳐진다.");
  } else {
    tone = settings.enabled ? "on" : "off";
    headline = settings.enabled ? "Docker 정리: 켜짐" : "Docker 정리: 꺼짐";
    lines.push(`주기: ${scheduleLabel(settings)}${settings.enabled ? "" : " (꺼져 있어 돌지 않음)"}`);
    const installed = status.schedule?.installed;
    if (settings.enabled && installed === false) {
      warnings.push("켜져 있는데 예약이 걸려 있지 않다. 설정을 다시 저장하면 다시 건다.");
    }
    if (!settings.enabled && installed === true) {
      warnings.push("꺼져 있는데 예약 파일이 남아 있다. 남은 예약이 돌아도 정리가 꺼져 있어 아무것도 지우지 않는다. 다시 끄면 치운다.");
    }
    if (settings.build_cache.enabled) {
      warnings.push(`빌드 캐시: ${settings.build_cache.older_than_days}일보다 오래된 것을 지움(다른 프로젝트의 빌드 캐시도 지워진다)`);
    } else {
      lines.push("빌드 캐시: 지우지 않음");
    }
  }
  if (status.running) {
    lines.push(`지금 정리하는 중(${status.run_started_at ? formatKst(status.run_started_at) : "시각 모름"}에 시작). 30분까지 걸릴 수 있다.`);
  }
  const last = lastLines(status.last);
  lines.push(...last.lines);
  warnings.push(...last.warnings);
  if (status.last_request !== null) {
    const at = status.last_request.at ? formatKst(status.last_request.at) : "때 모름";
    warnings.push(`앱에서 시작한 정리가 기록을 남기지 못하고 끝났다(${at}): ${status.last_request.error ?? "까닭 모름"}`);
  }
  return { tone, headline, lines, warnings, enabled: settings === null ? null : settings.enabled, running: status.running, failure: null };
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function previewLines(result: DockerCleanupResult<DockerCleanupPreview>): { lines: string[]; warnings: string[] } {
  if (result.data === null) {
    const code = result.failure?.code ?? "bad_response";
    const lines = [cleanupMessage(code, result.failure?.message)];
    if (code === "docker_unavailable" && result.failure?.message) {
      lines.push(`엔진의 글: ${result.failure.message}`);
    }
    return { lines: [], warnings: lines };
  }
  const preview = result.data;
  const lines: string[] = [];
  const warnings: string[] = [];
  if (!preview.enabled) {
    warnings.push("정리가 꺼져 있어 지금은 아무것도 지우지 않는다.");
  }
  lines.push(
    preview.images.length === 0
      ? "지금 정리하면 지울 이미지가 없다."
      : `지금 정리하면 이미지 ${preview.images.length}개, 어림 ${formatBytes(preview.image_bytes)}를 지운다(층을 함께 쓰는 이미지는 실제보다 크게 셀 수 있다).`,
  );
  if (preview.skipped_in_use > 0) {
    lines.push(`쓰는 중이라 지우지 않는 이미지 ${preview.skipped_in_use}개.`);
  }
  lines.push("쓰는 이미지와 다른 프로젝트의 이미지는 지우지 않는다.");
  const cache = preview.build_cache;
  if (cache?.enabled) {
    warnings.push(
      `빌드 캐시: ${cache.older_than_days ?? "?"}일보다 오래된 것을 지운다. 다른 프로젝트의 빌드 캐시도 지워진다. 전체 ${formatBytes(cache.total)}, 되찾을 수 있는 크기 ${formatBytes(cache.reclaimable)}(날수로 가리기 전).`,
    );
  } else if (cache) {
    lines.push(`빌드 캐시는 지우지 않는다(지금 전체 ${formatBytes(cache.total)}).`);
  }
  return { lines, warnings };
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export interface ChangeLines {
  alert: string | null;
  lines: string[];
  failed: boolean;
}

function enabledWord(enabled: boolean): string {
  return enabled ? "켜져" : "꺼져";
}

// before: 보내기 전의 켜짐. turningOff: 끄기를 보냈는지(그때 꺼진 것은 알릴 일이 아니다).
// reread: unknown 뒤 다시 읽은 상태(없으면 아직 읽지 않음, null이면 읽지 못함).
// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function changeLines(
  change: DockerCleanupChange,
  before: boolean | null,
  turningOff: boolean,
  reread?: DockerCleanupResult<DockerCleanupStatus> | null,
): ChangeLines {
  if (change.outcome === "changed") {
    const enabled = change.status?.settings?.enabled;
    const now = enabled === undefined ? "설정이 깨짐" : enabled ? "켜짐" : "꺼짐";
    return { alert: null, lines: [`바꿨다. Docker 정리: ${now}.`], failed: false };
  }
  const why = change.code === null ? "까닭 모름" : cleanupMessage(change.code, change.message);
  // state 없는 internal은 엔진이 바꾸는 도중에 오류가 났을 수 있어 상태를 모른다(4.11).
  const internal = change.outcome === "refused" && change.state === null && change.code === "internal";
  if (change.outcome === "refused" && !internal) {
    const state = change.state;
    if (state === null) {
      return { alert: null, lines: [`${why} 상태는 그대로다.`], failed: true };
    }
    const lines: string[] = [];
    // 엔진의 글이나 outcome의 이름이 아니라 enabled로 지금 상태를 쓴다.
    if (state.enabled === null) {
      lines.push(`바꾸지 못했다(${why.replace(/\.$/, "")}). 켜져 있는지 확인하지 못했다. 다시 읽어 확인한다.`);
    } else {
      lines.push(`바꾸지 못했다(${why.replace(/\.$/, "")}). Docker 정리는 지금 ${enabledWord(state.enabled)} 있다.`);
    }
    // 켜져 있으면 예약이 남은 것이 정상이라 붙이지 않는다.
    if (state.schedule_installed === true && state.enabled !== true) {
      lines.push("예약 파일이 남아 있다. 정리가 꺼져 있으면 남은 예약이 돌아도 지우지 않는다. 다시 끄면 치운다.");
    }
    const alert = before === true && state.enabled === false && !turningOff ? TURNED_OFF_ALERT : null;
    return { alert, lines, failed: true };
  }
  const lines = [
    internal ? `바꾸지 못했다(${why.replace(/\.$/, "")}). 엔진 안에서 오류가 나 지금 상태를 모른다. 상태를 다시 읽는다.` : "답을 받지 못해 바뀌었는지 모른다. 상태를 다시 읽는다.",
  ];
  let alert: string | null = null;
  if (reread !== undefined) {
    const enabled = reread?.data?.settings?.enabled;
    if (reread === null || reread.data === null) {
      lines.push("다시 읽지 못해 지금 상태를 모른다.");
    } else if (enabled === undefined) {
      lines.push("다시 읽어 보니 설정 파일이 깨져 있다.");
    } else {
      lines.push(`다시 읽어 보니 Docker 정리는 ${enabledWord(enabled)} 있다.`);
      if (before === true && enabled === false && !turningOff) {
        alert = TURNED_OFF_ALERT;
      }
    }
  }
  return { alert, lines, failed: true };
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function runLine(run: DockerCleanupRun): { text: string; failed: boolean } {
  if (run.outcome === "started") {
    return { text: `정리를 시작했다(${run.startedAt ? formatKst(run.startedAt) : "시각 모름"}).`, failed: false };
  }
  if (run.outcome === "refused") {
    if (run.code === "cleanup_busy") {
      return { text: "이미 정리하는 중이다.", failed: true };
    }
    return { text: cleanupMessage(run.code ?? "bad_response", run.message), failed: true };
  }
  return { text: "답을 받지 못해 정리가 시작됐는지 모른다. 상태를 다시 읽는다.", failed: true };
}

// 이 화면에서 시작한 정리가 끝났을 때의 결과 줄. 새 기록의 status를 따른다.
// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function finishedLine(status: DockerCleanupStatus, requestBefore: string | null): { text: string; failed: boolean } {
  const request = status.last_request;
  if (request !== null && (request.at ?? null) !== requestBefore) {
    return { text: "정리가 기록을 남기지 못하고 끝났다. 위의 글을 본다.", failed: true };
  }
  const last = status.last;
  const failures = Array.isArray(last?.failures) ? last.failures : [];
  const lock = failures.length > 0 && failures.every((item) => typeof item === "object" && item !== null && (item as Record<string, unknown>).what === "lock");
  if (lock) {
    return { text: "다른 정리가 돌고 있어 이번에는 하지 않고 끝났다.", failed: false };
  }
  switch (last?.status) {
    case "done":
      return { text: "정리가 끝났다. 위의 마지막 정리를 본다.", failed: false };
    case "partial":
      return { text: "정리가 일부 실패로 끝났다. 위의 실패 줄을 본다.", failed: true };
    case "failed":
      return { text: "정리가 실패로 끝났다. 위의 실패 줄을 본다.", failed: true };
    case "disabled":
      return { text: "정리가 꺼져 있어 하지 않고 끝났다.", failed: true };
    default:
      return { text: "정리가 끝났다. 위의 마지막 정리를 본다.", failed: false };
  }
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function runBlocked(view: CleanupView, busy: boolean): string | null {
  if (view.tone === "unknown") {
    return "상태를 읽지 못해 정리할 수 없다.";
  }
  if (view.tone === "broken") {
    return "설정 파일이 깨져 정리할 수 없다.";
  }
  if (view.running) {
    return "이미 정리하는 중이다.";
  }
  if (view.enabled === false) {
    return "정리가 꺼져 있어 지금 정리할 수 없다. 먼저 켠다.";
  }
  if (busy) {
    return "요청 중이다.";
  }
  return null;
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function timeProblem(time: string): string | null {
  return /^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(time) ? null : "시각은 00:00~23:59의 HH:MM으로 쓴다.";
}

// @doc: knowledge/semantic/design/Desktop.md#510-docker-정리-화면
export function daysProblem(days: number): string | null {
  return Number.isInteger(days) && days >= 1 && days <= 3650 ? null : "날수는 1~3650의 정수로 쓴다.";
}
