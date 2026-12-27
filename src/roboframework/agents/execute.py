"""제안 실행기(3.4, 16.5): 제안을 계산 창 안에서 하나씩 지금의 `experiments` 명령을 자식으로 불러 돌린다.

LLM이 없는 믿는 코드다. 부르는 명령과 인자는 코드가 정하고(제안은 파일의 내용만 정함), 홀드아웃·확인 구간·
`--early-start`·GPU를 넘길 길이 없다. 같은 시도를 두 번 돌리지 않으려고 이유 글에 제안의 지문을 넣고, 다시 할 때
기록에서 그 지문을 먼저 찾는다. 자식은 `nice`로 낮추고 메모리의 합을 보며, 실행 잠금을 물려받는다.

    python -m roboframework.agents.execute

@doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
"""

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from roboframework.agents.allocation_run import (
    EXIT_PAUSED,
    EXIT_REFUSED,
    GATE_BROKEN,
    AllocationGuard,
    allocation_command,
    allocation_fits,
    allocation_parts,
    allocation_result,
    close_refused,
    is_training,
    resume_refusal,
)
from roboframework.agents.backlog import (
    ScreeningCandidate,
    formula_symbols,
    screening_order,
)
from roboframework.agents.cards import EVIDENCE_LEVELS, CardStore
from roboframework.agents.collect import formula_key, known_from_screenings
from roboframework.agents.convert import sync_cards
from roboframework.agents.env import tool_check_environment
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line, read_json, read_lines, write_json
from roboframework.agents.formula_check import check_formula
from roboframework.agents.model_view import GATE1_FILE, save_visible_correlations
from roboframework.agents.paths import AgentPaths, check_folders
from roboframework.agents.proposals import (
    ExecuteOutcome,
    PendingProposal,
    MarkState,
    Proposal,
    ProposalFailed,
    ProposalKind,
    ProposalLeftForPerson,
    ProposalUnfilled,
    ProposalPaused,
    ProposalQueue,
    ProposalRefused,
    ProposalRunner,
    was_left,
)
from roboframework.agents.confirm_advice import keep_advice
from roboframework.agents.schedule import (
    HOMEWORK_LOCK_NAME,
    HOMEWORK_WANTED_NAME,
    RETRAIN_WANTED_NAME,
    Window,
    compute_window,
    fits,
    homework_wanted,
)
from roboframework.agents.scores import keep_scores, note_cpu
from roboframework.agents.settings import AgentSettings
from roboframework.agents.tool_night import TOOL_COLUMNS_FOLDER, ToolNight, find_tool_parts
from roboframework.agents.view import clean_value

# 자식(실험 명령과 그 아래 프로세스들)의 메모리 합의 상한. 31GB 기계에서 하루 매매·수집 컨테이너와 데스크톱의 몫
# (약 6GB)과 여유(약 5GB)를 빼고 정했다. 넘으면 자식의 무리 전체를 끝낸다.
# @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
MEMORY_LIMIT_BYTES = 20 * 1024**3
# 자식의 우선순위(`nice`). 매매·수집이 먼저다.
# @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
NICE = 10
# 창이 끝난 뒤에도 돌고 있으면 이만큼 더 기다린 뒤 끝낸다(끝날 어림이 빗나간 것).
# @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
OVERRUN_SECONDS = 30 * 60
# 자식에 늘 넘기는 변수: GPU를 쓰지 않는다.
# @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
CHILD_FIXED_ENV: Mapping[str, str] = {"ROBOFRAMEWORK_DEVICE": "cpu", "CUDA_VISIBLE_DEVICES": ""}
# 처리 표시의 결과에 옮기는 칸(넣는 목록). 홀드아웃·확인의 칸은 없다. LLM에게 다시 보내는 칸은 없다(16.5).
# @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
SCREENING_RESULT_FIELDS = ("kind", "screening", "status", "quarter", "candidate", "power_t", "adjusted_t",
                           "strong", "pool", "explored", "promising", "tested_count", "summary")
# @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
EXPERIMENT_RESULT_FIELDS = ("kind", "attempt", "status", "quarter", "experiment_id", "adjusted_sharpe", "summary")
_TAG = re.compile(r"\[agent-proposal ([0-9a-f]{16})\]")
_NUMBER = re.compile(r"[0-9]{6}")
_RECORD_MAX_BYTES = 64 * 1024 * 1024
_POLL_SECONDS = 2.0
# 코드 툴 때문에 이번에 넘어간 까닭(19.8.1). 바퀴마다 다시 보므로 한 번만 적는다.
# @doc: knowledge/semantic/design/EngineAgents.md#1981-새-툴의-저녁과-밤
TOOL_SKIPS = ("window_end", "sandbox_unavailable", "tool_needs_check", "tool_failed_tonight", "code_tools_off",
              "broken_column")
# 숙제 때문에 창을 열지 못한 까닭(`homework_lock_missing`, `homework_lock_unusable`, `homework_wanted`)을 적는 파일
# (`runs/execute/` 안, 시각과 까닭만). 숙제가 쥐고 있는 것(`homework_busy`)은 보통이라 적지 않는다.
# @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
CLOSED_FILE = "closed.jsonl"
_OUTPUT_MAX_BYTES = 4 * 1024 * 1024
_SCRATCH = "scratch"
# 실험 제안을 돌리는 에이전트의 차례(17.6: 변환의 실험이 먼저).
# @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
EXPERIMENT_AGENT_ORDER = ("convert", "model", "random", "trade")
# 하나씩 번갈아 도는 두 팔(next_arm).
# @doc: knowledge/semantic/design/EngineEvolution.md#43-두-팔의-차례
ARMS = ("model", "random")
_SCORED_PROPOSERS = tuple(f"agent.{arm}" for arm in ARMS)
# 휴장일의 남는 시간에 `bases` 상위 다섯에 하는 일(17.6). 시도로 세지 않고 순위와 `bases`를 바꾸지 않는다.
# @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
HOLIDAY_JOBS = ("fill_seeds", "yearly_m", "cscv")
# 휴장일의 일을 한 날마다 적는 파일(`runs/execute/holiday_done.jsonl`). 같은 날 같은 일을 다시 하지 않는다.
# @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
HOLIDAY_DONE_FILE = "holiday_done.jsonl"
_HOLIDAY_BASES = 5
_KST = dt.timezone(dt.timedelta(hours=9))


# 창마다 처음 한 번 통계량 상관을 채우고 거른 사본을 둔 기록(`runs/execute/correlations.jsonl`: 창의 시작, 상태).
# @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
CORRELATIONS_FILE = "correlations.jsonl"


class Terminated(BaseException):
    """실행기가 SIGTERM을 받았다. 자식의 세션을 끝내고 잠금을 풀며 물러난다. 제안 하나의 실패로 삼켜지지 않게
    `BaseException`이다(그 제안은 started로 남아 다음에 기록에서 지문을 먼저 찾는다).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """


