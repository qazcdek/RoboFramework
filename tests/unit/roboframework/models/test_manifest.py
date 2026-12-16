"""설명서 타입과 성과 기록의 구간 규칙 테스트.

@doc: knowledge/semantic/design/Models.md#6-설명서
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from roboframework.market import AssetClass, BarInterval, Currency, Market
from roboframework.models import (
    DataRequirement,
    Evaluation,
    EvaluationSplit,
    HoldingPeriod,
    ModelKind,
    ModelManifest,
    Period,
)


def _period(start_year: int, end_year: int) -> Period:
    return Period(
        start=datetime(start_year, 1, 1, tzinfo=UTC), end=datetime(end_year, 1, 1, tzinfo=UTC)
    )


def _evaluation(split: EvaluationSplit, period: Period) -> Evaluation:
    return Evaluation(split=split, period=period, metrics={"total_return": 0.1})


class TestPeriod:
    """Period: 시간대 있는 반열린 구간, 겹침과 포함.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    def test_overlaps_and_contains(self) -> None:
        whole = _period(2020, 2024)
        assert whole.overlaps(_period(2023, 2025))
        assert not whole.overlaps(_period(2024, 2025))
        assert not _period(2024, 2025).overlaps(whole)
        assert whole.contains(_period(2021, 2024))
        assert whole.contains(whole)
        assert not whole.contains(_period(2023, 2025))

    def test_rejects_bad_bounds(self) -> None:
        with pytest.raises(ValueError, match="earlier"):
            _period(2024, 2024)
        with pytest.raises(ValueError, match="time zone"):
            Period(start=datetime(2020, 1, 1), end=datetime(2021, 1, 1, tzinfo=UTC))
        with pytest.raises(TypeError):
            Period(start="2020-01-01", end=datetime(2021, 1, 1, tzinfo=UTC))  # type: ignore[arg-type]

    def test_rejects_non_period_argument(self) -> None:
        with pytest.raises(TypeError, match="Period"):
            _period(2020, 2021).overlaps("2020")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="Period"):
            _period(2020, 2021).contains(None)  # type: ignore[arg-type]


class TestHoldingPeriod:
    """HoldingPeriod: 초 단위의 양수 범위.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    def test_accepts_range(self) -> None:
        holding = HoldingPeriod(minimum=timedelta(minutes=5), maximum=timedelta(minutes=5))
        assert holding.minimum == holding.maximum

    @pytest.mark.parametrize(
        ("minimum", "maximum"),
        [
            (timedelta(0), timedelta(days=1)),
            (timedelta(days=-1), timedelta(days=1)),
            (timedelta(seconds=1, microseconds=5), timedelta(days=1)),
            (timedelta(days=2), timedelta(days=1)),
        ],
    )
    def test_rejects_bad_values(self, minimum: timedelta, maximum: timedelta) -> None:
        with pytest.raises(ValueError):
            HoldingPeriod(minimum=minimum, maximum=maximum)

    def test_rejects_non_timedelta(self) -> None:
        with pytest.raises(TypeError, match="timedelta"):
            HoldingPeriod(minimum=60, maximum=timedelta(days=1))  # type: ignore[arg-type]


class TestDataRequirement:
    """DataRequirement: 시장, 봉 주기, 1 이상의 봉 개수.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    def test_accepts_values(self) -> None:
        item = DataRequirement(market=Market.US, interval=BarInterval.MINUTE_5, lookback=1)
        assert item.lookback == 1

    @pytest.mark.parametrize(
        "fields",
        [
            {"market": "KR", "interval": BarInterval.DAY, "lookback": 1},
            {"market": Market.KR, "interval": "1d", "lookback": 1},
            {"market": Market.KR, "interval": BarInterval.DAY, "lookback": True},
            {"market": Market.KR, "interval": BarInterval.DAY, "lookback": 1.0},
        ],
    )
    def test_rejects_wrong_types(self, fields: dict) -> None:
        with pytest.raises(TypeError):
            DataRequirement(**fields)

    def test_rejects_zero_lookback(self) -> None:
        with pytest.raises(ValueError, match="lookback"):
            DataRequirement(market=Market.KR, interval=BarInterval.DAY, lookback=0)


