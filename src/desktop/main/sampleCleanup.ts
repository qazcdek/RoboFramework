// 예시 Docker 정리(Desktop.md 4.11). 메모리에만 두고 docker와 엔진을 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리

import type {
  DockerCleanupChange,
  DockerCleanupLast,
  DockerCleanupPatch,
  DockerCleanupPreview,
  DockerCleanupResult,
  DockerCleanupRun,
  DockerCleanupSettings,
  DockerCleanupSource,
  DockerCleanupStatus,
} from "./contract.js";

// 주소의 `&cleanup=<장면>`으로 고른다. 없거나 모르는 값이면 on(켜짐, 마지막 정리 끝남).
// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export const SAMPLE_CLEANUP_SCENES = [
  "on",
  "off",
  "never",
  "broken",
  "nodocker",
  "running",
  "failed",
  "lock",
  "disabled",
  "turnoff",
  "unknownstate",
  "slow",
  "down",
] as const;

const GB = 1_000_000_000;
const SETTINGS_FILE = "/home/me/.config/roboframework/docker-cleanup.json";
const LOG_FILE = "/home/me/.local/state/roboframework/docker-cleanup.jsonl";

function defaults(enabled: boolean): DockerCleanupSettings {
  return { enabled, schedule: "weekly", weekday: "sun", time: "04:30", build_cache: { enabled: false, older_than_days: 14 } };
}

function doneLast(at: string, sizes: number[], failures: unknown[] = []): DockerCleanupLast {
  return {
    at,
    status: failures.length === 0 ? "done" : "partial",
    images: sizes.map((size, i) => ({ id: `sha256:${String(i + 1).repeat(12)}`, size })),
    image_bytes: sizes.reduce((sum, size) => sum + size, 0),
    build_cache: { enabled: false, older_than_days: 14, reclaimed: null },
    failures,
  };
}

