"""1층 합격 기준: 한곳의 문턱, 관문의 값, 실력 없는 후보의 m, 관문의 판정.

@doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
"""

import math
import random
import statistics
from dataclasses import replace
from datetime import date, timedelta

import pytest

from roboframework.backtest import adjusted_sharpe
from roboframework.experiments.acceptance import (
    CRITERIA,
    AcceptanceCriteria,
    annual_alpha,
    choosing_gate,
    combined_t,
    confirmation_gate,
    cost_gate,
    difference_t,
    holdout_gate,
    ic_t,
    join_days,
    money_t,
    positive_quarter_share,
    may_enter,
    replacement_failures,
    seed_sharpes,
    stress_gate,
    yearly_ic_t,
)
from roboframework.models import daily_mean


def _days(count: int, start: date = date(2016, 1, 4)) -> list[date]:
    days = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _series(days: list[date], values: list[float]) -> dict[date, float]:
    return dict(zip(days, values, strict=True))


class TestCriteria:
    """문턱은 한곳에 판과 함께 있고, 바꿀 값은 필드 하나씩이다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    def test_the_defaults_are_version_4_with_the_user_answers(self) -> None:
        assert CRITERIA.to_document() == {
            "version": 5,
            "min_validation_days": 504,
            "choosing_m": 0.5,
            "confirmation_m": 1.645,
            "min_reference_wins": 4,
            "holdout_m": 0.0,
            "quarter_share": 0.5,
            "year_t_floor": -2.0,
            "stress_ic_t_floor": -2.0,
            "stress_sharpe_floor": -1.0,
            "cost_multiple": 1.5,
            "replace_t": 1.0,
            "confirmations_per_quarter": 3,
            "confirmations_total": 10,
            "quarter_days": 63,
            "min_confirmation_days": 234,
            "min_value_stocks": 100,
            "value_day_share": 0.95,
        }

    def test_a_user_answer_changes_one_field(self) -> None:
        strict = replace(CRITERIA, version=CRITERIA.version + 1, confirmation_m=2.576)
        gate = confirmation_gate(
            sharpe=1.0, m=2.0, quarter_share=0.6, yearly_t={2016: 1.0}, beats_references=True,
            delisting_ok=True, criteria=strict,
        )  # fmt: skip
        assert not gate.passed and gate.failures == ("m 2.0000 < 2.576",)

    @pytest.mark.parametrize(
        ("changes", "error"),
        [
            ({"version": 0}, ValueError),
            ({"version": True}, TypeError),
            ({"choosing_m": math.nan}, ValueError),
            ({"min_reference_wins": 0}, ValueError),
            ({"min_reference_wins": 6}, ValueError),
            ({"choosing_m": "1"}, TypeError),
            ({"cost_multiple": 0.5}, ValueError),
            ({"quarter_share": 1.5}, ValueError),
            ({"confirmations_per_quarter": 11}, ValueError),
            ({"quarter_days": 0}, ValueError),
            ({"min_value_stocks": 0}, ValueError),
            ({"value_day_share": 1.5}, ValueError),
        ],
    )
    def test_wrong_values_are_rejected(self, changes: dict, error: type) -> None:
        with pytest.raises(error):
            AcceptanceCriteria(**changes)

    def test_a_required_year_without_ic_is_not_passed(self) -> None:
        arguments = {
            "sharpe": 1.0, "m": 2.0, "quarter_share": 0.6, "yearly_t": {2017: 1.0, 2019: 1.0},
            "beats_references": True, "delisting_ok": True,
        }  # fmt: skip
        assert confirmation_gate(**arguments).passed
        gate = confirmation_gate(**arguments, required_years=(2017, 2018, 2019))
        assert not gate.passed and gate.failures == ("years without IC: [2018]",)


class TestGateValues:
    """관문의 값: S, t_돈, t_IC, m, 흔들림, 차이, 비용.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    def test_money_t_and_m(self) -> None:
        assert money_t(1.0, 252) == 1.0
        assert money_t(0.5, 1008) == pytest.approx(1.0)
        assert combined_t(1.0, 2.0) == 1.5
        with pytest.raises(ValueError):
            money_t(1.0, 0)
        with pytest.raises(ValueError):
            combined_t(math.inf, 0.0)

    def test_ic_t_uses_a_lag_of_twice_the_answer_days_and_the_null_scale(self) -> None:
        rng = random.Random(1)
        days = _days(300)
        ic = _series(days, [rng.gauss(0.01, 0.1) for _ in days])
        expected = daily_mean([ic[day] for day in days], 10).t
        assert ic_t(ic, answer_days=5, null_scale=1.0) == pytest.approx(expected)
        assert ic_t(ic, answer_days=5, null_scale=2.0) == pytest.approx(expected / 2)
        shuffled = dict(reversed(list(ic.items())))
        assert ic_t(shuffled, answer_days=5, null_scale=1.0) == pytest.approx(expected)
        with pytest.raises(ValueError):
            ic_t(ic, answer_days=5, null_scale=0.0)
        with pytest.raises(ValueError):
            ic_t({}, answer_days=5, null_scale=1.0)
        with pytest.raises(TypeError):
            ic_t(ic, answer_days=True, null_scale=1.0)

    def test_seed_sharpes_average_the_adjusted_sharpe_of_each_seed(self) -> None:
        rng = random.Random(2)
        days = _days(100)
        market = _series(days, [rng.gauss(0, 0.01) for _ in days])
        seeds = [_series(days, [0.8 * market[day] + rng.gauss(0.0005, 0.01) for day in days]) for _ in range(3)]
        found = seed_sharpes(seeds, market)
        assert found.values == tuple(adjusted_sharpe(seed, market) for seed in seeds)
        assert found.mean == pytest.approx(statistics.fmean(found.values))
        with pytest.raises(ValueError):
            seed_sharpes([], market)
        with pytest.raises(ValueError):
            seed_sharpes([dict(list(seeds[0].items())[1:])], market)

    def test_quarter_share_drops_the_short_last_group(self) -> None:
        days = _days(63 * 3 + 10)
        values = [0.1] * 63 + [-0.1] * 63 + [0.1] * 63 + [-5.0] * 10
        assert positive_quarter_share(_series(days, values)) == pytest.approx(2 / 3)
        assert positive_quarter_share(_series(days[:62], values[:62])) is None

    def test_yearly_ic_t_splits_by_calendar_year(self) -> None:
        rng = random.Random(3)
        days = _days(600)
        ic = _series(days, [rng.gauss(0, 0.1) for _ in days])
        yearly = yearly_ic_t(ic, answer_days=5, null_scale=1.0)
        assert list(yearly) == [2016, 2017, 2018]
        only_2017 = {day: value for day, value in ic.items() if day.year == 2017}
        assert yearly[2017] == ic_t(only_2017, answer_days=5, null_scale=1.0)

    def test_difference_t_uses_the_common_days(self) -> None:
        days = _days(50)
        rng = random.Random(4)
        one = _series(days, [rng.gauss(0.001, 0.01) for _ in days])
        other = _series(days[5:], [rng.gauss(0, 0.01) for _ in days[5:]])
        expected = daily_mean([one[day] - other[day] for day in days[5:]], 10).t
        assert difference_t(one, other, answer_days=5) == pytest.approx(expected)
        with pytest.raises(ValueError, match="common days"):
            difference_t(dict(list(one.items())[:2]), other, answer_days=5)

    def test_annual_alpha_is_the_intercept_against_the_basket(self) -> None:
        days = _days(200)
        rng = random.Random(5)
        market = _series(days, [rng.gauss(0, 0.01) for _ in days])
        own = {day: 0.0002 + 1.3 * value for day, value in market.items()}
        assert annual_alpha(own, market) == pytest.approx(0.0002 * 252)
        with pytest.raises(ValueError, match="same days"):
            annual_alpha(own, dict(list(market.items())[1:]))

    def test_join_days_refuses_counting_a_day_twice(self) -> None:
        first = {date(2017, 1, 2): 0.1}
        second = {date(2024, 1, 2): 0.2}
        assert join_days(second, first) == {date(2017, 1, 2): 0.1, date(2024, 1, 2): 0.2}
        with pytest.raises(ValueError, match="share days"):
            join_days(first, first)


