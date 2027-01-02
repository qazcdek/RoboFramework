"""2020년 앞의 날: 기본은 주지 않음, 채우기 표시마다 멈춤이나 표시, 지수만 2016년부터 채워도 같은 특징값과 목표.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import shutil
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import (
    EarlyDataError,
    PastMarketData,
    StoredDailyMarketData,
    check_early_days,
)
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Experiment,
    compute_experiment_features,
    compute_experiment_future_returns,
)
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
)
from roboframework.storage.backfill import BackfillStatus, BackfillStatusLog
from tests.unit.roboframework.backtest.conftest import make_walk
from tests.unit.roboframework.backtest.test_stored_data import _bar, _store

KR = Market.KR
SURVIVOR = Instrument(market=KR, symbol="000001", asset_class=AssetClass.STOCK)
DELISTED = Instrument(market=KR, symbol="000009", asset_class=AssetClass.STOCK)
EARLY = (date(2019, 12, 26), date(2019, 12, 27), date(2019, 12, 30))
LATE = (date(2020, 1, 2), date(2020, 1, 3), date(2020, 1, 6))
END = LATE[-1]


def _backfilled(folder: Path, *, status: BackfillStatus | None) -> None:
    """2020년부터의 저장소에 2019년 끝 사흘의 원주가·수정주가·지수·금리와 채우기 표시를 더한다."""
    _store(folder, {SURVIVOR: [(1000, 1000, 5000)] * 3}, days=LATE, rates={LATE[0]: "1.5"})
    # 살아남은 종목은 사흘째에 2대 1 분할(원주가가 반), 폐지 종목은 2019-12-27까지만 있다.
    early = {
        SURVIVOR: {EARLY[0]: _bar(SURVIVOR, EARLY[0], 2000), EARLY[1]: _bar(SURVIVOR, EARLY[1], 2000),
                   EARLY[2]: _bar(SURVIVOR, EARLY[2], 1000)},
        DELISTED: {EARLY[0]: _bar(DELISTED, EARLY[0], 300), EARLY[1]: None},
    }  # fmt: skip
    RawDailyBarStore(folder).update_backfill(KR, early)
    adjusted = AdjustedDailyBarStore(folder)
    adjusted.update(KR, {SURVIVOR: [AdjustedDay(day=day, bar=_bar(SURVIVOR, day, 1000)) for day in EARLY]})
    adjusted.replace(KR, {DELISTED: [AdjustedDay(day=EARLY[0], bar=_bar(DELISTED, EARLY[0], 300)),
                                     AdjustedDay(day=EARLY[1], bar=None)]})  # fmt: skip
    IndexCloseStore(folder).update(KR, "KOSPI", {day: Decimal(2200) for day in EARLY})
    IndexCloseStore(folder).update(KR, "CD91", {EARLY[0]: Decimal("1.4")})
    SecurityGroupStore(folder).update(KR, {DELISTED.symbol: "ST"})
    if status is not None:
        BackfillStatusLog(folder).write(KR, status)


def _status(survivors_only: bool) -> BackfillStatus:
    return BackfillStatus(first_day=date(2019, 12, 2), survivors_only=survivors_only, delisted_count=4)


class TestEarlyDays:
    """기본은 2020-01-02 앞을 주지 않고, 켤 때 채우기 표시를 보아 멈추거나 표시를 남긴다.

    @doc: knowledge/semantic/design/Backtest.md#441-2020년-앞의-날
    """

    def test_default_never_gives_early_days(self, tmp_path: Path) -> None:
        _backfilled(tmp_path, status=_status(False))
        data = StoredDailyMarketData(tmp_path, end=END)
        assert data.trading_days() == LATE and data.early_data is None
        with pytest.raises(ValueError, match="early_days"):
            StoredDailyMarketData(tmp_path, start=EARLY[0], end=END)
        # 2020-01-02부터면 켜도 아무것도 바뀌지 않는다.
        assert StoredDailyMarketData(tmp_path, end=END, early_days=True).early_data is None

    def test_no_status_stops_even_when_accepted(self, tmp_path: Path) -> None:
        _backfilled(tmp_path, status=None)
        for accept in (False, True):
            with pytest.raises(EarlyDataError, match="no backfill status"):
                StoredDailyMarketData(
                    tmp_path, start=EARLY[0], end=END, early_days=True, accept_survivors_only=accept
                )

    def test_survivors_only_stops_unless_accepted_and_is_marked(self, tmp_path: Path) -> None:
        _backfilled(tmp_path, status=_status(True))
        with pytest.raises(EarlyDataError, match="survivors"):
            StoredDailyMarketData(tmp_path, start=EARLY[0], end=END, early_days=True)
        data = StoredDailyMarketData(
            tmp_path, start=EARLY[0], end=END, early_days=True, accept_survivors_only=True
        )
        assert data.early_data.to_document() == {
            "start": "2019-12-26", "backfill_first_day": "2019-12-02", "survivors_only": True,
            "accepted_survivors_only": True, "delisted_count": 4,
        }  # fmt: skip
        assert data.trading_days() == EARLY + LATE

    def test_complete_backfill_is_marked_without_survivors(self, tmp_path: Path) -> None:
        _backfilled(tmp_path, status=_status(False))
        data = StoredDailyMarketData(tmp_path, start=EARLY[0], end=END, early_days=True)
        assert data.early_data.survivors_only is False
        assert data.early_data.accepted_survivors_only is False
        # 상장주식수가 없어도 원주가에 행이 있으면 상장된 날이고, 폐지 종목은 그 뒤로 없다.
        assert data.quotes(EARLY[0]).keys() == {SURVIVOR, DELISTED}
        assert data.quotes(EARLY[1])[DELISTED].bar is None
        assert data.quotes(EARLY[2]).keys() == {SURVIVOR}
        assert DELISTED not in data.quotes(LATE[0])
        # 분할은 상장주식수 없이 가격 비율로 찾는다.
        assert data.quotes(EARLY[2])[SURVIVOR].share_factor == 2
        assert data.risk_free_rate(EARLY[0]) == Decimal("1.4")
        assert data.index_close(EARLY[1]) == 2200

    def test_start_before_the_backfill_and_bad_values(self, tmp_path: Path) -> None:
        _backfilled(tmp_path, status=_status(False))
        with pytest.raises(EarlyDataError, match="first backfilled day"):
            check_early_days(tmp_path, date(2019, 11, 29))
        with pytest.raises(ValueError, match="not before"):
            check_early_days(tmp_path, LATE[0])
        with pytest.raises(TypeError):
            StoredDailyMarketData(tmp_path, end=END, early_days=1)  # type: ignore[arg-type]


class TestIndexBackfill:
    """지수와 금리만 2016년부터 채워도 기본 시세와 그것으로 만든 특징값과 목표는 같다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    def test_same_features_and_targets(self, tmp_path: Path) -> None:
        walk = make_walk(6, 60)
        days = []
        day = date(2020, 1, 2)
        while len(days) < 60:
            if day.weekday() < 5:
                days.append(day)
            day += timedelta(days=1)
        rows = {item: [(close, close, 1_000_000) for _, close in series] for item, series in walk.items()}
        plain = tmp_path / "plain"
        _store(plain, rows, days=tuple(days), rates={day: f"1.{n % 9}" for n, day in enumerate(days)})
        IndexCloseStore(plain).update(KR, "KOSPI200", {day: Decimal(300) + n for n, day in enumerate(days)})
        filled = tmp_path / "filled"
        shutil.copytree(plain, filled)
        calendar = (date(2016, 1, 4) + timedelta(days=n) for n in range(1458))
        old = [day for day in calendar if day.weekday() < 5 and day < date(2020, 1, 1)]
        store = IndexCloseStore(filled)
        for name, base in (("KOSPI", 1900), ("KOSPI200", 250), ("CD91", 1)):
            store.update(KR, name, {day: Decimal(base) + Decimal(n % 7) for n, day in enumerate(old)})

        experiment = Experiment(
            training_days=30, validation_days=30,
            universe=PartChoice("top_trading_value", {"days": 5, "size": 4}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}),
                      PartChoice("market_trend", {"days": 5, "volatility_days": 10, "index": "KOSPI200"})),
            target=PartChoice("forward_return", {"horizon_days": 5}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": True}),
        )  # fmt: skip

        def inputs(folder: Path) -> tuple:
            data = StoredDailyMarketData(folder, end=days[-1])
            past = PastMarketData(data, days[-1])
            series = past.daily_series()
            features = compute_experiment_features(
                experiment, past.trading_days(), series, days[20:-5],
                rates=past.risk_free_rates(), indexes=past.index_closes(experiment.indexes),
            )  # fmt: skip
            universes = {day: list(rows) for day, rows in features.items() if rows}
            targets = compute_experiment_future_returns(experiment, past.trading_days(), series, universes)
            return (
                data.trading_days(), [data.index_close(day) for day in days],
                [data.risk_free_rate(day) for day in days],
                dict(data.named_index_closes("KOSPI200", days[0], days[-1])), features, targets,
            )

        plain_inputs, filled_inputs = inputs(plain), inputs(filled)
        assert plain_inputs[4] and plain_inputs[5]
        for left, right in zip(plain_inputs, filled_inputs, strict=True):
            assert left == right
