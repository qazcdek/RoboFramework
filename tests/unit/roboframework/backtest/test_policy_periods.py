"""두 구간 시험의 기간, 예측이 배운 날의 검사, 구간의 성적.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from roboframework.backtest import (
    EARLY_TEST_END,
    EARLY_TEST_START,
    WARMUP_DAYS,
    AccountLine,
    LearnedTooLate,
    period_performance,
    plan_policy_periods,
    require_learned_before,
    require_walk_forward,
    split_holdout,
)


def _weekdays(first: date, last: date) -> list[date]:
    days, day = [], first
    while day <= last:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


DAYS = _weekdays(date(2019, 6, 3), date(2026, 9, 30))
SPLIT = split_holdout(DAYS, as_of=date(2026, 12, 20), gap_days=210)


def _plan(days: list[date] = DAYS, **changes: object):  # type: ignore[no-untyped-def]
    options = {
        "split": SPLIT, "horizon_days": 20, "reward_days": 20, "validation_days": 60,
        "least_training_days": 10,
    } | changes  # fmt: skip
    return plan_policy_periods(days, **options)  # type: ignore[arg-type]


class TestPeriods:
    """앞 시험은 2020년, 학습은 간격 뒤부터 열린 구간 끝의 검증 앞까지, 뒤 시험은 홀드아웃이다.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """

    def test_training_never_touches_2020_or_the_gap(self) -> None:
        plan = _plan()
        early = [day for day in DAYS if EARLY_TEST_START <= day <= EARLY_TEST_END]
        assert plan.early_test == (early[0], early[-1])
        # 간격은 예측 기간과 보상 기간을 합친 것이다.
        assert plan.gap_days == 40
        gap = DAYS.index(plan.training[0]) - DAYS.index(early[-1]) - 1
        assert gap == plan.gap_days and plan.training[0] > EARLY_TEST_END
        assert (
            DAYS.index(plan.validation[0]) - DAYS.index(plan.training[1]) - 1
            == plan.gap_days
        )
        assert (
            plan.validation[1] == SPLIT.open_end
            and plan.training[1] < plan.validation[0]
        )
        assert plan.late_test == (SPLIT.holdout_start, SPLIT.holdout_end)
        assert (
            DAYS.index(plan.early_test[0]) - DAYS.index(plan.early_run[0])
            == WARMUP_DAYS
        )
        assert (
            DAYS.index(plan.late_test[0]) - DAYS.index(plan.late_run[0]) == WARMUP_DAYS
        )
        assert plan.early_cutoff == date(2019, 12, 31) and plan.early_reason is None
        # 보상 기간이 0이면 예측 기간만, 짧으면 20일이다.
        assert (
            _plan(reward_days=0).gap_days == 20
            and _plan(horizon_days=5, reward_days=5).gap_days == 20
        )
        assert plan.to_document()["training"] == {
            "start": plan.training[0].isoformat(),
            "end": plan.training[1].isoformat(),
        }

    def test_without_early_days_the_reason_is_kept_and_training_is_the_same(
        self,
    ) -> None:
        plan = _plan()
        given = _plan(early_reason="no backfill status in the data folder")
        assert (
            given.early_test is None
            and given.early_run is None
            and given.early_cutoff is None
        )
        assert given.early_reason == "no backfill status in the data folder"
        assert (given.training, given.validation, given.late_test) == (
            plan.training,
            plan.validation,
            plan.late_test,
        )
        # 2020년 앞에 미리 굴릴 날이 모자라면 스스로 까닭을 적는다.
        short = [day for day in DAYS if day >= date(2019, 12, 2)]
        found = _plan(
            short, split=split_holdout(short, as_of=date(2026, 12, 20), gap_days=210)
        )
        assert (
            found.early_test is None
            and "needs 60 trading days before 2020-01-02" in found.early_reason
        )

    def test_bad_inputs(self) -> None:
        with pytest.raises(ValueError, match="no trading day from 2020-01-02"):
            _plan([day for day in DAYS if day.year != 2020])
        with pytest.raises(ValueError, match="less than"):
            _plan(least_training_days=5000)
        with pytest.raises(ValueError, match="horizon_days"):
            _plan(horizon_days=0)


class TestLearnedDays:
    """앞 시험의 예측은 2019년까지 배운 모델만, 학습에 넣는 예측은 날마다 그날 앞의 자료로만 배운 것.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """

    def test_predictions_learned_after_2019_are_refused(self) -> None:
        early = [day for day in DAYS if day.year == 2020]
        cutoff = date(2019, 12, 31)
        require_learned_before(dict.fromkeys(early, date(2019, 12, 2)), early, cutoff)
        later = dict.fromkeys(early, date(2019, 12, 2)) | {early[100]: date(2020, 5, 4)}
        with pytest.raises(
            LearnedTooLate, match="trained until 2020-05-04, after 2019-12-31"
        ):
            require_learned_before(later, early, cutoff)
        with pytest.raises(LearnedTooLate, match="no prediction"):
            require_learned_before({}, early, cutoff)

    def test_walk_forward_needs_the_answer_days(self) -> None:
        days = DAYS[:50]
        good = {day: days[number - 5] for number, day in enumerate(days) if number >= 5}
        require_walk_forward(good, days, 5)
        with pytest.raises(LearnedTooLate, match="less than 5 trading days before"):
            require_walk_forward(good | {days[30]: days[27]}, days, 5)
        with pytest.raises(LearnedTooLate, match="no prediction"):
            require_walk_forward(good, days, 5, days=days[:10])


def _lines(days: list[date], returns: list[float]) -> list[AccountLine]:
    return [
        AccountLine(
            day=day, equity=Decimal(1), daily_return=value, risk_free=0.0001, reward=value, cost=Decimal(0),
            cost_before_netting=Decimal(0), saved_cost=Decimal(0), weights={}, cash_weight=Decimal(1),
            decided=False,
        )
        for day, value in zip(days, returns, strict=True)
    ]  # fmt: skip


class TestPerformance:
    """구간의 성적: 이름마다와 KOSPI200, 현금, 가장 큰 하락, 평온한 때와 거친 때.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """

    def test_each_name_with_the_index_cash_and_regimes(self) -> None:
        days = DAYS[:40]
        # 앞 20일은 잔잔하고 뒤 20일은 크게 흔들리는 지수.
        closes, value = {}, 100.0
        for number, day in enumerate(days):
            value *= 1 + (0.001 if number < 20 else (0.03 if number % 2 else -0.03))
            closes[day] = value
        test = days[25:]
        grpo = _lines(test, [0.01, -0.02, 0.01] * 5)
        equal = _lines(test, [0.0] * 15)
        found = period_performance({"grpo": grpo, "equal_weight": equal}, index_closes=closes,
                                   start=test[0], end=test[-1], regime_days=5)  # fmt: skip
        results = found["results"]
        assert set(results) == {"grpo", "equal_weight", "kospi200", "cash"}
        assert found["day_count"] == 15 and found["start"] == test[0].isoformat()
        assert (
            results["equal_weight"]["total_return"] == 0
            and results["equal_weight"]["max_drawdown"] == 0
        )
        assert results["grpo"]["max_drawdown"] < -0.019
        assert results["cash"]["mean_daily_return"] == pytest.approx(0.0001)
        assert results["kospi200"]["mean_daily_return"] == pytest.approx(
            sum(closes[day] / closes[days[days.index(day) - 1]] - 1 for day in test)
            / 15
        )
        regimes = found["regimes"]
        assert (
            regimes["calm_days"] + regimes["turbulent_days"] + regimes["unknown_days"]
            == 15
        )
        assert results["grpo"]["calm"]["days"] == regimes["calm_days"]
        with pytest.raises(ValueError, match="other days"):
            period_performance({"grpo": grpo, "equal_weight": equal[1:]}, index_closes=closes,
                               start=test[0], end=test[-1])  # fmt: skip
        with pytest.raises(ValueError, match="no close"):
            period_performance(
                {"grpo": grpo}, index_closes={}, start=test[0], end=test[-1]
            )
