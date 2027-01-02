"""제안 실행기의 운용 시도(18.8의 단계 3, M5-T6): `allocate`를 부르기 전의 거절(꺼짐, S64, 40시간), 창마다의 끝날
어림(한 바퀴), 멈추고 잇기, 월 재학습(M6-T4)과의 잠금, 결과의 칸.

믿는 코드다(LLM 없음). 실제 강화학습을 시작해도 되는지는 trade_round의 표시(S64)로만 정하고, 지금은 표의 ID가 들지
않아(TABLE_IDS_READY) 늘 거짓이다. 그래서 `grpo` 운용 시도 제안은 돌지 않고 `before_training`으로 닫힌다.

@doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
"""

import datetime as dt
import fcntl
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.agents.files import read_json
from roboframework.agents.proposals import (
    ExecuteOutcome,
    MarkState,
    Proposal,
    ProposalKind,
    ProposalQueue,
)
from roboframework.agents.schedule import Window
from roboframework.agents.settings import AgentSettings

# 월 재학습(M6-T4)의 잠금 파일. 기록 폴더 옆의 `retrain/` 안이다. 없으면 실행기가 만들어 쥔다(먼저 쥔 쪽이 이김).
# @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
RETRAIN_LOCK_NAME = "retrain.lock"
# 처리 표시의 결과에 옮기는 칸(열린 구간의 값만, 홀드아웃·확인 없음).
# @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
ALLOCATION_RESULT_FIELDS = ("kind", "allocation", "status", "quarter", "setting_id", "rule", "summary")
# `allocate`가 바퀴 사이에서 멈췄을 때 낼 종료 코드(experiments에 바람, `--stop-at`).
# @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
EXIT_PAUSED = 3
# `allocate`가 시도로 적기 앞에 거절했을 때의 종료 코드(S64의 표시가 없음, 읽기 검사).
# @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
EXIT_REFUSED = 2
# 닫지 않고 이번 회차만 쉬는 까닭: S64의 표시를 읽지 못했다(trade_phase의 까닭과 같은 이름).
# @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
GATE_BROKEN = "gate_broken"
_RECORD_MAX_BYTES = 64 * 1024 * 1024


def allocation_parts(proposal: Proposal) -> tuple[int, Mapping[str, Any]]:
    """운용 시도 제안의 파일 `{"prediction": <예측 시도 번호>, "setting": <운용 설정>}`. 틀리면 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    file = proposal.file
    prediction, setting = file.get("prediction"), file.get("setting")
    if set(file) != {"prediction", "setting"} or isinstance(prediction, bool) or not isinstance(prediction, int) \
            or prediction < 1 or not isinstance(setting, Mapping):
        raise ValueError("an allocation proposal must be {\"prediction\": <number>, \"setting\": {...}}")
    return prediction, setting


def is_training(proposal: Proposal) -> bool:
    """강화학습(`grpo`)의 운용 시도 제안인가. 모양이 틀리면 거짓(거절은 allocation_refusal이 함).

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    try:
        return allocation_parts(proposal)[1].get("rule") == "grpo"
    except ValueError:
        return False