class TestEvaluation:
    """Evaluation: 구간 종류, 기간, 이름 붙은 지표.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    def test_stores_read_only_float_metrics(self) -> None:
        metrics = {"trade_count": 12, "sharpe_ratio": 1.4}
        evaluation = Evaluation(
            split=EvaluationSplit.HOLDOUT, period=_period(2024, 2025), metrics=metrics
        )
        metrics.clear()
        assert evaluation.metrics == {"trade_count": 12.0, "sharpe_ratio": 1.4}
        with pytest.raises(TypeError):
            evaluation.metrics["x"] = 1.0  # type: ignore[index]

    @pytest.mark.parametrize(
        ("fields", "error"),
        [
            ({"metrics": {}}, ValueError),
            ({"metrics": {"Total": 1.0}}, ValueError),
            ({"metrics": {"total": float("nan")}}, ValueError),
            ({"metrics": [("total", 1.0)]}, TypeError),
            ({"split": "holdout"}, TypeError),
            ({"period": (1, 2)}, TypeError),
        ],
    )
    def test_rejects_bad_fields(self, fields: dict, error: type[Exception]) -> None:
        values = {
            "split": EvaluationSplit.HOLDOUT,
            "period": _period(2024, 2025),
            "metrics": {"total_return": 0.1},
        }
        values.update(fields)
        with pytest.raises(error):
            Evaluation(**values)


class TestModelManifest:
    """ModelManifest: 필드 검사와 순서열·집합 변환.

    @doc: knowledge/semantic/design/Models.md#62-modelmanifest
    """

    def test_converts_collections_and_defaults(
        self, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        manifest = make_manifest(
            features=["a", "b"],
            markets=[Market.KR, Market.US, Market.KR],
            asset_classes={AssetClass.STOCK},
            data=[],
        )
        assert manifest.features == ("a", "b")
        assert manifest.markets == frozenset({Market.KR, Market.US})
        assert manifest.asset_classes == frozenset({AssetClass.STOCK})
        assert manifest.data == ()
        assert manifest.training_period is None
        assert manifest.evaluations == ()
        assert manifest.description == ""

    @pytest.mark.parametrize(
        "fields",
        [
            {"name": "Momentum"},
            {"name": "-x"},
            {"version": "1.0"},
            {"version": "01.0.0"},
            {"version": "1.0.0-beta"},
            {"features": ("a", "a")},
            {"features": ("Return",)},
            {"prediction_name": "forward-return"},
            {"markets": ()},
            {"asset_classes": []},
            {
                "data": [
                    DataRequirement(market=Market.KR, interval=BarInterval.DAY, lookback=5),
                    DataRequirement(market=Market.KR, interval=BarInterval.DAY, lookback=9),
                ]
            },
        ],
    )
    def test_rejects_bad_values(
        self, make_manifest: Callable[..., ModelManifest], fields: dict
    ) -> None:
        with pytest.raises(ValueError):
            make_manifest(**fields)

    @pytest.mark.parametrize(
        "fields",
        [
            {"name": 1},
            {"kind": "prediction"},
            {"features": "return_20d"},
            {"markets": ["KR"]},
            {"asset_classes": [AssetClass.STOCK, "etf"]},
            {"holding_period": timedelta(days=1)},
            {"data": [("KR", "1d", 5)]},
            {"training_period": (1, 2)},
            {"evaluations": [{"split": "holdout"}]},
            {"description": None},
        ],
    )
    def test_rejects_wrong_types(
        self, make_manifest: Callable[..., ModelManifest], fields: dict
    ) -> None:
        with pytest.raises(TypeError):
            make_manifest(**fields)

    def test_policy_may_have_no_features(
        self, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        manifest = make_manifest(
            kind=ModelKind.POLICY, features=(), data=(), base_currency=Currency.USD
        )
        assert manifest.kind is ModelKind.POLICY
        assert manifest.features == ()
        assert manifest.base_currency is Currency.USD

    def test_base_currency_only_for_policy(
        self, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        assert make_manifest().base_currency is None
        with pytest.raises(ValueError, match="policy manifest must have base_currency"):
            make_manifest(kind=ModelKind.POLICY)
        with pytest.raises(ValueError, match="prediction manifest must not"):
            make_manifest(base_currency=Currency.KRW)
        with pytest.raises(TypeError, match="Currency"):
            make_manifest(kind=ModelKind.POLICY, base_currency="KRW")


class TestEvaluationPeriods:
    """성과 기록의 구간 규칙: 학습 구간과 검증 구간을 섞지 않는다.

    @doc: knowledge/semantic/design/Models.md#62-modelmanifest
    """

    def test_accepts_separated_periods(self, make_manifest: Callable[..., ModelManifest]) -> None:
        manifest = make_manifest(
            training_period=_period(2018, 2022),
            evaluations=[
                _evaluation(EvaluationSplit.TRAINING, _period(2018, 2022)),
                _evaluation(EvaluationSplit.VALIDATION, _period(2022, 2023)),
                _evaluation(EvaluationSplit.HOLDOUT, _period(2023, 2024)),
                _evaluation(EvaluationSplit.PAPER, _period(2024, 2025)),
            ],
        )
        assert [e.split for e in manifest.evaluations] == list(EvaluationSplit)

    def test_accepts_untrained_model_without_training_record(
        self, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        manifest = make_manifest(evaluations=[_evaluation(EvaluationSplit.HOLDOUT, _period(2020, 2021))])
        assert manifest.training_period is None

    @pytest.mark.parametrize(
        ("training", "evaluations", "message"),
        [
            (None, [(EvaluationSplit.TRAINING, (2018, 2019))], "within"),
            ((2018, 2022), [(EvaluationSplit.TRAINING, (2021, 2023))], "within"),
            ((2018, 2022), [(EvaluationSplit.VALIDATION, (2021, 2023))], "overlap training"),
            ((2018, 2022), [(EvaluationSplit.HOLDOUT, (2017, 2019))], "overlap training"),
            ((2018, 2022), [(EvaluationSplit.PAPER, (2019, 2020))], "overlap training"),
            (
                (2018, 2022),
                [(EvaluationSplit.VALIDATION, (2022, 2024)), (EvaluationSplit.HOLDOUT, (2023, 2025))],
                "overlap validation",
            ),
        ],
    )
    def test_rejects_mixed_periods(
        self,
        make_manifest: Callable[..., ModelManifest],
        training: tuple[int, int] | None,
        evaluations: list[tuple[EvaluationSplit, tuple[int, int]]],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            make_manifest(
                training_period=None if training is None else _period(*training),
                evaluations=[_evaluation(split, _period(*years)) for split, years in evaluations],
            )
