// 전략 카드 화면(Desktop.md 5.11)의 글과 셈. 사용자는 개발자가 아니므로 쉬운 우리말로 쓰고, ID와 코드 이름은
// 자세히 보기에만 둔다. 카드의 글은 밖에서 왔으므로 글로만 다루고 HTML로 풀지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면

import type {
  AgentCardItem,
  AgentCardList,
  AgentChange,
  AgentChoice,
  AgentFailure,
  AgentJournal,
  AgentResult,
  AgentStatus,
} from "../main/contract";
import { isAllowedLink } from "../main/contract";
import { formatKst, formatWon } from "./dashboard";

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const AGENTS_NOTE =
  "에이전트는 늘 스스로 전략을 모으고 시험한다. 여기서 언제든 무엇을 했는지 보고, 마음에 들지 않는 카드를 거절하거나 에이전트를 멈출 수 있다.";

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const RESUME_CONFIRM = "에이전트가 다시 스스로 전략을 모으고 시험하며, 정해 둔 한도 안에서 돈을 쓴다. 다시 돌릴까요?";

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const REJECT_CONFIRM =
  "이 카드를 거절한다. 에이전트는 이 카드로 새 시험을 하지 않는다. 이미 끝난 시험과 실험은 되돌리지 않는다. 거절할까요?";

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const STATUS_LABELS: Record<string, string> = {
  ready: "차례를 기다림",
  approved: "허락함",
  held: "보류함",
  rejected_by_human: "거절함",
  needs_data: "자료가 없어 못 씀",
  needs_operator: "계산법이 없어 못 씀",
  not_daily: "하루 단위가 아니라 못 씀",
  over_window: "너무 긴 기간이 필요해 못 씀",
  duplicate: "이미 있는 것과 같음",
  variant: "이미 있는 것의 변형",
  taken: "식으로 바꾸는 중",
  converted: "식으로 바꿈",
  screened: "시험을 마침",
  in_experiment: "실험에 들어감",
  failed: "실패함",
  given_up: "그만둠",
  expired: "오래 밀려 닫힘",
};

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const SOURCE_LABELS: Record<string, string> = {
  arxiv: "arXiv 논문",
  alpha_list: "공개 알파 목록",
};

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const RUNNER_LABELS: Record<string, string> = {
  collect: "전략 모으기",
  convert: "식으로 바꾸기",
  model: "모델 제안",
  trade: "운용 제안",
  execute: "제안 시험",
};

// 실행기의 이름. 모르는 이름도 무엇인지 알 수 있게 이름을 붙인다.
function runnerLabel(name: string): string {
  return RUNNER_LABELS[name] ?? `다른 일(${name})`;
}

const BY_LABELS: Record<string, string> = {
  collect: "모으기",
  convert: "바꾸기",
  execute: "시험",
  person: "사람",
};

const DECIDED_BY_LABELS: Record<string, string> = { api: "앱", cli: "명령줄", telegram: "텔레그램" };

const CHOICE_LABELS: Record<string, string> = { approve: "허락", hold: "보류", reject: "거절" };

// 아직 닫히지 않은 상태. 이 상태로 오래 있으면 "14일 넘게 그대로"를 붙인다.
const OPEN_STATUSES = new Set(["ready", "approved", "held", "needs_data", "needs_operator", "not_daily", "over_window"]);