@dataclass(frozen=True)
class ExecutePlaces:
    """제안 실행기가 쓰는 자리: 시세, 시도 기록, 검사 기록, 연구 설정 파일(모두 절대 경로).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """

    data_dir: Path
    journal_dir: Path
    screening_dir: Path
    settings_file: Path
    trade_gate_dir: Path | None = None
    child_dirs: tuple[Path, ...] = ()

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "ExecutePlaces":
        """2.2의 변수에서. 없거나 상대 경로면 AgentRefused. 운용 시도의 S64 표시 폴더(`ROBOFRAMEWORK_TRADE_GATE_DIR`,
        절대 경로일 때만)와 자식이 쓸 수 있는 폴더(child_dirs)도 읽는다(18.11)."""
        from roboframework.agents.trade_round import TRADE_GATE_DIR_ENV, child_dirs

        values: dict[str, Any] = {}
        for name, variable in (("data_dir", "ROBOFRAMEWORK_DATA_DIR"), ("journal_dir", "ROBOFRAMEWORK_JOURNAL_DIR"),
                               ("screening_dir", "ROBOFRAMEWORK_SCREENING_DIR"),
                               ("settings_file", "ROBOFRAMEWORK_RESEARCH_SETTINGS")):
            text = environ.get(variable, "").strip()
            if not text or not Path(text).is_absolute():
                raise AgentRefused(f"{variable} must be an absolute path")
            values[name] = Path(text)
        gate = environ.get(TRADE_GATE_DIR_ENV, "").strip()
        values["trade_gate_dir"] = Path(gate) if gate and Path(gate).is_absolute() else None
        values["child_dirs"] = child_dirs(environ)
        return cls(**values)

    @property
    def tool_columns_dir(self) -> Path:
        """코드 툴의 열 파일의 폴더(`<기록 폴더>/../tool_columns`, 19.7)."""
        return self.journal_dir.parent / TOOL_COLUMNS_FOLDER

    @property
    def homework_lock(self) -> Path:
        """숙제의 계산 잠금(`<기록 폴더>/../homework/compute.lock`, 16.6)."""
        return self.journal_dir.parent / "homework" / HOMEWORK_LOCK_NAME

    @property
    def homework_wanted(self) -> Path:
        """사람이 건 숙제가 기다린다는 표시(`<기록 폴더>/../homework/compute.wanted`, 16.6)."""
        return self.journal_dir.parent / "homework" / HOMEWORK_WANTED_NAME

    @property
    def retrain_wanted(self) -> Path:
        """믿는 다른 계산이 잠금을 기다린다는 표시(`<기록 폴더>/../retrain/retrain.wanted`, 16.6)."""
        return self.journal_dir.parent / "retrain" / RETRAIN_WANTED_NAME


@dataclass(frozen=True)
class ChildResult:
    """자식 하나의 끝: 종료 코드, 끊었으면 그 까닭(`memory`, `overrun`, `stopped`), 가장 컸던 메모리 합, 표준 출력(앞
    `_OUTPUT_MAX_BYTES`까지. 이미 성공한 같은 시도를 찾는 데만 씀), 자식과 그 아래에서 거둔 프로세스가 쓴 CPU 시간(모르면
    None. 끊겨 거두지 못한 일꾼의 것은 들지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """

    returncode: int | None
    killed: str | None = None
    peak_bytes: int = 0
    output: str = ""
    cpu_seconds: float | None = None


ChildRunner = Callable[[Sequence[str], Mapping[str, str], Sequence[int], dt.datetime], ChildResult]


def proposal_tag(proposal: Proposal) -> str:
    """제안의 지문: 제안 파일의 내용(키 순서를 맞춘 JSON)의 SHA-256 앞 16자.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    text = json.dumps(proposal.to_record(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def reason_for(proposal: Proposal) -> str:
    """시도 기록에 남길 이유: 제안의 이유와 `[agent-proposal <지문>]`.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    return f"{proposal.reason} [agent-proposal {proposal_tag(proposal)}]"


def find_attempt(folder: Path, tag: str) -> tuple[int, str] | None:
    """기록 폴더(`<번호>/proposal.json`의 `reason`)에서 그 지문의 시도를 찾는다. (번호, 상태). 상태는 result.json의
    `status`(`succeeded`, `failed`)이거나 결과가 없으면 `unfinished`다. 실험 모듈을 가져오지 않고 파일만 읽는다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    if not folder.is_dir():
        return None
    for entry in sorted(folder.iterdir(), reverse=True):
        if not _NUMBER.fullmatch(entry.name):
            continue
        try:
            proposal = read_json(entry / "proposal.json", _RECORD_MAX_BYTES)
        except AgentFileError:
            continue
        match = _TAG.search(str((proposal or {}).get("reason", "")))
        if match is None or match.group(1) != tag:
            continue
        try:
            result = read_json(entry / "result.json", _RECORD_MAX_BYTES)
        except AgentFileError:
            result = None
        status = str(result.get("status")) if isinstance(result, dict) else "unfinished"
        return int(entry.name), status
    return None


def screening_result(folder: Path, number: int, proposal: Proposal) -> dict[str, Any]:
    """검사 기록 하나에서 허락한 칸만(SCREENING_RESULT_FIELDS): 번호, 상태, 분기, 이 제안의 알파의 열 이름, 예측력과
    기본 지표를 뺀 예측력의 t값, 강한 알파인지, 약한 알파 풀에 들었는지, 탐색으로 골랐는지(검사의 처음 판정),
    그 셋의 하나라도 참인지(`promising`), 판정한 때의 M.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    entry = folder / f"{number:06d}"
    record = read_json(entry / "proposal.json", _RECORD_MAX_BYTES) or {}
    result = read_json(entry / "result.json", _RECORD_MAX_BYTES) or {}
    explorations = read_json(entry / "explorations.json", _RECORD_MAX_BYTES)
    if not isinstance(explorations, dict) or not explorations.get("explorations"):
        # 판정이 없으면 '쓸 만하지 않음'으로 닫지 않는다. 검사가 판정을 쓰기 전에 죽었을 수 있다.
        raise ProposalLeftForPerson(f"screening {number} has no explorations.json")
    keys = _keys(proposal)
    tools = {part["params"].get("tool") for part in find_tool_parts(proposal.file["alphas"])}
    name = next((candidate.get("name") for candidate in record.get("candidates") or []
                 if isinstance(candidate, dict) and (
                     candidate.get("key") in keys or tools and _key_tool(candidate.get("key")) in tools)), None)
    measured = next((candidate for candidate in ((result.get("result") or {}).get("candidates") or [])
                     if isinstance(candidate, dict) and candidate.get("name") == name), {})
    first = explorations["explorations"][0] if isinstance(explorations["explorations"][0], dict) else {}
    strong = name in (first.get("strong") or [])
    pool = name in (first.get("pool") or [])
    explored = name in (first.get("explored") or [])
    details = {
        "kind": "screening", "screening": number, "status": result.get("status", "unfinished"),
        "quarter": record.get("quarter"), "candidate": name,
        "power_t": _t(measured.get("power")), "adjusted_t": _t(measured.get("adjusted_power")),
        "strong": strong, "pool": pool, "explored": explored, "promising": strong or pool or explored,
        "tested_count": first.get("tested_count"),
        "summary": f"screening {number} {'promising' if strong or pool or explored else 'not promising'}",
    }
    return {key: details[key] for key in SCREENING_RESULT_FIELDS}


def experiment_result(folder: Path, number: int) -> dict[str, Any]:
    """시도 기록 하나에서 허락한 칸만(EXPERIMENT_RESULT_FIELDS): 번호, 상태, 분기, 실험 ID, 비교 기간의 시장 영향을 뺀
    성과(`adjusted_sharpe`, 열린 구간).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    entry = folder / f"{number:06d}"
    record = read_json(entry / "proposal.json", _RECORD_MAX_BYTES) or {}
    result = read_json(entry / "result.json", _RECORD_MAX_BYTES) or {}
    comparison = (result.get("result") or {}).get("comparison") or {}
    details = {"kind": "experiment", "attempt": number, "status": result.get("status", "unfinished"),
               "quarter": record.get("quarter"), "experiment_id": record.get("experiment_id"),
               "adjusted_sharpe": comparison.get("adjusted_sharpe"), "summary": f"attempt {number}"}
    return {key: details[key] for key in EXPERIMENT_RESULT_FIELDS}


def find_same_success(folder: Path, output: str) -> int | None:
    """`run`이 새 기록 없이 0으로 끝났을 때(같은 분기·연구 설정에서 같은 실험이 이미 성공함, Experiments.md 5.1의
    2): 자식이 찍은 시도(JSON)의 실험 ID·연구 설정 ID·분기와 같고 결과가 `succeeded`인 기록을 폴더에서 찾아 번호를
    낸다. 찍은 것이 없거나 맞는 기록이 없으면 None이다. 찍은 번호를 믿지 않고 기록에서 다시 찾는다.
    2020년 앞의 날을 쓴 시도(`early_data`)는 `run`이 같은 시도로 보지 않으므로 건너뛴다. 그것을 고르면 결과가 비어 숨긴
    실험이 있었음이 드러난다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    try:
        printed = json.loads(output)
    except ValueError:
        return None
    if not isinstance(printed, dict) or printed.get("status") != "succeeded":
        return None
    wanted = tuple(printed.get(name) for name in ("experiment_id", "settings_id", "quarter"))
    if not all(isinstance(value, str) and value for value in wanted) or not folder.is_dir():
        return None
    for entry in sorted(folder.iterdir(), reverse=True):
        if not _NUMBER.fullmatch(entry.name):
            continue
        try:
            record = read_json(entry / "proposal.json", _RECORD_MAX_BYTES) or {}
            result = read_json(entry / "result.json", _RECORD_MAX_BYTES) or {}
        except AgentFileError:
            continue
        if not isinstance(record, dict) or not isinstance(result, dict):
            continue
        inner = result.get("result")
        if record.get("early_data") is not None or isinstance(inner, dict) and inner.get("early_data") is not None:
            continue
        if tuple(record.get(name) for name in ("experiment_id", "settings_id", "quarter")) == wanted \
                and result.get("status") == "succeeded":
            return int(entry.name)
    return None


