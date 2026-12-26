"""운용 에이전트의 한 회차(믿는 쪽, LLM 없음)와 S64의 막음: 1층과 2층의 통과 표시를 읽어 지금의 때(켜지기 전,
표, 쉼, 열림)를 정하고, 표시가 없거나 깨졌으면 LLM도 학습도 시작하지 않고 까닭을 남긴다.

표시는 에이전트 폴더 밖, 1·2층 확인 장부의 폴더(TRADE_GATE_DIR_ENV)에 experiments가 쓰고 이 프로세스만 읽는다.
그 변수는 운용 에이전트의 프로세스에 넘기지 않는다. 때는 믿는 자리(표시의 폴더)에만 적고, 에이전트가 읽을 수 있는
`skipped.jsonl`에는 때를 드러내지 않는 까닭만 적는다(18.6의 한계 밖으로 새지 않게).

지금 부르는 회차는 rules_round(명령 `python -m roboframework.agents.trade_round`)다. 학습이 없는 운용 설정만 다루므로
S64의 표시를 읽지도 받지도 않는다(18.13). 표시를 보는 trade_round는 강화학습을 여는 날에 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
"""

import argparse
import contextlib
import datetime as dt
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line, file_lock, read_lines
from roboframework.agents.paths import AgentPaths
from roboframework.agents.rounds import child_problem, note_refusal, round_exit_code, run_folders
from roboframework.agents.settings import AgentSettings

# 1·2층 확인 장부의 폴더(표시의 자리)를 주는 변수. 믿는 회차만 받고 자식에게 넘기지 않는다.
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
TRADE_GATE_DIR_ENV = "ROBOFRAMEWORK_TRADE_GATE_DIR"
# 1층·2층 통과의 표시(experiments의 확인·잠근 시험 명령이 두 층 모두 관문 5까지 합격했을 때 씀).
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
TRADE_GATE_FILE = "trade_gate.json"
# 회차마다 때와 까닭을 적는 믿는 기록(표시의 폴더 안).
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
TRADE_ROUNDS_FILE = "trade_rounds.jsonl"
# 첫 분기의 표를 돌려도 되는가. 운용 시도 ID에 낸 쪽(`table`)이 들기 전(M5-T6 → backtest)에는 거짓이다.
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
TABLE_IDS_READY = False
# 표시의 `checked_at`이 지금보다 이만큼 넘게 앞서면 깨진 것으로 본다.
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
FUTURE_TOLERANCE = dt.timedelta(minutes=5)
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
TRADE_GATE_FORMAT = "roboframework.trade-gate"
# 건너뛴 회차의 기록(`runs/trade/skipped.jsonl`).
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
SKIPPED_FILE = "skipped.jsonl"
# 한 회차가 자식이 끝날 때까지 쥐는 잠금의 이름. 자식의 실행기가 쥐는 `trade`와 다르다.
# @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
TRADE_ROUND_LOCK = "trade-round"
# 때마다 한 주에 LLM을 부르는 수(켜지기 전 1, 열린 뒤 2, 표와 쉼 0).
# @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
WEEKLY_CALLS: Mapping[str, int] = {"rules_only": 1, "table": 0, "rest": 0, "open": 2}
_GATE_MAX_BYTES = 64 * 1024
_KST = dt.timezone(dt.timedelta(hours=9))


class GateProblem(ValueError):
    """표시를 쓸 수 없는 까닭(`gate_missing`, `gate_broken`).

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def child_dirs(environ: Mapping[str, str]) -> tuple[Path, ...]:
    """자식이 쓸 수 있는 폴더: 어느 실행기의 자식에게든 넘기는 폴더 변수(AGENT_ENV의 `_DIR`)와 `TMPDIR`. 절대
    경로만. `HOME`은 넣지 않는다(표시의 폴더가 그 아래에 있는 것은 보통이다).

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    from roboframework.agents.env import AGENT_ENV

    names = sorted({name for names in AGENT_ENV.values() for name in names if name.endswith("_DIR")} | {"TMPDIR"})
    found = []
    for name in names:
        text = environ.get(name, "").strip()
        if text and Path(text).is_absolute():
            found.append(Path(text))
    return tuple(found)