const STALE_DAYS = 14;
const TITLE_LIMIT = 80;
const TEXT_LIMIT = 2000;

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function statusLabel(status: string | null | undefined): string {
  return typeof status === "string" && status in STATUS_LABELS ? STATUS_LABELS[status] : "알 수 없는 상태";
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function sourceLabel(kind: string | null | undefined): string {
  return typeof kind === "string" && kind in SOURCE_LABELS ? SOURCE_LABELS[kind] : "그 밖의 출처";
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function shortTitle(title: unknown): string {
  if (typeof title !== "string" || title.trim() === "") {
    return "(제목 없음)";
  }
  const chars = Array.from(title.trim());
  return chars.length > TITLE_LIMIT ? `${chars.slice(0, TITLE_LIMIT).join("")}…` : chars.join("");
}

// 긴 글은 2,000자에서 자른다.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function longText(text: unknown): string | null {
  if (typeof text !== "string" || text.trim() === "") {
    return null;
  }
  const chars = Array.from(text);
  return chars.length > TEXT_LIMIT ? `${chars.slice(0, TEXT_LIMIT).join("")} (길어서 줄임)` : text;
}

// 지금 상태가 된 지 14일이 넘었고 아직 닫히지 않았으면 그 날 수, 아니면 null.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function staleDays(card: Pick<AgentCardItem, "status" | "since">, now: Date): number | null {
  if (typeof card.status !== "string" || !OPEN_STATUSES.has(card.status) || typeof card.since !== "string") {
    return null;
  }
  const since = Date.parse(card.since);
  if (Number.isNaN(since)) {
    return null;
  }
  const days = Math.floor((now.getTime() - since) / 86400000);
  return days > STALE_DAYS ? days : null;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface CardFilter {
  status: string | null;
  // "arxiv" | "alpha_list" | "other" | null(전체)
  source: string | null;
  title: string;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface CardRow {
  cardId: string;
  title: string;
  status: string;
  rawStatus: string;
  source: string;
  since: string;
  stale: string | null;
  // 허락(되돌리기)을 보일지: 보류하거나 거절한 카드.
  canUndo: boolean;
}

function matchesSource(card: AgentCardItem, source: string | null): boolean {
  if (source === null) {
    return true;
  }
  const kind = card.source?.kind ?? null;
  if (source === "other") {
    return kind === null || !(kind in SOURCE_LABELS);
  }
  return kind === source;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function cardRows(list: AgentCardList, filter: CardFilter, now: Date): CardRow[] {
  const needle = filter.title.trim().toLowerCase();
  return list.cards
    .filter((card) => filter.status === null || card.status === filter.status)
    .filter((card) => matchesSource(card, filter.source))
    .filter((card) => needle === "" || (typeof card.title === "string" && card.title.toLowerCase().includes(needle)))
    .map((card) => {
      const days = staleDays(card, now);
      return {
        cardId: card.card_id,
        title: shortTitle(card.title),
        status: statusLabel(card.status),
        rawStatus: typeof card.status === "string" ? card.status : "",
        source: sourceLabel(card.source?.kind),
        since: typeof card.since === "string" ? formatKst(card.since) : "—",
        stale: days === null ? null : `${STALE_DAYS}일 넘게 그대로(${days}일)`,
        canUndo: card.status === "held" || card.status === "rejected_by_human",
      };
    });
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function listNotes(list: AgentCardList, filtered: boolean, shown: number): { empty: string | null; warnings: string[] } {
  const warnings: string[] = [];
  if (list.broken.length > 0) {
    warnings.push(`읽을 수 없는 카드 파일이 ${list.broken.length}개 있다.`);
  }
  if (list.broken_decisions.length > 0) {
    warnings.push(`결정 파일이 깨진 카드 ${list.broken_decisions.length}개는 보류한 것으로 친다.`);
  }
  if (list.dropped > 0) {
    warnings.push(`읽을 수 없는 줄 ${list.dropped}개를 뺐다.`);
  }
  let empty: string | null = null;
  if (shown === 0) {
    empty = filtered ? "고른 조건에 맞는 카드가 없다." : "아직 모은 카드가 없다.";
  }
  return { empty, warnings };
}

const ENGINE_MESSAGES: Record<string, string> = {
  not_configured: "에이전트를 아직 켜지 않았다. 에이전트가 쓸 폴더를 정하고 엔진을 다시 켜면 여기에 보인다.",
  agents_refused: "에이전트 폴더가 지켜야 할 곳(저장소, 계좌·데이터 폴더, 키)과 겹쳐 엔진이 읽기를 거절했다. 폴더 설정을 고쳐야 한다.",
  agents_unreadable: "카드나 기록 파일을 읽지 못했다. 파일이 깨졌을 수 있다.",
  agents_failed: "엔진이 에이전트 기록을 읽다가 실패했다. 잠시 뒤 다시 읽어 본다.",
  agents_timeout: "엔진이 30초 안에 답하지 않았다. 잠시 뒤 다시 읽어 본다.",
  card_not_found: "이 카드를 찾을 수 없다. 목록을 다시 읽는다.",
  bad_request: "요청의 모양이 틀려 보내지 않았다.",
  shutting_down: "엔진이 꺼지는 중이다.",
};

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function failureText(failure: AgentFailure | null | undefined): string {
  if (failure === null || failure === undefined) {
    return "";
  }
  if (failure.from === "engine") {
    return ENGINE_MESSAGES[failure.code] ?? "엔진이 요청을 처리하지 못했다.";
  }
  if (failure.code === "bad_request") {
    return ENGINE_MESSAGES.bad_request;
  }
  // 앱 쪽의 실패는 주 프로세스가 준 글이다(키·토큰이 없다).
  return failure.message;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface StatusView {
  headline: string;
  tone: "running" | "stopped" | "unknown";
  lines: string[];
  warnings: string[];
  failure: string | null;
  // 멈춘 까닭과 다시 돌리는 방법(stopNotes). alarm이면 오류로 그만둔 것이라 붉게 드러낸다.
  stops: StopNote[];
  // 붉게 드러낼 줄(읽지 못한 실행 기록).
  alarms: string[];
  // 자세히 보기: 실행기의 원래 이름과 끝난 까닭.
  details: Array<[string, string]>;
}

const STOP_REASONS: Record<string, string> = {
  budget: "정해 둔 AI 쓰기 한도(돈, 부르는 횟수, 무료 몫 가운데 하나)에 닿아 멈췄다. 한도가 다시 차면 다음 차례에 저절로 다시 돈다.",
  ledger: "쓴 돈의 기록을 읽지 못해 멈췄다. 기록 파일을 고쳐야 다시 돈다.",
  llm: "AI의 답을 잇달아 받지 못해 멈췄다(연결 실패나 붐빔). 다음 차례에 저절로 다시 해 본다.",
  sandbox: "시험을 돌릴 격리된 자리를 쓸 수 없어 멈췄다. 격리 도구(Docker)가 돌아가야 다시 돈다.",
  error: "뜻밖의 오류로 멈췄다. 다음 차례에 다시 해 본다. 되풀이되면 엔진의 기록을 본다.",
};

// 정상으로 끝난 까닭. 멈춘 것이 아니므로 까닭을 쓰지 않는다.
const NORMAL_ENDS = new Set(["idle", "limit"]);

// 오류로 그만둔 까닭. 붉게 드러낸다.
const ALARM_ENDS = new Set(["ledger", "llm", "sandbox", "error"]);

// 실행기 줄에 붙이는 끝난 까닭의 짧은 이름.
const END_LABELS: Record<string, string> = {
  idle: "할 일이 없어 쉼",
  limit: "한 번의 양을 채움",
  stopped: "멈춤으로 그만둠",
  budget: "AI 쓰기 한도로 그만둠",
  ledger: "비용 기록 오류로 그만둠",
  llm: "AI의 답을 받지 못해 그만둠",
  sandbox: "격리 도구 오류로 그만둠",
  backlog: "밀려서 쉼",
  error: "오류로 그만둠",
};

// 한도의 종류(엔진이 실행 기록에 실으면, Connectors.md 4.8.1)마다 멈춘 까닭과 짧은 이름.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const LIMIT_REASONS: Record<string, { text: string; label: string }> = {
  money: {
    text: "AI에 쓸 수 있는 돈의 한도에 닿아 멈췄다. 하루 한도면 한국 시각 자정이, 한 달 한도면 다음 달이 되어야 다음 차례에 다시 돈다.",
    label: "돈의 한도로 그만둠",
  },
  day: {
    text: "오늘 AI를 부를 수 있는 횟수(무료 몫 포함)를 다 써서 멈췄다. 날이 바뀌면 다음 차례에 저절로 다시 돈다.",
    label: "하루 횟수의 한도로 그만둠",
  },
  minute: {
    text: "무료 AI의 분당 횟수가 차서 멈췄다. 잠시 뒤 다음 차례에 저절로 다시 돈다.",
    label: "분당 횟수의 한도로 그만둠",
  },
};

type RunEnd = { reason?: string | null; limit?: string | null };

// 끝난 까닭을 정한다. 한도의 종류가 있으면 llm도 한도로 본다(무료 몫이 찬 것을 연결 실패로 말하지 않는다).
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function endOf(run: RunEnd): { reason: string | null; limit: string | null } {
  const reason = typeof run.reason === "string" ? run.reason : null;
  const limit = typeof run.limit === "string" && Object.hasOwn(LIMIT_REASONS, run.limit) ? run.limit : null;
  if (limit !== null && (reason === "budget" || reason === "llm")) {
    return { reason: "budget", limit };
  }
  return { reason, limit: null };
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface StopNote {
  text: string;
  alarm: boolean;
}

// 멈춘 까닭과 다시 돌리는 방법을 한 줄씩 쓴다.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function stopNotes(data: AgentStatus): StopNote[] {
  const notes: StopNote[] = [];
  if (data.stopped) {
    notes.push({ alarm: false, text: "누군가 모두 멈춤을 눌렀다(이 앱, 명령줄, 텔레그램 가운데 하나). 아래 '다시 돌리기'를 누르면 다음 차례부터 다시 돈다." });
  }
  for (const [name, run] of Object.entries(data.last_runs ?? {})) {
    if (run === null || run === undefined || run.broken === true || typeof run.finished_at !== "string") {
      continue;
    }
    const { reason, limit } = endOf(run);
    if (reason === null || NORMAL_ENDS.has(reason)) {
      continue;
    }
    const label = runnerLabel(name);
    let text: string;
    if (reason === "stopped") {
      text = data.stopped ? "모두 멈춤 때문에 멈췄다." : "모두 멈춤 때문에 멈췄다. 다음 차례에 하던 것을 이어서 한다.";
    } else if (reason === "backlog" && name === "collect") {
      const waiting = data.cards?.waiting;
      const resume = data.cards?.resume_at;
      text =
        typeof waiting === "number" && typeof resume === "number"
          ? `다음 단계가 밀려 쉬는 중이다(식으로 바꾸기를 기다리는 카드 ${waiting}개). ${resume}개 아래로 줄면 저절로 다시 돈다.`
          : "다음 단계가 밀려 쉬는 중이다. 기다리는 카드가 줄면 저절로 다시 돈다.";
    } else if (reason === "backlog") {
      text = "다음 단계가 밀려 쉬는 중이다. 기다리는 일이 줄면 저절로 다시 돈다.";
    } else if (limit !== null) {
      text = LIMIT_REASONS[limit].text;
    } else {
      text = STOP_REASONS[reason] ?? "알 수 없는 까닭으로 멈췄다. 다음 차례에 다시 해 본다.";
    }
    notes.push({ text: `${label}: ${text}`, alarm: ALARM_ENDS.has(reason) });
  }
  return notes;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function statusView(result: AgentResult<AgentStatus> | null): StatusView {
  if (result === null || result.data === null) {
    return {
      headline: "에이전트: 모름",
      tone: "unknown",
      lines: [],
      warnings: [],
      failure: result === null ? null : failureText(result.failure),
      stops: [],
      alarms: [],
      details: [],
    };
  }
  const data = result.data;
  const lines: string[] = [];
  const warnings: string[] = [];
  const alarms: string[] = [];
  const runs = data.last_runs ?? {};
  const names = Object.keys(runs);
  if (names.length === 0) {
    lines.push("아직 돈 적 없음");
  }
  for (const name of names) {
    const run = runs[name];
    const label = runnerLabel(name);
    if (run === null || run === undefined) {
      lines.push(`${label}: 아직 돈 적 없음`);
      continue;
    }
    if (run.broken === true) {
      alarms.push(`${label}: 마지막 실행의 기록을 읽지 못했다(파일이 깨졌을 수 있다).`);
      continue;
    }
    let state = "도는 중이거나 멈춤";
    if (typeof run.finished_at === "string") {
      const { reason, limit } = endOf(run);
      const name = limit !== null ? LIMIT_REASONS[limit].label : reason === null ? null : (END_LABELS[reason] ?? "알 수 없는 까닭");
      state = name === null ? "끝남" : `끝남 · ${name}`;
    }
    lines.push(`${label}: ${formatKst(run.started_at)}에 시작 · ${state}`);
  }
  const spent = data.spent;
  if (spent !== null && spent !== undefined && typeof spent.error === "string") {
    warnings.push("쓴 돈의 기록을 읽지 못했다.");
  } else if (spent === null || spent === undefined || (typeof spent.today_krw !== "string" && typeof spent.month_krw !== "string")) {
    lines.push("쓴 돈: 아직 볼 수 없음");
  } else {
    lines.push(`오늘 쓴 돈: ${formatWon(spent.today_krw ?? null)} · 이번 달: ${formatWon(spent.month_krw ?? null)}`);
  }
  const cards = data.cards;
  if (cards !== null && cards !== undefined) {
    lines.push(`기다리는 카드 ${cards.waiting ?? 0}개(코드가 필요한 것 ${cards.waiting_code ?? 0}개)`);
    if ((cards.broken ?? 0) > 0) {
      warnings.push(`읽을 수 없는 카드 파일 ${cards.broken}개`);
    }
  }
  return {
    headline: data.stopped ? "에이전트: 멈춤" : "에이전트: 도는 중",
    tone: data.stopped ? "stopped" : "running",
    lines,
    warnings,
    failure: null,
    stops: stopNotes(data),
    alarms,
    details: names.map((name): [string, string] => [
      name,
      runs[name]?.broken === true ? "broken" : String(runs[name]?.reason ?? "—"),
    ]),
  };
}

// 멈춤·다시 돎·결정의 결과 줄.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
// title은 결정한 카드의 제목이다(80자에서 자름). 멈춤·다시 돎에는 없다.
export function changeText(
  action: "stop" | "resume" | AgentChoice,
  change: AgentChange,
  title: string | null = null,
): { text: string; failed: boolean } {
  // 카드의 결정이 실패하거나 모르면 어느 카드인지 앞에 붙인다(그사이 다른 카드를 열었어도 알 수 있게).
  const card = action !== "stop" && action !== "resume" && title !== null ? `${shortTitle(title)}: ` : "";
  if (change.outcome === "unknown") {
    return { text: `${card}엔진의 답을 받지 못해 바뀌었는지 모른다.`, failed: true };
  }
  if (change.outcome === "refused") {
    return { text: `${card}바뀌지 않았다. ${failureText(change.failure)}`.trim(), failed: true };
  }
  const named = title === null ? "" : `: ${shortTitle(title)}`;
  const heard = "에이전트가 다음 일 앞에서 이 결정을 본다.";
  const done: Record<string, string> = {
    stop: "멈췄다. 하던 일 하나는 마저 끝내고, 그 뒤로는 새 일을 시작하지 않는다.",
    resume: "다시 돌린다. 다음 차례부터 에이전트가 일을 시작한다.",
    reject: `거절했다${named}. ${heard}`,
    hold: `보류했다${named}. ${heard}`,
    approve: `막은 것을 풀었다${named}. ${heard}`,
  };
  return { text: done[action], failed: false };
}

// 바꾼 뒤 상태를 다시 읽었는지 덧붙인다. 모를 때만 붙인다(읽지 못했는데 읽었다고 쓰지 않는다).
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function reloadNote(line: { text: string; failed: boolean }, outcome: AgentChange["outcome"], reread: boolean): string {
  if (outcome !== "unknown") {
    return line.text;
  }
  return `${line.text} ${reread ? "상태를 다시 읽었다." : "상태도 다시 읽지 못했다."}`;
}

// 열 주소를 다듬는다. URL로 읽지 못하면 null.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function cleanLink(url: string): string | null {
  try {
    return new URL(url).href;
  } catch {
    return null;
  }
}

function records<T>(value: unknown, dropped: { count: number }): T[] {
  // 배열 안의 줄 가운데 객체가 아닌 것은 빼고 센다.
  if (!Array.isArray(value)) {
    return [];
  }
  const kept = value.filter((item) => typeof item === "object" && item !== null && !Array.isArray(item));
  dropped.count += value.length - kept.length;
  return kept as T[];
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface JournalLink {
  url: string;
  // 정해진 곳이면 브라우저로 열 수 있다.
  allowed: boolean;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface JournalView {
  title: string;
  status: string;
  idea: string | null;
  source: string;
  sourceTitle: string | null;
  link: JournalLink | null;
  formula: string;
  horizon: string | null;
  history: string[];
  decisions: string[];
  tests: string[];
  cost: string;
  warnings: string[];
  details: Array<[string, string]>;
}

function text(value: unknown): string {
  if (value === null || value === undefined) {
    return "—";
  }
  return typeof value === "string" ? value : JSON.stringify(value);
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function journalView(journal: AgentJournal): JournalView {
  const calc = journal.calculation ?? null;
  let formula = "식이 아직 없다.";
  if (calc !== null && typeof calc.written === "string" && calc.written.trim() !== "") {
    formula = longText(calc.written) ?? formula;
  } else if (calc !== null && typeof calc.formula === "string" && calc.formula.trim() !== "") {
    formula = longText(calc.formula) ?? formula;
  } else if (calc?.kind === "code_needed") {
    formula = "식이 아직 없다. 코드로 만들어야 한다.";
  }
  const raw = typeof journal.source?.url === "string" && journal.source.url !== "" ? journal.source.url : null;
  const url = raw === null ? null : (cleanLink(raw) ?? raw);
  const dropped = { count: 0 };
  type Line<K extends "history" | "decision_log" | "proposals"> = NonNullable<AgentJournal[K]>[number];
  const history = records<Line<"history">>(journal.history, dropped).map((line) => {
    const by = typeof line.by === "string" ? (BY_LABELS[line.by] ?? "다른 쪽") : "다른 쪽";
    const reason = typeof line.reason === "string" && line.reason !== "" ? ` · 까닭: ${line.reason}` : "";
    return `${formatKst(line.at)} ${statusLabel(line.status)} (${by})${reason}`;
  });
  const decisions = records<Line<"decision_log">>(journal.decision_log, dropped).map((line) => {
    if (line.broken === true) {
      return "결정의 이력 파일을 읽지 못했다.";
    }
    const choice = typeof line.choice === "string" ? (CHOICE_LABELS[line.choice] ?? "알 수 없는 결정") : "알 수 없는 결정";
    const by = typeof line.by === "string" ? (DECIDED_BY_LABELS[line.by] ?? "다른 곳") : "다른 곳";
    const note = typeof line.note === "string" && line.note !== "" ? ` · 메모: ${line.note}` : "";
    const applied = line.applied === true ? " · 지금 쓰이는 결정" : "";
    return `${formatKst(line.at)} ${choice} (${by})${note}${applied}`;
  });
  const tests = records<Line<"proposals">>(journal.proposals, dropped).map((proposal) => {
    const mark = typeof proposal.mark === "object" && proposal.mark !== null ? proposal.mark : null;
    proposal = { ...proposal, mark };
    const state = proposal.mark?.state;
    const reason = typeof proposal.mark?.reason === "string" && proposal.mark.reason !== "" ? ` · ${proposal.mark.reason}` : "";
    const stateText = typeof state === "string" ? `처리: ${state}` : "아직 처리하지 않음";
    return `${formatKst(proposal.submitted_at)}에 낸 시험 · ${stateText}${reason}`;
  });
  const costValue = journal.cost?.cost_krw;
  let cost = "이 카드를 만드는 데 쓴 돈: 모름";
  if (typeof costValue === "string") {
    cost = `이 카드를 만드는 데 쓴 돈: ${formatWon(costValue)}`;
    if (journal.cost?.shared === true) {
      cost += " (한 번의 호출로 카드 여럿을 만들어 나눈 값)";
    }
  }
  const warnings: string[] = [];
  if (dropped.count > 0) {
    warnings.push("이 카드의 기록 가운데 읽지 못한 줄이 있다.");
  }
  if (journal.decision_broken === true) {
    warnings.push("결정 파일이 깨져 보류한 것으로 친다. 다시 결정하면 고쳐진다.");
  }
  return {
    title: typeof journal.title === "string" && journal.title.trim() !== "" ? journal.title : "(제목 없음)",
    status: statusLabel(journal.status),
    idea: longText(journal.idea),
    source: sourceLabel(journal.source?.kind),
    sourceTitle: typeof journal.source?.title === "string" ? journal.source.title : null,
    link: url === null ? null : { url, allowed: isAllowedLink(url) },
    formula,
    horizon: typeof journal.horizon_days === "number" ? `${journal.horizon_days}거래일 뒤를 본다` : null,
    history: history.length > 0 ? history : ["기록 없음"],
    decisions: decisions.length > 0 ? decisions : ["사람의 결정 없음"],
    tests: tests.length > 0 ? tests : ["아직 시험하지 않음"],
    cost,
    warnings,
    details: [
      ["카드 ID", journal.card_id],
      ["상태의 원래 이름", text(journal.status)],
      ["파일의 상태", text(journal.stored_status)],
      ["분류", text(journal.category)],
      ["근거", text(journal.evidence)],
      ["판정", text(journal.feasibility)],
      ["겹침", text(journal.overlap)],
      ["만든 실행", text(journal.created_by)],
      ["받은 글의 SHA-256", text(journal.raw?.text_sha256)],
      ["받은 글의 자리", text(journal.raw?.file)],
    ],
  };
}

// ---- 에이전트가 한 일(M5-T2): 엔진의 상태 답에 이미 있는 쓴 돈, 이번 주 몫, 실행마다의 수, 그만둔 일 ----

const ACTIVITY_UNKNOWN = "모름";

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface ActivityRun {
  label: string;
  lines: string[];
  broken: boolean;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface GivenUpLine {
  text: string;
  // 살리는 명령. 할 일 ID나 실행기 이름에 쓸 수 없는 글자가 있으면 null(명령을 보이지 않는다).
  command: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface ActivityView {
  // 문제가 있어(그만둔 일, 깨진 살린 기록, 사람이 볼 운용 시도나 계산 창) 처음부터 펴고 붉게 드러낼지.
  attention: boolean;
  title: string;
  money: string[];
  week: string[];
  runs: ActivityRun[];
  givenUp: GivenUpLine[];
  // 그만둔 일이 없을 때의 한 줄("그만둔 일 없음" 또는 옛 엔진의 "그만둔 일: 모름").
  givenUpNote: string | null;
  // 읽지 못해 모르는 것(실행기의 그만둔 일 칸이 깨짐, 살린 기록의 칸이 없거나 깨짐). 주황으로 보인다.
  unknowns: string[];
  alarms: string[];
  // 운용 시도와 강화학습, 시험 계산을 시작하지 못한 날. 옛 엔진이라 칸이 없으면 null(보이지 않는다).
  trade: TradeView | null;
  closed: ClosedView | null;
}

// 살리는 명령에 넣어도 되는 글자(셸이 따로 뜻을 붙이지 않는 것).
const SAFE_ID = /^[A-Za-z0-9._:-]+$/;

const COUNT_LABELS: Record<string, string> = { done: "끝남", failed: "실패", skipped: "건너뜀", given_up: "그만둠" };

function isRecordValue(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function countOf(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
}

function wonText(value: unknown): string {
  if (typeof value !== "string") {
    return ACTIVITY_UNKNOWN;
  }
  const text = formatWon(value);
  return text === "—" ? ACTIVITY_UNKNOWN : text;
}

// 걸린 시간: "42초", "3분 20초", "1시간 5분".
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function durationText(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    return ACTIVITY_UNKNOWN;
  }
  const total = Math.round(value);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  if (hours > 0) {
    return minutes > 0 ? `${hours}시간 ${minutes}분` : `${hours}시간`;
  }
  if (minutes > 0) {
    return seconds > 0 ? `${minutes}분 ${seconds}초` : `${minutes}분`;
  }
  return `${seconds}초`;
}

function countsText(value: unknown): string {
  if (!isRecordValue(value)) {
    return `처리: ${ACTIVITY_UNKNOWN}`;
  }
  const parts: string[] = [];
  let total = 0;
  let other = 0;
  for (const [name, raw] of Object.entries(value)) {
    const count = countOf(raw);
    if (count === null) {
      return `처리: ${ACTIVITY_UNKNOWN}`;
    }
    total += count;
    if (name in COUNT_LABELS) {
      parts.push(`${COUNT_LABELS[name]} ${count}`);
    } else {
      other += count;
    }
  }
  if (other > 0) {
    parts.push(`그 밖 ${other}`);
  }
  return parts.length === 0 ? "처리 0개" : `처리 ${total}개(${parts.join(", ")})`;
}

function callsText(value: unknown): string {
  if (!isRecordValue(value)) {
    return `부른 횟수: ${ACTIVITY_UNKNOWN}`;
  }
  const free = countOf(value.free);
  const paid = countOf(value.paid);
  return `부른 횟수: 무료 ${free === null ? ACTIVITY_UNKNOWN : `${free}번`}, 유료 ${paid === null ? ACTIVITY_UNKNOWN : `${paid}번`}`;
}

function runnerOrder(names: string[]): string[] {
  const known = Object.keys(RUNNER_LABELS).filter((name) => names.includes(name));
  return [...known, ...names.filter((name) => !(name in RUNNER_LABELS)).sort()];
}

function weekLines(week: unknown): string[] {
  if (!isRecordValue(week)) {
    return [`이번 주에 쓴 몫: ${ACTIVITY_UNKNOWN}`];
  }
  const caps = isRecordValue(week.caps) ? week.caps : {};
  const line = (label: string, unit: string, used: unknown, cap: unknown, capLabel = "한 주"): string => {
    const u = countOf(used);
    const c = countOf(cap);
    const usedText = u === null ? ACTIVITY_UNKNOWN : `${u}${unit}`;
    const capText = c === null ? ACTIVITY_UNKNOWN : `${c}${unit}`;
    const full = u !== null && c !== null && u >= c ? " (다 씀, 다음 주까지 쉰다)" : "";
    return `${label} ${usedText} / ${capLabel} ${capText}${full}`;
  };
  const lines = [
    line("새 후보", "개", week.new_candidates, caps.new_candidates),
    line("시험 실행", "번", week.runs, caps.runs),
    line("운용 시도", "번", week.allocations, caps.allocations),
  ];
  if (isRecordValue(week.per_source)) {
    for (const [source, used] of Object.entries(week.per_source).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) {
      lines.push(line(sourceLabel(source), "개", used, caps.per_source, "출처마다"));
    }
  }
  return lines;
}

function runLines(run: NonNullable<NonNullable<AgentStatus["last_runs"]>[string]> | null | undefined): { lines: string[]; broken: boolean } {
  if (run === null || run === undefined) {
    return { lines: ["아직 돈 적 없음"], broken: false };
  }
  if (run.broken === true) {
    return { lines: ["기록을 읽지 못했다"], broken: true };
  }
  if (typeof run.finished_at !== "string") {
    return { lines: ["도는 중이거나 멈춤 — 처리 수는 끝난 뒤에 보인다"], broken: false };
  }
  const lines = [countsText(run.counts), `걸린 시간 ${durationText(run.seconds)}`, callsText(run.calls)];
  const spent = isRecordValue(run.spent) ? run.spent : null;
  lines.push(`이 실행이 끝난 때 오늘 쓴 돈 ${wonText(spent?.day_krw)}`);
  return { lines, broken: false };
}

// 운용 시도 제안이 닫힌 까닭(엔진의 `trade.proposals`의 거절·실패·만료)의 쉬운 이름.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const TRADE_END_REASONS: Record<string, string> = {
  before_training: "강화학습이 아직 닫혀 있음",
  too_long: "시간이 너무 오래 걸림",
  not_a_setting: "쓸 수 없는 설정",
  not_allocation: "제안의 모양이 틀림",
  trade_agent_off: "운용 에이전트가 꺼짐",
  rejected_by_human: "사람이 거절함",
  too_many_pauses: "너무 여러 번 멈춤",
  backlog: "차례가 너무 오래 밀림",
};

// 강화학습이 닫힌 까닭(엔진의 `trade.training.reason`).
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export const TRAINING_REASON_TEXTS: Record<string, string> = {
  trade_agent_off: "운용 에이전트가 꺼져 있다.",
  gate_missing: "앞 단계를 통과했다는 확인 기록이 아직 없다.",
  gate_broken: "앞 단계의 확인 기록 파일이 깨져 읽지 못했다. 사람이 확인한다.",
  layers_not_passed: "예측 모델과 매매 전략이 모두 시험을 통과해야 열린다.",
  table_ids_not_ready: "처음에 돌릴 시험 목록이 아직 준비되지 않았다.",
  resting: "정해 둔 시험을 마치고 다음 분기까지 쉰다.",
};

const TRAINING_NAME = "강화학습(AI가 연습하며 배우는 운용)";

const LAYER_LABELS: Record<string, string> = { passed: "통과", not_passed: "아직 통과하지 못함", unknown: "확인하지 못함" };

// 값이 있는 칸만 고르는 이름표. 물려받은 속성(`constructor` 등)은 보지 않는다.
function ownLabel(labels: Record<string, string>, name: unknown): string | null {
  return typeof name === "string" && Object.hasOwn(labels, name) ? labels[name] : null;
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface TradeView {
  lines: string[];
  // 사람이 볼 것(붉게).
  alarms: string[];
  attention: boolean;
}

// 닫힌 제안의 까닭마다 수. 모양이 틀리면 null.
function endReasons(value: unknown): { total: number; text: string } | null {
  if (!isRecordValue(value)) {
    return null;
  }
  const parts: string[] = [];
  let total = 0;
  let other = 0;
  for (const [reason, raw] of Object.entries(value)) {
    const count = countOf(raw);
    if (count === null) {
      return null;
    }
    total += count;
    const label = ownLabel(TRADE_END_REASONS, reason);
    if (label === null) {
      other += count;
    } else if (count > 0) {
      parts.push(`${label} ${count}개`);
    }
  }
  if (other > 0) {
    parts.push(`그 밖 ${other}개`);
  }
  return { total, text: parts.join(", ") };
}

// 운용 에이전트가 한 일과 강화학습이 닫힌 까닭(엔진의 `trade`). 옛 엔진이라 칸이 없으면 null이다.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function tradeView(value: unknown): TradeView | null {
  if (value === undefined || value === null) {
    return null;
  }
  if (!isRecordValue(value)) {
    return { lines: [`운용 에이전트: ${ACTIVITY_UNKNOWN}`], alarms: [], attention: true };
  }
  const lines: string[] = [];
  const alarms: string[] = [];
  let broken = false;
  if (typeof value.enabled !== "boolean") {
    lines.push(`운용 에이전트: ${ACTIVITY_UNKNOWN}`);
    broken = true;
  } else {
    lines.push(value.enabled ? "운용 에이전트: 켜져 있다" : "운용 에이전트: 꺼져 있다. 운용 시도를 새로 내지 않고, 낸 제안도 돌리지 않는다.");
  }

  const counts = isRecordValue(value.proposals) ? value.proposals : {};
  const total = countOf(counts.total);
  const ends = { refused: endReasons(counts.refused), failed: endReasons(counts.failed), expired: endReasons(counts.expired) };
  const states: Array<[string, number | null]> = [
    ["차례를 기다림", countOf(counts.waiting)],
    ["돌리는 중", countOf(counts.running)],
    ["끝남", countOf(counts.done)],
    ["돌리지 않고 닫음", ends.refused?.total ?? null],
    ["실패", ends.failed?.total ?? null],
    ["오래 밀려 닫힘", ends.expired?.total ?? null],
    ["기록이 깨짐", countOf(counts.broken)],
  ];
  const shown = states.filter(([, count]) => count !== 0).map(([label, count]) => `${label} ${count ?? ACTIVITY_UNKNOWN}`);
  broken = broken || total === null || states.some(([, count]) => count === null);
  if (total === 0 && shown.length === 0) {
    lines.push("운용 시도 제안: 아직 없음");
  } else {
    lines.push(`운용 시도 제안 ${total === null ? ACTIVITY_UNKNOWN : `${total}개`}${shown.length === 0 ? "" : `: ${shown.join(", ")}`}`);
  }
  // 0이면 쓰지 않고, 빠지거나 틀린 값이면 모름으로 쓰고 편다.
  const extra = (raw: unknown, unknownText: string, known: (count: number) => void): void => {
    const count = countOf(raw);
    if (count === null) {
      lines.push(`${unknownText}: ${ACTIVITY_UNKNOWN}`);
      broken = true;
    } else if (count > 0) {
      known(count);
    }
  };
  extra(counts.paused, "돌리던 것 가운데 잠시 멈춘 것", (n) => lines.push(`돌리던 것 가운데 ${n}개는 잠시 멈췄다. 다음 계산 시간에 이어서 한다.`));
  extra(counts.pauses, "돌리다가 잠시 멈춘 횟수", (n) => lines.push(`돌리다가 잠시 멈춘 횟수: 모두 ${n}번`));
  const titles = { refused: "돌리지 않고 닫은 까닭", failed: "실패한 까닭", expired: "오래 밀려 닫힌 까닭" };
  for (const state of ["refused", "failed", "expired"] as const) {
    const end = ends[state];
    if (end !== null && end.total > 0) {
      lines.push(`${titles[state]}: ${end.text}`);
    }
  }
  extra(counts.left_for_person, "사람이 확인할 돌리다 만 운용 시도", (n) =>
    alarms.push(`돌리다 만 운용 시도 ${n}개는 끝났는지 알 수 없어 다시 돌리지 않는다. 실험 기록을 사람이 확인한다.`),
  );
  const brokenMarks = countOf(counts.broken);
  if (brokenMarks !== null && brokenMarks > 0) {
    alarms.push(`처리 기록이 깨진 운용 시도 제안이 ${brokenMarks}개 있다. 돌리지 않고 둔다. 사람이 확인한다.`);
  }

  const training = isRecordValue(value.training) ? value.training : {};
  if (training.open === true) {
    lines.push(`${TRAINING_NAME}: 지금 시작할 수 있다`);
  } else if (training.open === false) {
    const line = `${TRAINING_NAME}: 닫혀 있다. ${ownLabel(TRAINING_REASON_TEXTS, training.reason) ?? "까닭을 알 수 없다."}`;
    (training.reason === "gate_broken" ? alarms : lines).push(line);
  } else {
    lines.push(`${TRAINING_NAME}: ${ACTIVITY_UNKNOWN}`);
    broken = true;
  }
  const [layer1, layer2] = [training.layer1, training.layer2].map((name) => ownLabel(LAYER_LABELS, name));
  broken = broken || layer1 === null || layer2 === null;
  lines.push(`예측 모델(1층): ${layer1 ?? ACTIVITY_UNKNOWN} · 매매 전략(2층): ${layer2 ?? ACTIVITY_UNKNOWN}`);
  return { lines, alarms, attention: broken || alarms.length > 0 };
}

// 제안 실행기가 계산을 시작하지 못한 까닭(엔진의 `closed`). alarm이면 사람이 고쳐야 열린다.
const CLOSED_TEXTS: Record<string, { text: string; alarm: boolean }> = {
  homework_lock_missing: { text: "다른 큰 계산(숙제)과 겹치지 않게 하는 잠금 파일이 없음", alarm: true },
  homework_lock_unusable: { text: "다른 큰 계산(숙제)과 겹치지 않게 하는 잠금 파일을 열 수 없음", alarm: true },
  homework_wanted: { text: "사람이 맡긴 큰 계산(숙제)에 자리를 내줌", alarm: false },
};

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export interface ClosedView {
  lines: Array<{ text: string; alarm: boolean }>;
  attention: boolean;
}

// 지난 7일 동안 시험 계산을 시작하지 못한 날의 요약(엔진의 `closed`). 옛 엔진이라 칸이 없으면 null이다.
// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function closedView(value: unknown): ClosedView | null {
  if (value === undefined || value === null) {
    return null;
  }
  if (!isRecordValue(value)) {
    return { lines: [{ text: ACTIVITY_UNKNOWN, alarm: false }], attention: true };
  }
  if (value.broken === true) {
    return { lines: [{ text: "시험 계산을 시작하지 못한 날의 기록을 읽지 못했다.", alarm: true }], attention: true };
  }
  let broken = false;
  const lines: ClosedView["lines"] = [];
  const others: Array<{ days: number | null; last: string | null }> = [];
  const line = (name: string, days: string, last: string | null): string =>
    `${name}: ${days}${last === null ? "" : `(마지막 ${formatKst(last)})`}`;
  for (const [reason, raw] of Object.entries(value)) {
    const entry = isRecordValue(raw) ? raw : {};
    const days = countOf(entry.days);
    const last = typeof entry.last_at === "string" && !Number.isNaN(Date.parse(entry.last_at)) ? entry.last_at : null;
    broken = broken || days === null;
    if (Object.hasOwn(CLOSED_TEXTS, reason)) {
      const { text, alarm } = CLOSED_TEXTS[reason];
      lines.push({ text: line(text, days === null ? ACTIVITY_UNKNOWN : `${days}일`, last), alarm });
    } else {
      others.push({ days, last });
    }
  }
  if (others.length > 0) {
    // 까닭마다의 날이 겹칠 수 있어 더하지 않는다.
    const known = others.map((item) => item.days).filter((days): days is number => days !== null);
    const days = known.length === 0 ? ACTIVITY_UNKNOWN : `${others.length > 1 ? "적어도 " : ""}${Math.max(...known)}일`;
    const lasts = others.map((item) => item.last).filter((last): last is string => last !== null);
    const latest = lasts.length === 0 ? null : lasts.reduce((a, b) => (Date.parse(a) >= Date.parse(b) ? a : b));
    lines.push({ text: line("그 밖의 까닭", days, latest), alarm: false });
  }
  if (lines.length === 0) {
    return { lines: [{ text: "지난 7일 동안 없음", alarm: false }], attention: false };
  }
  return { lines, attention: broken || lines.some((item) => item.alarm) };
}

// @doc: knowledge/semantic/design/Desktop.md#511-전략-카드-화면
export function activityView(data: AgentStatus): ActivityView {
  const money: string[] = [];
  const spent = data.spent;
  if (spent !== null && spent !== undefined && typeof spent.error === "string") {
    money.push("쓴 돈의 기록을 읽지 못해 모른다.");
  } else {
    money.push(`오늘 ${wonText(spent?.today_krw)} · 이번 달 ${wonText(spent?.month_krw)}`);
    const free = wonText(spent?.free_shadow_today_krw);
    money.push(free === ACTIVITY_UNKNOWN ? `무료 호출을 유료로 셈한 값: ${ACTIVITY_UNKNOWN}` : `무료 호출을 유료로 셈하면 오늘 ${free} 어치(실제로 나간 돈은 아니다)`);
  }
  const lastRuns = data.last_runs ?? {};
  const runs = runnerOrder(Object.keys(lastRuns)).map((name): ActivityRun => {
    const { lines, broken } = runLines(lastRuns[name]);
    return { label: runnerLabel(name), lines, broken };
  });
  const givenUp: GivenUpLine[] = [];
  const unknowns: string[] = [];
  // 엔진이 준 칸이 깨졌는지(옛 엔진이라 칸이 없는 것과 가른다). 깨졌으면 펴서 드러낸다.
  let broken = false;
  let givenUpNote: string | null = null;
  if (!isRecordValue(data.given_up)) {
    givenUpNote = `그만둔 일: ${ACTIVITY_UNKNOWN}`;
    broken = data.given_up !== undefined && data.given_up !== null;
  } else {
    for (const name of runnerOrder(Object.keys(data.given_up))) {
      const items = data.given_up[name];
      if (!isRecordValue(items)) {
        unknowns.push(`${runnerLabel(name)}: 그만둔 일 모름`);
        broken = true;
        continue;
      }
      for (const [itemId, raw] of Object.entries(items).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) {
        const failures = countOf(raw);
        const safe = SAFE_ID.test(name) && SAFE_ID.test(itemId);
        givenUp.push({
          text: `${runnerLabel(name)}: 할 일 하나를 ${failures === null ? "여러" : failures}번 실패해 그만뒀다. 같은 실패에 돈을 더 쓰지 않으려고 다시 고르지 않는다. ${
            safe ? "까닭을 고친 뒤 명령줄에서 살린다." : "할 일의 이름에 쓸 수 없는 글자가 있어 살리는 명령을 보이지 않는다. 명령줄에서 확인한다."
          }`,
          command: safe ? `python -m roboframework.agents revive ${name} '${itemId}'` : null,
        });
      }
    }
    if (givenUp.length === 0 && unknowns.length === 0) {
      givenUpNote = "그만둔 일 없음";
    }
  }
  let alarms: string[] = [];
  if (Array.isArray(data.revived_broken)) {
    alarms = data.revived_broken
      .filter((name): name is string => typeof name === "string")
      .map((name) => `${runnerLabel(name)}: 살린 기록(revived.jsonl)을 읽지 못했다. 그만둔 일을 다시 고를지 알 수 없다.`);
  } else {
    unknowns.push("살린 기록을 읽었는지 모름");
    broken = broken || (data.revived_broken !== undefined && data.revived_broken !== null);
  }
  const trade = tradeView(data.trade);
  const closed = closedView(data.closed);
  const attention = givenUp.length > 0 || alarms.length > 0 || broken || trade?.attention === true || closed?.attention === true;
  return {
    attention,
    title: attention ? "에이전트가 한 일 보기 — 사람이 볼 것이 있다" : "에이전트가 한 일 보기",
    money,
    week: weekLines(data.week),
    runs,
    givenUp,
    givenUpNote,
    unknowns,
    alarms,
    trade,
    closed,
  };
}
