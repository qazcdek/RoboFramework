"""시세 밖의 입력: 늦춤, 주식 수 맞춤, 공매도 금지, 그때 알던 판, 저장소를 읽는 원천.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from roboframework.backtest import PastMarketData, external
from roboframework.backtest.external import (
    ExternalSource,
    Point,
    StoredExternalSource,
)
from roboframework.backtest.runner import _UniverseMarketData
from roboframework.features.fundamental_inputs import FUNDAMENTAL_INPUTS
from roboframework.market import Instrument, Market
from roboframework.storage.flows import (
    FlowDataset,
    FlowFetch,
    FlowProgressLog,
    FlowRow,
    FlowStore,
    flow_value_names,
)

from .conftest import DAY0, A, B, FakeMarketData

_KST = Market.KR.timezone
_EARLY = datetime(2000, 1, 1, tzinfo=UTC)


class FakeSource(ExternalSource):
    """(자료, 종목, 기준일)마다 (받은 시각, {열: 값}) 판들을 든 원천.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def __init__(
        self,
        versions: Mapping[tuple[FlowDataset, str, date], list[tuple[datetime, Mapping[str, Decimal | None]]]],
        since: Mapping[FlowDataset, date] | None = None,
    ) -> None:
        self.versions = versions
        self.since = since or {}
        self.asked: list[Point] = []

    def daily_since(self, dataset: FlowDataset) -> date | None:
        return self.since.get(dataset)

    def read(self, dataset: FlowDataset, column: str, points: Iterable[Point]) -> dict[Point, Decimal | None]:
        result: dict[Point, Decimal | None] = {}
        for point in points:
            self.asked.append(point)
            symbol, day, moment = point
            known = [values for received, values in self.versions.get((dataset, symbol, day), []) if received <= moment]
            result[point] = known[-1].get(column) if known else None
        return result


