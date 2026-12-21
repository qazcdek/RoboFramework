"""지수 종가를 쓰는 실험: 그날까지의 종가만 넘김, 잠긴 기간을 읽지 않음, 없는 지수, 저장소에서 읽기.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import random
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import (
    LockedDataError,
    MissingIndexError,
    PastMarketData,
    require_stored_indexes,
    run_screening,
    run_walk_forward,
)
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage import IndexCloseStore

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
REGIME = PartChoice("volatility_x_return", {"market_days": 5, "days": 5, "index": "KOSPI200"})


def _index(count: int, seed: int = 7) -> list[int]:
    generator = random.Random(seed)
    level, closes = 3000.0, []
    for _ in range(count):
        level *= 1 + generator.gauss(0, 0.01)
        closes.append(round(level))
    return closes


def test_past_data_gives_closes_only_until_its_last_day(market_data: Callable) -> None:
    """마지막 날까지의 종가만 주고, 그 뒤를 달라면 원본을 부르지 않고 잠근다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    source = market_data(
        {A: [(100, 100)] * 10}, named={"KOSPI200": [1, 2, None, 4, 5, 6, 7, 8, 9, 10]}
    )
    past = PastMarketData(source, source.days[5])
    closes = past.index_closes(["KOSPI200"], 4)
    assert dict(closes["KOSPI200"]) == {
        source.days[3]: Decimal(4),
        source.days[4]: Decimal(5),
        source.days[5]: Decimal(6),
    }
    assert set(past.index_closes(["KOSPI200"])["KOSPI200"]) == {
        source.days[n] for n in (0, 1, 3, 4, 5)
    }
    assert all(end <= source.days[5] for _, _, end in source.index_requests)
    asked = len(source.index_requests)
    with pytest.raises(LockedDataError):
        past.named_index_closes("KOSPI200", source.days[0], source.days[6])
    assert len(source.index_requests) == asked
    with pytest.raises(MissingIndexError, match="KOSPI100"):
        past.index_closes(["KOSPI100"])
    with pytest.raises(TypeError):
        past.index_closes("KOSPI200")


def test_walk_forward_passes_closes_until_each_day(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """학습과 예측이 지수 종가를 그날까지만 받고, 잠긴 기간의 종가를 바꿔도 결과가 같다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    prices = random_walk(12, 280)
    closes = _index(280)
    with_regime = experiment(
        features=(
            PartChoice("momentum", {"days": 9, "skip_days": 1}),
            PartChoice("trading_value", {"days": 5}),
            REGIME,
        )
    )
    assert with_regime.indexes == ("KOSPI200",)
    source = market_data(prices, named={"KOSPI200": closes})
    as_of = source.days[-1] + timedelta(days=100)
    result = run_walk_forward(data=source, as_of=as_of, experiment=with_regime, settings=settings())
    assert source.index_requests
    assert all(end <= result.split.open_end for _, _, end in source.index_requests)
    # 잠긴 기간의 지수를 바꿔도 예측과 성과가 같다.
    cut = source.days.index(result.split.open_end) + 1
    other = market_data(prices, named={"KOSPI200": closes[:cut] + [1] * (280 - cut)})
    again = run_walk_forward(data=other, as_of=as_of, experiment=with_regime, settings=settings())
    assert again.predictions.fingerprint == result.predictions.fingerprint
    assert again.whole.backtest == result.whole.backtest
    # 지수가 없으면 학습하기 전에 알 수 있게 멈춘다.
    with pytest.raises(MissingIndexError, match="KOSPI200"):
        run_walk_forward(
            data=market_data(prices), as_of=as_of, experiment=with_regime, settings=settings()
        )


def test_experiment_without_indexes_never_asks(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """지수를 쓰지 않는 실험은 지수를 묻지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(12, 280))
    run_walk_forward(
        data=source,
        as_of=source.days[-1] + timedelta(days=100),
        experiment=experiment(),
        settings=settings(),
    )
    assert source.index_requests == []


def test_screening_passes_closes_until_the_data_end(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """알파 검사도 비교 기간 첫날의 전 거래일까지의 종가만 받는다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    source = market_data(random_walk(30, 400), named={"KOSPI200": _index(400)})
    run = run_screening(
        data=source,
        as_of=source.days[-1] + timedelta(days=100),
        alphas=[REGIME],
        target=PartChoice("forward_return", {"horizon_days": 5}),
        settings=settings(),
        fake_alphas=3,
        fake_answers=3,
    )
    assert source.index_requests
    assert all(end <= run.period.data_end for _, _, end in source.index_requests)
    assert run.alphas == ("volatility_kospi200_5d_x_return_5d",)


def test_stored_indexes_are_checked(tmp_path: Path) -> None:
    """저장소에 지수 종가가 하루도 없으면 수집하라고 알린다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """
    IndexCloseStore(tmp_path).update(Market.KR, "KOSPI200", {date(2024, 1, 2): Decimal(350)})
    require_stored_indexes(tmp_path, ["KOSPI200"], end=date(2024, 12, 31))
    with pytest.raises(MissingIndexError, match="collect") as raised:
        require_stored_indexes(tmp_path, ["KOSPI200", "KOSDAQ150"], end=date(2024, 12, 31))
    assert raised.value.name == "KOSDAQ150"
