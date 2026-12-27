// 화면마다 진짜 엔진 API에 이어, 자료가 있을 때와 비었을 때와 실패할 때를 화면의 셈(renderer의 함수)까지 돌려 본다(M4-T4).
// 엔진은 임시 폴더와 지어낸 자료로 띄운다(liveEngine). 증권사, 텔레그램은 부르지 않고, 회원 서버(Supabase)는 이 파일이 띄운
// 127.0.0.1의 가짜 서버, docker는 늘 실패하는 가짜 명령이다. 키 보관소도 임시 폴더의 가짜다. 바깥 네트워크에 나가지 않는다.
// 처음 쓰는 사람의 길(로그인 설정 없음 → 키 넣기 → 로그인 → 계좌 보기 → 자동 투자 끄고 켜기 → 긴급 정지)을 차례로 따라간다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { appendFileSync, chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { join } from "node:path";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { statusView, listNotes, failureText as agentFailureText } from "../../../../src/desktop/renderer/agents";
import { authResultLine, sessionView } from "../../../../src/desktop/renderer/auth";
import { autoTradingView, changeLine } from "../../../../src/desktop/renderer/autoTrading";
import { orderRows, safetySummary, weightGaps } from "../../../../src/desktop/renderer/dashboard";
import { cleanupView, previewLines } from "../../../../src/desktop/renderer/dockerCleanup";
import { dayView, fillFailureText, monthView } from "../../../../src/desktop/renderer/fillCompare";
import { changeResultLine, keysStateLine } from "../../../../src/desktop/renderer/keys";
import { currentView } from "../../../../src/desktop/renderer/models";

import { freePort, launch, shutdown, type Launched } from "./liveEngine";

const TODAY = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Seoul" }).format(new Date());
const AT = new Date().toISOString();
const SAMSUNG = { market: "KR", symbol: "005930", asset_class: "stock" };
const HYNIX = { market: "KR", symbol: "000660", asset_class: "stock" };
const FAKE_KEY = "sb_publishable_fake_value_only_for_live_test";
const PASSWORD = "fake-password-for-live-test";

// 받아들인 계좌, 오늘의 회차 하나(위험 관리가 막은 주문 하나, 낸 주문 하나와 그 체결), 회차 뒤 계좌 조회를 적은 주문 기록.
// 줄의 모양은 EngineTrading.md 3.2~3.3이다.
function journal(mode: "paper" | "live"): string {
  const bought = { client_order_id: "c1", instrument: SAMSUNG, side: "buy", quantity: "10", order_type: "limit", limit_price: "70000" };
  const blocked = { client_order_id: "c2", instrument: HYNIX, side: "buy", quantity: "100", order_type: "market", limit_price: null };
  const snapshot = (cash: string, positions: unknown[]) => ({
    mode,
    taken_at: AT,
    balances: [{ currency: "KRW", cash, available: cash }],
    positions,
    open_orders: [],
  });
  const lines = [
    { type: "adopted", at: AT, snapshot: snapshot("1000000", []), baseline_equity: "1000000" },
    { type: "run_started", at: AT, run: "r1", day: TODAY },
    { type: "account_state", at: AT, run: "r1", state: { equity: "1000000", day_start_equity: "1000000", last_prices: [{ instrument: SAMSUNG, value: "71000" }] } },
    { type: "decision", at: AT, run: "r1", request: blocked, approved: false, rejections: [{ reason: "order_value", detail: "over the limit" }] },
    { type: "decision", at: AT, run: "r1", request: bought, approved: true, rejections: [] },
    { type: "submitting", at: AT, run: "r1", request: bought, value: "700000" },
    { type: "placed", at: AT, run: "r1", client_order_id: "c1", order: { order_id: "o1", request: bought, status: "filled", filled_quantity: "10", submitted_at: AT } },
    { type: "snapshot", at: AT, run: "r1", phase: "after", snapshot: snapshot("300000", [{ instrument: SAMSUNG, quantity: "10", average_price: "70000" }]) },
    { type: "fill", at: AT, client_order_id: "c1", day: TODAY, order_id: "o1", filled_quantity: "10", average_price: "70000" },
    { type: "run_finished", at: AT, run: "r1", status: "ok" },
  ];
  return lines.map((line) => JSON.stringify(line)).join("\n") + "\n";
}