def command_for(proposal: Proposal, file: Path, places: ExecutePlaces) -> list[str]:
    """부를 명령. `screen`과 `run`뿐이고 인자는 코드가 정한다(`--early-start`, 홀드아웃·확인의 폴더, 장치는 없다).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    commands = {ProposalKind.SCREENING: "screen", ProposalKind.EXPERIMENT: "run"}
    if proposal.kind not in commands:
        raise ValueError(f"{proposal.kind} proposals are not run yet")
    return [sys.executable, "-m", "roboframework.experiments", commands[proposal.kind], str(file),
            "--data-dir", str(places.data_dir), "--journal-dir", str(places.journal_dir),
            "--settings", str(places.settings_file), "--screening-dir", str(places.screening_dir),
            "--reason", reason_for(proposal), "--proposed-by", proposal.proposed_by,
            *(("--tool-columns-dir", str(places.tool_columns_dir)) if find_tool_parts(proposal.file) else ())]


def gate1_command(number: int, places: ExecutePlaces) -> list[str]:
    """`gate1-common`을 부르는 명령: 그 시도의 1단계의 값(없으면)과 통계량 상관의 표를 채운다. 시도로 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    return [sys.executable, "-m", "roboframework.experiments", "gate1-common", str(number),
            "--data-dir", str(places.data_dir), "--journal-dir", str(places.journal_dir),
            "--settings", str(places.settings_file), "--screening-dir", str(places.screening_dir)]


def _correlations_filled(child: ChildResult) -> bool:
    # 1은 준 시도의 값을 재지 못했다는 것(연구 설정이 다름 따위)이고, 표는 그 뒤에 채운다. 표까지 갔으면 출력에 짝의 수가 있다.
    if child.killed is not None or child.returncode not in (0, 1):
        return False
    try:
        printed = json.loads(child.output)
    except ValueError:
        return False
    return isinstance(printed, dict) and isinstance(printed.get("correlation_pairs_written"), int)


def run_child(argv: Sequence[str], env: Mapping[str, str], keep_fds: Sequence[int], deadline: dt.datetime, *,
              memory_limit: int = MEMORY_LIMIT_BYTES, now: Callable[[], dt.datetime] | None = None,
              stop: Callable[[], bool] | None = None, started: Callable[[int], None] | None = None) -> ChildResult:
    """자식을 새 세션으로, `nice` NICE로, 넘긴 환경만으로 띄운다. keep_fds(실행 잠금 등)는 물려줘 자식이 살아 있는
    동안 잠금이 풀리지 않게 한다. 세션의 프로세스들의 메모리(RSS) 합이 memory_limit를 넘거나 deadline을 넘으면 세션
    전체를 끝낸다. stop이 참이 되어도 끝낸다(`stopped`). started에는 띄운 바로 뒤의 세션 번호를 준다. 출력은 버린다(결과는 기록에서 읽는다). 메모리를 셀 `/proc`가 없으면 자식을 띄우지 않고 RuntimeError다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    require_proc()
    clock = now or (lambda: dt.datetime.now(dt.UTC))
    before = _children_cpu()
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            list(argv), env=dict(env), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
            start_new_session=True, pass_fds=tuple(keep_fds), close_fds=True)
        try:
            if started is not None:
                started(process.pid)
            try:
                # 실험 명령이 일꾼을 띄우기 전에 낮춘다. 그 아래 프로세스는 이 값을 물려받는다.
                os.setpriority(os.PRIO_PROCESS, process.pid, NICE)
            except OSError:
                pass
            peak = 0
            killed = None
            while True:
                try:
                    process.wait(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    pass
                used = session_memory(process.pid)
                peak = max(peak, used)
                killed = "memory" if used > memory_limit else "overrun" if clock() > deadline else \
                    "stopped" if stop is not None and stop() else None
                if killed is not None:
                    break
        finally:
            # 끝났든 끊었든 신호를 받았든 세션에 남은 일꾼까지 늘 끝낸다(잠금 없이 남지 않게).
            end_session(process)
        output.seek(0)
        text = output.read(_OUTPUT_MAX_BYTES).decode("utf-8", errors="replace")
    return ChildResult(process.returncode, killed, peak, text, _children_cpu() - before)


def _children_cpu() -> float:
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def end_session(process: subprocess.Popen[bytes]) -> None:
    """자식의 세션(프로세스 무리) 전체를 SIGKILL로 끝내고 자식을 거둔다. 이미 없으면 그냥 지나간다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()


def clean_scratch(paths: AgentPaths) -> int:
    """앞 실행기가 죽어 남긴 임시 폴더(`runs/execute/<번호>/scratch`)를 지운다. 실행 잠금을 쥔 뒤에만 부른다.
    지운 수.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    removed = 0
    runs = paths.runs_dir("execute")
    if not runs.is_dir():
        return 0
    for entry in runs.iterdir():
        scratch = entry / _SCRATCH
        if _NUMBER.fullmatch(entry.name) and scratch.is_dir() and not scratch.is_symlink():
            shutil.rmtree(scratch, ignore_errors=True)
            removed += 1
    return removed


def require_proc() -> None:
    """메모리를 셀 `/proc`가 있는지 본다. 없으면(Mac 따위) RuntimeError. 자식을 띄우거나 제안을 집기 앞에 부른다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    try:
        os.listdir("/proc")
        found = Path("/proc/self/stat").is_file()
    except OSError:
        found = False
    if not found:
        raise RuntimeError("/proc is missing: the memory limit of the experiments cannot be kept on this system")


