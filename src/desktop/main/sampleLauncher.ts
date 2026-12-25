// 엔진 없이 시작 화면을 보이는 예시 자료다. 명령을 돌리지 않는다(Deploy.md 9.3, 17.3의 모양).
// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기

import type { EngineCheck, EngineStatus, LauncherSource, SetupReport, SetupResult } from "./contract.js";

const REPO = "/home/me/RoboFramework";
const TOKEN_FILE = `${REPO}/private/trading/api/token`;
const SETTINGS = {
  trading_dir: `${REPO}/private/trading`,
  risk_settings: null,
  targets_dir: `${REPO}/private/targets`,
  data_dir: `${REPO}/private/data`,
};

function check(state: string, overrides: Partial<EngineCheck> = {}): EngineCheck {
  return {
    state,
    port: 8731,
    token_file: TOKEN_FILE,
    settings: SETTINGS,
    container: "not_running",
    problems: [],
    warnings: [],
    ...overrides,
  };
}

const RISK_WARNING = "위험 관리 폴더(ROBOFRAMEWORK_RISK_DIR)를 정하지 않았다. 긴급 정지가 듣지 않는다.";

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export const SAMPLE_ENGINE_SCENES = ["ready", "attached", "starting", "mismatch", "bad_settings", "port_in_use", "exited", "spawn_failed", "recheck_mismatch"] as const;

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export type SampleEngineScene = (typeof SAMPLE_ENGINE_SCENES)[number];

function sceneStatus(scene: SampleEngineScene, now: () => Date): EngineStatus {
  const base = { reason: null, recheck: null } as const;
  switch (scene) {
    case "attached":
      return {
        ...base,
        phase: "attached",
        exitCode: 3,
        startedByApp: false,
        check: check("running", { container: "running", settings: { ...SETTINGS, risk_settings: `${REPO}/private/risk/risk.toml` } }),
      };
    case "starting":
      return { ...base, phase: "starting", exitCode: null, startedByApp: true, check: check("ready") };
    case "mismatch":
      return {
        ...base,
        phase: "failed",
        exitCode: 5,
        startedByApp: false,
        check: check("mismatch", {
          container: "running",
          problems: [`매매 컨테이너의 /trading은 /srv/roboframework/trading인데 엔진 API는 ${REPO}/private/trading을 쓴다.`],
        }),
      };
    case "bad_settings":
      return {
        ...base,
        phase: "failed",
        exitCode: 2,
        startedByApp: false,
        check: check("bad_settings", { token_file: null, problems: ["ROBOFRAMEWORK_TRADING_DIR이 비었다."] }),
      };
    case "port_in_use":
      return {
        ...base,
        phase: "failed",
        exitCode: 4,
        startedByApp: false,
        check: check("port_in_use", { problems: ["127.0.0.1:8731을 다른 프로그램이 쓴다."] }),
      };
    case "exited":
      return { ...base, phase: "exited", exitCode: 1, startedByApp: false, check: check("ready") };
    case "spawn_failed":
      return { phase: "failed", exitCode: null, reason: "spawn_failed", startedByApp: false, check: null, recheck: null };
    case "recheck_mismatch":
      return {
        phase: "ready",
        exitCode: null,
        reason: null,
        startedByApp: true,
        check: check("ready", { container: "running" }),
        recheck: {
          exitCode: 5,
          check: check("mismatch", { container: "running", problems: ["매매 컨테이너의 /risk가 엔진 API의 위험 관리 폴더와 다르다."] }),
          at: now().toISOString(),
          reason: null,
        },
      };
    default:
      return { ...base, phase: "ready", exitCode: null, startedByApp: true, check: check("ready", { warnings: [RISK_WARNING] }) };
  }
}