// 127.0.0.1의 가짜 회원 서버. 비밀번호 "wrong"은 틀렸다고 답한다. 받은 요청의 경로만 적는다(값은 적지 않는다).
function fakeSupabase(paths: string[]): Server {
  return createServer((request, response) => {
    let body = "";
    request.on("data", (chunk: Buffer) => {
      body += chunk.toString();
    });
    request.on("end", () => {
      const url = request.url ?? "";
      paths.push(url.split("?")[0]);
      const send = (status: number, value: unknown) => {
        response.writeHead(status, { "content-type": "application/json" });
        response.end(JSON.stringify(value));
      };
      const user = { id: "u-live-1", email: "tester@example.com", email_confirmed_at: AT, created_at: AT };
      if (url.startsWith("/auth/v1/token")) {
        const password = (JSON.parse(body || "{}") as { password?: string }).password;
        return password === "wrong"
          ? send(400, { error_code: "invalid_credentials", msg: "Invalid login credentials" })
          : send(200, { access_token: "fake-access", refresh_token: "fake-refresh", expires_in: 3600, user });
      }
      if (url.startsWith("/auth/v1/user")) {
        return send(200, user);
      }
      if (url.startsWith("/auth/v1/logout")) {
        response.writeHead(204);
        return response.end();
      }
      return send(404, { msg: "not here" });
    });
  });
}

let launched: Launched | null = null;
let supabase: Server | null = null;
const supabasePaths: string[] = [];
let dir = "";
let haltFile = "";
const journalFile = () => join(dir, "account", "journal.jsonl");

beforeAll(async () => {
  const port = await freePort();
  supabase = fakeSupabase(supabasePaths);
  await new Promise<void>((done) => supabase?.listen(port, "127.0.0.1", () => done()));
  launched = await launch((root) => {
    for (const name of ["bin", "agents", "store"]) {
      mkdirSync(join(root, name));
    }
    // 늘 실패하는 가짜 docker. 진짜 Docker에 닿지 않는다.
    writeFileSync(join(root, "bin", "docker"), "#!/bin/sh\necho 'Cannot connect to the Docker daemon' >&2\nexit 1\n");
    chmodSync(join(root, "bin", "docker"), 0o755);
    const risk = join(root, "config", "risk.toml");
    writeFileSync(risk, 'max_order_value = 2000000\nmax_daily_order_value = "10000000"\nhalt_file = "HALT"\n');
    haltFile = join(root, "config", "HALT");
    return {
      PATH: `${join(root, "bin")}:${process.env.PATH ?? "/usr/bin:/bin"}`,
      SUPABASE_URL: `http://127.0.0.1:${port}`,
      ROBOFRAMEWORK_RISK_SETTINGS: risk,
      ROBOFRAMEWORK_AGENTS_DIR: join(root, "agents"),
      ROBOFRAMEWORK_DATA_DIR: join(root, "store"),
      ROBOFRAMEWORK_DOCKER_CLEANUP_SETTINGS: join(root, "config", "cleanup.json"),
      ROBOFRAMEWORK_DOCKER_CLEANUP_LOG: join(root, "config", "cleanup.jsonl"),
    };
  });
  dir = launched.dir;
}, 40000);

afterAll(async () => {
  await shutdown(launched);
  await new Promise<void>((done) => (supabase === null ? done() : supabase.close(() => done())));
});

function engine() {
  if (launched === null) {
    throw new Error("엔진이 뜨지 않았다");
  }
  return launched.engine;
}

