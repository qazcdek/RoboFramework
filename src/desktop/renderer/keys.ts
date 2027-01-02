// 키 관리 화면의 묶음과 글을 정한다. 키 값은 여기 오지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면

import type { KeyChangeResult, KeyReach, KeyRow, KeysResult } from "../main/contract";
import { keyChangeUnsure } from "../main/contract";
import { formatKst } from "./dashboard";

const KEY_MESSAGES: Record<string, string> = {
  bad_value: "값의 모양이 틀렸다. 앞뒤 빈칸과 줄바꿈 없이 넣는다. 모의 계좌번호는 50123456-01 모양이고, 회원 이메일은 이메일 모양이다.",
  unknown_key: "엔진이 모르는 키 이름이다.",
  trading_running: "매매 회차가 도는 중이라 모의 키를 바꾸거나 지우지 않았다. 회차가 끝난 뒤 다시 한다.",
  trading_interrupted:
    "매매 회차가 도중에 끊긴 채 남아 모의 키를 바꾸거나 지우지 않았다. 기다려도 풀리지 않는다. 증권사 앱에서 계좌와 미체결 주문을 확인한 뒤 매매 서비스 쪽에서 `python -m roboframework.trading adopt`로 계좌를 다시 받아들이고, 그 뒤 키를 다시 바꾼다. 옛 키가 만료되어 받아들이기가 증권사에 닿지 못하면, 먼저 명령줄에서 `python -m roboframework.secrets set KIS_PAPER_APP_KEY`(와 `KIS_PAPER_APP_SECRET`)로 키를 바꾼 뒤 받아들인다.",
  account_in_use:
    "이 계좌 폴더는 이미 계좌를 받아들여서 계좌번호를 바꾸거나 모의 앱 키를 지울 수 없다. 다른 계좌는 새 계좌 폴더에서 받아들인다.",
  store_broken: "키 보관소 파일을 읽지 못했다. 바꾸지 않았다.",
  key_file_problem: "열쇠 파일이 없거나 권한이 넓거나 보관소와 맞지 않는다. 바꾸지 않았다.",
  journal_broken: "매매 중인지 보려고 읽은 주문 기록이 깨져 바꾸지 않았다.",
  not_configured: "엔진 연결 설정이 없다.",
  unreachable: "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다.",
  timeout: "답이 오지 않았다. 바뀌었는지 모르니 목록을 다시 읽어 확인한다.",
  dropped: "답을 받기 전에 엔진과의 연결이 끊겼다. 바뀌었을 수 있으니 목록을 다시 읽어 확인한다. 목록을 읽지 못하면 엔진을 다시 켠 뒤 확인한다.",
  unauthorized: "엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 다시 한다.",
  bad_response: "엔진의 답을 읽을 수 없다. 바뀌었는지 목록을 다시 읽어 확인한다.",
};

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export const KNOWN_KEY_CODES = Object.keys(KEY_MESSAGES);

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function keyMessage(code: string | null): string {
  if (code === null) {
    return "";
  }
  if (code === "internal" || code.startsWith("http_")) {
    return `엔진 안에서 오류가 났다(${code}). 바뀌었는지 모르니 목록을 다시 읽어 확인한다.`;
  }
  return KEY_MESSAGES[code] ?? `키 요청이 실패했다(${code}).`;
}