class TestNoSkill:
    """실력 없는 후보를 많이 재도 m은 1 밖으로 퍼지지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    def test_m_of_many_no_skill_candidates_stays_within_one(self) -> None:
        rng = random.Random(20261225)
        answer_days = 5
        days = _days(504)
        values = []
        for _ in range(300):
            # 정답 5일이 겹쳐 IC가 5일씩 이어지는 실력 없는 예측.
            noise = [rng.gauss(0, 0.1) for _ in range(len(days) + answer_days - 1)]
            ic = _series(days, [statistics.fmean(noise[n : n + answer_days]) for n in range(len(days))])
            market = _series(days, [rng.gauss(0, 0.01) for _ in days])
            seeds = [_series(days, [market[day] + rng.gauss(0, 0.01) for day in days]) for _ in range(2)]
            sharpe = seed_sharpes(seeds, market).mean
            values.append(combined_t(ic_t(ic, answer_days=answer_days, null_scale=1.0), money_t(sharpe, len(days))))
        assert abs(statistics.fmean(values)) < 0.2
        assert statistics.stdev(values) < 1.0
        passing = sum(value >= CRITERIA.confirmation_m for value in values) / len(values)
        assert passing < 0.05


class TestGates:
    """관문의 판정은 9.3의 표 그대로다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    def test_choosing(self) -> None:
        assert choosing_gate(sharpe=0.1, m=0.5, validation_days=504).passed
        failed = choosing_gate(sharpe=0.0, m=0.49, validation_days=503)
        assert not failed.passed and len(failed.failures) == 3
        assert failed.to_document()["name"] == "choosing"

    def test_confirmation(self) -> None:
        good = {
            "sharpe": 0.5, "m": 1.645, "quarter_share": 0.5, "yearly_t": {2016: -1.9, 2017: 1.0},
            "beats_references": True, "delisting_ok": True,
        }  # fmt: skip
        assert confirmation_gate(**good).passed
        for changes in (
            {"sharpe": 0.0},
            {"m": 1.64},
            {"quarter_share": 0.49},
            {"quarter_share": None},
            {"yearly_t": {2016: -2.0}},
            {"beats_references": False},
            {"delisting_ok": False},
        ):
            assert not confirmation_gate(**(good | changes)).passed, changes

    def test_stress_fails_when_it_cannot_be_measured(self) -> None:
        assert stress_gate(ic_t=-1.99, sharpe=-0.99).passed
        assert not stress_gate(ic_t=-2.0, sharpe=0.0).passed
        assert not stress_gate(ic_t=0.0, sharpe=-1.0).passed
        assert stress_gate(ic_t=None, sharpe=1.0).failures == ("cannot be measured",)
        assert not stress_gate(ic_t=1.0, sharpe=None).passed

    def test_holdout(self) -> None:
        assert holdout_gate(sharpe=0.01, m=0.01).passed
        assert not holdout_gate(sharpe=0.01, m=0.0).passed
        assert not holdout_gate(sharpe=0.0, m=1.0).passed

    def test_cost_pays_the_cost_once_more(self) -> None:
        # S68: 비용 1.5배라 연 α − 0.5 × 한 해 비용 ≥ 0.
        assert cost_gate(alpha=0.05, annual_cost=0.1).passed
        assert not cost_gate(alpha=0.05, annual_cost=0.1001).passed
        assert not cost_gate(alpha=0.05, annual_cost=0.06, criteria=replace(CRITERIA, cost_multiple=2.0)).passed
        with pytest.raises(ValueError):
            cost_gate(alpha=0.05, annual_cost=-0.01)

    def test_replacing_the_incumbent(self) -> None:
        one, two = "confirmation_difference", "holdout_difference"
        assert replacement_failures(confirmation_t=1.0, holdout_mean=0.0) == ()
        assert replacement_failures(confirmation_t=0.99, holdout_mean=0.1) == (one,)
        assert replacement_failures(confirmation_t=2.0, holdout_mean=-0.0001) == (two,)
        # 재지 않은 것은 지킨 것으로 치지 않는다.
        assert replacement_failures(confirmation_t=None, holdout_mean=None) == (one, two)
        with pytest.raises(ValueError):
            replacement_failures(confirmation_t=float("nan"), holdout_mean=0.0)

    def test_entering_needs_the_pass_and_the_replacement(self) -> None:
        # S68: 처음 합격한 1층도 시도 33을 바꾸는 조건을 지켜야 한다.
        assert may_enter(is_accepted=True, failed_replacement=())
        assert not may_enter(is_accepted=True, failed_replacement=("holdout_difference",))
        assert not may_enter(is_accepted=False, failed_replacement=())