describe("처음 쓰는 사람의 길", () => {
  it("1. 회원 서버의 공개 키가 없으면 할 일(키 관리 화면에서 넣기)을 먼저 알린다", async () => {
    const view = sessionView(await engine().loadSession());
    expect(view).toMatchObject({ signedIn: false, headline: "회원 서버 설정이 없다", warn: true });
    expect(view.detail).toContain("키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY");
  });

  it("2. 빈 키 보관소: 첫 키를 넣으면 만든다고 알리고, 넣은 키는 값 없이 넣음으로만 보인다", async () => {
    expect(keysStateLine(await engine().loadKeys())).toEqual({ text: "키 보관소가 아직 없다. 첫 키를 넣으면 만든다.", warn: false });
    const set = await engine().setKey("SUPABASE_PUBLISHABLE_KEY", FAKE_KEY);
    expect(changeResultLine("set", set)).toBe("SUPABASE_PUBLISHABLE_KEY를 넣었다.");
    const keys = await engine().loadKeys();
    expect(keys.keys?.keys.find((row) => row.name === "SUPABASE_PUBLISHABLE_KEY")?.stored).toBe(true);
    expect(JSON.stringify(keys)).not.toContain(FAKE_KEY);
    expect(JSON.stringify(set)).not.toContain(FAKE_KEY);
  });

  it("3. 로그인: 틀린 비밀번호, 맞는 비밀번호, 로그인 상태, 로그아웃", async () => {
    expect(sessionView(await engine().loadSession()).headline).toBe("로그인하지 않았다");
    expect(authResultLine("sign-in", await engine().signIn("tester@example.com", "wrong"))).toBe("이메일이나 비밀번호가 틀렸다.");
    const signedIn = await engine().signIn("tester@example.com", PASSWORD);
    expect(authResultLine("sign-in", signedIn)).toBe("로그인했다.");
    expect(sessionView(await engine().loadSession())).toMatchObject({ signedIn: true, headline: "로그인됨: t***@example.com" });
    expect(authResultLine("sign-out", await engine().signOut())).toContain("로그아웃");
    expect(sessionView(await engine().loadSession()).headline).toBe("로그인하지 않았다");
    // 가짜 회원 서버의 인증 경로만 불렀다.
    expect(supabasePaths.every((path) => path.startsWith("/auth/v1/"))).toBe(true);
  });

  it("4. 계좌 보기: 받아들인 계좌가 없으면 비었다고, 기록이 생기면 계좌·주문·목표·평가액을 보인다", async () => {
    const empty = await engine().loadDashboard();
    expect(empty.data?.account.status).toBe("empty");
    expect(safetySummary(empty.data?.safety ?? null)).toMatchObject({ state: "running", emergencyHalted: false });

    writeFileSync(journalFile(), journal("paper"));
    writeFileSync(
      join(dir, "targets", `${TODAY}.json`),
      JSON.stringify({
        format: "roboframework.daily-targets",
        format_version: 1,
        day: TODAY,
        created_at: AT,
        target: { weights: [{ symbol: "005930", asset_class: "stock", weight: "0.7" }], cash: "0.3" },
      }),
    );
    const result = await engine().loadDashboard();
    expect(result.failure).toBeNull();
    const data = result.data;
    expect(data?.account).toMatchObject({ status: "ok", mode: "paper", equity: "1010000", cash: "300000" });
    expect(data?.history.days).toEqual([expect.objectContaining({ day: TODAY, equity: "1010000" })]);
    const rows = orderRows(data?.orders.orders ?? []);
    expect(rows.map((row) => [row.symbol, row.result, row.filled])).toEqual([
      ["000660", "위험 관리가 막음", "0/100"],
      ["005930", "접수", "10/10"],
    ]);
    // 위험 관리의 거부 까닭도 엔진의 이름이 아니라 쉬운 글로 보인다.
    expect(rows[0].reasons).not.toContain("order_value");
    const gaps = weightGaps(data?.targets ?? null, data?.account ?? null);
    expect(gaps.map((gap) => gap.symbol)).toEqual(["005930", "현금"]);
    expect(safetySummary(data?.safety ?? null)?.usageLine).toContain("700,000원");
    const models = await engine().loadCurrentModels();
    expect(models.failure).toBeNull();
    expect(currentView(models.data ?? {})).toBeTruthy();
  });

  it("5. 자동 투자: 끄고 켜기, 실계좌면 켜기를 거부하고 상태는 그대로", async () => {
    expect(autoTradingView(await engine().loadAutoTrading(), false).headline).toBe("자동 투자: 켜짐");
    expect(changeLine(await engine().setAutoTrading(false, "시험"), false, true).text).toBe("자동 투자를 껐다.");
    expect(changeLine(await engine().setAutoTrading(true, ""), true, false).text).toBe("자동 투자를 켰다.");
    writeFileSync(journalFile(), journal("live"));
    await engine().setAutoTrading(false, "");
    const refused = changeLine(await engine().setAutoTrading(true, ""), true, false);
    expect(refused).toMatchObject({ failed: true, text: "실계좌에서는 앱이 자동 투자를 켜지 않는다. 상태는 그대로다." });
    expect(autoTradingView(await engine().loadAutoTrading(), false).headline).toBe("자동 투자: 꺼짐");
    writeFileSync(journalFile(), journal("paper"));
    await engine().setAutoTrading(true, "");
  });

  it("6. 긴급 정지: 정지 파일이 생기고 안전 칸이 정지로 바뀐다", async () => {
    const stop = await engine().stopTrading("처음 쓰는 길의 시험");
    expect(stop).toMatchObject({ outcome: "stopped", stopped: true });
    expect(existsSync(haltFile)).toBe(true);
    const after = await engine().loadDashboard();
    expect(safetySummary(after.data?.safety ?? null)?.emergencyHalted).toBe(true);
  });
});

