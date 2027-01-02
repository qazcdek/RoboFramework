// 화면의 자료층(createEngineSource)을 진짜 엔진 API(`python -m roboframework.api`)에 이어 본다.
// 임시 폴더와 가짜 값만 쓴다. 실제 계좌 폴더, .env, 키 보관소, 바깥 네트워크는 쓰지 않는다(SUPABASE_URL을 주지 않는다).
// 엔진을 띄우느라 느려서 `npm test`와 따로 `npm run test:live`로 부른다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import type { ChildProcess } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { KEY_NAMES } from "../../../../src/desktop/main/contract";
import type { createEngineSource } from "../../../../src/desktop/main/engine";
import { autoTradingView } from "../../../../src/desktop/renderer/autoTrading";
import {
  applyResult,
  cashWeight,
  equityChart,
  initialState,
  orderRows,
  safetySummary,
  weightGaps,
} from "../../../../src/desktop/renderer/dashboard";
import { currentView, foldRows, multipleTestingLine } from "../../../../src/desktop/renderer/models";

import { launch, shutdown, waitFor, type Launched } from "./liveEngine";

let launched: Launched | null = null;
let tokenFile = "";
let child: ChildProcess | null = null;
let engine: ReturnType<typeof createEngineSource>;

beforeAll(async () => {
  launched = await launch();
  ({ tokenFile, child, engine } = launched);
}, 30000);

afterAll(async () => {
  await shutdown(launched);
});

describe("진짜 엔진 API에 이어 본 자료층", () => {
  it("계좌 화면의 다섯 읽기가 화면의 모양 검사를 통과하고 화면의 셈이 멈추지 않는다", async () => {
    const result = await engine.loadDashboard();
    expect(result.failure).toBeNull();
    expect(result.source).toBe("engine");
    const data = result.data;
    expect(data).not.toBeNull();
    if (data === null) {
      return;
    }
    for (const part of [data.account, data.targets, data.orders, data.history, data.safety]) {
      expect(["ok", "empty", "broken"]).toContain(part.status);
    }
    // 빈 계좌 폴더: 받아들인 계좌가 없다.
    expect(data.account.status).toBe("empty");
    // 위험 관리 설정을 주지 않았으니 정지 여부를 모른다(EngineApi 2.6).
    expect(data.safety.halted).toBeNull();
    const state = applyResult(initialState(), result);
    expect(state.data).not.toBeNull();
    expect(() => [
      safetySummary(data.safety),
      orderRows(data.orders.orders ?? []),
      weightGaps(data.targets, data.account),
      cashWeight(data.account),
      equityChart(data.history, 760, 200),
    ]).not.toThrow();
    expect(JSON.stringify(result)).not.toContain(readFileSync(tokenFile, "utf8").trim());
  });

  it("회원 계정은 회원 서버 설정이 없어 not_configured이고 바깥에 나가지 않는다", async () => {
    const session = await engine.loadSession();
    expect(session.failure).toBeNull();
    expect(session.session?.status).toBe("not_configured");
  });

  it("키 목록의 이름이 화면의 KEY_NAMES와 같고 비어 있다", async () => {
    const keys = await engine.loadKeys();
    expect(keys.failure).toBeNull();
    expect(keys.keys?.keys.map((row) => row.name)).toEqual([...KEY_NAMES]);
    expect(keys.keys?.keys.every((row) => row.stored === false)).toBe(true);
  });

  it("모델 읽기 세 경로: 빈 기록 폴더, 없는 번호, 목표 파일 없음", async () => {
    const list = await engine.listAttempts("prediction");
    expect(list.failure).toBeNull();
    expect(list.data).toMatchObject({ kind: "prediction", attempt_count: 0, broken_count: 0, attempts: [] });
    const allocation = await engine.listAttempts("allocation");
    expect(allocation.failure).toBeNull();
    expect(allocation.data?.attempts).toEqual([]);
    const missing = await engine.showAttempt("prediction", 1);
    expect(missing.failure?.code).toBe("attempt_not_found");
    const current = await engine.loadCurrentModels();
    expect(current.failure).toBeNull();
    const candidates = await engine.loadModelCandidates();
    expect(candidates).toMatchObject({ failure: null, data: { now: { paper: null, live: null }, next: [], blocked: [] } });
    const view = currentView(current.data ?? {});
    expect(view.prediction).toBe("모름");
    expect(view.allocationState).toBe("unknown");
    expect(view.note).not.toBeNull();
    expect(() => [foldRows({ number: 1, status: "succeeded", folds: [] }), multipleTestingLine({ number: 1, status: "succeeded", multiple_testing: null })]).not.toThrow();
  });

  it("자동 투자: 처음 켜짐, 끄고 다시 읽음, 이미 꺼짐이면 그대로, 켬", async () => {
    const first = await engine.loadAutoTrading();
    expect(first).toEqual({ state: { enabled: true, changed_at: null, changed_by: null, reason: null, problem: null }, failure: null });
    expect(autoTradingView(first, null).headline).toBe("자동 투자: 켜짐");
    const off = await engine.setAutoTrading(false, "시험으로 끔");
    expect(off.outcome).toBe("changed");
    expect(off.state).toMatchObject({ enabled: false, changed_by: "app", reason: "시험으로 끔", problem: null });
    expect(typeof off.state?.changed_at).toBe("string");
    const again = await engine.setAutoTrading(false, "");
    expect(again.outcome).toBe("changed");
    expect(again.state?.changed_at).toBe(off.state?.changed_at);
    const read = await engine.loadAutoTrading();
    expect(autoTradingView(read, null).headline).toBe("자동 투자: 꺼짐");
    // 받아들인 계좌가 없으니 실계좌가 아니라 켜기를 받는다.
    const on = await engine.setAutoTrading(true, "");
    expect(on).toMatchObject({ outcome: "changed", state: { enabled: true, changed_by: "app" } });
    // 까닭이 200자를 넘으면 엔진이 거부한다(화면과 IPC는 보내기 전에 막는다).
    const long = await engine.setAutoTrading(false, "x".repeat(201));
    expect(long).toMatchObject({ outcome: "refused", code: "bad_request" });
  });

  it("긴급 정지: 위험 관리 설정이 없으면 정지되지 않았다고 확실히 알린다", async () => {
    const stop = await engine.stopTrading("시험");
    expect(stop.outcome).toBe("not_stopped");
    expect(stop.stopped).toBe(false);
    expect(stop.message).toContain("정지되지 않았다");
  });

  it("엔진을 끄면 토큰 파일을 지운다", async () => {
    child?.kill("SIGTERM");
    await waitFor(() => child?.exitCode !== null, 10000);
    expect(existsSync(tokenFile)).toBe(false);
    const after = await engine.loadAutoTrading();
    expect(after.state).toBeNull();
    expect(after.failure?.code).toBe("unreachable");
  });
});