const REPORT: SetupReport = {
  version: 1,
  platform: "ubuntu",
  ready: false,
  restart: "none",
  checks: [
    { id: "os", status: "ok", title: "운영체제", detail: "Ubuntu 24.04", action: "" },
    { id: "uv", status: "ok", title: "uv", detail: "0.9.5", action: "" },
    { id: "engine", status: "ok", title: "엔진", detail: ".venv에 깔려 있음", action: "" },
    { id: "docker", status: "missing", title: "Docker", detail: "설치되지 않음", action: "" },
    {
      id: "data_dir",
      status: "action",
      title: "데이터 폴더",
      detail: "ROBOFRAMEWORK_DATA_DIR이 비었다",
      action: `ROBOFRAMEWORK_DATA_DIR=${REPO}/private/data 를 .env에 적는다. 터미널에서 돌리면 묻고 대신 한다.`,
    },
    {
      id: "electron_sandbox",
      status: "action",
      title: "Electron 격리",
      detail: "AppArmor가 사용자 이름공간을 막는다",
      action: "아래의 관리자 명령을 터미널에서 한다.",
    },
    { id: "env_file", status: "warning", title: "환경 변수 파일", detail: "DART_API_KEY가 없다(공시만 꺼진다)", action: "" },
    { id: "toolkit", status: "skipped", title: "NVIDIA Container Toolkit", detail: "Docker가 없어 건너뜀", action: "" },
    { id: "server_kis", status: "unknown", title: "한국투자증권 서버", detail: "확인하지 못함", action: "" },
  ],
  steps: [
    {
      id: "docker",
      title: "Docker 설치",
      warning: "공식 apt 저장소를 더한다.",
      commands: ["sudo apt-get update", "sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin"],
      needs_admin: true,
    },
  ],
  manual_steps: [
    {
      id: "electron_sandbox",
      title: "Electron 격리 켜기(setuid 도우미)",
      warning: "npm ci로 Electron을 다시 깔면 다시 한다.",
      commands: [
        `sudo chown root:root ${REPO}/node_modules/electron/dist/chrome-sandbox`,
        `sudo chmod 4755 ${REPO}/node_modules/electron/dist/chrome-sandbox`,
      ],
      needs_admin: true,
    },
  ],
  fill: {
    env_file: `${REPO}/.env`,
    create_file: false,
    lines: [
      {
        name: "ROBOFRAMEWORK_DATA_DIR",
        value: `${REPO}/private/data`,
        line: `ROBOFRAMEWORK_DATA_DIR=${REPO}/private/data`,
        now: "비었음",
        make_dir: true,
      },
    ],
  },
};

// @doc: knowledge/semantic/design/Desktop.md#49-엔진-띄우기
export function sampleLauncher(scene: string | null = null, now: () => Date = () => new Date()): LauncherSource {
  const chosen: SampleEngineScene = (SAMPLE_ENGINE_SCENES as readonly string[]).includes(scene ?? "")
    ? (scene as SampleEngineScene)
    : "ready";
  let status = sceneStatus(chosen, now);
  return {
    async engineStatus(): Promise<EngineStatus> {
      return structuredClone(status);
    },
    async startEngine(): Promise<EngineStatus> {
      // 예시 자료는 명령을 돌리지 않는다. 실패한 장면이면 다시 띄운 것처럼 ready로 바꾼다.
      if (status.phase === "failed" || status.phase === "exited") {
        status = sceneStatus("ready", now);
      }
      return structuredClone(status);
    },
    async recheckEngine(): Promise<EngineStatus> {
      // 예시의 다시 확인: 떠 있으면 띄울 때와 같은 결과(기본은 매매 컨테이너가 없어 견주지 못함, attached는 같음), 아니면 떠 있지 않음.
      if (status.phase === "ready" || status.phase === "attached") {
        status = {
          ...status,
          recheck: status.recheck ?? { exitCode: 0, check: { ...(status.check ?? check("running")), state: "running" }, at: now().toISOString(), reason: null },
        };
      } else {
        status = { ...status, recheck: { exitCode: null, check: null, at: now().toISOString(), reason: "not_running" } };
      }
      return structuredClone(status);
    },
    async checkSetup(): Promise<SetupResult> {
      return { report: structuredClone(REPORT), failure: null };
    },
  };
}