const SERVICES: Record<string, string> = {
  collection: "수집",
  realtime: "실시간 시세",
  trading: "매매",
  telegram: "텔레그램 봇",
};

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function serviceLabel(service: string): string {
  return SERVICES[service] ?? service;
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export interface KeySection {
  id: "live" | "paper" | "data" | "llm" | "notify" | "account";
  title: string;
  note: string | null;
  tone: "live" | "paper" | "plain";
  rows: KeyRow[];
}

const SECTIONS: Array<Omit<KeySection, "rows"> & { match: (row: KeyRow) => boolean }> = [
  {
    id: "paper",
    title: "모의투자 키",
    note: "모의 계좌로 주문하는 데 쓴다.",
    tone: "paper",
    match: (row) => row.mode === "paper",
  },
  {
    id: "live",
    title: "실전 키 · 시세에만 씀",
    note: "실전 계좌의 키는 시세·호가를 받는 데만 쓰고 주문에 쓰지 않는다. 실전 주문을 켜는 길은 앱에도 엔진에도 없다.",
    tone: "live",
    match: (row) => row.mode === "live",
  },
  { id: "data", title: "데이터 키", note: null, tone: "plain", match: (row) => row.mode === null && row.group === "data" },
  { id: "llm", title: "LLM 키", note: null, tone: "plain", match: (row) => row.mode === null && row.group === "llm" },
  { id: "notify", title: "알림 키", note: null, tone: "plain", match: (row) => row.mode === null && row.group === "notify" },
  { id: "account", title: "회원 계정 키", note: null, tone: "plain", match: (row) => row.mode === null && row.group === "account" },
];

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function keySections(rows: KeyRow[]): KeySection[] {
  const sections: KeySection[] = [];
  const used = new Set<string>();
  for (const { match, ...section } of SECTIONS) {
    const picked = rows.filter((row) => !used.has(row.name) && match(row));
    picked.forEach((row) => used.add(row.name));
    if (picked.length > 0) {
      sections.push({ ...section, rows: picked });
    }
  }
  const rest = rows.filter((row) => !used.has(row.name));
  if (rest.length > 0) {
    sections.push({ id: "data", title: "그 밖의 키", note: null, tone: "plain", rows: rest });
  }
  return sections;
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function storedLabel(row: KeyRow): string {
  if (row.stored === null) {
    return "모름";
  }
  return row.stored ? "들어 있음" : "없음";
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function updatedLabel(row: KeyRow): string {
  if (!row.stored) {
    return "—";
  }
  return row.updated_at === null ? "모름(명령줄로 바꿈)" : formatKst(row.updated_at);
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function servicesLabel(row: KeyRow): string {
  const names = row.services.map(serviceLabel);
  if (row.name === "SUPABASE_PUBLISHABLE_KEY") {
    names.push("앱의 로그인(바로)");
  }
  return names.length === 0 ? "아직 쓰는 서비스가 없다" : names.join(", ");
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function reachLine(reach: KeyReach): string {
  const service = serviceLabel(reach.service);
  if (reach.when === "after_split_and_restart") {
    return `${service}: ${reach.key_file}를 다시 만들고 컨테이너를 다시 띄운 뒤에 닿는다. 그 전에는 옛 키를 쓴다.`;
  }
  return `${service}: ${reach.when}`;
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function changeImpact(row: KeyRow, action: "set" | "delete"): string | null {
  // 확인을 한 번 더 받을 때 보일 글. 확인이 필요 없으면 null(매매에 닿지 않는 넣기·바꾸기).
  const affectsTrading = row.services.includes("trading");
  if (action === "set" && !affectsTrading) {
    return null;
  }
  const parts: string[] = [];
  const note = keyInputNote(row);
  if (action === "set" && note !== null) {
    parts.push(note);
  }
  if (action === "delete") {
    parts.push(`${row.name}를 보관소에서 지운다. 되돌릴 수 없고, 다시 쓰려면 값을 새로 넣어야 한다.`);
  } else {
    parts.push(`${row.name}를 새 값으로 바꾼다.`);
  }
  if (row.services.length > 0) {
    parts.push(
      `이 키를 쓰는 서비스: ${row.services.map(serviceLabel).join(", ")}. 나눈 키 파일을 다시 만들고 다시 띄우면 그 서비스가 ${action === "delete" ? "이 키 없이" : "새 키로"} 돈다.`,
    );
  }
  if (affectsTrading) {
    parts.push(
      action === "delete"
        ? "매매에 쓰는 키다. 지운 뒤 다시 띄우면 다음 매매 회차가 증권사나 회원 서버에 닿지 못할 수 있다."
        : "매매에 쓰는 키다. 틀린 값이면 다음 매매 회차가 실패한다. 매매 회차가 도는 중이면 엔진이 거절한다.",
    );
  }
  return parts.join(" ");
}

// Gemini 무료 등급 키의 이름. 엔진의 purpose 글과 상관없이 화면이 경고를 늘 보인다.
const FREE_LLM_KEY = "GEMINI_FREE_API_KEY";

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function keyInputNote(row: KeyRow): string | null {
  // 모의투자 앱 키·시크릿 칸에 실전 키를 넣는 실수를 막는 글. 무료 등급 칸에 유료 키를 넣는 실수도 막는다. 그 밖의 키는 null.
  if (row.mode === "paper" && row.name !== "KIS_PAPER_ACCOUNT_NO") {
    return "모의투자 앱 키만 넣는다. 실전 키를 넣으면 다음 회차가 증권사 오류로 멈춘다.";
  }
  if (row.name === FREE_LLM_KEY) {
    return "결제를 잇지 않은(무료 등급) 프로젝트의 키만 넣는다. 유료 키는 GEMINI_API_KEY에 넣는다.";
  }
  return null;
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function keyRowNote(row: KeyRow): string | null {
  // 줄의 쓰임 아래에 덧붙이는 경고. 지금은 Gemini 무료 등급 키 하나다.
  if (row.name === FREE_LLM_KEY) {
    return "무료 등급: 보낸 내용이 구글의 제품 개선에 쓰일 수 있음. 연결 시험처럼 허락한 일만 쓰고, 계좌·주문·사용자가 쓴 글은 보내지 않는다.";
  }
  return null;
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function changeResultLine(action: "set" | "delete", result: KeyChangeResult): string {
  if (!result.ok) {
    return `${result.name}: ${keyMessage(result.code)}`;
  }
  if (action === "delete") {
    return result.existed === false ? `${result.name}: 원래 없던 키다.` : `${result.name}를 지웠다.`;
  }
  return result.created === true ? `${result.name}를 넣었다.` : `${result.name}를 바꿨다.`;
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function keysStateLine(result: KeysResult | null): { text: string; warn: boolean } | null {
  if (result === null) {
    return { text: "키 목록을 읽는 중", warn: false };
  }
  if (result.keys === null) {
    return { text: `키 목록을 읽지 못했다. ${result.failure?.message ?? ""}`.trim(), warn: true };
  }
  if (result.keys.status === "broken") {
    return { text: `키 보관소를 읽지 못했다: ${result.keys.problem ?? "까닭 모름"}`, warn: true };
  }
  if (!result.keys.store_exists) {
    return { text: "키 보관소가 아직 없다. 첫 키를 넣으면 만든다.", warn: false };
  }
  return null;
}

// 넣기·지우기의 결과가 바뀌었는지 모르는 것인지. 그러면 다시 읽는 동안 옛 목록에 읽는 중 표시를 한다.
// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export function needsRecheck(change: KeyChangeResult): boolean {
  return keyChangeUnsure(change);
}

// @doc: knowledge/semantic/design/Desktop.md#55-키-관리-화면
export const RECHECKING_NOTE = "목록을 다시 읽는 중이다. 아래는 바꾸기 전의 목록일 수 있다.";
