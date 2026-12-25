"""강화학습에 쓰는 지수 평균(0으로 당긴 과거 평균) 테스트.

@doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
"""

import datetime
import json
import math
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.models.index_baseline import (
    SHRINK_GRID,
    ShrunkHistoryMeanForecaster,
    choose_shrink,
    main,
)
from roboframework.models.index_forecast import HistoryMeanForecaster, check_no_peeking

FIRST = datetime.date(2019, 1, 1)


def drifting(count: int, drift: float, first: datetime.date = FIRST) -> tuple[list[datetime.date], list[float]]:
    """하루 drift씩 오르며 흔들리는 가짜 종가와 날짜(하루 간격).

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """
    days = [first + datetime.timedelta(days=index) for index in range(count)]
    closes = [100 * math.exp(drift * index + 0.01 * math.sin(index * 1.7)) for index in range(count)]
    return days, closes


def hand_score(closes: list[float], weight: float, skip: int, horizons: tuple[int, ...]) -> float:
    """기간마다 MSE(w) ÷ MSE(늘 0%)의 평균을 손으로(그대로) 계산한다.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """
    ratios = []
    for horizon in horizons:
        model = zero = 0.0
        for index in range(skip, len(closes) - horizon):
            returns = [math.log(closes[k + 1] / closes[k]) for k in range(index)]
            mean = sum(returns) / len(returns)
            actual = math.log(closes[index + horizon] / closes[index])
            model += (actual - weight * mean * horizon) ** 2
            zero += actual**2
        ratios.append(model / zero)
    return sum(ratios) / len(ratios)


class TestForecaster:
    """예측은 과거 평균 × w × h이고 그날까지의 종가만 쓴다.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """

    def test_mean_and_spread(self) -> None:
        _, closes = drifting(60, 0.002)
        (plain,) = HistoryMeanForecaster().forecast_many([closes])
        (half,) = ShrunkHistoryMeanForecaster(0.5).forecast_many([closes])
        (none,) = ShrunkHistoryMeanForecaster(0).forecast_many([closes])
        for horizon in (1, 5, 20):
            assert half[horizon].mean == pytest.approx(0.5 * plain[horizon].mean)
            assert half[horizon].std == pytest.approx(plain[horizon].std)
            assert none[horizon].mean == 0.0
        # 손으로: 평균 하루 수익률 = ln(마지막 ÷ 처음) ÷ (날 수 − 1).
        assert half[5].mean == pytest.approx(0.5 * 5 * math.log(closes[-1] / closes[0]) / 59)
        with pytest.raises(ValueError):
            ShrunkHistoryMeanForecaster(1.5)

    def test_no_future(self) -> None:
        _, closes = drifting(400, 0.001)
        forecaster = ShrunkHistoryMeanForecaster(0.3)
        assert check_no_peeking(forecaster, closes, list(range(252, 400)))
        changed = closes[:301] + [value * 2 for value in closes[301:]]
        assert forecaster.forecast_many([closes[:301]]) == forecaster.forecast_many([changed[:301]])


