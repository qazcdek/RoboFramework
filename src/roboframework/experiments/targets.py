"""모의 매매가 장 시작 전에 부를 그날의 목표 비중을 만들고 파일로 둔다.

@doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
"""

import enum
import json
import multiprocessing
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path

from roboframework.backtest import (
    DailyMarketData,
    LiveTargets,
    ResearchSettings,
    make_live_targets,
)
from roboframework.market import Instrument, require_aware
from roboframework.models import (
    Experiment,
    TargetWeights,
    experiment_from_json,
    experiment_to_json,
)

from .journal import Attempt, AttemptStatus, ExperimentJournal, quarter_at
from .runner import _describe, _work

type LoadQuotes = Callable[[date], DailyMarketData]
type ReadIndexDays = Callable[[date], Sequence[date]]

_FORMAT = "roboframework.daily-targets"
_FORMAT_VERSION = 1
# 이 안에 KOSPI 종가가 없으면 지수 수집이 멈춘 것으로 본다. 가장 긴 연휴보다 넉넉하다.
_CALENDAR_DAYS = 10


class RefusalReason(enum.StrEnum):
    """목표를 내지 않은 까닭.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    STALE_CALENDAR = "stale_calendar"
    STALE_QUOTES = "stale_quotes"
    NO_ATTEMPT = "no_attempt"
    CANNOT_RERUN = "cannot_rerun"
    FAILED = "failed"

    @property
    def is_stale(self) -> bool:
        """시세가 갱신되지 않아 낸 것이면 참."""
        return self in (RefusalReason.STALE_CALENDAR, RefusalReason.STALE_QUOTES)


class TargetsRefused(Exception):
    """목표를 내지 않는다. 주문하지 않는 쪽이다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def __init__(self, reason: RefusalReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason

    def __reduce__(self) -> tuple[object, ...]:
        # 새 프로세스에서 부른 쪽으로 넘길 수 있게 한다.
        return (TargetsRefused, (self.reason, str(self)))


@dataclass(frozen=True, slots=True, kw_only=True)
class ChosenAttempt:
    """목표를 낼 시도와 고른 방법.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    attempt: Attempt
    experiment: Experiment
    chosen_by: str
    ranking_quarter: str | None


def choose_attempt(
    journal: ExperimentJournal, settings: ResearchSettings, day: date, number: int | None = None
) -> ChosenAttempt:
    """순위 1위나 고른 번호의 시도. 쓸 수 없으면 TargetsRefused.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    if number is None:
        attempt, quarter = _top_attempt(journal, settings, day)
        chosen_by = "ranking"
    else:
        attempt, quarter = _numbered_attempt(journal, settings, number), None
        chosen_by = "user"
    if attempt.members or attempt.is_portfolio_trial or attempt.is_allocation_trial:
        raise TargetsRefused(
            RefusalReason.CANNOT_RERUN,
            f"attempt {attempt.number} is not one experiment and cannot be trained again",
        )
    experiment = experiment_from_json(json.dumps(attempt.experiment))
    if not experiment.is_tradable:
        raise TargetsRefused(
            RefusalReason.CANNOT_RERUN, f"attempt {attempt.number} predicts something not tradable"
        )
    return ChosenAttempt(
        attempt=attempt, experiment=experiment, chosen_by=chosen_by, ranking_quarter=quarter
    )


def find_close_day(
    day: date,
    index_days: Sequence[date],
    quote_days: Sequence[date],
    close: date | None = None,
) -> date:
    """결정하는 날. KOSPI 종가나 시세가 갱신되지 않았으면 TargetsRefused.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    before = sorted(item for item in index_days if item < day)
    if close is not None:
        if close >= day or close not in before:
            raise ValueError(f"--close {close} must be a day with a KOSPI close before {day}")
    elif not before or before[-1] < day - timedelta(days=_CALENDAR_DAYS):
        raise TargetsRefused(
            RefusalReason.STALE_CALENDAR,
            f"no KOSPI close in the {_CALENDAR_DAYS} days before {day}; collect index closes",
        )
    found = close or before[-1]
    last = max((item for item in quote_days if item <= found), default=None)
    if last != found:
        raise TargetsRefused(
            RefusalReason.STALE_QUOTES,
            f"the prices of {found} are not stored yet (last stored day: {last})",
        )
    return found


class TargetsBook:
    """주문할 날마다 목표 파일 하나를 둔다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._directory = Path(directory)

    def path(self, day: date) -> Path:
        """그날 파일의 경로."""
        return self._directory / f"{day.isoformat()}.json"

    def read(self, day: date) -> dict[str, object] | None:
        """그날 파일의 내용. 없으면 None."""
        path = self.path(day)
        if not path.exists():
            return None
        content = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(content, dict) or (
            content.get("format"),
            content.get("format_version"),
        ) != (_FORMAT, _FORMAT_VERSION):
            raise ValueError(f"{path} is not a daily targets file")
        return content

    def write(self, day: date, document: Mapping[str, object]) -> None:
        """다 쓴 뒤 바꿔 넣는다. 이미 있으면 ValueError."""
        path = self.path(day)
        if path.exists():
            raise ValueError(f"{path} already exists")
        self._directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)


