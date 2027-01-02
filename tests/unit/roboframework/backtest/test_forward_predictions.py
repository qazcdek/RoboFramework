"""홀드아웃 뒤의 워크포워드 예측: 배우지 않은 날, 구간 경계, 늘린 마지막 날, 모델 폴더, 잘못된 입력.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

import pytest

from roboframework.backtest import ForwardPredictions, PastMarketData, TrainingHistory, predict_forward
from roboframework.backtest import validation
from roboframework.backtest.predictions import PredictedDay, predict_days, predict_held_stocks
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import ExperimentModel, train_experiment


class TestPredictForward:
    """predict_forward: 날마다 정답까지의 날 이상 앞에서 끝난 학습으로 예측한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    def test_each_day_uses_a_model_that_ended_answer_days_before(
        self, market_data: Callable, random_walk: Callable, experiment: Callable
    ) -> None:
        data = market_data(random_walk(20, 150, seed=7))
        made = experiment()
        days = list(data.days)
        result = predict_forward(data=data, experiment=made, first=days[100], last=days[130], retrain_days=10)
        assert isinstance(result, ForwardPredictions)
        assert sorted(result.predictions.days) == days[100:131]
        assert set(result.model_days) == set(days[100:131])
        for number in range(100, 131):
            # 구간은 first부터 10거래일씩이고, 구간의 모델은 구간 첫날보다 A일 앞에서 끝난다.
            block = 100 + (number - 100) // 10 * 10
            assert result.model_days[days[number]] == days[block - made.answer_days]
            assert number - days.index(result.model_days[days[number]]) >= made.answer_days
        assert max(data.requested) <= days[130]

    def test_a_later_last_day_keeps_the_earlier_predictions(
        self, market_data: Callable, random_walk: Callable, experiment: Callable
    ) -> None:
        data = market_data(random_walk(20, 150, seed=8))
        days = list(data.days)
        short = predict_forward(data=data, experiment=experiment(), first=days[100], last=days[124], retrain_days=10)
        long = predict_forward(data=data, experiment=experiment(), first=days[100], last=days[134], retrain_days=10)
        for day in days[100:125]:
            assert short.predictions.on(day) == long.predictions.on(day)
            assert short.model_days[day] == long.model_days[day]

    def test_saved_models_are_used_again(
        self,
        market_data: Callable,
        random_walk: Callable,
        experiment: Callable,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        prices = random_walk(20, 150, seed=9)
        held = next(iter(prices))
        data = market_data(prices)
        days = list(data.days)
        arguments = {"data": data, "experiment": experiment(), "first": days[100], "last": days[125]}
        first = predict_forward(**arguments, retrain_days=10, models_dir=tmp_path)
        assert len([path for path in tmp_path.iterdir() if path.is_dir()]) == 3

        # 모든 날로 배운 구간의 모델은 다른 폴더에 두고, 학습이 끝나는 날과 예측하는 날은 같다.
        full = predict_forward(
            **arguments, retrain_days=10, models_dir=tmp_path,
            history=TrainingHistory(data=data, first_day=days[0]),
        )  # fmt: skip
        assert full.model_days == first.model_days and sorted(full.predictions.days) == sorted(first.predictions.days)
        assert full.predictions.fingerprint != first.predictions.fingerprint
        assert len([path for path in tmp_path.iterdir() if path.is_dir()]) == 6
        assert first.held_predictions is None and full.held_predictions is None

        def refuse(*_: object) -> None:
            raise AssertionError("a saved model was trained again")

        ordinary, supplemental = validation.predict_days, validation.predict_held_stocks
        regular_blocks: list[tuple[ExperimentModel, date]] = []
        held_days: list[date] = []
        expanded_days: list[date] = []

        def watch_regular(
            model: ExperimentModel, past: PastMarketData, days: Sequence[date], *, held_by_day=None
        ) -> dict[date, PredictedDay]:
            if held_by_day is not None:
                assert tuple(days) == (past.last_day,)
                assert held_by_day == {past.last_day: (held,)}
                expanded_days.extend(days)
                return ordinary(model, past, days, held_by_day=held_by_day)
            regular_blocks.append((model, days[-1]))
            return ordinary(model, past, days)

        def watch_held(
            model: ExperimentModel, past: PastMarketData, day: date, stocks: Sequence[Instrument]
        ) -> PredictedDay:
            assert regular_blocks[-1] == (model, day)
            assert past.last_day == day
            assert stocks == (held,)
            held_days.append(day)
            return supplemental(model, past, day, stocks)

        monkeypatch.setattr(validation, "_fit", refuse)
        monkeypatch.setattr(validation, "predict_days", watch_regular)
        monkeypatch.setattr(validation, "predict_held_stocks", watch_held)
        again = predict_forward(**arguments, retrain_days=10, models_dir=tmp_path, held_stocks=(held,))
        assert all(first.predictions.on(day) == again.predictions.on(day) for day in days[100:126])
        assert first.model_days == again.model_days
        assert held_days == [days[125]]
        assert again.held_predictions is not None and set(again.held_predictions.predictions) == {held}
        applied = predict_forward(
            **arguments, retrain_days=10, models_dir=tmp_path, held_stocks=(held,), apply_held_stocks=True,
        )
        assert expanded_days == [days[125]] and held_days == [days[125]]
        assert applied.model_days == again.model_days and applied.predictions == again.predictions
        assert applied.held_predictions == again.held_predictions
        assert applied.expanded_close is not None
        assert applied.expanded_close.predictions[held] == again.held_predictions.predictions[held]

    def test_wrong_inputs(self, market_data: Callable, random_walk: Callable, experiment: Callable) -> None:
        data = market_data(random_walk(20, 150, seed=10))
        days = list(data.days)
        with pytest.raises(ValueError, match="no trading day"):
            predict_forward(data=data, experiment=experiment(), first=days[-1], last=days[100])
        with pytest.raises(ValueError, match="retrain_days"):
            predict_forward(data=data, experiment=experiment(), first=days[100], last=days[110], retrain_days=0)
        with pytest.raises(ValueError, match="needs"):
            predict_forward(data=data, experiment=experiment(), first=days[10], last=days[20])
        with pytest.raises(TypeError, match="Experiment"):
            predict_forward(data=data, experiment="x", first=days[100], last=days[110])  # type: ignore[arg-type]


class TestPredictHeldStocks:
    """그날의 기본 종목군과 보유 종목을 함께 평가하고 보유 예측만 받는다.

    @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
    """

    def test_scores_the_expanded_universe_only_on_the_requested_day(
        self, market_data: Callable, random_walk: Callable, experiment: Callable
    ) -> None:
        prices = random_walk(8, 130, seed=17)
        stocks = list(prices)
        suspended, recently_listed = stocks[-2:]
        prices[suspended][115] = None
        prices[recently_listed][:115] = [None] * 115
        source = market_data(prices)
        days = source.days
        close = days[115]
        past = PastMarketData(source, days[94])
        made = experiment(universe=PartChoice("top_trading_value", {"days": 5, "size": 4}))
        model = train_experiment(
            made, past.trading_days(), past.daily_series(95), start=days[65], end=days[94], version="1.0.0"
        )
        market = PastMarketData(source, days[-1])
        baseline = predict_days(model, market, (days[114], close))
        ordinary = baseline[close]
        assert len(ordinary.predictions) == 4
        held_in_universe = next(iter(ordinary.predictions))
        held_outside = [item for item in stocks[:6] if item not in ordinary.predictions]
        absent = Instrument(market=Market.KR, symbol="900001", asset_class=AssetClass.STOCK)
        etf = Instrument(market=Market.KR, symbol="900002", asset_class=AssetClass.ETF)
        foreign = Instrument(market=Market.US, symbol="ABC", asset_class=AssetClass.STOCK)
        requested = [*reversed(held_outside), held_in_universe, held_outside[0], suspended, recently_listed, absent, etf, foreign]
        held = {held_in_universe, *held_outside}
        expanded = predict_days(model, market, (days[114], close), held_by_day={close: requested})
        added = expanded[close].predictions
        assert added.keys() == ordinary.predictions.keys() | set(held_outside)
        assert any(added[item] != ordinary.predictions[item] for item in ordinary.predictions)
        assert expanded[days[114]] == baseline[days[114]]

        result = predict_held_stocks(model, market, close, requested)
        assert result.predictions == {item: added[item] for item in held}
        assert result.risk_free == ordinary.risk_free
        assert predict_days(model, market, (days[114], close)) == baseline
        assert max(source.requested) == close