describe("화면마다 비었을 때와 실패할 때", () => {
  it("에이전트: 빈 폴더는 아직 돈 적 없음과 빈 카드 목록, 틀린 카드 번호는 쉬운 글", async () => {
    const status = statusView(await engine().loadAgentStatus());
    expect(status.failure).toBeNull();
    // 엔진의 실행기 다섯이 모두 이름이 있다("다른 일"이 없다).
    expect(status.lines.filter((line) => line.includes("아직 돈 적 없음"))).toHaveLength(5);
    expect(status.lines.join("\n")).not.toContain("다른 일");
    const cards = await engine().listAgentCards(null);
    expect(listNotes(cards.data ?? { count: 0, cards: [], broken: [], broken_decisions: [], dropped: 0 }, false, 0).empty).toBe("아직 모은 카드가 없다.");
    expect(await engine().loadAgentScoreboard()).toMatchObject({
      data: {
        enabled: false, records: "none", unreadable: [], arms: [], left: {}, week: { model: { used: 0 } },
        costs: [{ arm: "model:1", version: 1, state: "none", spent_krw: null, unknown_calls: null }],
      },
      failure: null,
    });
    const missing = await engine().showAgentCard("not-a-card");
    expect(missing.failure?.code).toBe("bad_request");
    expect(agentFailureText(missing.failure)).not.toBe("");
  });

  it("Docker 정리: 설정이 없으면 꺼짐, Docker가 없으면 그 글, 깨진 설정은 경고", async () => {
    const view = cleanupView(await engine().loadDockerCleanup());
    expect(view).toMatchObject({ headline: "Docker 정리: 꺼짐", failure: null });
    const preview = previewLines(await engine().previewDockerCleanup());
    expect(preview.warnings[0]).toBe("Docker가 없거나 멈춰 있다. Docker를 켠 뒤 다시 한다.");
    writeFileSync(join(dir, "config", "cleanup.json"), "this is not json");
    const broken = cleanupView(await engine().loadDockerCleanup());
    expect(broken.warnings.join(" ")).not.toBe("");
  });

  it("체결 견줌: 일봉이 없는 날과 달은 0이 아니라 기다림으로 보인다", async () => {
    writeFileSync(journalFile(), journal("paper"));
    const day = await engine().loadFillDay(null);
    expect(day.failure).toBeNull();
    expect(dayView(day.data ?? { day: TODAY, rows: [] }).missing).toContain("일봉이 아직 없어");
    const month = await engine().loadFillMonth(null);
    expect(month.failure).toBeNull();
    const view = monthView(month.data ?? { month: "", days: [], summary: null });
    expect(view.conclusion).toContain("일봉이나 체결 기록이 아직 없어");
    expect(view.missingDays).toEqual([expect.stringContaining("일봉 없음")]);
  });

  it("깨진 주문 기록: 계좌·주문·평가액은 읽을 수 없다고 하고, 체결 견줌은 쉬운 글로 실패한다", async () => {
    appendFileSync(journalFile(), "not json\n{");
    const result = await engine().loadDashboard();
    expect(result.failure).toBeNull();
    for (const part of [result.data?.account, result.data?.orders, result.data?.history]) {
      expect(part?.status).toBe("broken");
      expect(part?.problem).toContain("journal.jsonl");
    }
    // 목표 파일은 따로 읽혀 그대로 보인다.
    expect(result.data?.targets.status).toBe("ok");
    const fills = await engine().loadFillDay(null);
    expect(fills.failure?.code).toBe("fill_compare_unreadable");
    expect(fillFailureText(fills.failure?.code ?? "")).toContain("주문 기록을 읽지 못해");
    writeFileSync(journalFile(), journal("paper"));
  });

  it("깨진 키 보관소: 목록은 읽지 못했다고 하고, 넣기는 바꾸지 않았다고 한다", async () => {
    const store = join(dir, "secrets", "secrets.enc");
    const before = readFileSync(store);
    writeFileSync(store, "garbage");
    const line = keysStateLine(await engine().loadKeys());
    expect(line?.warn).toBe(true);
    expect(line?.text).toContain("키 보관소를 읽지 못했다");
    expect(changeResultLine("set", await engine().setKey("GEMINI_API_KEY", "x"))).toBe("GEMINI_API_KEY: 키 보관소 파일을 읽지 못했다. 바꾸지 않았다.");
    writeFileSync(store, before);
  });

  it("엔진이 죽으면 화면마다 닿지 못했다고 하고 옛 상태를 맞다고 하지 않는다", async () => {
    launched?.child.kill("SIGTERM");
    await new Promise((done) => setTimeout(done, 1500));
    const source = engine();
    expect((await source.loadDashboard()).failure?.kind).toBe("unreachable");
    expect((await source.loadAutoTrading()).state).toBeNull();
    expect((await source.deleteKey("GEMINI_API_KEY")).code).toBe("unreachable");
    expect(await source.stopTrading("")).toMatchObject({ outcome: "not_stopped", stopped: false });
    expect(sessionView(await source.loadSession()).headline).toBe("로그인 상태를 알 수 없다");
  });
});
