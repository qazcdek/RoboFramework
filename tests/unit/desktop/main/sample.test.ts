// 예시 자료의 모양과 합, 정지 흉내를 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import {
  createSampleSource,
  maskEmail,
  SAMPLE_OFFLINE_EMAIL,
  SAMPLE_TAKEN_EMAIL,
  SAMPLE_WRONG_PASSWORD,
  sampleDashboard,
} from "../../../../src/desktop/main/sample";

describe("sample", () => {
  it("모의 계좌이고 총액은 현금과 보유의 합, 보유는 종목 평가 금액의 합이다", () => {
    const data = sampleDashboard();
    const account = data.account;
    expect(account.mode).toBe("paper");
    expect(Number(account.equity)).toBe(Number(account.cash) + Number(account.holdings_value));
    const sum = account.positions.reduce((total, row) => total + Number(row.value), 0);
    expect(Number(account.holdings_value)).toBe(sum);
    expect(data.history.days.length).toBeGreaterThanOrEqual(20);
    expect(data.history.days[data.history.days.length - 1].equity).toBe(account.equity);
    const weights = data.targets.weights.reduce((total, row) => total + Number(row.weight), 0) + Number(data.targets.cash);
    expect(weights).toBeCloseTo(1, 10);
    expect(new Set(data.orders.orders.map((order) => order.result))).toEqual(new Set(["placed", "rejected", "unknown"]));
    expect(data.safety.halted).toBe(false);
  });

  it("예시 자료라고 밝히고, 정지를 누르면 그 실행 동안 정지가 켜진다", async () => {
    const source = createSampleSource(() => new Date("2026-12-28T00:09:30Z"));
    const first = await source.loadDashboard();
    expect(first.source).toBe("sample");
    expect(first.data?.safety.halted).toBe(false);

    const stop = await source.stopTrading("화면에서 정지");
    expect(stop).toMatchObject({ outcome: "stopped", stopped: true, alreadyHalted: false, haltedAt: "2026-12-28T00:09:30.000Z" });
    const after = await source.loadDashboard();
    expect(after.data?.safety.halted).toBe(true);
    expect(after.data?.safety.halt?.reason).toBe("desktop: 화면에서 정지");
    expect((await source.stopTrading("")).alreadyHalted).toBe(true);
  });
});

describe("예시 회원 계정", () => {
  it("로그아웃 상태로 시작하고, 로그인하면 가린 이메일로 로그인 상태가 된다", async () => {
    const source = createSampleSource();
    expect((await source.loadSession()).session).toMatchObject({ status: "signed_out", email: null, uploads: "off" });
    expect(await source.signIn("alice@example.com", "secret-1")).toMatchObject({ ok: true, signedIn: true, email: "a***@example.com" });
    const session = (await source.loadSession()).session;
    expect(session).toMatchObject({ status: "signed_in", email: "a***@example.com", uploads: "on" });
    expect(JSON.stringify(session)).not.toContain("secret-1");
    expect(await source.signIn("bob@example.com", "secret-2")).toMatchObject({ ok: false, code: "other_user" });
    expect(await source.signOut()).toMatchObject({ ok: true, signedIn: false });
    expect((await source.loadSession()).session?.status).toBe("signed_out");
  });

  it("실패의 까닭을 흉내 낸다", async () => {
    const source = createSampleSource();
    expect((await source.signIn("a@example.com", SAMPLE_WRONG_PASSWORD)).code).toBe("invalid_credentials");
    expect((await source.signUp(SAMPLE_TAKEN_EMAIL, "secret-1")).code).toBe("user_exists");
    expect((await source.signIn(SAMPLE_OFFLINE_EMAIL, "secret-1")).code).toBe("supabase_unreachable");
    expect((await source.signIn("no-at", "secret-1")).code).toBe("bad_request");
    expect(await source.signUp("new@example.com", "secret-1")).toMatchObject({ ok: true, signedIn: true });
  });

  it("이메일은 첫 글자와 @ 뒤만 보인다", () => {
    expect(maskEmail("alice@example.com")).toBe("a***@example.com");
    expect(maskEmail("@x")).toBe("***");
  });
});