describe("위험 관리 설정을 준 엔진의 긴급 정지", () => {
  let risky: Launched | null = null;
  let haltFile = "";

  beforeAll(async () => {
    // 위험 관리 설정(EngineRisk.md 3.1)도 임시 폴더 안이다. 금액은 TOML 정수나 문자열로 적는다.
    risky = await launch((dir) => {
      const settings = join(dir, "config", "risk.toml");
      writeFileSync(settings, 'max_order_value = 2000000\nmax_daily_order_value = "10000000"\nhalt_file = "HALT"\n');
      haltFile = join(dir, "config", "HALT");
      return { ROBOFRAMEWORK_RISK_SETTINGS: settings };
    });
  }, 30000);

  afterAll(async () => {
    await shutdown(risky);
  });

  it("정지를 켜면 긴급 정지 파일이 생기고 안전 칸이 정지로 보이며, 다시 눌러도 이미 정지다", async () => {
    if (risky === null) {
      throw new Error("엔진이 뜨지 않았다");
    }
    const source = risky.engine;
    const before = await source.loadDashboard();
    expect(before.failure).toBeNull();
    expect(before.data?.safety).toMatchObject({ settings_ok: true, halted: false, limits: { max_order_value: "2000000", max_daily_order_value: "10000000" } });
    expect(safetySummary(before.data?.safety ?? null)?.emergencyHalted).toBe(false);
    expect(existsSync(haltFile)).toBe(false);

    const stop = await source.stopTrading("시험");
    expect(stop).toMatchObject({ outcome: "stopped", stopped: true, alreadyHalted: false, message: null });
    expect(typeof stop.haltedAt).toBe("string");
    expect(existsSync(haltFile)).toBe(true);
    expect(JSON.parse(readFileSync(haltFile, "utf8"))).toMatchObject({ reason: "desktop: 시험" });

    const after = await source.loadDashboard();
    expect(after.failure).toBeNull();
    expect(after.data?.safety).toMatchObject({ halted: true, halt: { halted_at: stop.haltedAt, reason: "desktop: 시험" } });
    expect(safetySummary(after.data?.safety ?? null)?.emergencyHalted).toBe(true);

    // 이미 정지면 파일을 건드리지 않고 이미 정지라고 답한다.
    const again = await source.stopTrading("");
    expect(again).toMatchObject({ outcome: "stopped", stopped: true, alreadyHalted: true, haltedAt: stop.haltedAt });
    expect(JSON.parse(readFileSync(haltFile, "utf8"))).toMatchObject({ reason: "desktop: 시험" });
  });
});