class SourcedData(FakeMarketData):
    """원천을 주는 가짜 시세. days를 주면 그 날들로 바꾼다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def __init__(self, *args: object, source: ExternalSource | None, days: tuple[date, ...] | None = None, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.source = source
        if days is not None:
            self.days = days

    def external_source(self) -> ExternalSource | None:
        return self.source


def _day(offset: int) -> date:
    return DAY0 + timedelta(days=offset)


def _every_day(dataset: FlowDataset, column: str, instrument: Instrument, count: int, scale: int = 1):
    """기준일 번호마다 값이 (번호 + 1) × scale인 판 하나씩(아주 이른 시각에 받음)."""
    return {
        (dataset, instrument.symbol, _day(offset)): [(_EARLY, {column: Decimal((offset + 1) * scale)})]
        for offset in range(count)
    }


def _prices(count: int, missing: Iterable[int] = ()) -> list[tuple[int, int] | None]:
    gone = set(missing)
    return [None if offset in gone else (100, 100) for offset in range(count)]


def _column(data: PastMarketData, name: str, instrument: Instrument = A, count: int | None = None):
    series = data.daily_series(count, external=[name])[instrument]
    return dict(zip(series.days, dict(series.external)[name], strict=True))


class TestDelayAndShares:
    """입력마다 늦춤만큼 앞의 기준일을 쓰고 수량을 배율로 맞춘다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def test_each_input_is_delayed_by_its_trading_days(self) -> None:
        source = FakeSource(
            {
                **_every_day(FlowDataset.INVESTOR, "foreign_net_qty", A, 10),
                **_every_day(FlowDataset.CREDIT, "loan_balance_qty", A, 10),
            }
        )
        data = PastMarketData(SourcedData({A: _prices(10)}, source=source), _day(9))
        foreign = _column(data, "foreign_net")
        credit = _column(data, "credit_balance")
        assert foreign[_day(0)] is None
        assert [foreign[_day(offset)] for offset in range(1, 10)] == list(range(1, 10))
        assert [credit[_day(offset)] for offset in range(3)] == [None] * 3
        assert [credit[_day(offset)] for offset in range(3, 10)] == list(range(1, 8))

    def test_every_input_reads_its_column(self) -> None:
        columns = {
            "foreign_net": (FlowDataset.INVESTOR, "foreign_net_qty"),
            "individual_net": (FlowDataset.INVESTOR, "individual_net_qty"),
            "institution_net": (FlowDataset.INVESTOR, "institution_net_qty"),
            "pension_net": (FlowDataset.INVESTOR, "pension_net_qty"),
            "short_volume": (FlowDataset.SHORT_SALE, "quantity"),
            "credit_balance": (FlowDataset.CREDIT, "loan_balance_qty"),
            "lending_balance": (FlowDataset.LOAN, "balance_qty"),
        }
        versions: dict = {}
        for scale, (dataset, column) in enumerate(columns.values(), start=1):
            for key, items in _every_day(dataset, column, A, 6, scale).items():
                versions.setdefault(key, [(_EARLY, {})])[0][1][column] = items[0][1][column]
        data = PastMarketData(SourcedData({A: _prices(6)}, source=FakeSource(versions)), _day(5))
        series = data.daily_series(external=list(columns))[A]
        external = dict(series.external)
        assert list(external) == sorted(columns)
        for scale, name in enumerate(columns, start=1):
            delay = 3 if name in ("credit_balance", "lending_balance") else 1
            assert external[name][5] == (5 - delay + 1) * scale

    def test_the_credit_ratio_is_a_ratio_and_is_not_adjusted(self) -> None:
        versions = {
            (FlowDataset.CREDIT, A.symbol, _day(offset)): [
                (_EARLY, {"loan_balance_qty": Decimal(10), "loan_balance_rate_percent": Decimal("12.5")})
            ]
            for offset in range(8)
        }
        data = PastMarketData(
            SourcedData({A: _prices(8)}, factors={(A, 4): Fraction(2)}, source=FakeSource(versions)), _day(7)
        )
        ratio = _column(data, "credit_ratio")
        balance = _column(data, "credit_balance")
        assert [ratio[_day(offset)] for offset in range(3, 8)] == [0.125] * 5
        # 분할한 날(4)과 그 뒤 3일(5, 6)은 기준일이 앞이라 두 배, 7일은 기준일이 4일이라 그대로다.
        assert [balance[_day(offset)] for offset in range(3, 8)] == [10, 20, 20, 20, 10]

    def test_quantities_follow_the_share_count_of_the_day_they_are_used(self) -> None:
        source = FakeSource({(FlowDataset.INVESTOR, A.symbol, _day(o)): [(_EARLY, {"foreign_net_qty": Decimal(-30)})] for o in range(8)})
        data = PastMarketData(
            SourcedData({A: _prices(8)}, factors={(A, 4): Fraction(3, 2)}, source=source), _day(7)
        )
        foreign = _column(data, "foreign_net")
        assert [foreign[_day(offset)] for offset in range(1, 8)] == [-30, -30, -30, -45, -30, -30, -30]
        merged = PastMarketData(SourcedData({A: _prices(8)}, factors={(A, 4): Fraction(1, 5)}, source=source), _day(7))
        foreign = _column(merged, "foreign_net")
        assert [foreign[_day(offset)] for offset in range(1, 8)] == [-30, -30, -30, -6, -30, -30, -30]

    def test_the_count_does_not_change_the_value_of_a_day(self) -> None:
        source = FakeSource(
            {
                **_every_day(FlowDataset.CREDIT, "loan_balance_qty", A, 12),
                **_every_day(FlowDataset.INVESTOR, "foreign_net_qty", A, 12),
            }
        )
        data = PastMarketData(
            SourcedData({A: _prices(12, missing=[6])}, factors={(A, 7): Fraction(2)}, source=source), _day(11)
        )
        for name in ("credit_balance", "foreign_net"):
            whole = _column(data, name)
            for count in (1, 2, 4, 5):
                part = _column(data, name, count=count)
                assert part == {day: whole[day] for day in part}

    def test_a_base_day_without_trading_is_empty(self) -> None:
        source = FakeSource(_every_day(FlowDataset.INVESTOR, "foreign_net_qty", A, 6))
        data = PastMarketData(SourcedData({A: _prices(6, missing=[2])}, source=source), _day(5))
        foreign = _column(data, "foreign_net")
        assert _day(2) not in foreign
        assert foreign[_day(3)] is None
        assert foreign[_day(4)] == 4

    def test_a_missing_row_is_empty_and_zero_stays_zero(self) -> None:
        source = FakeSource(
            {
                (FlowDataset.INVESTOR, A.symbol, _day(1)): [(_EARLY, {"foreign_net_qty": Decimal(0)})],
                (FlowDataset.INVESTOR, A.symbol, _day(2)): [(_EARLY, {"foreign_net_qty": None})],
            }
        )
        data = PastMarketData(SourcedData({A: _prices(5)}, source=source), _day(4))
        foreign = _column(data, "foreign_net")
        assert [foreign[_day(offset)] for offset in range(5)] == [None, None, 0, None, None]

    def test_short_volume_is_empty_while_short_selling_is_banned(self) -> None:
        days = tuple(date(2025, 3, 27) + timedelta(days=offset) for offset in range(6))
        versions = {
            (FlowDataset.SHORT_SALE, A.symbol, day): [(_EARLY, {"quantity": Decimal(7)})] for day in days
        }
        data = PastMarketData(SourcedData({A: _prices(6)}, source=FakeSource(versions), days=days), days[-1])
        series = data.daily_series(external=["short_volume"])[A]
        # 기준일 3-27 ~ 3-30은 금지, 3-31부터 허락.
        assert dict(series.external)["short_volume"] == (None, None, None, None, None, 7.0)