def session_memory(session: int) -> int:
    """그 세션 ID의 모든 프로세스의 RSS 합(바이트, `/proc`).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    total = 0
    page = os.sysconf("SC_PAGE_SIZE")
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as handle:
                fields = handle.read().rsplit(")", 1)[1].split()
            if int(fields[3]) != session:  # 세션 ID(stat의 여섯째 칸)
                continue
            with open(f"/proc/{name}/statm", encoding="ascii") as handle:
                total += int(handle.read().split()[1]) * page
        except (OSError, IndexError, ValueError):
            continue
    return total


class SubprocessExecutor:
    """ProposalRunner의 executor. 먼저 기록에서 이 제안의 지문을 찾아(성공이면 앞 결과, 실패면 ProposalFailed,
    끝나지 않았으면 ProposalLeftForPerson) 같은 시도를 두 번 돌리지 않는다. 없으면 파일을 임시 폴더에 쓰고 명령을
    자식으로 부른 뒤 기록에서 결과를 읽는다. 종료 코드 2(시도로 세지 않음)는 다시 할 수 있는 실패다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """

    def __init__(self, places: ExecutePlaces, env: Mapping[str, str], *, keep_fds: Sequence[int] = (),
                 deadline: Callable[[], dt.datetime], runner: ChildRunner | None = None,
                 scratch: Path | None = None, guard: AllocationGuard | None = None,
                 on_cpu: Callable[[str, float | None], None] | None = None,
                 file_for: Callable[[Proposal], Mapping[str, Any]] | None = None) -> None:
        self._places = places
        # 코드 툴의 자리를 만든 열로 바꾼 파일을 준다(19.7). 없으면 제안의 파일 그대로다.
        self._file_for = file_for or (lambda proposal: proposal.file)
        self._guard = guard
        self._on_cpu = on_cpu
        self._paused: set[str] = set()
        self._scratch = scratch
        self._env = {**dict(env), **CHILD_FIXED_ENV}
        self._keep = tuple(keep_fds)
        self._deadline = deadline
        self._runner = runner or (lambda argv, env, fds, until: run_child(argv, env, fds, until))
        self.children = 0

    def __call__(self, proposal: Proposal) -> dict[str, Any]:
        if proposal.kind is ProposalKind.ALLOCATION:
            return self._allocate(proposal)
        folder = self._folder(proposal)
        tag = proposal_tag(proposal)
        found = find_attempt(folder, tag)
        if found is None:
            content = self._file_for(proposal)
            if self._scratch is not None:
                self._scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="roboframework-proposal-", dir=self._scratch) as scratch:
                file = Path(scratch) / "proposal.json"
                file.write_text(json.dumps(dict(content), ensure_ascii=False), encoding="utf-8")
                self.children += 1
                child = self._runner(command_for(proposal, file, self._places), self._env, self._keep,
                                     self._deadline())
            self._note_cpu(proposal, child)
            found = find_attempt(folder, tag)
            if found is None and child.killed is None and child.returncode == 0 \
                    and proposal.kind is ProposalKind.EXPERIMENT:
                same = find_same_success(folder, child.output)
                if same is not None:  # 같은 실험이 이미 성공해 새 기록이 없다. 그 결과로 끝낸다.
                    if proposal.proposed_by in _SCORED_PROPOSERS:
                        self._fill_gate1(proposal, same)
                    return experiment_result(folder, same)
            if found is None:
                if child.killed is not None:
                    raise RuntimeError(f"killed:{child.killed}")
                raise RuntimeError(f"exit:{child.returncode}")  # 2: 시도로 세지 않음, 다시 할 수 있다.
            if child.killed is not None and found[1] == "unfinished":
                raise ProposalLeftForPerson(f"killed:{child.killed} attempt {found[0]}")
        number, status = found
        if status == "unfinished":
            raise ProposalLeftForPerson(f"attempt {number} unfinished")
        if status != "succeeded":
            raise ProposalFailed(f"attempt {number} {status}")
        if proposal.kind is ProposalKind.SCREENING:
            return screening_result(folder, number, proposal)
        return experiment_result(folder, number)

    def _fill_gate1(self, proposal: Proposal, number: int) -> None:
        # 1단계의 값이 생기기 앞의 시도와 같은 것을 냈으면 그 값을 채운다. 비워 두면 결과가 늘 null이라 숨긴 옛 실험이
        # 있었음이 드러난다. 잴 수 없는 시도(0으로 끝나고 파일이 없음)는 새로 돌려도 값이 없으므로 그대로 둔다.
        file = self._places.journal_dir / f"{number:06d}" / GATE1_FILE
        if file.exists():
            return
        self.children += 1
        child = self._runner(gate1_command(number, self._places), self._env, self._keep, self._deadline())
        self._note_cpu(proposal, child)
        if (child.killed is not None or child.returncode != 0) and not file.exists():
            raise ProposalUnfilled(f"gate1:{child.killed or child.returncode}")  # 다시 할 수 있다.

    def _note_cpu(self, proposal: Proposal, child: ChildResult) -> None:
        # 성적표의 CPU 시간. 적지 못해도 제안의 결과는 그대로다(줄에 null로 남음).
        if self._on_cpu is not None and proposal.proposed_by in _SCORED_PROPOSERS:
            try:
                self._on_cpu(proposal_tag(proposal), child.cpu_seconds)
            except (OSError, AgentFileError, ValueError):
                pass

    def _allocate(self, proposal: Proposal) -> dict[str, Any]:
        # 운용 시도(18.11). 설정을 끈 동안에는 실행기가 운용 시도를 보지 않으므로 여기 오는 것은 켜 두었을 때
        # started가 된 것이다. 그것은 닫는다.
        guard = self._guard
        if guard is None:
            raise ProposalFailed("refused: trade_agent_off")
        refusal = guard.refusal(proposal)
        tag = proposal_tag(proposal)
        if refusal is not None:
            self._raise_untrained(refusal, recorded=find_attempt(guard.allocation_dir, tag) is not None)
            raise ProposalFailed(f"refused: {refusal}")
        if tag in self._paused:  # 이 창에서 이미 멈춘 것은 다음 창에 잇는다(같은 창에서 다시 부르지 않음).
            raise ProposalPaused("window_end", counted=False)
        prediction, setting = allocation_parts(proposal)
        training = is_training(proposal)
        folder = guard.allocation_dir
        found = find_attempt(folder, tag)
        if found is not None and found[1] == "unfinished" and not training:
            raise ProposalLeftForPerson(f"allocation {found[0]} unfinished")
        if found is not None and found[1] == "unfinished":
            changed = resume_refusal(folder, found[0], settings_file=self._places.settings_file, now=guard.now())
            if changed is not None:
                raise ProposalFailed(changed)
        if found is None or found[1] == "unfinished":  # 없거나, 멈춘 GRPO 시도면 같은 명령으로 잇는다.
            if self._scratch is not None:
                self._scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="roboframework-proposal-", dir=self._scratch) as scratch:
                file = Path(scratch) / "setting.json"
                file.write_text(json.dumps(dict(setting), ensure_ascii=False), encoding="utf-8")
                argv = allocation_command(
                    proposal, file, prediction=prediction, journal_dir=self._places.journal_dir,
                    settings_file=self._places.settings_file, data_dir=self._places.data_dir,
                    allocation_dir=folder, screening_dir=self._places.screening_dir, reason=reason_for(proposal),
                    stop_at=guard.stop_at() if training else None,
                    trade_gate_dir=guard.gate_dir if training else None)
                # 월 재학습의 잠금은 자식을 돌리는 동안에만 쥔다(18.11). 쥐지 못하면 세지 않는 멈춤이다.
                if not guard.hold_retrain():
                    raise ProposalPaused("retrain_busy", counted=False)
                try:
                    self.children += 1
                    child = self._runner(argv, self._env, (*self._keep, *guard.descriptors()), self._deadline())
                finally:
                    guard.release_retrain()
            found = find_attempt(folder, tag)
            if training and child.killed is None and child.returncode == EXIT_REFUSED:
                # 실행기가 본 뒤 자식이 보기 앞에 표시가 사라지거나 깨졌을 수 있다.
                self._raise_untrained(guard.refusal(proposal), recorded=found is not None)
            if found is None or found[1] == "unfinished":
                if training and (child.returncode == EXIT_PAUSED or child.killed == "overrun"):
                    # 닫힌 제안의 멈춘 기록을 이었으면 이 제안의 지문은 기록에 없다(found가 None). 그래도 멈춤이다.
                    self._paused.add(tag)
                    raise ProposalPaused("window_end")
                if child.killed is None and child.returncode == 0:
                    same = find_same_success(folder, child.output)
                    if same is not None:
                        return allocation_result(folder, same)
                if found is None or training:
                    raise RuntimeError(f"killed:{child.killed}" if child.killed else f"exit:{child.returncode}")
                raise ProposalLeftForPerson(f"allocation {found[0]} unfinished"
                                            + (f" killed:{child.killed}" if child.killed else ""))
        number, status = found
        if status != "succeeded":
            raise ProposalFailed(f"allocation {number} {status}")
        return allocation_result(folder, number)

    @staticmethod
    def _raise_untrained(refusal: str | None, *, recorded: bool) -> None:
        # S64의 표시 때문에 배우지 않은 것은 실패로 세지 않는다: 읽지 못했으면 쉬고, 허락하지 않으면 refused로 닫는다.
        if refusal == GATE_BROKEN:
            raise ProposalPaused(GATE_BROKEN, counted=False)
        if refusal == "before_training":
            raise ProposalRefused(refusal, recorded=recorded)

    def _folder(self, proposal: Proposal) -> Path:
        if proposal.kind is ProposalKind.SCREENING:
            return self._places.screening_dir
        if proposal.kind is ProposalKind.EXPERIMENT:
            return self._places.journal_dir
        raise ValueError(f"{proposal.kind} proposals are not run yet")


@dataclass
class ExecuteReport:
    """제안 실행기 한 번의 결과: 실행 번호, 끝난 까닭, 제안마다 다룬 것, 카드에 이은 것, 성적표의 상태(keep_scores. 모델
    에이전트가 꺼져 있으면 None).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """

    run: int | None
    reason: str
    outcomes: list[ExecuteOutcome] = field(default_factory=list)
    synced: list[tuple[str, str]] = field(default_factory=list)
    holiday: list[dict[str, Any]] = field(default_factory=list)
    scores: str | None = None


def new_keys_counter(screening_dir: Path) -> Callable[[Proposal], int]:
    """검사 제안의 후보 가운데 검사 기록에 없는 열쇠의 수(3.4.1의 셈)를 세는 함수.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    def count(proposal: Proposal) -> int:
        known = known_from_screenings(screening_dir).keys
        # 코드 툴의 열쇠는 열을 만들어야 안다. 상한을 넘기지 않게 모두 새것으로 센다.
        return len(_keys(proposal) - set(known)) + len(find_tool_parts(proposal.file["alphas"]))

    return count


