"""두 층의 잠근 시험이 함께 쓰는 것: 한 후보를 홀드아웃에서 한 번 재고, 관문 5를 셈해 장부에 적는 차례와 장부의 읽기.

@doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
"""

import dataclasses
import fcntl
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from roboframework.backtest import (
    DailyMarketData,
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutLedger,
    HoldoutSplit,
    PastMarketData,
    ResearchSettings,
    quarter_of,
    split_holdout,
)
from roboframework.backtest.gate_measure import GateMeasure
from roboframework.backtest.holdout import read_returns
from roboframework.market import Market, require_aware

from .acceptance import AcceptanceCriteria
from .confirmation_run import pooled_cost_gate, save_returns
from .counted_run import (
    LocalSession,
    ProcessSession,
    failure_text,
    require_loader,
    require_writable_folder,
    run_recorded,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class LockedVerdict:
    """잠근 시험이 보이는 것. 홀드아웃의 값은 넣지 않는다. 관문 4를 지나지 못하면 관문 5는 None이다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    candidate_id: str
    holdout_passed: bool
    cost_passed: bool | None
    failed_conditions: tuple[str, ...]
    attempt_count: int
    start: date
    day_count: int

    @property
    def is_accepted(self) -> bool:
        """관문 4와 5를 모두 지나 그 층의 합격이면 참."""
        return self.holdout_passed and self.cost_passed is True

    def to_document(self) -> dict[str, object]:
        """명령이 출력하는 JSON 값."""
        return {
            "candidate_id": self.candidate_id,
            "outcome": "passed" if self.is_accepted else "failed",
            "measured": {"start": self.start.isoformat(), "day_count": self.day_count},
            "gates": {"holdout": self.holdout_passed, "cost": self.cost_passed},
            "failed_conditions": list(self.failed_conditions),
            "holdout_count": self.attempt_count,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TestedCandidate:
    """장부에서 읽은, 끝난 잠근 시험. failure가 None이면 그 층의 합격이고, day는 관문 5를 지난 날이다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    started_at: datetime
    day: date
    failure: str | None
    provisional: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LockedCandidate:
    """시험할 후보 하나. facts는 장부의 measures에 더 적을, 재기 전에 아는 것이다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    candidate_id: str
    layer: int
    title: str
    version: str
    # 관문 5가 모을 확인 구간의 수익 파일.
    confirmed_returns: Path
    model_sha256: str
    facts: Mapping[str, object]


class LockedRun:
    """한 후보를 홀드아웃에서 한 번 재고 관문 4와 5를 판정해 홀드아웃 장부에 적는다. 두 층이 함께 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    def __init__(
        self,
        *,
        data: DailyMarketData,
        settings: ResearchSettings,
        directory: str | os.PathLike[str],
        criteria: AcceptanceCriteria,
        load_data: Callable[[], DailyMarketData] | None = None,
        clock: Callable[[], datetime] | None = None,
        create_ledger: bool = False,
    ) -> None:
        if not isinstance(settings, ResearchSettings):
            raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
        if load_data is not None:
            require_loader(load_data)
        self.settings = settings
        self.criteria = criteria
        self.ledger = HoldoutLedger(directory, limit=settings.holdout_limit)
        self._data = data
        self._directory = Path(directory)
        self._load_data = load_data
        self._clock = clock or (lambda: datetime.now(UTC))
        self._create_ledger = create_ledger
        # 부르는 쪽이 지난 분기의 경계를 주어 그 분기의 상한을 피하지 못하게 직접 정한다.
        today = require_aware(self._clock(), "clock").astimezone(Market.KR.timezone).date()
        self._quarter = quarter_of(today)
        self.split = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days)

    def run(
        self,
        candidate: LockedCandidate,
        *,
        prepare: Callable[..., object],
        measure: Callable[..., object],
        arguments: tuple,
        judge: Callable[[Mapping[str, object]], tuple[dict[str, object], tuple[str, ...]]],
        follow: Callable[..., object] | None = None,
        more: Callable[[Mapping[str, object], object, str | None], Mapping[str, object]] = lambda *_: {},
    ) -> tuple[LockedVerdict, dict[str, object]]:
        """미리 알 수 있는 실패는 적기 전에 거절하고, 준비를 마치면 적은 뒤에만 홀드아웃을 잰다.

        prepare(시세, 설정, *arguments, 경계)와 measure(준비한 것)는 모듈의 함수다. 잰 값의 `candidate`가 후보다.
        judge는 관문 4의 값과 지키지 못한 조건을 낸다. 보일 것과 장부의 measures를 준다.

        follow(준비한 것)는 후보의 수익을 남기고 판정한 뒤에 이어 잰다. more(잰 값, 이어 잰 것, 재지 못한 까닭)는
        장부에 더 적을 값을 낸다. 이어 재다 실패하거나, 새 프로세스가 죽거나, Ctrl+C로 멈춰도 후보의 판정은 적는다.
        """
        name = candidate.candidate_id
        confirmed = candidate.confirmed_returns
        if read_returns(confirmed) is None:
            raise ValueError(f"the returns of the confirmation {confirmed} are missing, so gate 5 cannot be measured")
        self._prepare_folder()
        started = self._attempt(candidate)
        self.ledger.require_open(started)
        returns = self.ledger.returns_path(started)
        if returns.exists():
            raise ValueError(f"a returns file for {name} already exists without a ledger record")
        require_writable_folder(returns.parent)
        with hold_test(self._directory, name):
            given = (self.settings.to_json(), *arguments, self.split)
            # 준비는 홀드아웃의 날을 예측하거나 돌리지 않는다. 여기서 실패하면 세지 않는다.
            session = (
                ProcessSession(self._load_data, prepare, measure, given, follow)
                if self._load_data is not None
                else LocalSession(prepare(self._data, *given), measure, follow)
            )
            interrupted = False
            started = self._attempt(candidate)

            def check() -> None:
                if started.quarter != self._quarter:
                    raise ValueError(f"the holdout of {self._quarter} is over; run the command again")
                # 다른 분기의 장부에 적힌 것은 begin이 보지 않는다.
                require_not_tested(self.ledger, name)
                require_writable_folder(returns.parent)

            def finish(found: Mapping[str, object]) -> tuple[HoldoutAttempt, tuple[LockedVerdict, dict[str, object]]]:
                nonlocal interrupted
                measured: GateMeasure = found["candidate"]  # type: ignore[assignment]
                values, failed = judge(found)
                # 판정을 적기 전에 날마다의 수익을 남긴다. 관문 5는 두 파일로만 잰다.
                saved = save_returns(returns, measured)
                cost = None
                if not failed:
                    cost = pooled_cost_gate(confirmed, returns, criteria=self.criteria)
                    if not cost["passed"]:
                        failed = ("cost",)
                followed, problem = None, None
                if follow is not None:
                    try:
                        followed = session.follow()
                    except BaseException as error:  # noqa: BLE001 - 한 번뿐인 후보의 판정을 잃지 않는다
                        interrupted = isinstance(error, KeyboardInterrupt)
                        problem = failure_text(error)
                measures = {
                    "layer": candidate.layer,
                    **{key: value for key, value in candidate.facts.items() if key != "provisional"},
                    "model_sha256": candidate.model_sha256,
                    "criteria_version": self.criteria.version,
                    # 공통 코드로 옮기기 앞의 장부와 같은 차례다.
                    **{key: value for key, value in candidate.facts.items() if key == "provisional"},
                    "holdout": values,
                    "cost": cost,
                    "failed_conditions": list(failed),
                    "returns_saved": saved,
                    **more(found, followed, problem),
                    "judged_on": self._clock().astimezone(Market.KR.timezone).date().isoformat(),
                }
                verdict = LockedVerdict(
                    candidate_id=name,
                    holdout_passed=bool(values["passed"]),
                    cost_passed=None if cost is None else bool(cost["passed"]),
                    failed_conditions=failed,
                    attempt_count=self.ledger.count(),
                    start=measured.start,
                    day_count=len(measured.benchmark),
                )
                finished = dataclasses.replace(
                    started, passed=bool(values["passed"]), metrics=measured.backtest.metrics, measures=measures
                )
                return finished, (verdict, measures)

            try:
                shown = run_recorded(
                    self.ledger, session, started, finish, check=check, name=f"the locked test of {name}"
                )
            finally:
                if follow is not None:
                    # 후보를 판정하다 실패했으면 이어 재던 프로세스가 남아 있다.
                    session.stop()
            if interrupted:
                raise KeyboardInterrupt
            return shown

    def _prepare_folder(self) -> None:
        """장부의 기록이 하나도 없으면 새로 만든다고 밝혔을 때만 쓴다. 잘못 친 경로에서 횟수를 처음부터 세지 않게 한다."""
        if not self._create_ledger and self.ledger.count() == 0:
            raise ValueError(
                f"the holdout folder {self._directory} has no record; say that a new ledger is wanted to use it"
            )
        self._directory.mkdir(parents=True, exist_ok=True)

    def _attempt(self, candidate: LockedCandidate) -> HoldoutAttempt:
        return HoldoutAttempt(
            experiment_id=candidate.candidate_id,
            model_name=candidate.title,
            model_version=candidate.version,
            split=self.split,
            started_at=self._clock(),
        )


