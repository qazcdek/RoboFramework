// 입출금 칸의 글과 입력 검사. 엔진에는 보내지 않고 모양만 정한다.
// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록

import type { TradingAccount } from "../main/accounts";
import type { Transfer, TransferResult } from "../main/contract";
import { AUTO_ADJUST_PREFIX, MAX_TRANSFER_NOTE_LENGTH, isTransferAmount, isTransferNote } from "../main/contract";
import { formatCompactWon, formatKst, formatWon } from "./dashboard";

// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록
export type TransferDirection = "deposit" | "withdrawal";

// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록
export interface TransferRow {
  key: string;
  day: string;
  direction: "입금" | "출금" | "—";
  amount: string;
  automatic: boolean;
  note: string;
}

// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록
export function transferRows(transfers: readonly Transfer[] | null | undefined): TransferRow[] {
  // 최근 날부터. 같은 날은 엔진이 준 차례의 뒤쪽(나중 기록)이 위로 온다.
  const rows = (Array.isArray(transfers) ? transfers : []).map((transfer, index) => {
    const value = Number(transfer.amount);
    const note = typeof transfer.note === "string" ? transfer.note : "";
    const automatic = note.startsWith(AUTO_ADJUST_PREFIX);
    return {
      key: `${transfer.day}:${index}`,
      day: transfer.day,
      direction: (value > 0 ? "입금" : value < 0 ? "출금" : "—") as TransferRow["direction"],
      amount: formatWon(transfer.amount, true),
      automatic,
      note: automatic ? note.slice(AUTO_ADJUST_PREFIX.length).trim() : note,
      index,
    };
  });
  rows.sort((a, b) => (a.day === b.day ? b.index - a.index : a.day < b.day ? 1 : -1));
  return rows.map(({ index: _index, ...row }) => row);
}

// 보낼 수 있으면 금액(출금은 -가 붙음)과 다듬은 메모, 아니면 칸마다의 까닭.
// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록
export type TransferCheck =
  | { ok: true; amount: string; note: string; won: string; compact: string }
  | { ok: false; direction: string | null; amount: string | null; note: string | null };

// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록
export function checkTransferInput(direction: TransferDirection | null, amountText: string, noteText: string): TransferCheck {
  const digits = amountText.trim();
  const plain = /^[0-9]{1,3}(,[0-9]{3})+$/.test(digits) ? digits.replaceAll(",", "") : digits;
  const note = noteText.trim();
  const directionProblem = direction === null ? "입금인지 출금인지 고른다." : null;
  let amountProblem: string | null = null;
  if (plain === "") amountProblem = "금액을 적는다.";
  else if (!/^[0-9]+$/.test(plain)) amountProblem = "금액은 원 단위 숫자로만 적는다(쉼표는 세 자리마다).";
  else if (/^0+$/.test(plain)) amountProblem = "0원은 기록하지 않는다.";
  else if (!isTransferAmount(plain.replace(/^0+/, ""))) amountProblem = "금액은 15자리까지 적는다.";
  let noteProblem: string | null = null;
  if (note.length > MAX_TRANSFER_NOTE_LENGTH) noteProblem = `메모는 ${MAX_TRANSFER_NOTE_LENGTH}자까지 적는다.`;
  else if (/\p{Cc}/u.test(note)) noteProblem = "메모에는 줄바꿈이나 제어 문자를 넣지 않는다.";
  else if (note.startsWith(AUTO_ADJUST_PREFIX)) noteProblem = `${AUTO_ADJUST_PREFIX}는 엔진이 맞춘 줄의 표시라 메모 앞에 쓰지 않는다.`;
  if (directionProblem !== null || amountProblem !== null || noteProblem !== null || direction === null || !isTransferNote(note)) {
    return { ok: false, direction: directionProblem, amount: amountProblem, note: noteProblem };
  }
  const positive = plain.replace(/^0+/, "");
  return {
    ok: true,
    amount: direction === "withdrawal" ? `-${positive}` : positive,
    note,
    won: formatWon(positive),
    compact: formatCompactWon(Number(positive)),
  };
}

// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록
export function accountName(account: TradingAccount): string {
  return account === "live" ? "실전 계좌" : "모의 계좌";
}

const REFUSED: Record<string, string> = {
  invalid_request: "엔진이 금액이나 메모를 받지 않았다",
  not_found: "이 엔진은 입출금 기록을 모른다. 엔진을 새 판으로 바꾼다.",
  wrong_account: "다른 계좌의 폴더나 기록이라 엔진이 받지 않았다.",
  journal_locked: "다른 프로그램이 주문 기록을 쓰는 중이다. 잠시 뒤 다시 보낸다.",
  not_adopted: "아직 받아들이지 않은 계좌라 기록할 수 없습니다.",
  idempotency_conflict: "같은 요청 번호로 다른 입출금이 이미 기록됐습니다. 해당 계좌의 이력을 확인해 주세요.",
  not_configured: "엔진에 모의 계좌 폴더가 없다.",
  account_not_configured: "엔진에 실전 계좌 폴더 설정이 없다.",
};

// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록
export function transferOutcomeLine(result: TransferResult): string {
  const name = accountName(result.account);
  if (result.outcome === "recorded") {
    const value = Number(result.amount);
    const kind = value < 0 ? "출금" : "입금";
    const when = result.recordedAt === null ? "" : `(${formatKst(result.recordedAt)})`;
    if (result.duplicate === true) return `${name}의 ${kind} ${formatWon(String(Math.abs(value)))}이 이미 기록되어 있습니다${when}.`;
    return `${name}에 ${kind} ${formatWon(String(Math.abs(value)))}을 기록했다${when}.`;
  }
  if (result.outcome === "refused") {
    const known = result.code === null ? undefined : REFUSED[result.code];
    const why = result.code === "invalid_request"
      ? `${known}(엔진의 글: ${result.message ?? "까닭 모름"}).`
      : known ?? result.message ?? "까닭 모름";
    return `${name}에 기록하지 않았다. ${why}`;
  }
  return `${name}에 기록됐는지 모른다. 해당 엔진과 계좌의 최신 입출금 목록에서 확인한 뒤에만 다시 보낸다. 구버전 엔진에서 그대로 다시 보내면 두 번 기록될 수 있다.`;
}