def sources_counter(paths: AgentPaths, screening_dir: Path) -> Callable[[Proposal], Mapping[str, int]]:
    """검사 제안의 출처(카드의 출처 종류와 ID)마다 새 후보 수.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    count = new_keys_counter(screening_dir)

    def sources(proposal: Proposal) -> Mapping[str, int]:
        return {_card_source(paths, proposal): count(proposal)}

    return sources


def screened_symbols(keys: Iterable[str]) -> list[frozenset[str]]:
    """검사 기록의 열쇠 가운데 홑식(`{"feature": {"name": "formula", ...}}`)의 식에 쓰인 이름들. 숙제의 두 식을
    짝지은 열쇠(`first`, `second`, `pair`), 식이 아닌 특성, 모르는 모양과 깨진 열쇠는 건너뛴다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    found: list[frozenset[str]] = []
    for key in keys:
        try:
            document = json.loads(key)
            feature = document["feature"] if isinstance(document, dict) else None
            if not isinstance(feature, dict) or feature.get("name") != "formula":
                continue
            found.append(formula_symbols(feature["params"]["text"]))
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
    return found


def proposal_order(paths: AgentPaths, screening_dir: Path, settings: AgentSettings, usage_per_source: Mapping[str, int],
                   *, window: Window | None, moment: dt.datetime,
                   allocations: Callable[[Proposal], bool] | None = None, first_arm: str = "model"
                   ) -> Callable[[Sequence[PendingProposal]], Sequence[PendingProposal]]:
    """돌릴 차례: 검사 제안은 3.4.2의 차례(screening_order), 그다음 실험 제안은 변환·모델·트레이딩의 차례
    (EXPERIMENT_AGENT_ORDER)로 에이전트마다 번호 차례이되 모델과 무작위 제안기는 first_arm부터 하나씩 번갈아, 마지막에 운용 시도 제안을 번호 차례로(allocations가 참인
    것만, 18.11. 없으면 운용 시도는 빼둠). 끝날 어림이 창 안에 들지 않는 종류, 주말 창의 두 팔의 실험(17.6:
    주말에는 새 실험을 내지 않음)은 이번에 빼둔다(표시 없음).

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    def order(items: Sequence[PendingProposal]) -> Sequence[PendingProposal]:
        screened = screened_symbols(known_from_screenings(screening_dir).keys)
        screenings = [item for item in items if item.proposal is not None
                      and item.proposal.kind is ProposalKind.SCREENING and fits(window, moment, "screening")]
        weekend = window is not None and window.kind == "weekend"
        experiments = sorted(
            (item for item in items if item.proposal is not None and item.proposal.kind is ProposalKind.EXPERIMENT
             and fits(window, moment, "experiment") and not (weekend and item.agent in ARMS)),
            key=lambda item: (EXPERIMENT_AGENT_ORDER.index(item.agent)
                              if item.agent in EXPERIMENT_AGENT_ORDER else len(EXPERIMENT_AGENT_ORDER), item.number))
        experiments = _in_turns(experiments, first_arm)
        by_place = {(item.agent, item.number): item for item in screenings}
        candidates = []
        for item in screenings:
            assert item.proposal is not None
            check = check_formula(_alpha_text(item.proposal))
            candidates.append(ScreeningCandidate(
                item.agent, item.number, (item.proposal.tool_ids or ("0" * 64,))[0], _evidence(paths, item.proposal),
                check.canonical or "close", _card_source(paths, item.proposal), item.proposal.submitted_at,
                max(1, len(item.proposal.file["alphas"]))))
        picks = screening_order(candidates, screened, per_source=settings.weekly_per_source,
                                source_used=usage_per_source)
        ordered = [by_place[(pick.candidate.agent, pick.candidate.number)] for pick in picks]
        allocating = [] if allocations is None else sorted(
            (item for item in items if item.proposal is not None and item.proposal.kind is ProposalKind.ALLOCATION
             and allocations(item.proposal)), key=lambda item: (item.agent, item.number))
        return [*ordered, *experiments, *allocating]

    return order


def _in_turns(items: Sequence[PendingProposal], first_arm: str) -> list[PendingProposal]:
    # 두 팔의 실험이 놓인 자리는 그대로 두고, 그 안에서 first_arm부터 하나씩 번갈아 놓는다. 한쪽이 떨어지면 나머지만 잇는다.
    sides = [[item for item in items if item.agent == arm] for arm in (first_arm, *(a for a in ARMS if a != first_arm))]
    turns = iter([side[place] for place in range(max(map(len, sides))) for side in sides if place < len(side)])
    return [next(turns) if item.agent in ARMS else item for item in items]


def next_arm(queue: ProposalQueue, start: dt.datetime) -> str:
    """이번에 먼저 돌 팔: start에 연 창에서 덜 돈 쪽. 같으면 start의 서울 날짜(이어지는 날의 번호)의 홀짝으로 정한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    @doc: knowledge/semantic/design/EngineEvolution.md#43-두-팔의-차례
    """
    ran = [queue.experiments_since(arm, start) for arm in ARMS]
    if ran[0] != ran[1]:
        return ARMS[0] if ran[0] < ran[1] else ARMS[1]
    return ARMS[start.astimezone(_KST).date().toordinal() % 2]


def execute_once(paths: AgentPaths, settings: AgentSettings, places: ExecutePlaces, *,
                 executor_env: Mapping[str, str], now: Callable[[], dt.datetime],
                 holidays: Mapping[int, frozenset[dt.date]], runner: ChildRunner | None = None,
                 tool_env: Mapping[str, str] | None = None) -> ExecuteReport:
    """제안 실행기 한 번. `locks/execute.lock`을 기다리지 않고 쥐고(못 쥐면 `busy`), `STOP`이면 `stopped`, 계산 창
    밖이면 `outside_window`로 실행 기록 없이 끝낸다. 어느 창이든 숙제의 계산 잠금을 기다리지 않고 쥐어야 연다
    (파일이 없으면 `homework_lock_missing`, 숙제가 쥐고 있으면 `homework_busy`, 사람이 건 숙제가 기다리면
    `homework_wanted`로 실행 기록 없이 끝냄). 창 안이면 실행 기록을 만들고, 오래 밀린 검사 제안을 닫고, 제안을
    하나씩(ProposalRunner의 limit 1) 끝날 어림이 창 안에 드는 동안 돌리며, 바퀴마다 결과를 카드에 잇는다
    (sync_cards). 일 하나를 시작하기 앞마다(곧 마칠 때마다) 사람이 건 숙제가 기다리는지 보아, 기다리면
    `homework_wanted`로 닫는다. 모델 에이전트를 켰으면 주말이 아닌 창의 처음에 통계량 상관의 사본을 새로 한다
    (refresh_correlations). 창의 처음과 제안을 하나 마칠 때마다 성적표의 줄을 굳히고 겨룸을 본다(keep_scores). 휴장일·주말 창에서 돌릴 제안이 없으면 휴장일의 일(run_holiday_jobs)을 하고,
    창의 처음에 지난 분기의 확인을 권할 후보를 정한다(keep_advice). 이 둘도 모델 에이전트를 켰을 때만이다.
    설정 `code_tools`를 켰으면 제안 앞에 새 코드 툴을 검사하고, 제안이 쓰는 열을 만들고, 제안 뒤에 남은 툴을
    검사한다(ToolNight). tool_env는 그 자식들의 환경이고, 없으면 executor_env에서 허락한 이름만 옮긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    check_folders(paths)
    lock_path = paths.lock_file("execute")
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    homework = None
    guard: AllocationGuard | None = None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return ExecuteReport(None, "busy")
        if paths.stopped():
            return ExecuteReport(None, "stopped")
        if compute_window(now(), holidays, settings, homework_idle=lambda: True) is None:
            return ExecuteReport(None, "outside_window")
        held = hold_homework(places.homework_lock)
        if isinstance(held, str):
            if held != "homework_busy":
                _note_closed(paths, now(), held)
            return ExecuteReport(None, held)
        homework = held
        if homework_wanted(places.homework_wanted, now()):
            _note_closed(paths, now(), "homework_wanted")
            return ExecuteReport(None, "homework_wanted")
        if homework_wanted(places.retrain_wanted, now()):
            # 까닭을 남기지 않는다. 다른 계산이 도는 때와 같은 말로 끝낸다(16.6).
            return ExecuteReport(None, "homework_busy")
        window = compute_window(now(), holidays, settings, homework_idle=lambda: homework is not None)
        if window is None:
            return ExecuteReport(None, "outside_window")
        clean_scratch(paths)
        number, run_dir = _new_run(paths)
        write_json(run_dir / "run.json", {"agent": "execute", "started_at": now().isoformat(),
                                          "window": {"start": window.start.isoformat(), "end": window.end.isoformat(),
                                                     "kind": window.kind},
                                          "memory_limit_bytes": MEMORY_LIMIT_BYTES, "nice": NICE})
        report = ExecuteReport(number, "idle")
        queue = ProposalQueue(paths)
        proposals = ProposalRunner(queue, settings)
        keep = [lock, homework]
        if settings.trade_agent:
            guard = AllocationGuard(settings, journal_dir=places.journal_dir, gate_dir=places.trade_gate_dir,
                                    agents_root=paths.root, stop_at=lambda: window.end, now=now,
                                    others=places.child_dirs)
        wanted = [False]

        def can_run(kind: str) -> bool:
            # 코드 툴의 검사와 열은 제안이 아니므로 can_start 대신 여기서 같은 것을 본다.
            moment = now()
            if homework_wanted(places.homework_wanted, moment):
                wanted[0] = True
                return False
            here = compute_window(moment, holidays, settings, homework_idle=lambda: homework is not None)
            return not paths.stopped() and here is not None and fits(here, moment, kind) and \
                not homework_wanted(places.retrain_wanted, moment)

        tools = ToolNight(
            paths, places.data_dir, places.settings_file, places.tool_columns_dir,
            tool_check_environment(executor_env) if tool_env is None else tool_env, keep, runner or run_child, now,
            lambda: window.end + dt.timedelta(seconds=OVERRUN_SECONDS), can_run,
            lambda proposal: find_attempt(places.screening_dir if proposal.kind is ProposalKind.SCREENING
                                          else places.journal_dir, proposal_tag(proposal)) is not None,
            window.start,
        ) if settings.code_tools else None

        def prepare(proposal: Proposal) -> str | None:
            if tools is not None:
                return tools.prepare(proposal)
            return "code_tools_off" if find_tool_parts(proposal.file) else None

        executor = SubprocessExecutor(places, executor_env, keep_fds=keep, runner=runner, scratch=run_dir / _SCRATCH,
                                      deadline=lambda: window.end + dt.timedelta(seconds=OVERRUN_SECONDS),
                                      guard=guard, on_cpu=(lambda tag, used: note_cpu(paths, tag, used))
                                      if settings.model_agent else None,
                                      file_for=None if tools is None else tools.file_for)

        def score() -> None:
            # 끝난 실험의 고르기 값을 굳히고 겨룸을 본다. 꺼져 있으면 아무것도 하지 않는다.
            if settings.model_agent:
                report.scores = keep_scores(paths, places.journal_dir, now=now())

        closed = [False]

        def can_start(proposal: Proposal, moment: dt.datetime) -> bool:
            # 새 제안(이어 하는 것도)을 시작하기 바로 앞에 지금 시각으로 창과 그 종류의 끝날 어림을 다시 본다.
            # 사람이 건 숙제가 기다리면 마친 일 뒤에서 비켜 준다.
            if homework_wanted(places.homework_wanted, moment):
                wanted[0] = True
                return False
            here = compute_window(moment, holidays, settings, homework_idle=lambda: homework is not None)
            if here is None or homework_wanted(places.retrain_wanted, moment) or \
                    not _kind_fits(here, moment, proposal, guard):
                closed[0] = True
                return False
            return True

        for outcome in proposals.expire(now=now()):
            report.outcomes.append(outcome)
        if guard is not None:
            report.outcomes.extend(close_refused(queue, guard, now()))
        report.synced.extend(sync_cards(paths, now()))
        score()
        advice = keep_advice(paths, places.journal_dir, now=now(), holidays=holidays) if settings.model_agent else None
        if settings.model_agent and window.kind != "weekend":
            refresh_correlations(paths, places, window, env=executor_env, keep_fds=keep, runner=runner or run_child,
                                 moment=now())
        left = settings.items_per_run["execute"]

        def run_proposals(*, again: bool = False) -> None:
            # 돌릴 수 있는 제안이 없을 때까지 돌린다. 멈춘 까닭이 있으면 report.reason에 적는다. again은 다시 재는 일 사이에
            # 다시 보는 것이다: 이미 적은 미룸을 또 적지 않고, 자식 없이 닫은 것이 있어도 다음 제안까지 본다.
            nonlocal left
            while left > 0:
                if paths.stopped():
                    report.reason = "stopped"
                    return
                moment = now()
                current = compute_window(moment, holidays, settings, homework_idle=lambda: homework is not None)
                if current is None or not fits(current, moment, "screening"):
                    report.reason = "window_end"
                    return
                if _resumed_kind_too_long(queue, current, moment, guard):
                    report.reason = "window_end"
                    return
                before = (executor.children, tools.failures if tools is not None else 0)
                usage = queue.week_usage(moment)
                outcomes = proposals.run_once(
                    executor, now=now, new_keys=new_keys_counter(places.screening_dir),
                    sources=sources_counter(paths, places.screening_dir),
                    order=proposal_order(
                        paths, places.screening_dir, settings, usage.per_source, window=current, moment=moment,
                        first_arm=next_arm(queue, window.start),
                        allocations=None if guard is None else (
                            lambda proposal, here=current, at=moment: allocation_fits(here, at, proposal)
                            and guard.can_pick(proposal))),
                    limit=1, can_start=can_start, prepare=prepare)
                report.outcomes.extend(item for item in outcomes if not (
                    (again or item.reason in TOOL_SKIPS)
                    and item.state in ("skipped", "broken_mark", "left_for_person") and item in report.outcomes))
                score()
                if wanted[0]:
                    report.reason = "homework_wanted"
                    return
                if closed[0]:
                    report.reason = "window_end"
                    return
                report.synced.extend(sync_cards(paths, now()))
                after = (executor.children, tools.failures if tools is not None else 0)
                if after == before and not (again and any(
                        item.state in (MarkState.DONE, MarkState.REFUSED, MarkState.FAILED) for item in outcomes)):
                    return
                left -= 1

        if tools is not None:
            tools.check_new()
        if wanted[0]:
            report.reason = "homework_wanted"
        else:
            run_proposals()
        if tools is not None and report.reason in ("idle", "window_end"):
            tools.check_rest()
            if wanted[0]:
                report.reason = "homework_wanted"
            elif paths.stopped():
                report.reason = "stopped"
        if settings.model_agent and window.kind in ("holiday", "weekend") and report.reason == "idle" and \
                not paths.stopped():
            def can_measure() -> bool:
                # 다시 재기는 제안이 없을 때만 한다. 앞의 일이 도는 동안 들어온 제안을 먼저 돌리고, 다 돌리지 못했으면 그만둔다.
                run_proposals(again=True)
                moment = now()
                return report.reason == "idle" and left > 0 and not paths.stopped() and \
                    not homework_wanted(places.homework_wanted, moment) and \
                    not homework_wanted(places.retrain_wanted, moment) and \
                    fits(compute_window(moment, holidays, settings, homework_idle=lambda: homework is not None),
                         moment, "experiment")

            report.holiday.extend(run_holiday_jobs(
                paths, run_dir,
                lambda job: (runner or run_child)(remeasure_command(job, places),
                                                  {**dict(executor_env), **CHILD_FIXED_ENV}, tuple(keep),
                                                  window.end + dt.timedelta(seconds=OVERRUN_SECONDS)),
                now=now, can_start=can_measure))
            if homework_wanted(places.homework_wanted, now()):
                report.reason = "homework_wanted"
        for outcome in report.outcomes:
            append_line(run_dir / "items.jsonl", {"agent": outcome.agent, "number": outcome.number,
                                                  "state": str(outcome.state), "reason": outcome.reason})
        write_json(run_dir / "result.json", {"reason": report.reason, "finished_at": now().isoformat(),
                                             "children": executor.children, "synced": report.synced,
                                             "holiday": report.holiday,
                                             **({} if report.scores is None else {"scores": report.scores}),
                                             **({} if advice is None else {"confirm_advice": advice}),
                                             **({"tools": tools.report} if tools is not None and tools.report else {})})
        shutil.rmtree(run_dir / _SCRATCH, ignore_errors=True)
        return report
    finally:
        if guard is not None:
            guard.close()
        if homework is not None:
            os.close(homework)
        os.close(lock)


