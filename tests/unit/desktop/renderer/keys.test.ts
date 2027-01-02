// 키 관리 화면의 묶음과 글을 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { KeyRow } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import {
  changeImpact,
  changeResultLine,
  keyInputNote,
  keyMessage,
  keyRowNote,
  keySections,
  keysStateLine,
  KNOWN_KEY_CODES,
  needsRecheck,
  reachLine,
  servicesLabel,
  storedLabel,
  updatedLabel,
} from "../../../../src/desktop/renderer/keys";

async function rows(): Promise<KeyRow[]> {
  return (await createSampleSource().loadKeys()).keys?.keys ?? [];
}

function row(list: KeyRow[], name: string): KeyRow {
  const found = list.find((item) => item.name === name);
  if (found === undefined) {
    throw new Error(name);
  }
  return found;
}

describe("keyMessage", () => {
  it("엔진 API 2.16의 여덟 code와 연결 실패를 모두 쉬운 글로 바꾼다", () => {
    const engine = ["bad_value", "unknown_key", "trading_running", "trading_interrupted", "account_in_use", "store_broken", "key_file_problem", "journal_broken"];
    const connection = ["not_configured", "unreachable", "timeout", "unauthorized", "bad_response", "dropped"];
    expect([...KNOWN_KEY_CODES].sort()).toEqual([...engine, ...connection].sort());
    for (const code of KNOWN_KEY_CODES) {
      expect(keyMessage(code)).not.toContain(code);
    }
    expect(keyMessage("new_code")).toBe("키 요청이 실패했다(new_code).");
    // 엔진 안의 오류는 바뀌었는지 모르므로 다시 읽어 확인하라고 하고, 다시 읽는 중 표시를 한다.
    for (const code of ["internal", "http_500"]) {
      expect(keyMessage(code)).toContain("바뀌었는지 모르니");
    }
    const change = (ok: boolean, code: string | null) => ({ ok, code, name: "K", created: null, existed: null, updatedAt: null, reaches: [] });
    expect(["timeout", "dropped", "bad_response", "internal", "http_502"].map((code) => needsRecheck(change(false, code)))).toEqual([true, true, true, true, true]);
    expect([needsRecheck(change(true, null)), needsRecheck(change(false, "bad_value")), needsRecheck(change(false, "unreachable"))]).toEqual([false, false, false]);
    expect(keyMessage(null)).toBe("");
    // 끊긴 회차는 기다리는 것과 다르다: 증권사에서 확인한 뒤 받아들이는 명령을 보인다.
    expect(keyMessage("trading_interrupted")).toContain("python -m roboframework.trading adopt");
    expect(keyMessage("trading_interrupted")).toContain("기다려도 풀리지 않는다");
    // 옛 키가 만료되어 받아들이기가 증권사에 닿지 못할 때 먼저 키를 바꾸는 길(EngineApi 2.16).
    expect(keyMessage("trading_interrupted")).toContain("python -m roboframework.secrets set KIS_PAPER_APP_KEY");
    expect(keyMessage("trading_interrupted")).toContain("KIS_PAPER_APP_SECRET");
    expect(keyMessage("trading_running")).not.toContain("adopt");
  });
});

describe("keySections", () => {
  it("모의, 실전(시세에만 씀), 데이터, LLM, 알림, 회원 계정으로 나눈다", async () => {
    const sections = keySections(await rows());
    expect(sections.map((section) => section.id)).toEqual(["paper", "live", "data", "llm", "notify", "account"]);
    const live = sections[1];
    expect(live.tone).toBe("live");
    expect(live.title).toBe("실전 키 · 시세에만 씀");
    expect(live.note).toContain("주문에 쓰지 않는다");
    expect(live.rows.map((item) => item.name)).toEqual(["KIS_APP_KEY", "KIS_APP_SECRET"]);
    expect(sections[0].rows.map((item) => item.name)).toEqual(["KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET", "KIS_PAPER_ACCOUNT_NO"]);
  });

  it("들어 있는지, 바꾼 날, 쓰는 서비스", async () => {
    const list = await rows();
    expect(storedLabel(row(list, "KIS_APP_KEY"))).toBe("들어 있음");
    expect(storedLabel(row(list, "DART_API_KEY"))).toBe("없음");
    expect(storedLabel({ ...row(list, "DART_API_KEY"), stored: null })).toBe("모름");
    expect(updatedLabel(row(list, "KIS_APP_KEY"))).toBe("12월 20일 12:00");
    expect(updatedLabel(row(list, "KIS_PAPER_ACCOUNT_NO"))).toBe("모름(명령줄로 바꿈)");
    expect(updatedLabel(row(list, "DART_API_KEY"))).toBe("—");
    expect(servicesLabel(row(list, "KIS_APP_KEY"))).toBe("수집, 실시간 시세");
    expect(servicesLabel(row(list, "GEMINI_API_KEY"))).toBe("아직 쓰는 서비스가 없다");
    expect(servicesLabel(row(list, "SUPABASE_PUBLISHABLE_KEY"))).toBe("매매, 앱의 로그인(바로)");
  });
});

