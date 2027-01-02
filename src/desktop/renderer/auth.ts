// 회원 계정 칸의 글을 정한다. 비밀번호는 여기 오지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면

import type { AuthResult, AuthSessionResult } from "../main/contract";

// 엔진 API 2.12의 `code`와 연결 실패의 종류를 쉬운 글로.
const AUTH_MESSAGES: Record<string, string> = {
  invalid_credentials: "이메일이나 비밀번호가 틀렸다.",
  user_exists: "이미 가입한 이메일이다. 로그인을 누른다.",
  other_user: "이 계좌 폴더는 다른 회원의 것이다. 처음 로그인한 회원으로 로그인한다.",
  weak_password: "비밀번호가 너무 약하다. 더 길게 만든다.",
  invalid_input: "회원 서버가 이 이메일을 받지 않았다.",
  email_not_confirmed: "확인 메일의 링크를 누른 뒤 로그인한다.",
  signup_disabled: "지금은 회원가입을 받지 않는다.",
  rate_limited: "시도가 너무 많다. 잠시 뒤 다시 한다.",
  session_storage: "로그인 정보를 파일에 쓰지 못했다. 계좌 폴더의 권한을 본다.",
  supabase_error: "회원 서버의 답을 알 수 없다. 잠시 뒤 다시 한다.",
  supabase_unreachable: "회원 서버에 닿지 못했다. 인터넷 연결을 본다.",
  not_configured: "회원 서버 설정이 없다. 저장소 맨 위의 설정 파일 .env에 SUPABASE_URL을 적고 앱을 다시 켠 뒤, 키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY를 넣는다.",
  bad_request: "이메일 모양이 틀렸거나 비밀번호가 비었다.",
  unreachable: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다.",
  timeout: "답이 오지 않았다. 로그인됐는지 모르니 로그인 상태를 다시 읽었다. 위의 상태를 본다.",
  dropped: "답을 받기 전에 엔진과의 연결이 끊겼다. 바뀌었을 수 있으니 로그인 상태를 다시 읽었다. 위의 상태를 본다.",
  unauthorized: "엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 다시 한다.",
  bad_response: "엔진의 답을 읽을 수 없다.",
};

// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면
export const KNOWN_AUTH_CODES = Object.keys(AUTH_MESSAGES);

// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면
export function authMessage(code: string | null): string {
  if (code === null) {
    return "";
  }
  return AUTH_MESSAGES[code] ?? `계정 요청이 실패했다(${code}).`;
}

// 회원 서버 설정이 없을 때 할 일을 먼저 쓰고 엔진의 글을 덧붙인다.
// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면
export function notConfiguredDetail(problem: string | null): string {
  const text = problem ?? "";
  const todo = text.includes("SUPABASE_PUBLISHABLE_KEY")
    ? "키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY(회원 서버의 공개 키)를 넣는다."
    : text.includes("SUPABASE_URL")
      ? "저장소 맨 위의 설정 파일 .env에 SUPABASE_URL(회원 서버 주소)을 적고 앱을 다시 켠다."
      : "저장소 맨 위의 설정 파일 .env에 SUPABASE_URL(회원 서버 주소)을 적고 앱을 다시 켠 뒤, 키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY(회원 서버의 공개 키)를 넣는다.";
  return text === "" ? todo : `${todo} (엔진의 글: ${text})`;
}

// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면
export function authResultLine(action: "sign-in" | "sign-up" | "sign-out", result: AuthResult): string {
  if (!result.ok) {
    return authMessage(result.code);
  }
  if (action === "sign-out") {
    return "로그아웃했다.";
  }
  if (result.needsConfirmation) {
    return "가입했다. 확인 메일의 링크를 누른 뒤 로그인한다.";
  }
  return action === "sign-up" ? "가입하고 로그인했다." : "로그인했다.";
}

// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면
export interface SessionView {
  signedIn: boolean;
  headline: string;
  detail: string | null;
  warn: boolean;
}

// @doc: knowledge/semantic/design/Desktop.md#54-회원-계정-화면
export function sessionView(result: AuthSessionResult | null): SessionView {
  if (result === null) {
    return { signedIn: false, headline: "로그인 상태를 읽는 중", detail: null, warn: false };
  }
  if (result.session === null) {
    return {
      signedIn: false,
      headline: "로그인 상태를 알 수 없다",
      detail: result.failure?.message ?? null,
      warn: true,
    };
  }
  const session = result.session;
  switch (session.status) {
    case "signed_in": {
      const notes: string[] = [];
      notes.push(session.uploads === "on" ? "투자 이력을 올린다." : "투자 이력을 올리지 않는다.");
      if (session.owner_matches === false) {
        notes.push("이 계좌 폴더의 회원과 다른 회원이다.");
      }
      if (session.email_confirmed === false) {
        notes.push("이메일을 아직 확인하지 않았다.");
      }
      // 로그인은 됐지만 엔진이 문제를 함께 알린 때(회원 파일을 읽지 못함 등). 까닭을 그대로 보인다.
      if (session.problem !== null && session.problem !== "") {
        notes.push(`문제: ${session.problem}`);
      }
      return {
        signedIn: true,
        headline: `로그인됨: ${session.email ?? "이메일 모름"}`,
        detail: notes.join(" "),
        warn: session.uploads !== "on" || (session.problem !== null && session.problem !== ""),
      };
    }
    case "signed_out":
      return { signedIn: false, headline: "로그인하지 않았다", detail: "투자 이력을 올리지 않는다.", warn: false };
    case "not_configured":
      return {
        signedIn: false,
        headline: "회원 서버 설정이 없다",
        detail: notConfiguredDetail(session.problem),
        warn: true,
      };
    default:
      return {
        signedIn: false,
        headline: "로그인 정보를 읽지 못했다",
        detail: session.problem,
        warn: true,
      };
  }
}
