// 회원 계정 칸의 글을 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { AuthSessionResponse } from "../../../../src/desktop/main/contract";
import { authMessage, authResultLine, KNOWN_AUTH_CODES, notConfiguredDetail, sessionView } from "../../../../src/desktop/renderer/auth";

const SIGNED_IN: AuthSessionResponse = {
  status: "signed_in",
  problem: null,
  email: "a***@example.com",
  email_confirmed: true,
  owner_bound: true,
  owner_matches: true,
  uploads: "on",
};

describe("authMessage", () => {
  it("엔진 API 2.12의 code와 연결 실패를 모두 쉬운 글로 바꾼다", () => {
    const engineCodes = [
      "bad_request",
      "invalid_credentials",
      "weak_password",
      "invalid_input",
      "email_not_confirmed",
      "signup_disabled",
      "user_exists",
      "other_user",
      "rate_limited",
      "session_storage",
      "supabase_error",
      "supabase_unreachable",
      "not_configured",
    ];
    const connection = ["unreachable", "timeout", "unauthorized", "bad_response", "dropped"];
    expect([...KNOWN_AUTH_CODES].sort()).toEqual([...engineCodes, ...connection].sort());
    for (const code of KNOWN_AUTH_CODES) {
      expect(authMessage(code)).not.toContain(code);
    }
  });

  it.each([
    ["invalid_credentials", "이메일이나 비밀번호가 틀렸다."],
    ["user_exists", "이미 가입한 이메일이다. 로그인을 누른다."],
    ["supabase_unreachable", "회원 서버에 닿지 못했다. 인터넷 연결을 본다."],
    ["unreachable", "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다."],
    ["not_configured", "회원 서버 설정이 없다. 저장소 맨 위의 설정 파일 .env에 SUPABASE_URL을 적고 앱을 다시 켠 뒤, 키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY를 넣는다."],
  ])("%s → %s", (code, text) => {
    expect(authMessage(code)).toBe(text);
  });

  it("모르는 code는 그 이름을 붙인다", () => {
    expect(authMessage("new_code")).toBe("계정 요청이 실패했다(new_code).");
    expect(authMessage(null)).toBe("");
  });
});

describe("authResultLine", () => {
  const ok = { ok: true, code: null, signedIn: true, needsConfirmation: false, email: "a***@example.com" };
  it("성공의 종류마다 다른 글", () => {
    expect(authResultLine("sign-in", ok)).toBe("로그인했다.");
    expect(authResultLine("sign-up", ok)).toBe("가입하고 로그인했다.");
    expect(authResultLine("sign-up", { ...ok, signedIn: false, needsConfirmation: true })).toBe("가입했다. 확인 메일의 링크를 누른 뒤 로그인한다.");
    expect(authResultLine("sign-out", { ...ok, signedIn: false })).toBe("로그아웃했다.");
    expect(authResultLine("sign-in", { ...ok, ok: false, code: "invalid_credentials" })).toBe("이메일이나 비밀번호가 틀렸다.");
  });
});

describe("sessionView", () => {
  it("상태마다 제목과 설명", () => {
    expect(sessionView(null).headline).toBe("로그인 상태를 읽는 중");
    expect(sessionView({ session: SIGNED_IN, failure: null })).toEqual({
      signedIn: true,
      headline: "로그인됨: a***@example.com",
      detail: "투자 이력을 올린다.",
      warn: false,
    });
    const other = sessionView({ session: { ...SIGNED_IN, owner_matches: false, uploads: "off" }, failure: null });
    expect(other).toMatchObject({ signedIn: true, warn: true });
    expect(other.detail).toContain("다른 회원");
    expect(sessionView({ session: { ...SIGNED_IN, status: "signed_out", email: null }, failure: null })).toMatchObject({
      signedIn: false,
      headline: "로그인하지 않았다",
    });
    expect(
      sessionView({ session: { ...SIGNED_IN, status: "not_configured", email: null, problem: "SUPABASE_URL" }, failure: null }),
    ).toMatchObject({ headline: "회원 서버 설정이 없다", detail: "저장소 맨 위의 설정 파일 .env에 SUPABASE_URL(회원 서버 주소)을 적고 앱을 다시 켠다. (엔진의 글: SUPABASE_URL)", warn: true });
    // 진짜 엔진이 공개 키가 없을 때 주는 글(M4-T4의 live 검사에서 본 것): 키 관리 화면으로 이끈다.
    expect(notConfiguredDetail("cannot read SUPABASE_PUBLISHABLE_KEY: SecretNotFoundError")).toBe(
      "키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY(회원 서버의 공개 키)를 넣는다. (엔진의 글: cannot read SUPABASE_PUBLISHABLE_KEY: SecretNotFoundError)",
    );
    expect(notConfiguredDetail(null)).toBe("저장소 맨 위의 설정 파일 .env에 SUPABASE_URL(회원 서버 주소)을 적고 앱을 다시 켠 뒤, 키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY(회원 서버의 공개 키)를 넣는다.");
    expect(sessionView({ session: { ...SIGNED_IN, status: "broken", problem: "세션 파일이 JSON이 아님" }, failure: null })).toMatchObject({
      headline: "로그인 정보를 읽지 못했다",
      warn: true,
    });
    expect(sessionView({ session: null, failure: { kind: "unreachable", message: "엔진에 닿지 못했다." } })).toMatchObject({
      headline: "로그인 상태를 알 수 없다",
      detail: "엔진에 닿지 못했다.",
    });
  });
});