class TestChoosing:
    """당기는 정도는 정한 날 앞의 자료로만 고른다.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """

    def test_scores_by_hand(self) -> None:
        days, closes = drifting(120, 0.002)
        choice = choose_shrink(days, closes, cutoff=days[-1] + datetime.timedelta(days=1), skip=60, horizons=(1, 5))
        scores = dict(choice.scores)
        for weight in (0.0, 0.5, 1.0):
            assert scores[weight] == pytest.approx(hand_score(closes, weight, 60, (1, 5)))
        assert scores[0.0] == pytest.approx(1.0)
        # 오르는 흐름이 뚜렷하면 과거 평균 쪽이 낫다.
        assert choice.weight > 0 and scores[choice.weight] == min(scores.values())
        assert [w for w, _ in choice.scores] == list(SHRINK_GRID)

    def test_days_after_the_cutoff_change_nothing(self) -> None:
        days, closes = drifting(1000, 0.001, first=datetime.date(2018, 6, 1))
        cutoff = datetime.date(2021, 1, 1)
        place = days.index(cutoff)
        before = choose_shrink(days, closes, cutoff=cutoff)
        changed = closes[:place] + [value * (3 if index % 2 else 0.2) for index, value in enumerate(closes[place:])]
        after = choose_shrink(days, changed, cutoff=cutoff)
        assert before == after
        assert before.last_day == days[place - 1]
        # 정답이 cutoff 뒤에 있는 날은 재지 않는다: 같은 자료를 cutoff에서 잘라 넘긴 것과 같다.
        assert choose_shrink(days[:place], closes[:place], cutoff=cutoff) == before

    def test_no_improvement_uses_zero(self) -> None:
        # 앞 300일은 오르고 뒤 200일은 내린다. 재는 날(252일부터)의 과거 평균은 양수라 당길수록 나쁘다.
        days = [FIRST + datetime.timedelta(days=index) for index in range(500)]
        closes = [100 * math.exp(0.003 * min(index, 300) - 0.003 * max(0, index - 300)) for index in range(500)]
        end = days[-1] + datetime.timedelta(days=1)
        choice = choose_shrink(days, closes, cutoff=end)
        assert choice.weight == 0.0 and "no improvement" in choice.note
        assert all(score >= 1.0 for weight, score in choice.scores if weight > 0)
        # 같은 후보가 둘이면 하나로 센다.
        twice = choose_shrink(days, closes, cutoff=end, grid=(0.0, 0.5, 0.5))
        assert [weight for weight, _ in twice.scores] == [0.0, 0.5]

    def test_too_short(self) -> None:
        days, closes = drifting(100, 0.001)
        choice = choose_shrink(days, closes, cutoff=days[-1])
        assert choice.weight == 0.0 and choice.scores == () and "not enough" in choice.note


class TestCommand:
    """명령의 JSON과 홀드아웃 거부.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """

    def test_json_and_holdout(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        days, closes = drifting(1000, 0.0008, first=datetime.date(2019, 1, 1))
        path = tmp_path / "c.parquet"
        pq.write_table(pa.table({"day": pa.array(days, pa.date32()), "close": closes}), path)
        output = tmp_path / "out.json"
        assert main(["--closes", str(path), "--end", "2021-09-01", "--start", "2021-01-04", "--output", str(output)]) == 0
        assert "weight=" in capsys.readouterr().out
        document = json.loads(output.read_text())
        shrink = document["shrink"]
        assert shrink["cutoff"] == "2021-01-01" and shrink["last_day"] == "2020-12-31"
        assert shrink["weight"] == choose_shrink(days, closes).weight
        assert [item["model"] for item in document["models"]][-1] == "history_mean_shrunk"
        assert document["peeking_checked"]["history_mean_shrunk"]
        assert main(["--closes", str(path), "--end", "2025-05-23"]) == 2
        assert "holdout" in capsys.readouterr().err

    def test_cutoff_and_start(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import roboframework.models.index_baseline as module

        days, closes = drifting(1000, 0.0008, first=datetime.date(2019, 1, 1))
        path = tmp_path / "c.parquet"
        pq.write_table(pa.table({"day": pa.array(days, pa.date32()), "close": closes}), path)
        base = ["--closes", str(path), "--end", "2021-06-01"]
        # 홀드아웃에 닿는 cutoff와 재는 첫날보다 늦은 cutoff는 거부한다.
        assert main([*base, "--cutoff", "2025-05-24"]) == 2
        assert "holdout" in capsys.readouterr().err
        assert main([*base, "--cutoff", "2021-03-01", "--start", "2021-02-01"]) == 2
        assert "after the first measured day" in capsys.readouterr().err
        # --start가 없으면 cutoff부터 재고, --end 뒤의 종가는 고르기에 넘기지 않는다.
        seen: list[datetime.date] = []
        real = module.choose_shrink

        def spy(days_in, closes_in, **options):  # type: ignore[no-untyped-def]
            seen.extend(days_in)
            return real(days_in, closes_in, **options)

        monkeypatch.setattr(module, "choose_shrink", spy)
        output = tmp_path / "out.json"
        assert main([*base, "--cutoff", "2021-01-01", "--output", str(output)]) == 0
        document = json.loads(output.read_text())
        assert document["start"] == "2021-01-01"
        assert max(seen) == datetime.date(2021, 6, 1)