class TestVersions:
    """자리의 정한 시각까지 받은 판만 쓴다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    @staticmethod
    def _decision(offset: int) -> datetime:
        """자리 offset의 정한 시각: 다음 거래일 07:00(한국 시각)."""
        return datetime.combine(_day(offset + 1), time(7), tzinfo=_KST)

    def _data(self, versions: dict, since: date | None) -> PastMarketData:
        source = FakeSource(versions, {} if since is None else {FlowDataset.INVESTOR: since})
        return PastMarketData(SourcedData({A: _prices(8)}, source=source), _day(7))

    def test_after_the_start_of_daily_collection_the_version_known_then_is_used(self) -> None:
        late = self._decision(4) + timedelta(seconds=1)
        on_time = self._decision(4)
        versions = {
            # 자리 4의 기준일 3: 고쳐진 줄. 앞 판은 시각 전에, 뒤 판은 시각 뒤에 왔다.
            (FlowDataset.INVESTOR, A.symbol, _day(3)): [
                (on_time - timedelta(hours=10), {"foreign_net_qty": Decimal(1)}),
                (late, {"foreign_net_qty": Decimal(2)}),
            ],
            # 자리 5의 기준일 4: 시각 뒤에 늦게 온 줄.
            (FlowDataset.INVESTOR, A.symbol, _day(4)): [
                (self._decision(5) + timedelta(minutes=1), {"foreign_net_qty": Decimal(3)})
            ],
            # 자리 6의 기준일 5: 정확히 정한 시각에 온 줄은 쓴다.
            (FlowDataset.INVESTOR, A.symbol, _day(5)): [(self._decision(6), {"foreign_net_qty": Decimal(4)})],
        }
        foreign = _column(self._data(versions, _day(0)), "foreign_net")
        assert foreign[_day(4)] == 1
        assert foreign[_day(5)] is None
        assert foreign[_day(6)] == 4
        # 뒤의 자리가 늦게 온 줄을 끌어 쓰지 않는다.
        assert foreign[_day(7)] is None

    def test_before_the_start_of_daily_collection_the_last_version_is_used(self) -> None:
        versions = {
            (FlowDataset.INVESTOR, A.symbol, _day(3)): [
                (_EARLY, {"foreign_net_qty": Decimal(1)}),
                (datetime(2030, 1, 1, tzinfo=UTC), {"foreign_net_qty": Decimal(2)}),
            ],
            (FlowDataset.INVESTOR, A.symbol, _day(4)): [
                (_EARLY, {"foreign_net_qty": Decimal(5)}),
                (datetime(2030, 1, 1, tzinfo=UTC), {"foreign_net_qty": Decimal(6)}),
            ],
        }
        # 모으기 시작한 날이 4일이면 기준일 3은 마지막 판, 기준일 4는 그때 알던 판이다.
        foreign = _column(self._data(versions, _day(4)), "foreign_net")
        assert foreign[_day(4)] == 2
        assert foreign[_day(5)] == 5
        # 모으기 시작한 날이 없으면 모두 마지막 판이다.
        foreign = _column(self._data(versions, None), "foreign_net")
        assert foreign[_day(4)] == 2
        assert foreign[_day(5)] == 6

    def test_the_last_day_is_fixed_at_the_next_weekday_morning(self) -> None:
        source = FakeSource({}, {FlowDataset.INVESTOR: _day(0)})
        data = PastMarketData(SourcedData({A: _prices(8)}, source=source), _day(7))
        data.daily_series(1, external=["foreign_net"])
        # 마지막 날 2026-01-12(월)의 다음 평일은 2026-01-13이다.
        assert source.asked == [(A.symbol, _day(6), datetime(2026, 1, 12, 22, tzinfo=UTC))]


class TestRefusedAndUnchanged:
    """모르는 입력과 원천 없음은 거부하고, 입력을 안 주면 앞과 같고, 감싼 시세는 원본의 원천을 준다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def test_without_inputs_the_series_are_the_same(self) -> None:
        plain = FakeMarketData({A: _prices(6), B: _prices(6, missing=[1])})
        sourced = SourcedData({A: _prices(6), B: _prices(6, missing=[1])}, source=FakeSource({}))
        expected = PastMarketData(plain, _day(5)).daily_series(4)
        assert PastMarketData(sourced, _day(5)).daily_series(4, external=()) == expected
        assert all(item.external == () for item in expected.values())

    def test_reading_in_parts_changes_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """종목을 어떻게 나눠 읽어도 값과 종목의 차례가 같고, 한 번에 묻는 자리는 나눈 만큼이다."""
        stocks = [Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=A.asset_class) for number in (5, 3, 9, 1)]
        versions: dict = {}
        for scale, item in enumerate(stocks, start=1):
            versions |= _every_day(FlowDataset.INVESTOR, "foreign_net_qty", item, 12, scale)
            versions |= _every_day(FlowDataset.LOAN, "balance_qty", item, 12, scale)
        versions[FlowDataset.INVESTOR, stocks[1].symbol, _day(9)] = [(datetime(2099, 1, 1, tzinfo=UTC), {"foreign_net_qty": Decimal(1)})]
        names = ["foreign_net", "pension_net", "lending_balance"]
        prices = {item: _prices(12, missing=[number + 2]) for number, item in enumerate(stocks)}

        def read(size: int, count: int | None) -> tuple[list, list[int]]:
            monkeypatch.setattr(external, "_BATCH", size)
            source = FakeSource(versions, since={FlowDataset.INVESTOR: _day(6)})
            data = SourcedData(prices, source=source, factors={(stocks[2], 7): Fraction(5)})
            sizes = []
            original = source.read
            monkeypatch.setattr(source, "read", lambda *asked: (sizes.append(len(asked[2])), original(*asked))[1])
            series = PastMarketData(data, _day(11)).daily_series(count, external=names)
            return [(item, one, one.external) for item, one in series.items()], sizes

        for count in (None, 5):
            whole, once = read(100, count)
            assert [item for item, *_ in whole] == stocks and len(once) == 3
            for size in (1, 3):
                parts, asked = read(size, count)
                assert parts == whole and sum(asked) == sum(once)
                assert max(asked) <= size * 12
        assert any(value is None for _, _, columns in whole for value in dict(columns)["foreign_net"])

    def test_without_a_source_inputs_are_refused(self) -> None:
        data = PastMarketData(FakeMarketData({A: _prices(4)}), _day(3))
        with pytest.raises(ValueError, match="no source"):
            data.daily_series(external=["foreign_net"])

    def test_an_unknown_input_is_refused(self) -> None:
        data = PastMarketData(SourcedData({A: _prices(4)}, source=FakeSource({})), _day(3))
        with pytest.raises(ValueError, match="unknown external inputs"):
            data.daily_series(external=["close"])
        with pytest.raises(TypeError):
            data.daily_series(external="foreign_net")
        with pytest.raises(ValueError, match="quarterly financial"):
            data.daily_series(external=[min(FUNDAMENTAL_INPUTS)])

    def test_wrappers_give_the_source_of_the_original(self) -> None:
        source = FakeSource(_every_day(FlowDataset.INVESTOR, "foreign_net_qty", A, 6))
        inner = PastMarketData(SourcedData({A: _prices(6), B: _prices(6)}, source=source), _day(5))
        outer = PastMarketData(inner, _day(4))
        assert outer.external_source() is source
        assert _column(outer, "foreign_net")[_day(4)] == 4
        assert _UniverseMarketData(inner, frozenset({A})).external_source() is source


