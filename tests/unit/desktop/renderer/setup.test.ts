// 시작 화면과 엔진 알림의 글과 판단을 검사한다. 종료 코드마다, 다시 확인, 항목의 묶음.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { EngineStatus } from "../../../../src/desktop/main/contract";
import {
  checkGroup,
  containerLabel,
  engineView,
  groupChecks,
  recheckLine,
  recheckVerdict,
  restartLine,
  setupFailure,
  setupStatusLabel,
  stopReachLine,
  TELEGRAM_STOP,
} from "../../../../src/desktop/renderer/setup";

function status(overrides: Partial<EngineStatus>): EngineStatus {
  return { phase: "ready", exitCode: null, reason: null, startedByApp: true, check: null, recheck: null, ...overrides };
}

describe("engineView", () => {
  it("떠 있고 알릴 것이 없으면 알림이 없다", () => {
    expect(engineView(status({})).tone).toBe("none");
    expect(engineView(status({ phase: "external" })).tone).toBe("none");
    expect(engineView(status({ check: { warnings: ["긴급 정지가 듣지 않는다"] } }))).toMatchObject({ tone: "warn", warnings: ["긴급 정지가 듣지 않는다"] });
    expect(engineView(status({ phase: "attached", exitCode: 3 }))).toMatchObject({ tone: "info", stopUnreachable: false });
    expect(engineView(status({ phase: "attached" })).title).toContain("앱을 닫아도 끄지 않는다");
    expect(engineView(status({ phase: "starting" })).title).toBe("엔진 API를 띄우는 중이다.");
  });

  it.each([
    [2, "엔진 설정이 틀렸다", "ROBOFRAMEWORK_TRADING_DIR"],
    [4, "포트(8731)", "ss -ltnp"],
    [5, "매매 컨테이너와 다르다", ".env와 셸의 값"],
    [9, "띄우기 전에 끝났다(코드 9)", "engine-api check"],
  ])("종료 코드 %i의 제목과 할 일", (code, title, todo) => {
    const view = engineView(status({ phase: "failed", exitCode: code, check: { problems: ["까닭"] } }));
    expect(view.title).toContain(title);
    expect(view.todo).toContain(todo);
    expect(view.problems).toEqual(["까닭"]);
    expect(view.canRestart).toBe(true);
    expect(view.stopUnreachable).toBe(code === 5);
    expect(view.tone).toBe(code === 5 ? "critical" : "danger");
  });

  it("명령 없음, 토큰 없음, 출력 없음, 도중에 죽음", () => {
    expect(engineView(status({ phase: "failed", reason: "spawn_failed" })).title).toContain("uv를 찾지 못해");
    expect(engineView(status({ phase: "failed", reason: "no_token" })).title).toContain("60초");
    expect(engineView(status({ phase: "failed", reason: "bad_output" })).title).toContain("답을 읽지 못했다");
    const died = engineView(status({ phase: "exited", exitCode: 1 }));
    expect(died.title).toBe("엔진 API가 도중에 멈췄다(코드 1)");
    expect(died.todo).toContain("긴급 정지는 듣지 않는다");
  });

  it("떠 있는데 다시 확인이 5면 크게 알린다", () => {
    const mismatch = status({ recheck: { exitCode: 5, check: { problems: ["/risk가 다르다"] }, at: "x", reason: null } });
    expect(engineView(mismatch)).toMatchObject({ tone: "critical", stopUnreachable: true, problems: ["/risk가 다르다"] });
    expect(stopReachLine(mismatch.recheck)).toEqual({
      tone: "danger",
      text: `정지가 매매에 닿지 않았을 수 있다. 엔진이 쓰는 폴더가 매매 컨테이너와 다르다. ${TELEGRAM_STOP}`,
    });
    expect(recheckLine(mismatch)).toContain("매매 컨테이너와 다르다");
    expect(TELEGRAM_STOP).toContain("/halt");
  });

  it("같다는 0이나 3이고 컨테이너가 running·stopped이고 위험 관리 설정이 있을 때만", () => {
    const settings = { risk_settings: "/risk/risk.toml" };
    for (const code of [0, 3]) {
      for (const container of ["running", "stopped"]) {
        const recheck = { exitCode: code, check: { container, settings }, at: "x", reason: null };
        expect(recheckVerdict(recheck).kind).toBe("same");
        expect(stopReachLine(recheck).tone).toBe("ok");
        expect(recheckLine(status({ recheck }))).toBe("매매 컨테이너와 같은 폴더인지 다시 확인했다: 같다.");
        expect(engineView(status({ recheck })).tone).toBe("none");
      }
    }
  });

  it.each([
    [{ exitCode: null, check: null, reason: "timeout" }, "시간 안에 끝나지 않았다"],
    [{ exitCode: null, check: null, reason: "spawn_failed" }, "띄우지 못했다"],
    [{ exitCode: null, check: null, reason: "not_running" }, "떠 있지 않다"],
    [{ exitCode: null, check: null, reason: "error" }, "앱 안에서 오류"],
    [{ exitCode: 2, check: null, reason: null }, "코드 2"],
    [{ exitCode: 0, check: { container: "not_running", settings: { risk_settings: "/r" } }, reason: null }, "견줄 매매 컨테이너가 없었다"],
    [{ exitCode: 0, check: { container: "no_docker", settings: { risk_settings: "/r" } }, reason: null }, "Docker가 없다"],
    [{ exitCode: 3, check: { container: "running", settings: { risk_settings: null } }, reason: null }, "위험 관리 폴더"],
    [{ exitCode: 0, check: { state: "ready", container: "running", settings: { risk_settings: "/r" } }, reason: null }, "엔진 API가 떠 있지 않다"],
  ] as const)("확인하지 못했거나 견줄 것이 없으면 같다고 하지 않는다 %#", (partial, why) => {
    const recheck = { ...partial, at: "x" } as never;
    expect(recheckVerdict(recheck).kind).toBe("unverified");
    const line = stopReachLine(recheck);
    expect(line.tone).toBe("danger");
    expect(line.text).toContain("정지가 매매에 닿았는지 확인하지 못했다");
    expect(line.text).toContain(why);
    expect(line.text).toContain("/halt");
    expect(recheckLine(status({ recheck }))).toContain("다시 확인하지 못했다");
  });

  it("긴급 정지 뒤 다시 확인이 0이어도 state가 ready면 떠 있는 엔진이 없어 확인하지 못했다", () => {
    const recheck = { exitCode: 0, check: { state: "ready", container: "running", settings: { risk_settings: "/risk/risk.toml" } }, at: "x", reason: null };
    expect(recheckVerdict(recheck)).toEqual({ kind: "unverified", why: "엔진 API가 떠 있지 않다" });
    expect(stopReachLine(recheck)).toEqual({
      tone: "danger",
      text: `정지가 매매에 닿았는지 확인하지 못했다(엔진 API가 떠 있지 않다). ${TELEGRAM_STOP}`,
    });
    expect(recheckLine(status({ recheck }))).not.toContain("같다");
  });

  it("결과가 없어도 같다고 하지 않고, 다시 확인한 경고를 쓴다", () => {
    expect(stopReachLine(null).text).toContain("확인하지 못했다");
    expect(recheckLine(status({}))).toBeNull();
    const view = engineView(
      status({ check: { warnings: ["a"] }, recheck: { exitCode: 0, check: { container: "running", warnings: ["a", "데이터 폴더가 다르다"] }, at: "x", reason: null } }),
    );
    expect(view.warnings).toEqual(["a", "데이터 폴더가 다르다"]);
    expect(containerLabel("stopped")).toContain("멈춰 있다");
  });
});