def holdout_data(data: DailyMarketData, split: HoldoutSplit) -> PastMarketData:
    """홀드아웃의 끝까지만 보이는 시세. 첫날과 끝날이 없으면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """
    visible = PastMarketData(data, split.holdout_end)
    days = visible.trading_days()
    if split.holdout_start not in days or days[-1] != split.holdout_end:
        raise ValueError(f"the data does not have the holdout from {split.holdout_start} to {split.holdout_end}")
    return visible


def require_not_tested(ledger: HoldoutLedger, candidate: str) -> None:
    """어느 분기에든 이 후보의 잠근 시험이 있으면 언제 어떻게 끝났는지와 함께 HoldoutAlreadyUsedError.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    for item in ledger.find(candidate):
        if not item.is_finished:
            result = "not finished (counted once)"
        elif item.error is None and "failed_conditions" not in (item.measures or {}):
            # 관문을 두기 전의 평가다. 홀드아웃을 이미 본 것이라 다시 시험하지 않는다.
            result = "measured by an older evaluation"
        else:
            failure = _failure(item)
            result = "passed" if failure is None else failure
        raise HoldoutAlreadyUsedError(
            f"candidate {candidate} already had its locked test at {item.started_at.isoformat()}: {result}"
        )


def read_tested(directory: str | os.PathLike[str], candidate: str) -> TestedCandidate | None:
    """장부에서 이 후보의 잠근 시험이 어떻게 끝났는지 읽는다. 없거나 지금 돌고 있으면 None이다.

    끝나지 않은 기록은 돌고 있는 시험이 없으면 죽은 것이라 지나지 못한 것으로 본다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    ledger = HoldoutLedger(directory, limit=1)
    if not ledger.find(candidate):
        return None
    try:
        with hold_test(directory, candidate):
            # 잠금을 쥔 뒤에 읽어야, 방금 끝난 시험을 죽은 것으로 보지 않는다.
            attempt = ledger.find(candidate)[0]
    except ValueError:
        return None
    measures = attempt.measures or {}
    judged_on = measures.get("judged_on")
    return TestedCandidate(
        started_at=attempt.started_at,
        # 끝내지 못했거나 오류로 끝난 것은 판정한 날이 없어 시작한 날이다.
        day=attempt.started_at.astimezone(Market.KR.timezone).date()
        if judged_on is None
        else date.fromisoformat(str(judged_on)),
        failure=_failure(attempt) if attempt.is_finished else "the locked test did not finish",
        provisional=measures.get("provisional"),  # type: ignore[arg-type]
    )


@contextmanager
def hold_test(directory: str | os.PathLike[str], candidate: str) -> Iterator[None]:
    """이 후보의 시험이 도는 동안 잠금 파일을 쥔다. 다른 프로세스가 쥐고 있으면 ValueError. 죽으면 저절로 풀린다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    with (Path(directory) / f".{candidate}.lock").open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"the locked test of {candidate} is running in another process") from None
        yield


def _failure(attempt: HoldoutAttempt) -> str | None:
    """끝난 시험이 지나지 못한 까닭. 조건의 이름만 적고 값은 적지 않는다. 지났으면 None."""
    if attempt.error is not None:
        return "the locked test failed with an error"
    failed = (attempt.measures or {}).get("failed_conditions")
    if not isinstance(failed, list):
        raise ValueError(f"the holdout record of {attempt.experiment_id} is not a locked test of layer 1 or 2")
    if not failed:
        return None
    gate = 5 if attempt.passed else 4
    return f"failed gate {gate} ({', '.join(failed)})"
