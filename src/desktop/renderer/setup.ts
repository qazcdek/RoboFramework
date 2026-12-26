// 시작 화면과 엔진 알림의 글과 판단. 사람이 할 명령은 보이고 복사하게만 한다.
// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면

import type { EngineRecheck, EngineStatus, SetupCheckItem } from "../main/contract";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export const TELEGRAM_STOP =
  "텔레그램 봇에 /halt <까닭>을 보내 멈춘다. 봇이 없으면 매매 서비스 쪽에서 python -m roboframework.risk halt를 돌리거나 증권사 앱에서 멈춘다.";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export const FILL_COMMAND = "bash deploy/setup.sh";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export const INSTALL_COMMAND = "bash deploy/setup.sh install";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export const STOP_ATTACHED_FIND = "pgrep -af 'roboframework.api --host 127.0.0.1'";

// 붙은 엔진을 끄는 방법: 먼저 번호를 찾아 눈으로 확인하고, 그 번호에만 SIGTERM을 보낸다(이름으로 한꺼번에 끄지 않는다).
// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export const STOP_ATTACHED_COMMAND = `${STOP_ATTACHED_FIND}\nkill -TERM <번호>`;

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function engineCheckCommand(): string {
  return "uv run --extra api python -m roboframework.services engine-api check";
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export type EngineTone = "none" | "info" | "warn" | "danger" | "critical";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export interface EngineView {
  tone: EngineTone;
  title: string | null;
  todo: string | null;
  problems: string[];
  warnings: string[];
  // 화면의 긴급 정지가 매매 서비스에 닿지 않을 때 참. 크게 알리고 텔레그램 정지를 적는다.
  stopUnreachable: boolean;
  // 다시 띄우기 단추를 둘지.
  canRestart: boolean;
}

const SETTING_LABELS: Record<string, string> = {
  risk_settings: "위험 관리 설정 파일",
  trading_dir: "매매 기록 폴더",
  targets_dir: "목표 파일 폴더",
  data_dir: "시세 저장소 폴더",
};

const SETTING_EFFECTS: Record<string, string> = {
  risk_settings: "위험 관리 설정 파일을 찾지 못했다(.env의 ROBOFRAMEWORK_RISK_DIR에 그 파일이 든 폴더를 적는다). 이대로는 앱의 긴급 정지가 걸리지 않고 계좌 화면이 '정지 여부 모름'으로 보인다.",
  trading_dir: "매매 기록 폴더가 정해지지 않았다. 계좌, 주문, 자동 투자 스위치를 볼 수 없다.",
  targets_dir: "목표 파일 폴더가 정해지지 않았다. 오늘의 목표 비중을 볼 수 없다.",
  data_dir: "시세 저장소 폴더가 정해지지 않았다. 최근가와 체결 견줌을 볼 수 없다.",
};

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export const SETTING_FIX =
  "저장소 맨 위의 설정 파일 .env에 그 폴더를 적고(매매 컨테이너와 같은 값) 앱을 다시 켠다. .env가 없으면 터미널에서 bash deploy/setup.sh를 돌려 만든다.";

// 시작 화면의 설정 이름: 쉬운 이름과 원래 이름.
// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function settingLabel(name: string): string {
  const label = SETTING_LABELS[name];
  return label === undefined ? name : `${label} (${name})`;
}

// 엔진이 비었다고 한 설정마다 무엇이 안 되는지와 고치는 곳(변수 이름만 쓰지 않는다).
// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function settingNotes(settings: Record<string, string | null> | null | undefined): string[] {
  const empty = Object.entries(settings ?? {}).filter(([, value]) => value === null || value === "");
  if (empty.length === 0) {
    return [];
  }
  return [...empty.map(([name]) => SETTING_EFFECTS[name] ?? `엔진의 설정 ${name}이 비었다.`), SETTING_FIX];
}

