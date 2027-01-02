// Docker 정리 화면의 글과 셈을 검사한다. 켜짐·꺼짐은 엔진의 글이 아니라 enabled로 정한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { DockerCleanupChange, DockerCleanupStatus } from "../../../../src/desktop/main/contract";
import {
  changeLines,
  cleanupMessage,
  cleanupView,
  daysProblem,
  failureText,
  finishedLine,
  formatBytes,
  lastLines,
  previewLines,
  runBlocked,
  runLine,
  scheduleLabel,
  timeProblem,
  TURNED_OFF_ALERT,
} from "../../../../src/desktop/renderer/dockerCleanup";

const SETTINGS = { enabled: true, schedule: "weekly", weekday: "sun", time: "04:30", build_cache: { enabled: false, older_than_days: 14 } };
const STATUS: DockerCleanupStatus = {
  settings: SETTINGS,
  settings_error: null,
  schedule: { installed: true },
  last: null,
  running: false,
  run_started_at: null,
  last_request: null,
  settings_file: null,
  log_file: null,
};
const ok = (status: Partial<DockerCleanupStatus>) => ({ data: { ...STATUS, ...status }, failure: null });

describe("글과 셈", () => {
  it("크기, 주기, 시각과 날수", () => {
    expect(formatBytes(6200000000)).toBe("6.2GB");
    expect(formatBytes(350000000)).toBe("350MB");
    expect(formatBytes(12000)).toBe("12kB");
    expect(formatBytes(512)).toBe("512B");
    expect(formatBytes("12.3GB")).toBe("12.3GB");
    expect(formatBytes(-1)).toBe("—");
    expect(formatBytes(null)).toBe("—");
    expect(scheduleLabel(SETTINGS)).toBe("매주 일요일 04:30");
    expect(scheduleLabel({ schedule: "daily", weekday: "sun", time: "03:00" })).toBe("매일 03:00");
    expect(scheduleLabel({ schedule: "hourly", weekday: "x", time: "03:00" })).toBe("hourly 03:00");
    expect(timeProblem("04:30")).toBeNull();
    for (const time of ["4:30", "24:00", "12:60", "０５:３０", "04:30 "]) {
      expect(timeProblem(time)).not.toBeNull();
    }
    expect(daysProblem(14)).toBeNull();
    expect(daysProblem(0)).not.toBeNull();
    expect(daysProblem(1.5)).not.toBeNull();
  });

  it("상태의 큰 글: 켜짐, 꺼짐, 깨짐, 모름, 읽는 중", () => {
    expect(cleanupView(null).headline).toBe("Docker 정리 상태를 읽는 중");
    const on = cleanupView(ok({}));
    expect(on).toMatchObject({ tone: "on", headline: "Docker 정리: 켜짐", enabled: true });
    expect(on.lines).toContain("주기: 매주 일요일 04:30");
    expect(on.lines).toContain("빌드 캐시: 지우지 않음");
    expect(on.lines).toContain("정리한 적이 없다.");
    const off = cleanupView(ok({ settings: { ...SETTINGS, enabled: false }, schedule: { installed: false } }));
    expect(off).toMatchObject({ tone: "off", headline: "Docker 정리: 꺼짐", enabled: false });
    expect(off.lines[0]).toContain("(꺼져 있어 돌지 않음)");
    const broken = cleanupView(ok({ settings: null, settings_error: "unknown key 'x'" }));
    expect(broken).toMatchObject({ tone: "broken", headline: "Docker 정리: 설정이 깨짐", enabled: null });
    expect(broken.warnings[0]).toContain("unknown key 'x'");
    const down = cleanupView({ data: null, failure: { code: "unreachable", message: "x" } });
    expect(down).toMatchObject({ tone: "unknown", headline: "Docker 정리: 모름", failure: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다." });
  });

  it("예약이 맞지 않음, 빌드 캐시 켜짐, 도는 중, 앞 요청의 실패", () => {
    expect(cleanupView(ok({ schedule: { installed: false } })).warnings[0]).toContain("예약이 걸려 있지 않다");
    expect(cleanupView(ok({ settings: { ...SETTINGS, enabled: false } })).warnings[0]).toContain("예약 파일이 남아 있다");
    const cache = cleanupView(ok({ settings: { ...SETTINGS, build_cache: { enabled: true, older_than_days: 7 } } }));
    expect(cache.warnings.join()).toContain("7일보다 오래된 것을 지움(다른 프로젝트의 빌드 캐시도 지워진다)");
    const running = cleanupView(ok({ running: true, run_started_at: "2027-01-12T04:00:00Z" }));
    expect(running.running).toBe(true);
    expect(running.lines.join()).toContain("지금 정리하는 중(1월 12일 13:00에 시작)");
    const request = cleanupView(ok({ last_request: { action: "run", at: "2027-01-11T00:12:00Z", error: "took too long" } }));
    expect(request.warnings.join()).toContain("앱에서 시작한 정리가 기록을 남기지 못하고 끝났다(1월 11일 09:12): took too long");
  });

  it("마지막 정리: 끝남, 지울 것 없음, 빌드 캐시, 실패 목록, 읽지 못함, 모르는 결과, 겹친 정리", () => {
    const done = lastLines({ at: "2027-01-09T19:30:02Z", status: "done", images: [{}, {}], image_bytes: 6200000000, build_cache: { reclaimed: "1.2GB" }, failures: [] });
    expect(done.lines).toEqual(["마지막 정리: 1월 10일 04:30 · 끝남 · 이미지 2개, 6.2GB를 되찾음", "빌드 캐시 1.2GB를 되찾음"]);
    expect(done.warnings).toEqual([]);
    expect(lastLines({ at: "2027-01-09T19:30:02Z", status: "done", images: [] }).lines[0]).toContain("지울 이미지가 없었다");
    const failed = lastLines({ at: null, status: "partial", images: [], failures: [{ what: "image sha256:3", detail: "in use" }, "plain", { odd: 1 }] });
    expect(failed.lines).toEqual([]);
    expect(failed.warnings).toEqual(["마지막 정리: 때 모름 · 일부 실패 · 지울 이미지가 없었다", "실패 3건:", "image sha256:3: in use", "plain", '{"odd":1}']);
    expect(lastLines({ at: null, status: "disabled", images: [], failures: [] })).toEqual({ lines: ["마지막 정리: 때 모름 · 꺼져 있어 정리하지 않았다."], warnings: [] });
    const docker = lastLines({ at: null, status: "failed", images: [], failures: [{ what: "docker", detail: "Cannot connect to the Docker daemon" }] });
    expect(docker.warnings).toEqual(["마지막 정리: 때 모름 · 실패(지우지 못했다)", "실패 1건:", "docker: Cannot connect to the Docker daemon"]);
    expect(lastLines({ status: "unreadable", error: "OSError" }).warnings).toEqual(["정리 기록을 읽지 못했다(OSError)."]);
    expect(lastLines({ at: null, status: "strange", images: [] }).lines[0]).toContain("결과: strange");
    const partial = lastLines({ at: null, status: "partial", images: [{}], image_bytes: 1000, build_cache: { reclaimed: "12.3GB" }, failures: [{ what: "build cache", detail: "prune failed" }] });
    expect(partial.warnings).toEqual(["마지막 정리: 때 모름 · 일부 실패 · 이미지 1개, 1kB를 되찾음", "실패 1건:", "build cache: prune failed"]);
    expect(partial.lines).toEqual(["빌드 캐시 12.3GB를 되찾음"]);
    const lock = lastLines({ at: "2027-01-11T19:30:01Z", status: "failed", failures: [{ what: "lock", detail: "held" }] });
    expect(lock).toEqual({ lines: ["마지막 정리: 1월 12일 04:30 · 다른 정리가 돌고 있어 이번에는 하지 않았다."], warnings: [] });
    expect(failureText({ what: "image sha256:1", detail: "conflict" })).toBe("image sha256:1: conflict");
    expect(failureText({ detail: "no what" })).toBe("no what");
    expect(failureText({ what: "build_cache", detail: "docker builder prune failed" })).toBe("build_cache: docker builder prune failed");
    expect(failureText("x".repeat(300))).toHaveLength(300);
    expect(failureText({ big: "y".repeat(300) }).length).toBeLessThanOrEqual(201);
  });

  it("미리 보기: 지울 것, 쓰는 중, 다른 프로젝트, 빌드 캐시, 꺼짐, docker 없음", () => {
    const base = { enabled: true, images: [{}, {}], image_bytes: 4600000000, skipped_in_use: 2, build_cache: { enabled: false, older_than_days: 14, total: "15.2GB", reclaimable: "12.3GB" } };
    const lines = previewLines({ data: base, failure: null });
    expect(lines.lines).toEqual([
      "지금 정리하면 이미지 2개, 어림 4.6GB를 지운다(층을 함께 쓰는 이미지는 실제보다 크게 셀 수 있다).",
      "쓰는 중이라 지우지 않는 이미지 2개.",
      "쓰는 이미지와 다른 프로젝트의 이미지는 지우지 않는다.",
      "빌드 캐시는 지우지 않는다(지금 전체 15.2GB).",
    ]);
    const cache = previewLines({ data: { ...base, enabled: false, images: [], skipped_in_use: 0, build_cache: { ...base.build_cache, enabled: true } }, failure: null });
    expect(cache.warnings[0]).toBe("정리가 꺼져 있어 지금은 아무것도 지우지 않는다.");
    expect(cache.warnings[1]).toContain("다른 프로젝트의 빌드 캐시도 지워진다. 전체 15.2GB, 되찾을 수 있는 크기 12.3GB");
    expect(cache.lines[0]).toBe("지금 정리하면 지울 이미지가 없다.");
    const nodocker = previewLines({ data: null, failure: { code: "docker_unavailable", message: "daemon down" } });
    expect(nodocker.warnings).toEqual(["Docker가 없거나 멈춰 있다. Docker를 켠 뒤 다시 한다.", "엔진의 글: daemon down"]);
  });
});

describe("설정 바꾸기의 결과", () => {
  const refused = (state: DockerCleanupChange["state"], code = "schedule_failed", message = "cleanup that was on is now off"): DockerCleanupChange => ({
    outcome: "refused",
    status: null,
    state,
    code,
    message,
  });

  it("엔진의 글이나 outcome 이름이 아니라 state.enabled로 지금 상태를 쓴다", () => {
    // 글은 "꺼졌다"지만 enabled는 참(left_on).
    const leftOn = changeLines(refused({ outcome: "left_on", enabled: true, schedule_installed: true }), true, false);
    expect(leftOn.alert).toBeNull();
    expect(leftOn.lines[0]).toBe("바꾸지 못했다(예약을 걸거나 지우지 못했다). Docker 정리는 지금 켜져 있다.");
    // 켜져 있으면 예약이 남은 것이 정상이라 "예약 파일이 남아 있다"를 붙이지 않는다.
    expect(leftOn.lines).toHaveLength(1);
    const offLeft = changeLines(refused({ outcome: "stayed_off", enabled: false, schedule_installed: true }), false, false);
    expect(offLeft.lines[1]).toContain("예약 파일이 남아 있다");
    // 모르는 outcome도 enabled로.
    const strange = changeLines(refused({ outcome: "brand_new", enabled: false, schedule_installed: false }), false, false);
    expect(strange.lines).toEqual(["바꾸지 못했다(예약을 걸거나 지우지 못했다). Docker 정리는 지금 꺼져 있다."]);
    const unsure = changeLines(refused({ outcome: "unknown", enabled: null, schedule_installed: null }, "cleanup_failed"), true, false);
    expect(unsure.lines[0]).toContain("켜져 있는지 확인하지 못했다. 다시 읽어 확인한다.");
    expect(unsure.alert).toBeNull();
  });

  it("켜져 있던 정리가 꺼지면 붉은 띠를 둔다(outcome 이름과 상관없이). 끄기를 보냈으면 두지 않는다", () => {
    expect(changeLines(refused({ outcome: "turned_off", enabled: false, schedule_installed: false }), true, false).alert).toBe(TURNED_OFF_ALERT);
    expect(changeLines(refused({ outcome: "restored", enabled: false, schedule_installed: false }), true, false).alert).toBe(TURNED_OFF_ALERT);
    expect(changeLines(refused({ outcome: "stayed_off", enabled: false, schedule_installed: false }), false, false).alert).toBeNull();
    expect(changeLines(refused({ outcome: "turned_off", enabled: false, schedule_installed: true }), true, true).alert).toBeNull();
  });

  it("state가 없는 거부, 바뀜, 모름 뒤 다시 읽음", () => {
    expect(changeLines(refused(null, "cleanup_busy", "busy"), true, false)).toEqual({ alert: null, lines: ["정리나 설정 바꾸기가 이미 도는 중이다. 끝난 뒤 다시 한다. 상태는 그대로다."], failed: true });
    expect(changeLines({ outcome: "changed", status: { ...STATUS, settings: { ...SETTINGS, enabled: false } }, state: null, code: null, message: null }, true, true).lines).toEqual([
      "바꿨다. Docker 정리: 꺼짐.",
    ]);
    const unknown: DockerCleanupChange = { outcome: "unknown", status: null, state: null, code: "timeout", message: "x" };
    expect(changeLines(unknown, true, false).lines).toEqual(["답을 받지 못해 바뀌었는지 모른다. 상태를 다시 읽는다."]);
    const offAfter = changeLines(unknown, true, false, ok({ settings: { ...SETTINGS, enabled: false } }));
    expect(offAfter.lines[1]).toBe("다시 읽어 보니 Docker 정리는 꺼져 있다.");
    expect(offAfter.alert).toBe(TURNED_OFF_ALERT);
    expect(changeLines(unknown, true, false, { data: null, failure: { code: "unreachable", message: "x" } }).lines[1]).toBe("다시 읽지 못해 지금 상태를 모른다.");
  });

  it("state 없는 internal은 상태를 모른다고 하고 다시 읽은 상태를 쓴다", () => {
    const internal: DockerCleanupChange = { outcome: "refused", status: null, state: null, code: "internal", message: "RuntimeError" };
    const first = changeLines(internal, true, false);
    expect(first.lines).toEqual(["바꾸지 못했다(엔진 안에서 오류가 났다). 엔진 안에서 오류가 나 지금 상태를 모른다. 상태를 다시 읽는다."]);
    expect(first.lines.join()).not.toContain("그대로다");
    const after = changeLines(internal, true, false, ok({ settings: { ...SETTINGS, enabled: false } }));
    expect(after.lines[1]).toBe("다시 읽어 보니 Docker 정리는 꺼져 있다.");
    expect(after.alert).toBe(TURNED_OFF_ALERT);
  });

  it("끝난 정리의 결과 줄은 새 기록을 따른다", () => {
    const end = (last: DockerCleanupStatus["last"], request: DockerCleanupStatus["last_request"] = null) => finishedLine({ ...STATUS, last, last_request: request }, null);
    expect(end({ status: "done" }).text).toBe("정리가 끝났다. 위의 마지막 정리를 본다.");
    expect(end({ status: "partial" }).text).toContain("일부 실패로 끝났다");
    expect(end({ status: "failed", failures: [{ what: "docker", detail: "x" }] }).text).toContain("실패로 끝났다");
    expect(end({ status: "failed", failures: [{ what: "lock", detail: "x" }] }).text).toBe("다른 정리가 돌고 있어 이번에는 하지 않고 끝났다.");
    expect(end({ status: "disabled" }).text).toContain("꺼져 있어 하지 않고 끝났다");
    expect(end({ status: "done" }, { at: "2027-01-12T00:00:00Z", error: "x" }).text).toContain("기록을 남기지 못하고 끝났다");
    expect(finishedLine({ ...STATUS, last: { status: "done" }, last_request: { at: "old", error: "x" } }, "old").text).toBe("정리가 끝났다. 위의 마지막 정리를 본다.");
  });

  it("code의 글과 지금 정리를 막는 까닭", () => {
    expect(cleanupMessage("bad_request", "time must be HH:MM")).toBe("값이 틀렸다(엔진의 글: time must be HH:MM).");
    expect(cleanupMessage("http_404")).toContain("엔진이 낡아");
    expect(cleanupMessage("weird")).toBe("Docker 정리를 하지 못했다(weird).");
    expect(runBlocked(cleanupView(ok({})), false)).toBeNull();
    expect(runBlocked(cleanupView(ok({})), true)).toBe("요청 중이다.");
    expect(runBlocked(cleanupView(ok({ settings: { ...SETTINGS, enabled: false } })), false)).toBe("정리가 꺼져 있어 지금 정리할 수 없다. 먼저 켠다.");
    expect(runBlocked(cleanupView(ok({ settings: null })), false)).toBe("설정 파일이 깨져 정리할 수 없다.");
    expect(runBlocked(cleanupView(ok({ running: true })), false)).toBe("이미 정리하는 중이다.");
    expect(runBlocked(cleanupView({ data: null, failure: { code: "timeout", message: "x" } }), false)).toBe("상태를 읽지 못해 정리할 수 없다.");
    expect(runLine({ outcome: "started", startedAt: "2027-01-12T04:00:00Z", code: null, message: null }).text).toBe("정리를 시작했다(1월 12일 13:00).");
    expect(runLine({ outcome: "refused", startedAt: null, code: "cleanup_busy", message: "x" }).text).toBe("이미 정리하는 중이다.");
    expect(runLine({ outcome: "unknown", startedAt: null, code: "timeout", message: "x" }).text).toContain("시작됐는지 모른다");
  });
});
