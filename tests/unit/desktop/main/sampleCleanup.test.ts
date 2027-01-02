// 예시 Docker 정리의 장면과 흉내를 검사한다. docker와 엔진은 부르지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import { createSampleSource } from "../../../../src/desktop/main/sample";
import { SAMPLE_CLEANUP_SCENES, sampleDockerCleanup } from "../../../../src/desktop/main/sampleCleanup";

const NOW = () => new Date("2027-01-12T04:00:00Z");

describe("sampleDockerCleanup", () => {
  it("처음은 켜짐, 매주 일요일 04:30, 빌드 캐시 꺼짐, 마지막 정리 끝남이고 예시 자료에도 있다", async () => {
    const status = (await createSampleSource(NOW).loadDockerCleanup()).data;
    expect(status?.settings).toEqual({ enabled: true, schedule: "weekly", weekday: "sun", time: "04:30", build_cache: { enabled: false, older_than_days: 14 } });
    expect(status?.schedule?.installed).toBe(true);
    expect(status?.last?.status).toBe("done");
    expect(status?.running).toBe(false);
  });

  it("장면마다 모습이 다르다", async () => {
    const load = async (scene: string) => sampleDockerCleanup(scene, NOW).loadDockerCleanup();
    expect((await load("off")).data).toMatchObject({ settings: { enabled: false }, last: null });
    expect((await load("never")).data).toMatchObject({ settings: { enabled: true }, last: null });
    expect((await load("broken")).data).toMatchObject({ settings: null });
    expect((await load("broken")).data?.settings_error).toContain("unknown key");
    expect((await load("running")).data).toMatchObject({ running: true });
    expect((await load("failed")).data?.last).toMatchObject({ status: "partial", failures: [{ what: "image sha256:333333333333" }] });
    expect(Object.keys((await load("failed")).data?.last?.failures?.[0] as object).sort()).toEqual(["detail", "what"]);
    expect((await load("disabled")).data).toMatchObject({ settings: { enabled: false }, schedule: { installed: true }, last: { status: "disabled", failures: [] } });
    expect((await load("failed")).data?.last_request?.error).toContain("1800");
    expect((await load("lock")).data?.last).toMatchObject({ status: "failed", failures: [{ what: "lock" }] });
    expect((await load("down")).failure?.code).toBe("unreachable");
    expect((await sampleDockerCleanup("nodocker", NOW).previewDockerCleanup()).failure?.code).toBe("docker_unavailable");
    expect(SAMPLE_CLEANUP_SCENES).toContain("unknownstate");
  });

  it("켜고 끄기와 주기 바꾸기가 메모리에 남고, 틀린 시각은 거부한다", async () => {
    const source = sampleDockerCleanup(null, NOW);
    expect((await source.setDockerCleanup({ enabled: false })).status?.settings?.enabled).toBe(false);
    expect((await source.loadDockerCleanup()).data?.schedule?.installed).toBe(false);
    const daily = await source.setDockerCleanup({ schedule: "daily", time: "03:00", build_cache: { enabled: true } });
    expect(daily.status?.settings).toMatchObject({ schedule: "daily", time: "03:00", build_cache: { enabled: true, older_than_days: 14 } });
    expect(await source.setDockerCleanup({ time: "25:00" })).toMatchObject({ outcome: "refused", code: "bad_request" });
    expect(sampleDockerCleanup(null, NOW)).not.toBe(source);
  });

  it("지금 정리하면 도는 중을 거쳐 기록이 쌓이고, 꺼짐·깨짐·도는 중이면 거부한다", async () => {
    const source = sampleDockerCleanup(null, NOW, 10);
    const run = await source.runDockerCleanup();
    expect(run.outcome).toBe("started");
    expect((await source.loadDockerCleanup()).data?.running).toBe(true);
    expect((await source.runDockerCleanup()).code).toBe("cleanup_busy");
    await new Promise((done) => setTimeout(done, 30));
    const after = (await source.loadDockerCleanup()).data;
    expect(after?.running).toBe(false);
    expect(after?.last?.at).toBe(NOW().toISOString());
    expect((await sampleDockerCleanup("off", NOW).runDockerCleanup()).code).toBe("cleanup_disabled");
    expect((await sampleDockerCleanup("broken", NOW).runDockerCleanup()).code).toBe("cleanup_settings_broken");
    expect((await sampleDockerCleanup("running", NOW).runDockerCleanup()).code).toBe("cleanup_busy");
  });

  it("깨진 설정은 끄기와 다섯 키 새로 쓰기만 받는다", async () => {
    const source = sampleDockerCleanup("broken", NOW);
    expect((await source.setDockerCleanup({ schedule: "daily" })).code).toBe("cleanup_settings_broken");
    expect((await source.setDockerCleanup({ enabled: false })).outcome).toBe("changed");
    const full = await source.setDockerCleanup({ enabled: false, schedule: "daily", weekday: "mon", time: "02:00", build_cache: { enabled: false, older_than_days: 7 } });
    expect(full.status?.settings).toMatchObject({ enabled: false, schedule: "daily", time: "02:00", build_cache: { older_than_days: 7 } });
  });

  it("실패 장면: 켜져 있던 정리가 꺼짐, 확인하지 못함, 답이 오지 않음", async () => {
    const off = await sampleDockerCleanup("turnoff", NOW).setDockerCleanup({ time: "05:00" });
    expect(off).toMatchObject({ outcome: "refused", code: "schedule_failed", state: { outcome: "turned_off", enabled: false } });
    const unknown = await sampleDockerCleanup("unknownstate", NOW).setDockerCleanup({ time: "05:00" });
    expect(unknown.state?.enabled).toBeNull();
    const slow = sampleDockerCleanup("slow", NOW);
    expect((await slow.setDockerCleanup({ enabled: false })).outcome).toBe("unknown");
    expect((await slow.loadDockerCleanup()).data?.settings?.enabled).toBe(false);
  });
});