describe("예시 키 관리", () => {
  const VALUE = "key-value-should-never-leak-9876";

  it("엔진 API 2.13의 열 개 키를 차례대로 주고 값은 없다", async () => {
    const source = createSampleSource();
    const { keys } = await source.loadKeys();
    expect(keys?.keys.map((row) => row.name)).toEqual([
      "KIS_APP_KEY",
      "KIS_APP_SECRET",
      "KIS_PAPER_APP_KEY",
      "KIS_PAPER_APP_SECRET",
      "KIS_PAPER_ACCOUNT_NO",
      "DATA_GO_KR_API_KEY",
      "DART_API_KEY",
      "GEMINI_API_KEY",
      "GEMINI_FREE_API_KEY",
      "TELEGRAM_BOT_TOKEN",
      "SUPABASE_PUBLISHABLE_KEY",
      "SUPABASE_EMAIL",
      "SUPABASE_PASSWORD",
    ]);
    expect(keys?.keys.filter((row) => row.mode === "live").every((row) => row.use === "market_data_only")).toBe(true);
  });

  it("넣고 지우면 들어 있는지와 닿는 곳이 바뀌고 값은 남지 않는다", async () => {
    const source = createSampleSource(() => new Date("2026-12-28T00:10:00Z"));
    const set = await source.setKey("GEMINI_API_KEY", VALUE);
    expect(set).toMatchObject({ ok: true, created: true, updatedAt: "2026-12-28T00:10:00.000Z", reaches: [] });
    const listed = await source.loadKeys();
    expect(listed.keys?.keys.find((row) => row.name === "GEMINI_API_KEY")).toMatchObject({ stored: true });
    expect(JSON.stringify([set, listed])).not.toContain(VALUE);
    const paper = await source.setKey("KIS_PAPER_APP_KEY", VALUE);
    expect(paper.reaches.map((reach) => reach.service)).toEqual(["trading", "realtime"]);
    expect(paper.reaches[0].command).toContain("secrets-trading.json\" KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET KIS_PAPER_ACCOUNT_NO SUPABASE_PUBLISHABLE_KEY SUPABASE_EMAIL SUPABASE_PASSWORD");
    expect(await source.deleteKey("GEMINI_API_KEY")).toMatchObject({ ok: true, existed: true });
    expect(await source.deleteKey("GEMINI_API_KEY")).toMatchObject({ ok: true, existed: false });
  });

  it("실패의 까닭을 흉내 낸다", async () => {
    const source = createSampleSource();
    expect((await source.setKey("GEMINI_API_KEY", " x")).code).toBe("bad_value");
    expect((await source.setKey("KIS_PAPER_ACCOUNT_NO", "123")).code).toBe("bad_value");
    expect((await source.setKey("KIS_PAPER_ACCOUNT_NO", "50123456-02")).code).toBe("account_in_use");
    expect((await source.deleteKey("KIS_PAPER_APP_KEY")).code).toBe("account_in_use");
    expect((await source.setKey("AWS", "x")).code).toBe("unknown_key");
  });
});

describe("예시 모델 관리", () => {
  it("지금 쓰는 모델, 두 목록, 자세히, 없는 번호", async () => {
    const source = createSampleSource();
    const current = await source.loadCurrentModels();
    expect(current.data?.prediction?.number).toBe(33);
    expect(current.data?.allocation_mismatch).toBe(false);
    const prediction = await source.listAttempts("prediction");
    expect(prediction.data?.attempt_count).toBe(prediction.data?.attempts.length);
    expect(prediction.data?.broken_count).toBe(1);
    expect(new Set(prediction.data?.attempts.map((item) => item.status))).toEqual(new Set(["succeeded", "failed", "broken", "unfinished"]));
    const allocation = await source.listAttempts("allocation");
    expect(allocation.data?.attempts.every((item) => item.kind === "allocation")).toBe(true);
    const detail = await source.showAttempt("prediction", 33);
    expect(detail.data?.folds).toHaveLength(3);
    expect(detail.data?.multiple_testing).toMatchObject({ trial_count: 6, passes: true });
    expect((detail.data?.references as Record<string, unknown> | undefined)?.kospi).toMatchObject({ after_costs: false, metrics: { sharpe: 0.38 } });
    const strategy = await source.showAttempt("prediction", 36);
    expect(strategy.data?.kind).toBe("strategy");
    expect(strategy.data?.model).toEqual({ strategy: "market_wide", predictions: 33 });
    expect(strategy.data?.validation).toMatchObject({ strategy: { adjusted_sharpe: 0.52 }, policy: { adjusted_sharpe: 0.63 } });
    const borrowed = await source.showAttempt("allocation", 3);
    expect(typeof borrowed.data?.model?.predictions).toBe("number");
    expect(borrowed.data?.folds?.[0]).toMatchObject({ number: 1, training: { start: "2016-01-04" } });
    expect((await source.showAttempt("prediction", 34)).data?.status).toBe("broken");
    expect((await source.showAttempt("allocation", 99)).failure?.code).toBe("attempt_not_found");
  });
});

describe("예시 자동 투자", () => {
  const AT = () => new Date("2026-12-28T00:10:00Z");

  it("처음에는 바꾼 기록 없이 켜짐이고, 끄고 켜면 바꾼 시각·곳·까닭이 남는다", async () => {
    const source = createSampleSource(AT);
    expect((await source.loadAutoTrading()).state).toEqual({ enabled: true, changed_at: null, changed_by: null, reason: null, problem: null });
    const off = await source.setAutoTrading(false, " 연휴 ");
    expect(off).toMatchObject({ outcome: "changed", state: { enabled: false, changed_at: "2026-12-28T00:10:00.000Z", changed_by: "app", reason: "연휴" } });
    // 이미 그 상태면 바꾼 시각이 그대로다.
    const again = await source.setAutoTrading(false, "");
    expect(again.state?.reason).toBe("연휴");
    expect((await source.setAutoTrading(true, "")).state?.enabled).toBe(true);
  });

  it("장면: 텔레그램으로 끔, 파일이 망가짐, 읽지 못함, 답이 오지 않음", async () => {
    expect((await createSampleSource(AT, null, "off").loadAutoTrading()).state).toMatchObject({ enabled: false, changed_by: "telegram" });
    expect((await createSampleSource(AT, null, "broken").loadAutoTrading()).state).toMatchObject({ enabled: false });
    expect((await createSampleSource(AT, null, "broken").loadAutoTrading()).state?.problem).toContain("JSON");
    expect(await createSampleSource(AT, null, "unreadable").loadAutoTrading()).toMatchObject({ state: null, failure: { code: "unreachable" } });
    const slow = createSampleSource(AT, null, "slow");
    expect(await slow.setAutoTrading(false, "")).toMatchObject({ outcome: "unknown" });
    expect((await slow.loadAutoTrading()).state?.enabled).toBe(false);
    expect((await createSampleSource(AT, null, "weird").loadAutoTrading()).state?.enabled).toBe(true);
  });
});