const RECHECK_LINE = "띄운 뒤 다시 확인해 보니 엔진이 쓰는 폴더가 매매 컨테이너와 다르다. 화면의 긴급 정지가 매매 서비스에 닿지 않을 수 있다.";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function engineView(status: EngineStatus): EngineView {
  const problems = status.check?.problems ?? [];
  // 띄울 때의 경고와 다시 확인한 경고를 함께 쓴다(같은 글은 한 번).
  // 빈 설정의 쉬운 글을 엔진의 경고 앞에 둔다.
  const warnings = [
    ...new Set([
      ...settingNotes(status.recheck?.check?.settings ?? status.check?.settings),
      ...(status.check?.warnings ?? []),
      ...(status.recheck?.check?.warnings ?? []),
    ]),
  ];
  const view = (tone: EngineTone, title: string | null, todo: string | null, extra: Partial<EngineView> = {}): EngineView => ({
    tone,
    title,
    todo,
    problems,
    warnings,
    stopUnreachable: false,
    canRestart: false,
    ...extra,
  });
  const running = status.phase === "ready" || status.phase === "attached" || status.phase === "external";
  if (running && status.recheck?.exitCode === 5) {
    // 띄울 때는 같았지만 그 뒤 매매 컨테이너나 .env가 바뀌었다.
    return view("critical", "엔진이 쓰는 폴더가 매매 컨테이너와 달라졌다", ".env와 매매 컨테이너를 맞추고 엔진 API를 다시 띄운다(앱을 다시 켠다).", {
      problems: status.recheck.check?.problems ?? [],
      warnings,
      stopUnreachable: true,
    });
  }
  switch (status.phase) {
    case "ready":
    case "external":
      return warnings.length > 0 ? view("warn", "엔진 API가 떠 있다. 알릴 것이 있다", null) : view("none", null, null);
    case "attached":
      return view(warnings.length > 0 ? "warn" : "info", "이미 떠 있던 엔진 API에 붙었다. 앱을 닫아도 끄지 않는다.", null);
    case "starting":
      return view("info", "엔진 API를 띄우는 중이다.", null);
    case "exited":
      return view(
        "danger",
        `엔진 API가 도중에 멈췄다${status.exitCode === null ? "" : `(코드 ${status.exitCode})`}`,
        "다시 띄운다. 그동안 화면의 긴급 정지는 듣지 않는다.",
        { canRestart: true },
      );
    default:
      break;
  }
  if (status.reason === "spawn_failed") {
    return view("danger", "uv를 찾지 못해 엔진을 띄우지 못했다", "시작 화면의 준비 확인을 따라 uv를 깔고 앱을 다시 켠다.", { canRestart: true });
  }
  if (status.reason === "no_token") {
    return view("danger", "엔진 API가 60초 안에 뜨지 않았다", `다시 띄운다. 되풀이되면 저장소 루트의 터미널에서 ${engineCheckCommand()}을 돌려 본다.`, {
      canRestart: true,
    });
  }
  if (status.reason === "bad_output") {
    return view("danger", "엔진 API의 답을 읽지 못했다", `다시 띄운다. 되풀이되면 저장소 루트의 터미널에서 ${engineCheckCommand()}을 돌려 본다.`, {
      canRestart: true,
    });
  }
  switch (status.exitCode) {
    case 2:
      return view(
        "danger",
        "엔진 설정이 틀렸다",
        ".env의 ROBOFRAMEWORK_TRADING_DIR이 있는 폴더의 절대 경로인지 본다. 시작 화면의 준비 확인을 본다.",
        { canRestart: true },
      );
    case 4:
      return view(
        "danger",
        "엔진 API의 포트(8731)를 다른 프로그램이 쓴다",
        "그 프로그램을 끄고 다시 띄운다. 터미널에서 ss -ltnp 'sport = :8731'로 찾는다.",
        { canRestart: true },
      );
    case 5:
      return view(
        "critical",
        "엔진이 쓸 폴더가 매매 컨테이너와 다르다(또는 견줄 수 없다)",
        ".env와 셸의 값, 매매 컨테이너를 띄운 .env를 맞추고 다시 띄운다.",
        { stopUnreachable: true, canRestart: true },
      );
    default:
      return view(
        "danger",
        `엔진 API가 띄우기 전에 끝났다${status.exitCode === null ? "" : `(코드 ${status.exitCode})`}`,
        `저장소 루트의 터미널에서 ${engineCheckCommand()}을 돌려 본다.`,
        { canRestart: true },
      );
  }
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export interface RecheckVerdict {
  // same: 견주어 같음. different: 다름(5). unverified: 확인하지 못했거나 견줄 것이 없었음.
  kind: "same" | "different" | "unverified";
  why: string;
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function recheckVerdict(recheck: EngineRecheck | null | undefined): RecheckVerdict {
  // "같다"는 종료 코드 0이나 3이고, 매매 컨테이너가 돌거나 멈춰 있어 실제로 견주었고, 위험 관리 설정이 있을 때만이다.
  if (recheck === null || recheck === undefined) {
    return { kind: "unverified", why: "다시 확인한 결과가 없다" };
  }
  if (recheck.exitCode === 5) {
    return { kind: "different", why: "엔진이 쓰는 폴더가 매매 컨테이너와 다르다" };
  }
  if (recheck.reason === "timeout") {
    return { kind: "unverified", why: "확인이 시간 안에 끝나지 않았다" };
  }
  if (recheck.reason === "not_running") {
    return { kind: "unverified", why: "엔진 API가 떠 있지 않다" };
  }
  if (recheck.reason === "error") {
    return { kind: "unverified", why: "확인하다가 앱 안에서 오류가 났다" };
  }
  if (recheck.reason === "spawn_failed") {
    return { kind: "unverified", why: "확인 명령을 띄우지 못했다" };
  }
  if (recheck.exitCode !== 0 && recheck.exitCode !== 3) {
    return { kind: "unverified", why: `확인이 실패했다(코드 ${recheck.exitCode ?? "모름"})` };
  }
  if (recheck.check?.state === "ready") {
    // 종료 코드 0이어도 state가 ready면 떠 있는 엔진이 없다는 뜻이라 정지를 받을 엔진이 없다.
    return { kind: "unverified", why: "엔진 API가 떠 있지 않다" };
  }
  const container = recheck.check?.container ?? null;
  if (container !== "running" && container !== "stopped") {
    return { kind: "unverified", why: `견줄 매매 컨테이너가 없었다(${containerLabel(container)})` };
  }
  const risk = recheck.check?.settings?.risk_settings;
  if (typeof risk !== "string" || risk === "") {
    return { kind: "unverified", why: "위험 관리 폴더를 정하지 않아 긴급 정지 파일이 없다" };
  }
  return { kind: "same", why: "매매 컨테이너와 같은 폴더다" };
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export const STOP_CHECKING = "정지가 매매에 닿았는지 확인하는 중이다.";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function stopReachLine(recheck: EngineRecheck | null | undefined): { tone: "ok" | "danger"; text: string } {
  // 긴급 정지를 보낸 뒤 다시 확인한 결과. 확인하지 못한 것을 "같다"나 말 없음으로 두지 않는다.
  const verdict = recheckVerdict(recheck);
  if (verdict.kind === "different") {
    return { tone: "danger", text: `정지가 매매에 닿지 않았을 수 있다. ${verdict.why}. ${TELEGRAM_STOP}` };
  }
  if (verdict.kind === "unverified") {
    return { tone: "danger", text: `정지가 매매에 닿았는지 확인하지 못했다(${verdict.why}). ${TELEGRAM_STOP}` };
  }
  return { tone: "ok", text: "엔진이 매매 컨테이너와 같은 폴더를 쓴다고 다시 확인했다." };
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function recheckLine(status: EngineStatus): string | null {
  const recheck = status.recheck;
  if (recheck === null) {
    return null;
  }
  const verdict = recheckVerdict(recheck);
  if (verdict.kind === "different") {
    return RECHECK_LINE;
  }
  if (verdict.kind === "same") {
    return "매매 컨테이너와 같은 폴더인지 다시 확인했다: 같다.";
  }
  return `매매 컨테이너와 같은 폴더인지 다시 확인하지 못했다: ${verdict.why}.`;
}

const CONTAINER: Record<string, string> = {
  running: "매매 컨테이너가 돌고 있다",
  stopped: "매매 컨테이너가 멈춰 있다(만들어져 있어 폴더를 견주었다)",
  not_running: "매매 컨테이너가 돌지 않는다",
  no_docker: "Docker가 없다(매매 컨테이너가 돌 수 없다)",
  daemon_off: "Docker가 꺼져 있다",
  unreachable: "매매 컨테이너와 견주지 못했다",
};

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function containerLabel(container: string | null | undefined): string {
  return container ? (CONTAINER[container] ?? container) : "모름";
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export type CheckGroup = "todo" | "warning" | "ok" | "skipped" | "unknown";

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function checkGroup(status: string): CheckGroup {
  if (status === "missing" || status === "action" || status === "waiting") {
    return "todo";
  }
  if (status === "warning") {
    return "warning";
  }
  if (status === "ok") {
    return "ok";
  }
  if (status === "skipped") {
    return "skipped";
  }
  return "unknown";
}

const GROUP_LABELS: Record<CheckGroup, string> = {
  todo: "할 일",
  warning: "확인 필요",
  ok: "준비됨",
  skipped: "건너뜀",
  unknown: "모름",
};

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function groupLabel(group: CheckGroup): string {
  return GROUP_LABELS[group];
}

const STATUS_LABELS: Record<string, string> = {
  ok: "준비됨",
  missing: "없음(설치)",
  action: "할 일",
  waiting: "다시 로그인·켜기",
  warning: "경고",
  skipped: "건너뜀",
};

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function setupStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? "모름";
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function groupChecks(checks: SetupCheckItem[]): Array<{ group: CheckGroup; label: string; items: SetupCheckItem[] }> {
  const order: CheckGroup[] = ["todo", "warning", "unknown", "ok", "skipped"];
  return order
    .map((group) => ({ group, label: groupLabel(group), items: checks.filter((item) => checkGroup(item.status) === group) }))
    .filter((entry) => entry.items.length > 0);
}

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function restartLine(restart: string | undefined): string | null {
  if (restart === "login") {
    return "다시 로그인해야 끝나는 것이 있다(docker 그룹). 로그아웃했다가 다시 들어온 뒤 다시 확인한다.";
  }
  if (restart === "reboot") {
    return "드라이버를 깔고 아직 다시 켜지 않았다. 컴퓨터를 다시 켠 뒤 다시 확인한다.";
  }
  return null;
}

const SETUP_FAILURES: Record<string, string> = {
  spawn_failed: "준비 확인을 돌리지 못했다. bash나 저장소의 deploy/setup.sh를 찾지 못했다.",
  timeout: "준비 확인이 제한 시간(3분) 안에 끝나지 않았다. 네트워크를 보고 다시 확인한다.",
  bad_output: "준비 확인의 출력을 읽지 못했다.",
  exit_2: "준비 확인 명령이 틀렸다(종료 코드 2).",
  bad_response: "준비 확인을 읽다가 앱 안에서 오류가 났다.",
};

// @doc: knowledge/semantic/design/Desktop.md#58-시작-화면
export function setupFailure(code: string): string {
  return SETUP_FAILURES[code] ?? `준비 확인이 실패했다(${code}).`;
}