describe("changeImpact", () => {
  it("지우기는 늘, 바꾸기는 매매에 닿을 때만 확인을 받는다", async () => {
    const list = await rows();
    expect(changeImpact(row(list, "GEMINI_API_KEY"), "set")).toBeNull();
    expect(changeImpact(row(list, "KIS_APP_KEY"), "set")).toBeNull();
    expect(changeImpact(row(list, "KIS_PAPER_APP_KEY"), "set")).toContain("매매에 쓰는 키다");
    expect(changeImpact(row(list, "GEMINI_API_KEY"), "delete")).toContain("되돌릴 수 없고");
    const paper = changeImpact(row(list, "KIS_PAPER_APP_KEY"), "delete");
    expect(paper).toContain("이 키를 쓰는 서비스: 매매, 실시간 시세");
    expect(paper).toContain("다음 매매 회차가");
  });
});

describe("결과와 상태의 글", () => {
  const ok = { ok: true, code: null, name: "GEMINI_API_KEY", created: true, existed: null, updatedAt: null, reaches: [] };
  it("결과 줄", () => {
    expect(changeResultLine("set", ok)).toBe("GEMINI_API_KEY를 넣었다.");
    expect(changeResultLine("set", { ...ok, created: false })).toBe("GEMINI_API_KEY를 바꿨다.");
    expect(changeResultLine("delete", { ...ok, existed: true })).toBe("GEMINI_API_KEY를 지웠다.");
    expect(changeResultLine("delete", { ...ok, existed: false })).toBe("GEMINI_API_KEY: 원래 없던 키다.");
    expect(changeResultLine("set", { ...ok, ok: false, code: "trading_running" })).toContain("매매 회차가 도는 중");
  });

  it("닿는 곳의 글", () => {
    expect(reachLine({ service: "trading", key_file: "secrets-trading.json", when: "after_split_and_restart", command: "x" })).toBe(
      "매매: secrets-trading.json를 다시 만들고 컨테이너를 다시 띄운 뒤에 닿는다. 그 전에는 옛 키를 쓴다.",
    );
  });

  it("목록의 상태", () => {
    expect(keysStateLine(null)?.text).toBe("키 목록을 읽는 중");
    expect(keysStateLine({ keys: null, failure: { kind: "unreachable", message: "엔진에 닿지 못했다." } })).toEqual({
      text: "키 목록을 읽지 못했다. 엔진에 닿지 못했다.",
      warn: true,
    });
    const base = { status: "ok" as const, problem: null, store_exists: true, live_keys: "market_data_only" as const, keys: [] };
    expect(keysStateLine({ keys: base, failure: null })).toBeNull();
    expect(keysStateLine({ keys: { ...base, store_exists: false }, failure: null })?.text).toContain("첫 키를 넣으면 만든다");
    expect(keysStateLine({ keys: { ...base, status: "broken", problem: "secrets.json: JSON이 아님" }, failure: null })).toEqual({
      text: "키 보관소를 읽지 못했다: secrets.json: JSON이 아님",
      warn: true,
    });
  });
});

describe("Gemini 무료 등급 키", () => {
  it("줄과 입력 칸에 무료 등급의 경고를 늘 보이고, 다른 키에는 보이지 않는다", async () => {
    const list = await rows();
    const free = row(list, "GEMINI_FREE_API_KEY");
    expect(free.group).toBe("llm");
    expect(keyRowNote(free)).toContain("무료 등급: 보낸 내용이 구글의 제품 개선에 쓰일 수 있음");
    expect(keyRowNote({ ...free, purpose: "" })).toContain("무료 등급");
    expect(keyInputNote(free)).toContain("GEMINI_API_KEY");
    for (const other of list.filter((item) => item.name !== "GEMINI_FREE_API_KEY")) {
      expect(keyRowNote(other)).toBeNull();
    }
    expect(keyInputNote(row(list, "GEMINI_API_KEY"))).toBeNull();
    const llm = keySections(list).find((section) => section.rows.some((item) => item.name === "GEMINI_API_KEY"));
    expect(llm?.rows.map((item) => item.name)).toEqual(["GEMINI_API_KEY", "GEMINI_FREE_API_KEY"]);
  });
});