def make_daily_targets(
    *,
    journal: ExperimentJournal,
    settings: ResearchSettings,
    book: TargetsBook,
    day: date,
    load_data: LoadQuotes,
    index_days: ReadIndexDays,
    number: int | None = None,
    close: date | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, object]:
    """그날 목표를 만들어 파일로 두고 내용을 돌려준다. 이미 있으면 그것을 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    saved = book.read(day)
    if saved is not None:
        wanted = {
            "attempt": number,
            "settings_id": settings.id,
            "close_day": None if close is None else close.isoformat(),
        }
        for name, value in wanted.items():
            if value is not None and saved[name] != value:
                raise ValueError(
                    f"the targets of {day} were made with {name} {saved[name]}, not {value}; "
                    f"move {book.path(day)} away to make them again"
                )
        return saved
    chosen = choose_attempt(journal, settings, day, number)
    # 시세는 새 프로세스에서 연다. 여기서는 KOSPI 종가로 결정하는 날만 정한다.
    close_day = _calendar_close(day, list(index_days(day)), close)
    outcome = _run_process(
        partial(
            _make_in_process,
            load_data,
            day,
            close_day,
            experiment_to_json(chosen.experiment),
            settings.to_json(),
        )
    )
    if isinstance(outcome, TargetsRefused):
        raise outcome
    if not isinstance(outcome, dict):
        raise TargetsRefused(RefusalReason.FAILED, str(getattr(outcome, "error", outcome)))
    created_at = require_aware((clock or (lambda: datetime.now(UTC)))(), "clock")
    document = _document(day, chosen, settings, outcome, created_at)
    book.write(day, document)
    return document


def _calendar_close(day: date, index_days: Sequence[date], close: date | None) -> date:
    """KOSPI 종가만으로 결정하는 날을 정한다. 시세는 아직 보지 않는다."""
    before = sorted(item for item in index_days if item < day)
    found = close or (before[-1] if before else None)
    # 시세의 거래일을 결정하는 날 하나로 두어 달력만 검사한다.
    return find_close_day(day, index_days, [found] if found else [], close)


def _make_in_process(
    load_data: LoadQuotes, day: date, close_day: date, experiment: str, settings: str
) -> dict[str, object] | TargetsRefused:
    """시세를 열어 그날 원주가가 있는지 보고 목표를 낸다. 읽기 전용 매핑은 넘길 수 없어 글로 바꾼다."""
    data = load_data(close_day)
    try:
        find_close_day(day, [close_day], data.trading_days(), close_day)
    except TargetsRefused as refused:
        return refused
    return _live_parts(
        make_live_targets(
            data=data,
            close_day=close_day,
            experiment=experiment_from_json(experiment),
            settings=ResearchSettings.from_json(settings),
        )
    )


def _run_process(work: Callable[[], object]) -> object:
    """새 프로세스에서 일을 하고 결과나 오류를 받는다."""
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_work, args=(sender, work))
    try:
        process.start()
        sender.close()
        try:
            outcome = receiver.recv()
        except EOFError:
            process.join()
            raise TargetsRefused(
                RefusalReason.FAILED,
                f"the process ended without a result, exit code {process.exitcode}",
            ) from None
        process.join()
        return outcome
    except KeyboardInterrupt:
        process.terminate()
        raise
    except TargetsRefused:
        raise
    except Exception as problem:
        raise TargetsRefused(RefusalReason.FAILED, _describe(problem)) from problem
    finally:
        receiver.close()


def _top_attempt(
    journal: ExperimentJournal, settings: ResearchSettings, day: date
) -> tuple[Attempt, str]:
    moment = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
    quarter = quarter_at(moment)
    quarters = sorted(
        {
            attempt.quarter
            for attempt in journal.attempts()
            if attempt.settings_id == settings.id and attempt.quarter <= quarter
        },
        reverse=True,
    )
    for found in quarters:
        ranked = journal.ranking(settings.id, found).attempts
        if ranked:
            return ranked[0], found
    raise TargetsRefused(
        RefusalReason.NO_ATTEMPT,
        f"no attempt is ranked for the research settings {settings.id[:12]} up to {quarter}",
    )


def _numbered_attempt(
    journal: ExperimentJournal, settings: ResearchSettings, number: int
) -> Attempt:
    if isinstance(number, bool) or not isinstance(number, int):
        raise TypeError(f"number must be int, got {type(number).__name__}")
    if number not in {attempt.number for attempt in journal.attempts()}:
        raise TargetsRefused(RefusalReason.NO_ATTEMPT, f"no attempt with the number {number}")
    attempt = journal.read(number)
    if attempt.status is not AttemptStatus.SUCCEEDED:
        raise TargetsRefused(RefusalReason.NO_ATTEMPT, f"attempt {number} did not succeed")
    if attempt.settings_id != settings.id:
        raise TargetsRefused(
            RefusalReason.NO_ATTEMPT, f"attempt {number} was run with other research settings"
        )
    return attempt


def _document(
    day: date,
    chosen: ChosenAttempt,
    settings: ResearchSettings,
    parts: Mapping[str, object],
    created_at: datetime,
) -> dict[str, object]:
    return {
        "format": _FORMAT,
        "format_version": _FORMAT_VERSION,
        "day": day.isoformat(),
        "attempt": chosen.attempt.number,
        "experiment_id": chosen.attempt.experiment_id,
        "settings_id": settings.id,
        "chosen_by": chosen.chosen_by,
        "ranking_quarter": chosen.ranking_quarter,
        "created_at": created_at.astimezone(UTC).isoformat(),
        **parts,
    }


def _live_parts(targets: LiveTargets) -> dict[str, object]:
    return {
        "close_day": targets.close_day.isoformat(),
        "target": _weights(targets.target),
        "tranches": [
            {
                "choice_day": item.choice_day.isoformat(),
                "chooses_today": item.chooses_today,
                **_weights(item.target),
            }
            for item in targets.tranches
        ],
        "predictions": {
            "prediction_name": targets.predictions.prediction_name,
            "days": {
                choice.isoformat(): [
                    {**_instrument(item), "prediction": value}
                    for item, value in sorted(
                        targets.predictions.on(choice).items(), key=lambda pair: pair[0].symbol
                    )
                ]
                for choice in targets.predictions.days
            },
        },
    }


def _weights(target: TargetWeights) -> dict[str, object]:
    return {
        "weights": [
            {**_instrument(item), "weight": _plain(weight)}
            for item, weight in sorted(target.weights.items(), key=lambda pair: pair[0].symbol)
            if weight > 0
        ],
        "cash": _plain(sum(target.cash.values(), Decimal(0))),
    }


def _instrument(item: Instrument) -> dict[str, str]:
    return {"market": item.market.value, "asset_class": item.asset_class.value, "symbol": item.symbol}


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) if value else "0"
