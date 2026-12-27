"""합격한 1층을 2016년부터의 모든 날로 다시 배워 목표를 낼 때: 자격, 시험한 길이로 배운 것과의 견줌, 그 기록.

@doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
"""

import json
import os
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from roboframework.backtest import (
    DailyMarketData,
    HoldoutLedger,
    PastMarketData,
    PredictionTable,
    ResearchSettings,
    Strategy,
    daily_returns,
    run_backtest,
    run_benchmark,
)
from roboframework.backtest.gate_measure import market_adjusted
from roboframework.backtest.predictions import refuse_tool_columns
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import Experiment, TargetWeights
from roboframework.models._ranks import rank_correlation
from roboframework.models.screening import daily_mean
from roboframework.storage.files import write_atomically

from .acceptance import CRITERIA, AcceptanceCriteria, may_enter
from .confirmation import ConfirmationLedger
from .confirmation_run import CONFIRMATION_FIRST_DAY, confirmation_candidate
from .trade_gate import accepted_candidates

# 배우기 시작하는 날. 폐지 종목까지 든 자료의 첫날이다.
# @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
FULL_HISTORY_FIRST_DAY = CONFIRMATION_FIRST_DAY
# 두 길이를 견주는 때(견줄 수 있는 거래일의 수). 두 번뿐이다.
# @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
LENGTH_CHECK_DAYS = (63, 126)
_CHECK_LAG = 5
_REVERT_T = -2.0
_FORMAT = "roboframework.full-history"
_FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class FullHistory:
    """모든 날로 다시 배우게 하는 설정: 긴 시세를 여는 함수와 자격을 볼 두 장부의 폴더.

    load_data는 결정하는 날을 받아 first_day부터 그날까지의 시세를 연다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """

    load_data: Callable[[date], DailyMarketData]
    confirmation_directory: str | os.PathLike[str]
    holdout_directory: str | os.PathLike[str]
    first_day: date = FULL_HISTORY_FIRST_DAY


def require_eligible(
    full: FullHistory, experiment: Experiment, settings: ResearchSettings, *, criteria: AcceptanceCriteria = CRITERIA
) -> None:
    """이 실험이 지금 판으로 1층에 합격했고 모의 계좌에 들어갈 자격이 있는지 장부로 본다. 아니면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """
    refuse_tool_columns(experiment, "to learn from the full history")
    candidate = confirmation_candidate([experiment.id])
    ledger = ConfirmationLedger(full.confirmation_directory)
    tests = HoldoutLedger(full.holdout_directory, limit=1).attempts()
    if candidate not in accepted_candidates(ledger, tests, layer=1, version=criteria.version):
        raise ValueError(
            f"candidate {candidate} is not accepted in layer 1 (gate 5, criteria version {criteria.version}), "
            "so it cannot learn from the full history"
        )
    if any(item.candidate_id == candidate and item.settings_id != settings.id for item in ledger.attempts()):
        raise ValueError(f"candidate {candidate} was accepted with other research settings")
    failed: set[str] = set()
    for item in tests:
        if item.experiment_id == candidate:
            # 적힌 것이 없으면 33을 바꾸는 조건을 보지 않은 것이다.
            found = (item.measures or {}).get("replacement")
            failed |= set(found["failed_conditions"]) if isinstance(found, Mapping) else {"not_measured"}
    if not may_enter(is_accepted=True, failed_replacement=failed):
        raise ValueError(f"candidate {candidate} is accepted but may not replace attempt 33: {', '.join(sorted(failed))}")


@dataclass(frozen=True, slots=True, kw_only=True)
class LengthCheck:
    """두 길이의 모델을 한 번 견준 결과. reverts가 참이면 시험한 길이로 돌아간다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """

    day_count: int
    start: date
    end: date
    t: float

    @property
    def reverts(self) -> bool:
        """긴 모델이 뚜렷이 못하면 참."""
        return self.t <= _REVERT_T

    def to_document(self) -> dict[str, object]:
        """목표 파일과 기록에 적는 JSON 값."""
        return {
            "day_count": self.day_count, "start": self.start.isoformat(), "end": self.end.isoformat(),
            "t": self.t, "reverts": self.reverts,
        }  # fmt: skip