def gate_file(gate_dir: Path | None, agents_root: Path, others: Sequence[Path] = ()) -> Path | None:
    """표시의 자리. 폴더를 주지 않았거나, 폴더나 파일이 심볼릭 링크이거나, 에이전트 폴더나 others(자식이 쓸 수 있는
    폴더, child_dirs)의 어느 것과 겹치면(그 안이거나 그것을 품음) None(없는 것으로 봄).

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    if gate_dir is None or not str(gate_dir).strip() or not gate_dir.is_absolute():
        return None
    path = gate_dir / TRADE_GATE_FILE
    try:
        if any(item.is_symlink() for item in (gate_dir, path)):
            return None
    except OSError:
        pass  # 볼 권한이 없다. 없는 것이 아니므로 read_trade_gate가 깨진 것으로 알린다.
    folder = gate_dir.resolve()
    for other in (agents_root, *others):
        place = other.resolve()
        if folder == place or folder.is_relative_to(place) or place.is_relative_to(folder):
            return None
    return path


def read_trade_gate(path: Path | None, *, now: dt.datetime | None = None) -> tuple[bool, bool]:
    """표시 `{"format": "roboframework.trade-gate", "format_version": 1, "layer1": {"passed", "evidence"}, "layer2":
    {"passed", "evidence"}, "checked_at"}`를 읽어 (1층 통과, 2층 통과)를 준다. 자리가 없거나(gate_file이 None) 파일이
    없거나 링크면 `gate_missing`, 읽을 권한이 없거나 크거나 JSON이 아니거나 칸·판·값이 틀리거나 `checked_at`이 now보다 FUTURE_TOLERANCE
    넘게 앞서면 `gate_broken`의 GateProblem이다(통과로 읽지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    if path is None:
        raise GateProblem("gate_missing")
    try:
        if path.is_symlink():
            raise GateProblem("gate_missing")
        raw = path.read_bytes()
    except FileNotFoundError:
        raise GateProblem("gate_missing") from None
    except OSError:
        raise GateProblem("gate_broken") from None
    try:
        if len(raw) > _GATE_MAX_BYTES:
            raise ValueError("too large")
        gate = json.loads(raw)
        if not isinstance(gate, dict) or set(gate) != {"format", "format_version", "layer1", "layer2", "checked_at"} \
                or gate["format"] != TRADE_GATE_FORMAT or gate["format_version"] != 1:
            raise ValueError("wrong shape")
        checked = dt.datetime.fromisoformat(gate["checked_at"])
        if checked.utcoffset() is None:
            raise ValueError("naive time")
        if now is not None and checked > now + FUTURE_TOLERANCE:
            raise ValueError("from the future")
        passed = []
        for name in ("layer1", "layer2"):
            layer = gate[name]
            if not isinstance(layer, dict) or set(layer) != {"passed", "evidence"} or \
                    not isinstance(layer["passed"], bool) or not isinstance(layer["evidence"], str):
                raise ValueError("wrong layer")
            passed.append(layer["passed"] and bool(layer["evidence"].strip()))
    except (ValueError, TypeError, RecursionError):
        raise GateProblem("gate_broken") from None
    return passed[0], passed[1]


def next_quarter_start(day: dt.date) -> dt.date:
    """day가 든 분기의 다음 분기 첫날.

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    month = (day.month - 1) // 3 * 3 + 4
    return dt.date(day.year + (month > 12), month - 12 if month > 12 else month, 1)


def trade_phase(*, enabled: bool, gate_path: Path | None, table_finished_on: dt.date | None,
                now: dt.datetime) -> tuple[str, str | None]:
    """지금의 때와 건너뛰는 까닭. 꺼졌으면 `("skip", "off")`, 표시가 없거나 깨졌으면 `("skip", "gate_missing" |
    "gate_broken")`(그 폴더를 보거나 쓸 권한이 없는 것도 `gate_broken`). 1층과 2층이 모두 통과하지 않았으면 `rules_only`(학습 없음), 통과했고 표가 끝나지 않았으면
    `table`(LLM 없음), 표가 끝난 다음 분기의 첫날 앞이면 `rest`(LLM 없음), 그 뒤는 `open`이다.

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    if not enabled:
        return "skip", "off"
    try:
        if gate_path is not None and not _writable(gate_path.parent):
            return "skip", "gate_broken"
        layer1, layer2 = read_trade_gate(gate_path, now=now)
    except GateProblem as problem:
        return "skip", problem.code
    if not (layer1 and layer2):
        return "rules_only", None
    if table_finished_on is None:
        return "table", None
    if now.astimezone(_KST).date() < next_quarter_start(table_finished_on):
        return "rest", None
    return "open", None


def _writable(folder: Path) -> bool:
    # 회차마다의 기록(TRADE_ROUNDS_FILE)을 쓸 수 있나. 폴더가 없는 것은 표시가 없는 것이라 여기서 막지 않는다.
    try:
        return not folder.is_dir() or os.access(folder, os.W_OK | os.X_OK)
    except OSError:
        return False


def training_allowed(phase: str) -> bool:
    """강화학습(`grpo`)의 운용 시도를 시작해도 되는 때인가: `open`, 그리고 TABLE_IDS_READY일 때의 `table`뿐이다
    (S64). 지금은 표의 ID가 들지 않아 `table`도 거짓이다.

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    return phase == "open" or (phase == "table" and TABLE_IDS_READY)


def trade_round(paths: AgentPaths, *, enabled: bool, gate_dir: Path | None, table_finished_on: dt.date | None,
                now: dt.datetime, calls_this_week: int, call_agent: Callable[[str], Any],
                others: Sequence[Path] = ()) -> dict[str, Any]:
    """한 회차: trade_phase로 때를 정하고, 그 때의 한 주 LLM 수(WEEKLY_CALLS)가 남았을 때만 call_agent(때)를 부른다
    (보기를 쓰고 에이전트를 띄우는 일, 단계 2·3이 붙임). gate_dir는 TRADE_GATE_DIR_ENV의 값이다. 때와 까닭은 표시의
    폴더의 TRADE_ROUNDS_FILE(믿는 자리)에, 부르지 않은 회차의 까닭은 SKIPPED_FILE에 적는다. SKIPPED_FILE의 까닭은
    `off`, `gate_missing`, `gate_broken`, `weekly_calls`, `not_due`(표가 돌거나 쉬는 때)뿐이고 때는 적지 않는다.
    표시가 없거나 깨졌거나 그 폴더에 쓸 수 없으면(`gate_broken`) LLM도 학습도 시작하지 않는다. others는 자식이 쓸 수 있는 폴더다(child_dirs).

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    path = gate_file(gate_dir, paths.root, others)
    phase, reason = trade_phase(enabled=enabled, gate_path=path, table_finished_on=table_finished_on, now=now)
    if reason is None and calls_this_week >= WEEKLY_CALLS[phase]:
        reason = "weekly_calls" if phase in ("rules_only", "open") else "not_due"
    training = phase != "skip" and training_allowed(phase)
    try:
        if path is not None and path.parent.is_dir():
            append_line(path.parent / TRADE_ROUNDS_FILE, {"at": now.isoformat(), "phase": phase, "reason": reason,
                                                          "training": training})
    except (OSError, AgentFileError):  # 믿는 자리를 보거나 쓸 수 없다. 죽지 않고 건너뛴 회차로 드러낸다.
        phase, reason, training = "skip", "off" if reason == "off" else "gate_broken", False
    if reason is not None:
        append_line(paths.runs_dir("trade") / SKIPPED_FILE, {"at": now.isoformat(), "reason": reason})
        return {"skipped": reason, "phase": phase, "training": training}
    return {"phase": phase, "training": training, "result": call_agent(phase)}


def calls_this_week(paths: AgentPaths, now: dt.datetime) -> int:
    """이번 주(KST 월~일)에 운용 에이전트가 답을 받은 실행의 수. 답을 받지 못한 실행(돈의 한도, 연결의 실패)은 세지
    않아 그 주에 다시 부를 수 있다. 읽을 수 없는 기록은 부른 것으로 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    from roboframework.agents.proposals import week_of

    found = 0
    for file in sorted(paths.runs_dir("trade").glob("*/calls.jsonl")):
        try:
            found += any(line.get("outcome") == "ok" and week_of(dt.datetime.fromisoformat(str(line.get("at"))))
                         == week_of(now) for line in read_lines(file, 4 * 1024 * 1024))
        except (AgentFileError, ValueError):
            found += 1
    return found


def rules_round(paths: AgentPaths, settings: AgentSettings, *, journal_dir: Path, now: dt.datetime,
                child_env: Mapping[str, str],
                spawn: Callable[[Sequence[str], Mapping[str, str]], int] | None = None) -> dict[str, Any]:
    """학습이 없는 운용 설정의 한 회차. 꺼져 있으면 `off`, 앞 회차가 아직 돌면(TRADE_ROUND_LOCK) `busy`, 이번 주에 이미 불렀으면 `weekly_calls`, 고정한 목록을 쓸 수
    없으면 TradeListsError의 code, 남은 몫이 없으면 `no_share`, 보기를 쓰지 못하면 `view_failed: <예외>`, 잠금 파일을 만들지
    못하면 `lock_failed: <예외>`로 쉬고 까닭을 SKIPPED_FILE에 적는다. 부른 자식이 답을 받지 못했으면 그 까닭(child_problem)도
    적고 `problem`에 싣는다. 아니면 새로 쓴 보기의 지문을 넘겨 운용 에이전트를 새 프로세스로 부른다. S64의 표시는 보지
    않는다: 통과했든 아니든 같은 때에 같은 보기로 부른다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    if not settings.trade_agent:  # 잠금 파일도 만들지 않는다.
        return _skip_rules(paths, now, "off")
    with contextlib.ExitStack() as stack:
        try:
            held = stack.enter_context(file_lock(paths.lock_file(TRADE_ROUND_LOCK), wait=False))
        except OSError as error:
            return _skip_rules(paths, now, f"lock_failed: {type(error).__name__}")
        if not held:
            return _skip_rules(paths, now, "busy")
        return _locked_rules_round(paths, settings, journal_dir, now, child_env, spawn or _spawn)


def _skip_rules(paths: AgentPaths, now: dt.datetime, reason: str) -> dict[str, Any]:
    append_line(paths.runs_dir("trade") / SKIPPED_FILE, {"at": now.isoformat(), "reason": reason})
    return {"skipped": reason}


def _locked_rules_round(paths: AgentPaths, settings: AgentSettings, journal_dir: Path, now: dt.datetime,
                        child_env: Mapping[str, str],
                        spawn: Callable[[Sequence[str], Mapping[str, str]], int]) -> dict[str, Any]:
    from roboframework.agents.trade import TRADE_VIEW_NAME, WEEKLY_TRADE_TRIALS
    from roboframework.agents.trade_view import TradeListsError, write_trade_view

    reason, digest = None, ""
    if calls_this_week(paths, now) >= WEEKLY_CALLS["rules_only"]:
        reason = "weekly_calls"
    else:
        try:
            (paths.views_dir / f"{TRADE_VIEW_NAME}.json").unlink(missing_ok=True)
            view, digest = write_trade_view(paths, journal_dir, now=now,
                                            weekly=min(WEEKLY_TRADE_TRIALS, settings.weekly_allocations))
            if not any(view["state"]["remaining"].values()):
                reason = "no_share"
        except TradeListsError as error:
            reason = error.code
        except (AgentFileError, OSError, ValueError, TypeError, KeyError) as error:
            reason = f"view_failed: {type(error).__name__}"
    if reason is not None:
        return _skip_rules(paths, now, reason)
    argv = [sys.executable, "-m", "roboframework.agents.trade", "--view-sha256", digest]
    before = run_folders(paths, "trade")
    code = spawn(argv, child_env)
    problem = child_problem(paths, "trade", before, code)
    if problem is None:
        return {"view_sha256": digest, "exit_code": code}
    _skip_rules(paths, now, problem)
    return {"view_sha256": digest, "exit_code": code, "problem": problem}


def _spawn(argv: Sequence[str], env: Mapping[str, str]) -> int:
    return subprocess.run(list(argv), env=dict(env), check=False).returncode


def check_rules_round(paths: AgentPaths, settings: AgentSettings, *, journal_dir: Path,
                      now: dt.datetime) -> dict[str, Any]:
    """사람이 켜기 앞에 보는 점검. 아무것도 쓰지 않고 LLM을 부르지 않는다. 목록을 쓸 수 있으면 `ready`가 참이고
    포트폴리오의 이름과 이번 분기에 빌릴 수 있는 예측의 시도 번호를, 아니면 까닭을 준다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    from roboframework.agents.trade_view import TradeListsError, build_trade_view

    try:
        view = build_trade_view(paths, journal_dir, now=now, weekly=settings.weekly_allocations)
    except TradeListsError as error:
        return {"trade_agent": settings.trade_agent, "ready": False, "reason": error.code}
    return {"trade_agent": settings.trade_agent, "ready": True,
            "portfolios": [item["name"] for item in view["portfolios"]],
            "predictions": [item["number"] for item in view["predictions"]], "trials": len(view["trials"])}


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄 `python -m roboframework.agents.trade_round`. 시도 기록 `ROBOFRAMEWORK_JOURNAL_DIR`을 읽어 rules_round를
    돈다. S64 표시의 폴더와 확인 장부의 이름 폴더는 읽지 않고 자식에게도 넘기지 않는다. 꺼져 있으면 에이전트의 키
    보관소도 보지 않고 까닭만 적는다. 결과를 JSON으로 찍고 0(건너뜀 포함), 거절이면 2, 자식이 실패하면 그 종료 코드.
    `--check`면 check_rules_round만 찍고, 준비되었으면 0, 아니면 1이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.trade_round")
    parser.add_argument("--check", action="store_true", help="show whether a round could run; writes nothing")
    options = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    from roboframework.agents.env import child_environment, refuse_forbidden
    from roboframework.agents.paths import agents_root, prepare_folders
    from roboframework.agents.settings import load_settings

    now = dt.datetime.now(dt.UTC)
    paths = None  # 켜진 회차일 때만 채운다(거절의 까닭을 남길 자리).
    try:
        refuse_forbidden(env)
        journal = env.get("ROBOFRAMEWORK_JOURNAL_DIR", "").strip()
        if not journal or not os.path.isabs(journal):
            raise AgentRefused("ROBOFRAMEWORK_JOURNAL_DIR must be an absolute path")
        root = AgentPaths(agents_root(env))
        settings = load_settings(root.settings_file)
        if options.check:
            shown = check_rules_round(root, settings, journal_dir=Path(journal), now=now)
            print(json.dumps(shown, ensure_ascii=False))
            return 0 if shown["ready"] else 1
        paths = root if settings.trade_agent else None
        child = child_environment("trade", env) if settings.trade_agent else {}
        prepare_folders(root)
        result = rules_round(root, settings, journal_dir=Path(journal), now=now, child_env=child)
    except (AgentRefused, AgentFileError, OSError, ValueError) as error:
        note_refusal(paths, "trade", now, error)
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return round_exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