def refresh_correlations(paths: AgentPaths, places: ExecutePlaces, window: Window, *, env: Mapping[str, str],
                         keep_fds: Sequence[int], runner: ChildRunner, moment: dt.datetime) -> str | None:
    """모델 에이전트가 볼 통계량 상관의 사본을 창마다 한 번 새로 한다. `gate1-common`이 시도 기록의 모든 짝을 채운
    뒤에 거르므로(save_visible_correlations), 사본은 숨긴 시도가 짝을 언제 채웠는지에 따라 달라지지 않는다. 시도로
    세지 않는다. 준 시도의 값을 재지 못해 1로 끝나도 표를 채웠으면 사본을 만든다. 표를 채우지 못하면 앞의 사본을 두고 같은 창에서 다시 하지 않는다. 상태(`done`, `failed`)를 CORRELATIONS_FILE에
    적고 돌려준다(`failed`는 주간 요약에 나온다). 보기가 아직 없거나 이 창에 이미 했거나 끝날 어림이 창 밖이면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    jobs = holiday_jobs(paths)
    log = paths.runs_dir("execute") / CORRELATIONS_FILE
    start = window.start.isoformat()
    try:
        tried = any(line.get("window") == start for line in read_lines(log, _RECORD_MAX_BYTES))
    except AgentFileError:
        tried = False
    if not jobs or tried or not fits(window, moment, "screening"):
        return None
    child = runner(gate1_command(jobs[0]["attempt"], places), {**dict(env), **CHILD_FIXED_ENV}, tuple(keep_fds),
                   window.end + dt.timedelta(seconds=OVERRUN_SECONDS))
    row: dict[str, Any] = {"window": start, "at": moment.isoformat(), "state": "failed"}
    if _correlations_filled(child):
        try:
            row = {**row, "state": "done", "pairs": save_visible_correlations(paths, places.journal_dir)}
        except (AgentFileError, OSError) as error:
            row["reason"] = str(error) if isinstance(error, AgentFileError) else type(error).__name__
    else:
        row["reason"] = f"killed:{child.killed}" if child.killed else f"exit:{child.returncode}"
    append_line(log, row)
    return str(row["state"])


def holiday_jobs(paths: AgentPaths) -> list[dict[str, Any]]:
    """휴장일의 일: 모델 보기(`views/model.json`)의 `bases` 앞 다섯 시도마다 HOLIDAY_JOBS. 보기가 없거나 깨졌으면 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    try:
        view = read_json(paths.views_dir / "model.json", _RECORD_MAX_BYTES)
    except AgentFileError:
        return []
    bases = view.get("bases") if isinstance(view, dict) else None
    numbers = [base.get("attempt") for base in bases or [] if isinstance(base, dict)][:_HOLIDAY_BASES]
    return [{"job": job, "attempt": number} for number in numbers
            if isinstance(number, int) and not isinstance(number, bool) for job in HOLIDAY_JOBS]


