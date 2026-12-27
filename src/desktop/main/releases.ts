// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { gt, prerelease, rcompare, valid } from "semver";

import { writeInstalledJson } from "./installed.js";
import type { ReleaseStatus } from "./installedTypes.js";

const REPOSITORY = "qazcdek/RoboFramework";
const RELEASES = `https://api.github.com/repos/${REPOSITORY}/releases?per_page=100`;
const PAGE = `https://github.com/${REPOSITORY}/releases/tag/desktop-v`;
const DAY = 24 * 60 * 60 * 1000;
const FILE = "desktop-release-check.json";

function assetName(version: string, platform: NodeJS.Platform, arch: string): string | null {
  if (platform === "darwin" && (arch === "arm64" || arch === "x64")) {
    return `RoboFramework-${version}-macos-${arch}.dmg`;
  }
  return platform === "linux" && arch === "x64" ? `roboframework-desktop_${version}_amd64.deb` : null;
}

function stableVersion(text: unknown): text is string {
  return typeof text === "string" && valid(text) === text && prerelease(text) === null;
}

function offered(versions: string[], current: string): ReleaseStatus {
  const latest = versions.sort(rcompare)[0];
  if (latest === undefined) {
    return { state: "none" };
  }
  return gt(latest, current) ? { state: "available", version: latest, page: `${PAGE}${encodeURIComponent(latest)}` } : { state: "current" };
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export async function createReleaseChecker(
  directory: string,
  version: string,
  open: (url: string) => Promise<void>,
  deps: { fetch: typeof fetch; now: () => number; platform: NodeJS.Platform; arch: NodeJS.Architecture; enabled?: boolean } =
    { fetch, now: Date.now, platform: process.platform, arch: process.arch },
) {
  if (deps.enabled !== true) {
    return {
      async check(_manual: boolean): Promise<ReleaseStatus> { return { state: "disabled" }; },
      async open(): Promise<void> {},
    };
  }
  let saved = { at: 0, until: 0, versions: [] as string[], state: "unavailable" as ReleaseStatus["state"] };
  try {
    const data = JSON.parse(await readFile(join(directory, FILE), "utf8"));
    if (Number.isFinite(data.at) && Number.isFinite(data.until) && Array.isArray(data.versions) && data.version === version) {
      saved = {
        at: data.at, until: Math.min(data.until, deps.now() + DAY, data.at + DAY), versions: data.versions.filter(stableVersion),
        state: data.state === "unavailable" || data.state === "rate_limited" ? data.state : "none",
      };
    }
  } catch {
    // No cached release check yet.
  }

  const latest = (): ReleaseStatus => saved.state === "unavailable" || saved.state === "rate_limited"
    ? { state: saved.state } : offered(saved.versions, version);
  let pending: Promise<ReleaseStatus> | null = null;

  async function read(at: number): Promise<ReleaseStatus> {
    saved = { at, until: 0, versions: [], state: "unavailable" };
    try {
      const response = await deps.fetch(RELEASES, { signal: AbortSignal.timeout(5000), redirect: "error" });
      const retry = response.headers.get("retry-after");
      if (response.status === 429 || (response.status === 403 && (retry !== null || response.headers.get("x-ratelimit-remaining") === "0"))) {
        const reset = Number(response.headers.get("x-ratelimit-reset")) * 1000;
        const retryAt = retry === null ? 0 : /^\d+$/.test(retry) ? at + Number(retry) * 1000 : Date.parse(retry);
        saved.until = Math.min(at + DAY, Math.max(at + 60000, reset || 0, retryAt || 0, reset || retryAt ? 0 : at + DAY / 24));
        saved.state = "rate_limited";
      } else if (response.ok) {
        const feed: unknown = await response.json();
        if (Array.isArray(feed)) {
          for (const release of feed) {
            if (!release || release.draft !== false || release.prerelease !== false ||
                typeof release.tag_name !== "string" || !release.tag_name.startsWith("desktop-v")) {
              continue;
            }
            const candidate = release.tag_name.slice("desktop-v".length);
            if (stableVersion(candidate) && Array.isArray(release.assets) &&
                release.assets.some((asset: { name?: unknown } | null) => asset?.name === assetName(candidate, deps.platform, deps.arch))) {
              saved.versions.push(candidate);
            }
          }
          saved.state = "none";
        }
      }
    } catch {
      // The last check failed, so the UI cannot assert that this version is current.
    }
    await writeInstalledJson(directory, FILE, { ...saved, version }).catch(() => undefined);
    return latest();
  }

  return {
    check(manual: boolean): Promise<ReleaseStatus> {
      const now = deps.now();
      if (pending !== null) {
        return pending;
      }
      if (!stableVersion(version) || assetName(version, deps.platform, deps.arch) === null) {
        return Promise.resolve({ state: "unavailable" });
      }
      if (now < saved.until || (!manual && saved.at > 0 && now - saved.at < DAY)) {
        return Promise.resolve(latest());
      }
      pending = read(now).finally(() => { pending = null; });
      return pending;
    },
    async open(): Promise<void> {
      const result = latest();
      if (result.state === "available") {
        await open(result.page);
      }
    },
  };
}