def _row(dataset: FlowDataset, symbol: str, day: date, **values: int | Decimal) -> FlowRow:
    full = dict.fromkeys(flow_value_names(dataset))
    full.update(values)
    return FlowRow(dataset=dataset, symbol=symbol, day=day, known_on=day, values=full)


class TestStoredSource:
    """저장소를 읽는 원천은 그때 알던 판을 주고, 모은 적 없는 자료와 모르는 열은 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def test_it_reads_the_version_known_at_each_moment(self, tmp_path: Path) -> None:
        store = FlowStore(tmp_path)
        first = datetime(2026, 1, 6, 9, tzinfo=UTC)
        second = datetime(2026, 1, 8, 9, tzinfo=UTC)
        for moment, value in ((first, 10), (second, 11)):
            row = _row(FlowDataset.INVESTOR, A.symbol, _day(0), foreign_net_qty=value)
            store.record(
                Market.KR,
                FlowDataset.INVESTOR,
                [FlowFetch(dataset=FlowDataset.INVESTOR, symbol=A.symbol, start=_day(0), end=_day(0), rows=(row,), received_at=moment)],
            )
        FlowProgressLog(tmp_path).add(Market.KR, FlowDataset.INVESTOR, {A.symbol: [(_day(0), _day(0))]}, second)
        source = StoredExternalSource(tmp_path)
        assert source.daily_since(FlowDataset.INVESTOR) is None
        before = (A.symbol, _day(0), first - timedelta(seconds=1))
        middle = (A.symbol, _day(0), second - timedelta(seconds=1))
        after = (A.symbol, _day(0), second)
        other = (A.symbol, _day(1), second)
        values = source.read(FlowDataset.INVESTOR, "foreign_net_qty", [before, middle, after, other])
        assert values == {before: None, middle: Decimal(10), after: Decimal(11), other: None}
        together = source.read_columns(FlowDataset.INVESTOR, ["foreign_net_qty", "pension_net_qty"], [before, after])
        assert together == {
            "foreign_net_qty": {before: None, after: Decimal(11)},
            "pension_net_qty": {before: None, after: None},
        }
        FlowProgressLog(tmp_path).start_daily(Market.KR, FlowDataset.INVESTOR, _day(1))
        assert source.daily_since(FlowDataset.INVESTOR) == _day(1)

    def test_a_dataset_that_was_never_collected_is_refused(self, tmp_path: Path) -> None:
        source = StoredExternalSource(tmp_path)
        with pytest.raises(ValueError, match="no credit data"):
            source.read(FlowDataset.CREDIT, "loan_balance_qty", [(A.symbol, _day(0), _EARLY)])

    def test_data_never_collected_is_refused_without_stocks(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="no loan data"):
            external.add_external(StoredExternalSource(tmp_path), ["lending_balance"], {}, {}, [_day(0)])

    def test_an_unknown_column_is_refused(self, tmp_path: Path) -> None:
        FlowProgressLog(tmp_path).add(Market.KR, FlowDataset.LOAN, {A.symbol: [(_day(0), _day(0))]}, _EARLY)
        with pytest.raises(ValueError, match="no columns"):
            StoredExternalSource(tmp_path).read(FlowDataset.LOAN, "missing_qty", [(A.symbol, _day(0), _EARLY)])


class _Stop(Exception):
    pass


class TestExperiments:
    """학습과 예측은 실험이 쓰는 입력만 넘긴다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    @staticmethod
    def _capture(monkeypatch: pytest.MonkeyPatch, module: object, name: str) -> list:
        seen: list = []

        def fake(experiment: object, trading_days: object, series: object, *args: object, **kwargs: object) -> None:
            seen.append(series)
            raise _Stop

        monkeypatch.setattr(module, name, fake)
        return seen

    def _data(self) -> PastMarketData:
        source = FakeSource(_every_day(FlowDataset.INVESTOR, "foreign_net_qty", A, 60))
        return PastMarketData(SourcedData({A: _prices(60), B: _prices(60)}, source=source), _day(59))

    def test_prediction_and_training_get_the_inputs_of_the_experiment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        from roboframework.backtest import predictions, validation
        from roboframework.features import PartChoice

        from .conftest import make_experiment

        uses = make_experiment(features=(PartChoice("formula", {"text": "foreign_net / volume"}),))
        plain = make_experiment()
        assert uses.external_inputs == ("foreign_net",)
        for experiment, expected in ((uses, ("foreign_net",)), (plain, ())):
            seen = self._capture(monkeypatch, predictions, "compute_experiment_features")
            with pytest.raises(_Stop):
                predictions.predict_days(SimpleNamespace(experiment=experiment), self._data(), [_day(59)])
            trained = self._capture(monkeypatch, validation, "train_experiment")
            with pytest.raises(_Stop):
                validation._fit(self._data(), experiment, _day(40), _day(59), "test")
            seen = [*seen, *trained]
            assert len(seen) == 2
            for series in seen:
                assert tuple(name for name, _ in series[A].external) == expected
            if expected:
                assert dict(seen[0][A].external)["foreign_net"][-1] == 59