def remeasure_command(job: Mapping[str, Any], places: ExecutePlaces) -> list[str]:
    """휴장일의 일 하나를 부르는 명령(`remeasure <이름> <시도 번호>`). 시도로 세지 않고 시도 폴더의 `remeasure/`에만 더한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    return [sys.executable, "-m", "roboframework.experiments", "remeasure", str(job["job"]), str(job["attempt"]),
            "--data-dir", str(places.data_dir), "--journal-dir", str(places.journal_dir),
            "--settings", str(places.settings_file), "--screening-dir", str(places.screening_dir)]


def run_holiday_jobs(paths: AgentPaths, run_dir: Path, runner: Callable[[Mapping[str, Any]], ChildResult], *,
                     now: Callable[[], dt.datetime], can_start: Callable[[], bool]) -> list[dict[str, Any]]:
    """휴장일의 일을 하나씩 한다. 오늘(KST) 이미 해 본 일(실패도)과, 다시 해도 값이 같은 일(끝낸 `fill_seeds`와
    `yearly_m`)은 건너뛰고, 일마다 그 앞에서 기다리는 제안·창·끝날 어림·`STOP`을 본다(can_start). 자식을 띄우지 못한 것도
    그 일 하나의 실패다. 처리 표시를 쓰지 않으므로 시도와 한 주 상한에 들지 않는다. 결과는 실행 기록의 `holiday.json`(일마다 새로 씀)과 HOLIDAY_DONE_FILE에만 남고 사람의 보기에만 보인다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    jobs = holiday_jobs(paths)
    if not jobs:
        return []
    done_file = paths.runs_dir("execute") / HOLIDAY_DONE_FILE
    day = now().astimezone(_KST).date().isoformat()
    try:
        lines = read_lines(done_file, _RECORD_MAX_BYTES)
    except AgentFileError:
        lines = []
    skip = {(line.get("job"), line.get("attempt")) for line in lines
            if line.get("day") == day or (line.get("state", "done") == "done" and line.get("job") != "cscv")}
    rows: list[dict[str, Any]] = []
    for job in jobs:
        if (job["job"], job["attempt"]) in skip:
            continue
        if not can_start():
            break
        try:
            state, result = _remeasured(runner(job))
        except OSError as error:
            state, result = "failed", {"error": f"launch:{type(error).__name__}"}
        rows.append({**job, "state": state, "result": result})
        write_json(run_dir / "holiday.json", {"jobs": rows})
        append_line(done_file, {"day": day, **job, "state": state})
    return rows


