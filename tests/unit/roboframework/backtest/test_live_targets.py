"""그날의 목표 비중: 미래 정보 차단, 몫마다의 고르는 날, 평균과 합, 잘못된 입력.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from roboframework.backtest import (
    DailyMarketData,
    DailyQuote,
    LiveTargets,
    TrainingHistory,
    TrancheTarget,
    make_live_targets,
    validation,
)
from roboframework.features import PartChoice
from roboframework.market import Currency, Instrument
from roboframework.models import ModelError


class _Some(DailyMarketData):
    """원본의 날 가운데 일부만 있는 시세."""

    def __init__(self, source: DailyMarketData, days: tuple[date, ...]) -> None:
        self.source, self.days = source, days

    def trading_days(self) -> tuple[date, ...]:
        return self.days

    def quotes(self, day: date) -> Mapping[Instrument, DailyQuote]:
        return self.source.quotes(day)

    def index_close(self, day: date) -> Decimal:
        return self.source.index_close(day)

    def risk_free_rate(self, day: date) -> Decimal:
        return self.source.risk_free_rate(day)


class TestMakeLiveTargets:
    """make_live_targets: 결정하는 날까지의 시세로 학습하고 몫의 목표를 더한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    def _call(self, data: object, close: int, experiment: Callable, settings: Callable, **changes: object) -> LiveTargets:
        return make_live_targets(
            data=data,
            close_day=data.days[close],
            experiment=experiment(**changes),
            settings=settings(tranche_count=4),
        )

    def test_later_quotes_change_nothing(
        self, market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
    ) -> None:
        """오늘 보유의 추가 예측도 미래 시세 없이 내고, 원래 목표에는 더하지 않는다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        prices = random_walk(25, 120, seed=4)
        close = 89
        # 결정하는 날 뒤의 시세를 크게 바꿔도 결과가 같아야 미래 정보가 들지 않은 것이다.
        changed = {
            item: series[: close + 1] + [(price * 3, price // 3) for price, _ in series[close + 1 :]]
            for item, series in prices.items()
        }
        first = market_data(prices)
        second = market_data(changed)
        ordinary = self._call(first, close, experiment, settings)
        held = next(iter(prices))

        def with_holdings(data: DailyMarketData) -> LiveTargets:
            return make_live_targets(
                data=data, close_day=data.trading_days()[close], experiment=experiment(),
                settings=settings(tranche_count=4), held_stocks=(held,),
            )

        one, two = with_holdings(first), with_holdings(second)
        assert one.target == two.target
        assert one.predictions.fingerprint == two.predictions.fingerprint
        assert one.tranches == two.tranches
        assert ordinary == replace(one, held_predictions=None)
        assert one.held_predictions is not None and set(one.held_predictions.predictions) == {held}
        assert one.held_predictions == two.held_predictions
        assert max(second.requested) <= second.days[close]
        assert one.close_day == first.days[close]
        assert one.target.as_of.date() == first.days[close]

    def test_each_tranche_and_the_average(
        self, market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
    ) -> None:
        data = market_data(random_walk(25, 120, seed=5))
        close = 100
        result = self._call(data, close, experiment, settings)
        # 5일 예측, 적어도 4몫이면 5몫이 하루씩 다른 날에 고른다.
        assert [item.choice_day for item in result.tranches] == list(data.days[close - 4 : close + 1])
        assert [item.chooses_today for item in result.tranches] == [False] * 4 + [True]
        assert sorted(result.predictions.days) == list(data.days[close - 4 : close + 1])
        assert all(isinstance(item, TrancheTarget) for item in result.tranches)
        target = result.target
        assert sum(target.weights.values()) + target.cash[Currency.KRW] == 1
        assert sum(target.weights.values()) <= 1
        assert all(weight > 0 for weight in target.weights.values())
        for instrument, weight in target.weights.items():
            mean = sum(
                (item.target.weights.get(instrument, Decimal(0)) for item in result.tranches),
                Decimal(0),
            ) / len(result.tranches)
            assert mean - Decimal("1E-12") < weight <= mean
        # 몫마다 연구 설정의 종목 수(3)까지 산다.
        assert all(len(item.target.weights) <= 3 for item in result.tranches)

    def test_the_supplemental_forecast_can_fail_without_losing_the_target(
        self, market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """보유 분석에서 복구할 수 있는 오류와 모델 실행을 중단할 오류를 구별한다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        prices = random_walk(25, 120, seed=14)
        held = (next(iter(prices)),)
        data = market_data(prices)
        arguments = dict(data=data, close_day=data.days[100], experiment=experiment(), settings=settings())
        expected = make_live_targets(**arguments)
        failure: Exception = ModelError("supplemental inference failed")

        def fail(*_: object) -> None:
            raise failure

        monkeypatch.setattr(validation, "predict_held_stocks", fail)
        assert make_live_targets(**arguments, held_stocks=held) == expected
        failure.__cause__ = ValueError("unsupported extra row")
        assert make_live_targets(**arguments, held_stocks=held) == expected
        failure = MemoryError("insufficient memory")
        with pytest.raises(MemoryError, match="insufficient memory"):
            make_live_targets(**arguments, held_stocks=held)
        wrapped = ModelError("model implementation failed")
        wrapped.__cause__ = failure
        failure = wrapped
        with pytest.raises(ModelError, match="model implementation failed"):
            make_live_targets(**arguments, held_stocks=held)

    def test_the_full_history_only_changes_the_training_days(
        self, market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        prices = random_walk(25, 140, seed=4)
        long = market_data(prices)
        # 예측하는 시세는 21일 늦게 시작한다. 고르는 날의 차례는 이 시세의 것이어야 한다.
        data = _Some(long, long.days[21:])
        close, made = long.days[120], experiment()
        periods = []
        fit = validation.train_experiment

        def watched(*arguments: object, **given: object) -> object:
            periods.append((given["start"], given["end"]))
            return fit(*arguments, **given)

        monkeypatch.setattr(validation, "train_experiment", watched)
        arguments = {"data": data, "close_day": close, "experiment": made, "settings": settings(tranche_count=1)}
        plain = make_live_targets(**arguments)
        full = make_live_targets(**arguments, history=TrainingHistory(data=long, first_day=long.days[2]))
        assert periods == [(long.days[121 - made.training_days], close), (long.days[1 + made.window], close)]
        assert [item.choice_day for item in full.tranches] == [item.choice_day for item in plain.tranches]
        assert full.predictions.fingerprint != plain.predictions.fingerprint
        # 결정하는 날 뒤의 긴 시세를 바꿔도 같다.
        changed = market_data({item: series[:121] + [(price * 3, price // 3) for price, _ in series[121:]] for item, series in prices.items()})
        again = make_live_targets(**arguments, history=TrainingHistory(data=changed, first_day=long.days[2]))
        assert again.predictions.fingerprint == full.predictions.fingerprint and max(changed.requested) <= close
        for history, match in (
            (TrainingHistory(data=long, first_day=long.days[0].replace(year=2000)), "does not have both"),
            (TrainingHistory(data=_Some(long, long.days[:120]), first_day=long.days[2]), "does not have both"),
            (TrainingHistory(data=long, first_day=long.days[100]), "fewer than"),
        ):
            with pytest.raises(ValueError, match=match):
                make_live_targets(**arguments, history=history)

    def test_wrong_inputs(
        self, market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
    ) -> None:
        data = market_data(random_walk(25, 120, seed=6))
        with pytest.raises(ValueError, match="not a trading day"):
            make_live_targets(
                data=data,
                close_day=data.days[-1].replace(year=data.days[-1].year + 1),
                experiment=experiment(),
                settings=settings(),
            )
        with pytest.raises(ValueError, match="training needs"):
            self._call(data, 20, experiment, settings)
        with pytest.raises(ValueError, match="cannot be traded"):
            self._call(
                data,
                100,
                experiment,
                settings,
                target=PartChoice("forward_excess_return", {"horizon_days": 5}),
                architecture=PartChoice("rank_linear", {}),
            )
        with pytest.raises(TypeError):
            make_live_targets(data=data, close_day=data.days[100], experiment="x", settings=settings())  # type: ignore[arg-type]