// @doc: knowledge/semantic/design/Desktop.md#411-docker-정리
export function sampleDockerCleanup(scene: string | null, now: () => Date = () => new Date(), runMs = 1500): DockerCleanupSource {
  const chosen = (SAMPLE_CLEANUP_SCENES as readonly string[]).includes(scene ?? "") ? (scene as string) : "on";
  let settings: DockerCleanupSettings | null =
    chosen === "broken" ? null : defaults(!(chosen === "off" || chosen === "disabled"));
  // disabled 장면: 꺼진 뒤 남은 예약이 돌아 "꺼져 있어 하지 않음"을 남겼다.
  let installed = chosen !== "off" && chosen !== "broken";
  let last: DockerCleanupLast | null =
    chosen === "off" || chosen === "never"
      ? null
      : chosen === "failed"
        ? doneLast("2027-01-10T04:30:02+09:00", [2.1 * GB], [{ what: "image sha256:333333333333", detail: "conflict: unable to remove image, it is being used by a stopped container" }])
        : chosen === "lock"
          ? { at: "2027-01-12T04:30:01+09:00", status: "failed", images: [], image_bytes: 0, build_cache: { enabled: false, older_than_days: 14, reclaimed: null }, failures: [{ what: "lock", detail: "another cleanup run holds the lock" }] }
          : chosen === "disabled"
            ? { at: "2027-01-12T04:30:00+09:00", status: "disabled", images: [], image_bytes: 0, build_cache: { enabled: false, older_than_days: 14, reclaimed: null }, failures: [] }
            : doneLast("2027-01-10T04:30:02+09:00", [4.1 * GB, 2.1 * GB]);
  let running = chosen === "running";
  let runStartedAt: string | null = running ? "2027-01-12T13:00:00+09:00" : null;
  const lastRequest =
    chosen === "failed" ? { action: "run", at: "2027-01-11T09:12:00+09:00", error: "docker-cleanup run took more than 1800 seconds" } : null;

  function status(): DockerCleanupStatus {
    return {
      settings: settings === null ? null : structuredClone(settings),
      settings_error: settings === null ? "docker-cleanup.json: unknown key 'scheduel'" : null,
      schedule: { kind: "systemd-user", installed, unit: "roboframework-docker-cleanup.timer" },
      last: last === null ? null : structuredClone(last),
      running,
      run_started_at: running ? runStartedAt : null,
      last_request: lastRequest,
      settings_file: SETTINGS_FILE,
      log_file: LOG_FILE,
    };
  }

  function down<T>(): DockerCleanupResult<T> {
    return { data: null, failure: { code: "unreachable", message: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다." } };
  }

  return {
    async loadDockerCleanup(): Promise<DockerCleanupResult<DockerCleanupStatus>> {
      return chosen === "down" ? down() : { data: status(), failure: null };
    },

    async previewDockerCleanup(): Promise<DockerCleanupResult<DockerCleanupPreview>> {
      if (chosen === "down") {
        return down();
      }
      if (chosen === "nodocker") {
        return { data: null, failure: { code: "docker_unavailable", message: "docker is not running: Cannot connect to the Docker daemon" } };
      }
      if (settings === null) {
        return { data: null, failure: { code: "cleanup_settings_broken", message: "the cleanup settings are broken" } };
      }
      return {
        data: {
          enabled: settings.enabled,
          images: [{ id: "sha256:444444444444", size: 3.4 * GB }, { id: "sha256:555555555555", size: 1.2 * GB }],
          image_bytes: 4.6 * GB,
          skipped_in_use: 2,
          build_cache: { ...settings.build_cache, total: "15.2GB", reclaimable: "12.3GB" },
        },
        failure: null,
      };
    },

    async setDockerCleanup(patch: DockerCleanupPatch): Promise<DockerCleanupChange> {
      if (chosen === "down") {
        return { outcome: "refused", status: null, state: null, code: "unreachable", message: "엔진에 닿지 못했다." };
      }
      if (running) {
        return { outcome: "refused", status: null, state: null, code: "cleanup_busy", message: "a cleanup run is already in progress" };
      }
      const wasOn = settings?.enabled === true;
      if (settings === null) {
        const full = patch.enabled !== undefined && patch.schedule !== undefined && patch.weekday !== undefined && patch.time !== undefined &&
          patch.build_cache?.enabled !== undefined && patch.build_cache.older_than_days !== undefined;
        if (Object.keys(patch).length === 1 && patch.enabled === false) {
          installed = false;
          return { outcome: "changed", status: status(), state: null, code: null, message: null };
        }
        if (!full) {
          return { outcome: "refused", status: null, state: null, code: "cleanup_settings_broken", message: "the cleanup settings are broken" };
        }
        settings = defaults(false);
      }
      const next: DockerCleanupSettings = {
        ...settings,
        ...(patch.enabled === undefined ? {} : { enabled: patch.enabled }),
        ...(patch.schedule === undefined ? {} : { schedule: patch.schedule }),
        ...(patch.weekday === undefined ? {} : { weekday: patch.weekday }),
        ...(patch.time === undefined ? {} : { time: patch.time }),
        build_cache: { ...settings.build_cache, ...(patch.build_cache ?? {}) },
      };
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(next.time) || !["daily", "weekly"].includes(next.schedule)) {
        return { outcome: "refused", status: null, state: null, code: "bad_request", message: "time must be HH:MM" };
      }
      if (chosen === "turnoff" && wasOn) {
        settings = { ...next, enabled: false };
        installed = false;
        return {
          outcome: "refused",
          status: null,
          state: { outcome: "turned_off", enabled: false, schedule_installed: false },
          code: "schedule_failed",
          message: "cleanup that was on is now off: systemctl --user enable failed",
        };
      }
      if (chosen === "unknownstate") {
        return {
          outcome: "refused",
          status: null,
          state: { outcome: "unknown", enabled: null, schedule_installed: true },
          code: "cleanup_failed",
          message: "docker-cleanup enable ended without JSON and the settings cannot be read",
        };
      }
      settings = next;
      installed = next.enabled;
      if (chosen === "slow") {
        return { outcome: "unknown", status: null, state: null, code: "timeout", message: "엔진이 제한 시간 안에 답하지 않았다." };
      }
      return { outcome: "changed", status: status(), state: null, code: null, message: null };
    },

    async runDockerCleanup(): Promise<DockerCleanupRun> {
      if (chosen === "down") {
        return { outcome: "refused", startedAt: null, code: "unreachable", message: "엔진에 닿지 못했다." };
      }
      if (settings === null) {
        return { outcome: "refused", startedAt: null, code: "cleanup_settings_broken", message: "the cleanup settings are broken" };
      }
      if (running) {
        return { outcome: "refused", startedAt: null, code: "cleanup_busy", message: `a cleanup run is already in progress since ${runStartedAt}` };
      }
      if (!settings.enabled) {
        return { outcome: "refused", startedAt: null, code: "cleanup_disabled", message: "cleanup is off" };
      }
      running = true;
      runStartedAt = now().toISOString();
      setTimeout(() => {
        running = false;
        last = doneLast(now().toISOString(), [3.4 * GB, 1.2 * GB]);
      }, runMs);
      return { outcome: "started", startedAt: runStartedAt, code: null, message: null };
    },
  };
}