def _remeasured(child: ChildResult) -> tuple[str, Any]:
    # 자식이 찍은 값. 끊겼거나 0이 아니거나 JSON 객체가 아니거나 NaN·끝없는 수·짝 없는 서로게이트가 들었으면 그 일만의 실패다.
    if child.killed is not None or child.returncode != 0:
        return "failed", {"error": f"killed:{child.killed}" if child.killed else f"exit:{child.returncode}"}
    try:
        found = json.loads(child.output)
        if not isinstance(found, dict) or not found:
            raise ValueError("no values")
        json.dumps(found, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return "done", clean_value(found)
    except (ValueError, RecursionError):
        return "failed", {"error": "unreadable_output"}


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄 `python -m roboframework.agents.execute`. 금지한 변수가 있으면 시작하지 않고, 자식에게는 2.2의 허락
    목록(`child_environment("execute")`)과 CHILD_FIXED_ENV만 넘긴다. 휴장일 파일은 `ROBOFRAMEWORK_MARKET_HOLIDAYS`
    (없으면 그해를 모르는 것으로 보아 평일은 개장일). 결과를 JSON으로 찍고 0, 거절이면 2.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    argparse.ArgumentParser(prog="python -m roboframework.agents.execute").parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    from roboframework.agents.compute import MARKET_HOLIDAYS_ENV, read_holidays
    from roboframework.agents.env import child_environment
    from roboframework.agents.paths import agents_root, prepare_folders
    from roboframework.agents.settings import load_settings

    try:
        require_proc()
        child = child_environment("execute", env)
        paths = AgentPaths(agents_root(env))
        settings = load_settings(paths.settings_file)
        prepare_folders(paths)
        places = ExecutePlaces.from_env(env)
        holidays_file = env.get(MARKET_HOLIDAYS_ENV, "").strip()
        holidays = read_holidays(Path(holidays_file)) if holidays_file else {}
        signal.signal(signal.SIGTERM, _terminate)
        report = execute_once(paths, settings, places, executor_env=child,
                              now=lambda: dt.datetime.now(dt.UTC), holidays=holidays, tool_env=tool_check_environment(env))
    except Terminated:
        print("terminated", file=sys.stderr)
        return 143
    except (AgentRefused, AgentFileError, OSError, ValueError, RuntimeError) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"run": report.run, "reason": report.reason, "synced": report.synced,
                      "outcomes": [{"agent": item.agent, "number": item.number, "state": str(item.state),
                                    "reason": item.reason} for item in report.outcomes]}, ensure_ascii=False))
    return 0


def _terminate(signum: int, frame: object) -> None:
    # SIGTERM: 예외로 바꿔 run_child의 finally(세션 끝내기)와 execute_once의 finally(잠금 풀기)를 지나게 한다.
    raise Terminated(f"signal {signum}")


def hold_homework(path: Path) -> int | str:
    """숙제의 계산 잠금을 기다리지 않고 쥔다. 쥐면 그 파일 기술자, 아니면 까닭: 파일이 없음(`homework_lock_missing`,
    숙제 서비스가 옛 판이거나 뜨지 않음. 만들지 않는다), 열 수 없음(`homework_lock_unusable`), 누가 쥐고 있음(`homework_busy`).

    @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
    """
    try:
        descriptor = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return "homework_lock_missing"
    except OSError:  # 권한, 링크(O_NOFOLLOW), 폴더가 아님
        return "homework_lock_unusable"
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        return "homework_busy"
    return descriptor


def _resumed_kind_too_long(queue: ProposalQueue, window: Window, moment: dt.datetime,
                           guard: AllocationGuard | None = None) -> bool:
    # started로 남은 제안은 run_once가 먼저 다시 부르므로, 그 끝날 어림이 창 안에 드는지 먼저 본다.
    for item in queue.pending(moment):
        if item.mark is not None and item.proposal is not None and (
                not was_left(item.mark) or item.proposal.kind is ProposalKind.ALLOCATION) and not _kind_fits(window, moment, item.proposal, guard):
            return True
    return False


def _kind_fits(window: Window, moment: dt.datetime, proposal: Proposal, guard: AllocationGuard | None) -> bool:
    # 운용 시도는 켜 두었으면 한 걸음(allocation_fits)으로, 그 밖은 종류의 끝날 어림(fits)으로 본다.
    if guard is not None and proposal.kind is ProposalKind.ALLOCATION:
        return allocation_fits(window, moment, proposal)
    return fits(window, moment, str(proposal.kind))


def _note_closed(paths: AgentPaths, moment: dt.datetime, reason: str) -> None:
    # 숙제 때문에 창을 열지 못한 까닭을 짧게 남긴다(주간 요약이 여러 날 이어진 것을 한 줄로 드러냄). 시각과 까닭뿐.
    append_line(paths.runs_dir("execute") / CLOSED_FILE, {"at": moment.isoformat(), "reason": reason})


def _alpha_text(proposal: Proposal) -> str:
    # 코드 툴의 알파에는 식이 없다. 차례를 정할 때 쓰는 이름은 식이 깨졌을 때와 같이 둔다.
    alpha = proposal.file["alphas"][0]
    return "close" if find_tool_parts(alpha) else str(alpha["params"]["text"])


def _key_tool(key: object) -> str | None:
    # 검사 기록의 열쇠가 코드 툴의 열이면 그 툴.
    try:
        feature = json.loads(str(key))["feature"]
        return str(feature["params"]["tool"]) if find_tool_parts(feature) else None
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


def _keys(proposal: Proposal) -> set[str]:
    horizon = proposal.file["target"]["params"]["horizon_days"]
    keys = set()
    for alpha in proposal.file["alphas"]:
        if find_tool_parts(alpha):
            continue
        check = check_formula(str(alpha["params"]["text"]))
        if check.canonical is not None:
            keys.add(formula_key(check.canonical, horizon))
    return keys


def _card_source(paths: AgentPaths, proposal: Proposal) -> str:
    for card_id in proposal.card_ids:
        try:
            card = CardStore(paths).read(card_id)
        except AgentFileError:
            continue
        if card is not None:
            source = card.record.get("source") or {}
            return f"{source.get('kind')}:{source.get('id')}"
    return "unknown"


def _evidence(paths: AgentPaths, proposal: Proposal) -> str:
    for card_id in proposal.card_ids:
        try:
            card = CardStore(paths).read(card_id)
        except AgentFileError:
            continue
        if card is not None and card.evidence in EVIDENCE_LEVELS:
            return str(card.evidence)
    return "none_stated"


def _t(bundle: object) -> float | None:
    return bundle.get("t") if isinstance(bundle, dict) and isinstance(bundle.get("t"), (int, float)) else None


def _new_run(paths: AgentPaths) -> tuple[int, Path]:
    runs = paths.runs_dir("execute")
    runs.mkdir(mode=0o700, parents=True, exist_ok=True)
    numbers = [int(name) for name in os.listdir(runs) if _NUMBER.fullmatch(name)]
    number = max(numbers, default=0) + 1
    while True:
        folder = runs / f"{number:06d}"
        try:
            folder.mkdir(mode=0o700)
            return number, folder
        except FileExistsError:
            number += 1


if __name__ == "__main__":
    raise SystemExit(main())