type Weights = Mapping[Instrument, Decimal]


@dataclass(frozen=True, slots=True, kw_only=True)
class LengthRecord:
    """실험 하나의 기록: 주문할 날마다 두 길이의 모델이 낸 계좌의 목표(긴 것, 시험한 것)와 끝낸 견줌.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """

    days: Mapping[date, tuple[Weights, Weights]] = field(default_factory=dict)
    checks: tuple[LengthCheck, ...] = ()

    @property
    def is_reverted(self) -> bool:
        """시험한 길이로 돌아갔으면 참."""
        return any(check.reverts for check in self.checks)

    @property
    def is_comparing(self) -> bool:
        """아직 견줄 것이 남았으면 참."""
        return not self.is_reverted and len(self.checks) < len(LENGTH_CHECK_DAYS)

    def with_checks(self, documents: Sequence[Mapping[str, object]]) -> "LengthRecord":
        """견줌을 to_document의 값들로 바꾼 기록."""
        return replace(self, checks=tuple(_read_check(item) for item in documents))


class LengthBook:
    """목표 폴더 안의 기록(full_history.json). 실험 ID마다 하나다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.path = Path(directory) / "full_history.json"

    def read(self, experiment_id: str) -> LengthRecord:
        """그 실험의 기록. 없으면 빈 기록이고, 읽을 수 없으면 ValueError."""
        found = self._all().get(experiment_id)
        if found is None:
            return LengthRecord()
        try:
            return LengthRecord(
                days={
                    date.fromisoformat(day): (_read_weights(pair["full"]), _read_weights(pair["tested"]))
                    for day, pair in found["days"].items()
                },
            ).with_checks(found["checks"])
        except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError) as error:
            raise ValueError(f"{self.path} cannot be read: {type(error).__name__}: {error}") from error

    def write(self, experiment_id: str, record: LengthRecord) -> None:
        """그 실험의 기록을 바꿔치기로 쓴다. 다른 실험의 것은 그대로 둔다."""
        experiments = self._all() | {
            experiment_id: {
                "days": {
                    day.isoformat(): {"full": _write_weights(full), "tested": _write_weights(tested)}
                    for day, (full, tested) in sorted(record.days.items())
                },
                "checks": [check.to_document() for check in record.checks],
            }
        }
        document = {"format": _FORMAT, "format_version": _FORMAT_VERSION, "experiments": experiments}
        text = json.dumps(document, ensure_ascii=False, sort_keys=True) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_atomically(self.path, lambda temporary: temporary.write_text(text, encoding="utf-8"))

    def _all(self) -> dict[str, dict]:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError as error:
            raise ValueError(f"{self.path} is not JSON: {error}") from error
        if (
            not isinstance(document, dict)
            or (document.get("format"), document.get("format_version")) != (_FORMAT, _FORMAT_VERSION)
            or not isinstance(document.get("experiments"), dict)
        ):
            raise ValueError(f"{self.path} is not a full history record")
        return document["experiments"]


def compared_days(record: LengthRecord, trading_days: Sequence[date]) -> list[date]:
    """두 목표가 모두 있고 그날의 시세도 있는 거래일. 두 모델 모두 배우지 않고 낸 날이다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """
    # 첫 거래일은 앞 거래일이 없어 매매할 수 없다.
    return sorted(record.days.keys() & set(trading_days[1:]))


def run_due_checks(data: DailyMarketData, record: LengthRecord, settings: ResearchSettings) -> LengthRecord:
    """찬 견줌을 차례로 하고 기록에 더한다. 이미 끝낸 것은 다시 하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """
    days = compared_days(record, data.trading_days())
    while record.is_comparing:
        count = LENGTH_CHECK_DAYS[len(record.checks)]
        if len(days) < count:
            break
        record = replace(record, checks=(*record.checks, _compare(data, record, days[:count], settings)))
    return record


def _compare(
    data: DailyMarketData, record: LengthRecord, days: Sequence[date], settings: ResearchSettings
) -> LengthCheck:
    """같은 비용과 체결로 두 목표를 따라 돌려, 날마다 시장 영향을 뺀 수익의 차이(긴 것 − 시험한 것)의 깎은 t값을 낸다."""
    past = PastMarketData(data, days[-1])
    benchmark = run_benchmark(past, days[0], days[-1])
    returns = []
    for number in (0, 1):
        targets = {day: record.days[day][number] for day in days}
        runs = []
        for fill in settings.fills():
            result = run_backtest(
                data=past, strategy=_Recorded(past.trading_days(), targets), start=days[0], end=days[-1],
                initial_cash=settings.initial_cash, cost_model=settings.cost_model,
                skip_threshold=settings.skip_threshold, annualization=settings.annualization, fill=fill,
            )  # fmt: skip
            runs.append(daily_returns(result.records, initial_equity=result.initial_equity))
        returns.append(market_adjusted({day: statistics.fmean(run[day] for run in runs) for day in runs[0]}, benchmark))
    full, tested = returns
    # 목표를 내지 않은 날은 두 계좌가 앞의 보유를 그대로 든 날이라 세지 않는다.
    t = daily_mean([full[day] - tested[day] for day in days], _CHECK_LAG).t
    return LengthCheck(day_count=len(days), start=days[0], end=days[-1], t=t)


class _Recorded(Strategy):
    """주문할 날마다 적어 둔 목표를 앞 거래일 장 마감에 내는 전략. 적힌 것이 없는 날에는 매매하지 않는다."""

    def __init__(self, trading_days: Sequence[date], targets: Mapping[date, Weights]) -> None:
        self._targets = {
            before: targets[day] for before, day in zip(trading_days, trading_days[1:], strict=False) if day in targets
        }

    def trades_after(self, market: PastMarketData) -> bool:
        return market.last_day in self._targets

    def decide(self, market: PastMarketData) -> TargetWeights:
        weights = self._targets[market.last_day]
        return TargetWeights(
            as_of=market.as_of, weights=weights, cash={Currency.KRW: 1 - sum(weights.values(), Decimal(0))}
        )


def last_rank_correlation(full: PredictionTable, tested: PredictionTable) -> dict[str, object] | None:
    """두 길이의 모델이 가장 늦은 날에 낸 예측의 순위 상관. 사람에게 보이기만 한다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """
    day = max(full.days.keys() & tested.days.keys(), default=None)
    if day is None:
        return None
    one, other = full.on(day), tested.on(day)
    items = sorted(one.keys() & other.keys(), key=lambda item: item.symbol)
    value = rank_correlation([one[item] for item in items], [other[item] for item in items]) if items else None
    return {"day": day.isoformat(), "value": value, "stock_count": len(items)}


def read_target(document: Mapping[str, object]) -> Weights:
    """목표 파일의 weights를 종목마다의 비중으로 읽는다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """
    return _read_weights(document["weights"])


def _read_check(item: Mapping[str, object]) -> LengthCheck:
    return LengthCheck(
        day_count=int(item["day_count"]),  # type: ignore[call-overload]
        start=date.fromisoformat(str(item["start"])),
        end=date.fromisoformat(str(item["end"])),
        t=float(item["t"]),  # type: ignore[arg-type]
    )


def _read_weights(items: object) -> Weights:
    return {
        Instrument(
            market=Market(item["market"]), symbol=item["symbol"], asset_class=AssetClass(item["asset_class"])
        ): Decimal(item["weight"])
        for item in items  # type: ignore[union-attr]
    }


def _write_weights(weights: Weights) -> list[dict[str, str]]:
    return [
        {
            "market": item.market.value, "asset_class": item.asset_class.value, "symbol": item.symbol,
            "weight": format(weight, "f"),
        }
        for item, weight in sorted(weights.items(), key=lambda pair: pair[0].symbol)
    ]  # fmt: skip
