"""홀드아웃 뒤의 워크포워드 예측: 배우지 않은 날, 구간 경계, 늘린 마지막 날, 모델 폴더, 잘못된 입력.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from roboframework.backtest import ForwardPredictions, TrainingHistory, predict_forward
from roboframework.backtest import validation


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
        data = market_data(random_walk(20, 150, seed=9))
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

        def refuse(*_: object) -> None:
            raise AssertionError("a saved model was trained again")

        monkeypatch.setattr(validation, "_fit", refuse)
        again = predict_forward(**arguments, retrain_days=10, models_dir=tmp_path)
        assert all(first.predictions.on(day) == again.predictions.on(day) for day in days[100:126])
        assert first.model_days == again.model_days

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