def allocation_refusal(proposal: Proposal, settings: AgentSettings, *, gate_dir: Path | None, agents_root: Path,
                       now: dt.datetime, others: Sequence[Path] = ()) -> str | None:
    """돌리지 않고 닫는 까닭. 운용 시도 제안이 아니면 None. `trade_agent_off`(설정 `[enable] trade_agent`가 끔. 끈
    동안 실행기는 운용 시도를 보지 않으므로 켜 둔 동안 started였던 것에만 씀), `not_allocation`(파일의 모양), `not_a_setting`(지금의 읽기
    함수가 받지 않음), `too_long`(끝날 어림 40시간 넘음), `before_training`(`grpo`인데 S64의 때가 학습을 허락하지 않음:
    표시가 없음, 두 층이 통과하지 않음, 표의 ID가 들지 않음). GATE_BROKEN은 `grpo`인데 표시를 읽지 못한 것이다: 없는
    것과 달리 닫지 않고 이번 회차만 쉰다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents.trade import (
        MAX_HOURS,
        ProposalProblem,
        estimate_hours,
        normal_setting,
    )
    from roboframework.agents.trade_round import (
        gate_file,
        trade_phase,
        training_allowed,
    )

    if proposal.kind is not ProposalKind.ALLOCATION:
        return None
    if not settings.trade_agent:
        return "trade_agent_off"
    try:
        _, setting = allocation_parts(proposal)
    except ValueError:
        return "not_allocation"
    try:
        document, _ = normal_setting(setting)
    except ProposalProblem:
        return "not_a_setting"
    if estimate_hours(document) > MAX_HOURS:
        return "too_long"
    if document.get("rule") == "grpo":
        phase, skipped = trade_phase(enabled=True, gate_path=gate_file(gate_dir, agents_root, others),
                                     table_finished_on=None, now=now)
        if skipped == GATE_BROKEN:
            return GATE_BROKEN
        if not training_allowed(phase):
            return "before_training"
    return None


def round_seconds(proposal: Proposal) -> float:
    """창 안에 들어야 하는 한 걸음의 어림(초): 학습이 없는 시도는 시도 전체(SIMPLE_HOURS), `grpo`는 한 바퀴(끝날
    어림 ÷ (rounds × folds)). 읽지 못하면 40시간(들지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents.trade import (
        GRPO_DEFAULTS,
        MAX_HOURS,
        ProposalProblem,
        estimate_hours,
        normal_setting,
    )

    try:
        document, _ = normal_setting(allocation_parts(proposal)[1])
    except (ValueError, ProposalProblem):
        return float(MAX_HOURS * 3600)
    hours = estimate_hours(document)
    if document.get("rule") == "grpo":
        values = {**GRPO_DEFAULTS, **dict(document.get("values") or {})}
        hours = hours / (int(values["rounds"]) * int(values["folds"]))
    return float(hours * Decimal(3600))


def allocation_fits(window: Window | None, moment: dt.datetime, proposal: Proposal) -> bool:
    """운용 시도를 지금 시작하거나 이어도 한 걸음(round_seconds)이 창의 끝 안인지.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    return window is not None and moment + dt.timedelta(seconds=round_seconds(proposal)) <= window.end


def allocation_command(proposal: Proposal, file: Path, *, prediction: int, journal_dir: Path, settings_file: Path,
                       data_dir: Path, allocation_dir: Path, screening_dir: Path, reason: str,
                       stop_at: dt.datetime | None, trade_gate_dir: Path | None) -> list[str]:
    """부를 명령 `python -m roboframework.experiments allocate <예측 번호> <설정 파일> …`. 인자는 코드가 정한다(홀드아웃,
    확인, 장치는 없다). stop_at은 `grpo`일 때 바퀴 사이에서 멈출 시각이다(`--stop-at`). trade_gate_dir는
    `grpo`일 때 S64 표시의 폴더다(`--trade-gate-dir`. 환경으로는 넘기지 않으므로 없으면 명령이 거절한다).

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    argv = [sys.executable, "-m", "roboframework.experiments", "allocate", str(prediction), str(file),
            "--data-dir", str(data_dir), "--journal-dir", str(journal_dir), "--settings", str(settings_file),
            "--screening-dir", str(screening_dir), "--allocation-dir", str(allocation_dir),
            "--reason", reason, "--proposed-by", proposal.proposed_by]
    if stop_at is not None:
        argv += ["--stop-at", stop_at.isoformat()]
    if trade_gate_dir is not None:
        argv += ["--trade-gate-dir", str(trade_gate_dir)]
    return argv


def allocation_result(folder: Path, number: int) -> dict[str, Any]:
    """운용 시도 기록 하나에서 허락한 칸만(ALLOCATION_RESULT_FIELDS): 번호, 상태, 분기, 설정 ID, 규칙. 18.3의 값은
    단계 2가 보기로 옮긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    entry = folder / f"{number:06d}"
    record = read_json(entry / "proposal.json", _RECORD_MAX_BYTES) or {}
    result = read_json(entry / "result.json", _RECORD_MAX_BYTES) or {}
    experiment = record.get("experiment") if isinstance(record.get("experiment"), Mapping) else {}
    setting = experiment.get("setting") if isinstance(experiment.get("setting"), Mapping) else {}
    details = {"kind": "allocation", "allocation": number, "status": result.get("status", "unfinished"),
               "quarter": record.get("quarter"), "setting_id": record.get("experiment_id"),
               "rule": setting.get("rule"), "summary": f"allocation {number}"}
    return {key: details[key] for key in ALLOCATION_RESULT_FIELDS}


def resume_refusal(folder: Path, number: int, *, settings_file: Path, now: dt.datetime) -> str | None:
    """멈춘 운용 시도 기록을 `allocate`가 더는 잇지 못하는 까닭. 기록의 연구 설정 ID가 지금 파일의 것과 다르면
    `settings_changed`, 분기가 now의 것과 다르면 `quarter_changed`, 아니면(알 수 없을 때도) None.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.backtest import ResearchSettings
    from roboframework.experiments.journal import quarter_at

    record = read_json(folder / f"{number:06d}" / "proposal.json", _RECORD_MAX_BYTES) or {}
    try:
        settings_id = ResearchSettings.from_json(settings_file.read_text(encoding="utf-8")).id
    except (OSError, ValueError, TypeError, KeyError):
        settings_id = None
    if settings_id is not None and record.get("settings_id") not in (None, settings_id):
        return "settings_changed"
    if record.get("quarter") not in (None, quarter_at(now)):
        return "quarter_changed"
    return None


def hold_retrain_lock(journal_dir: Path) -> int | None:
    """월 재학습의 잠금(`<기록 폴더>/../retrain/retrain.lock`)을 기다리지 않고 쥔다. 폴더가 없으면 만든다(파일도).
    쥐면 그 파일 기술자, 재학습이 쥐고 있거나 열 수 없으면 None(운용 시도를 시작하지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    folder = journal_dir.parent / "retrain"
    try:
        if folder.is_symlink():
            return None
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(folder / RETRAIN_LOCK_NAME, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        return None
    return descriptor



class AllocationGuard:
    """제안 실행기 한 번의 운용 시도 쪽 몫: 표시 폴더(S64), 월 재학습의 잠금(운용 시도의 자식을 실제로 돌리는
    동안에만 쥠), 창의 끝(GRPO가 멈출 시각). 설정 `[enable] trade_agent`를 켰을 때만 만든다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """

    def __init__(self, settings: AgentSettings, *, journal_dir: Path, gate_dir: Path | None, agents_root: Path,
                 stop_at: Callable[[], dt.datetime], now: Callable[[], dt.datetime],
                 others: Sequence[Path] = ()) -> None:
        self.settings = settings
        self.others = tuple(others)
        self.journal_dir = journal_dir
        self.gate_dir = gate_dir
        self.agents_root = agents_root
        self.stop_at = stop_at
        self.now = now
        self._lock: int | None = None

    @property
    def allocation_dir(self) -> Path:
        """운용 시도 기록(`<기록 폴더>/../allocations`, experiments의 처음 값과 같음)."""
        return self.journal_dir.parent / "allocations"

    def refusal(self, proposal: Proposal) -> str | None:
        """지금 시각으로 allocation_refusal."""
        return allocation_refusal(proposal, self.settings, gate_dir=self.gate_dir, agents_root=self.agents_root,
                                  now=self.now(), others=self.others)

    def can_pick(self, proposal: Proposal) -> bool:
        """새 운용 시도를 이번 회차에 골라도 되나: 표시를 읽지 못한 것이 아니고 월 재학습이 잠금을 쥐지 않음."""
        return self.refusal(proposal) != GATE_BROKEN and self.retrain_free()

    def retrain_free(self) -> bool:
        """월 재학습이 잠금을 쥐고 있지 않은가(쥐어 보고 곧 놓음. 고를 때 쓴다)."""
        if self._lock is not None:
            return True
        descriptor = hold_retrain_lock(self.journal_dir)
        if descriptor is None:
            return False
        os.close(descriptor)
        return True

    def hold_retrain(self) -> bool:
        """자식을 돌리기 바로 앞에 월 재학습의 잠금을 쥔다(release_retrain까지). 쥐었나."""
        if self._lock is None:
            self._lock = hold_retrain_lock(self.journal_dir)
        return self._lock is not None

    def release_retrain(self) -> None:
        """쥔 재학습의 잠금을 놓는다."""
        self.close()

    def descriptors(self) -> tuple[int, ...]:
        """자식에게 물려줄 잠금(쥐었으면 재학습의 잠금)."""
        return () if self._lock is None else (self._lock,)

    def close(self) -> None:
        """쥔 잠금을 푼다."""
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None


def close_refused(queue: ProposalQueue, guard: AllocationGuard, moment: dt.datetime) -> list[ExecuteOutcome]:
    """표시가 없는 운용 시도 제안 가운데 돌리지 않을 것(allocation_refusal)을 refused로 닫는다(started를 쓰기 전이라
    한 주의 셈에 들지 않음). GATE_BROKEN이면 표시를 쓰지 않고 `skipped`로만 알린다. 다룬 것.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    closed = []
    for item in queue.pending(moment):
        if item.mark is not None or item.proposal is None or item.proposal.kind is not ProposalKind.ALLOCATION:
            continue
        reason = guard.refusal(item.proposal)
        if reason == GATE_BROKEN:
            closed.append(ExecuteOutcome(item.agent, item.number, "skipped", reason))
        elif reason is not None:
            queue.write_mark(item.agent, item.number, MarkState.REFUSED, at=moment, reason=reason,
                             kind=str(item.proposal.kind))
            closed.append(ExecuteOutcome(item.agent, item.number, MarkState.REFUSED, reason))
    return closed