describe("준비 확인의 글", () => {
  it("상태마다 묶음: 준비됨, 할 일, 확인 필요, 건너뜀, 모름", () => {
    expect(["ok", "missing", "action", "waiting", "warning", "skipped", "weird"].map(checkGroup)).toEqual([
      "ok",
      "todo",
      "todo",
      "todo",
      "warning",
      "skipped",
      "unknown",
    ]);
    expect(setupStatusLabel("missing")).toBe("없음(설치)");
    expect(setupStatusLabel("weird")).toBe("모름");
    const groups = groupChecks([
      { id: "os", status: "ok" },
      { id: "uv", status: "missing" },
      { id: "x", status: "weird" },
      { id: "env_file", status: "warning" },
    ]);
    expect(groups.map((g) => [g.label, g.items.map((i) => i.id)])).toEqual([
      ["할 일", ["uv"]],
      ["확인 필요", ["env_file"]],
      ["모름", ["x"]],
      ["준비됨", ["os"]],
    ]);
  });

  it("다시 로그인·켜기, 실패 글, 매매 컨테이너", () => {
    expect(restartLine("login")).toContain("다시 로그인");
    expect(restartLine("reboot")).toContain("다시 켠");
    expect(restartLine("none")).toBeNull();
    expect(setupFailure("spawn_failed")).toContain("deploy/setup.sh");
    expect(setupFailure("exit_9")).toBe("준비 확인이 실패했다(exit_9).");
    expect(containerLabel("running")).toBe("매매 컨테이너가 돌고 있다");
    expect(containerLabel(null)).toBe("모름");
  });
});
