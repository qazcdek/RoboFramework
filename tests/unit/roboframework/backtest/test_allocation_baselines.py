"""이어 굴리기(할인 합, 학습 구간 끝에서 멈춤, 사이 결정)와 기준값 후보(B0~B6, c_t, 심어 둔 초과수익).

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
import random
import statistics
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    BASELINES,
    PastMarketData,
    PortfolioSpec,
    Rollout,
    adjusted_reward,
    baseline_advantages,
    group_advantages,
    market_floors,
    run_allocation,
)
from roboframework.backtest.allocation_diagnosis import (
    _block_counts,
    _null_reference,
    _snr,
)
from roboframework.backtest.portfolio_report import daily_risk_free
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import AllocationDecision, AllocationInputs, AllocationRule

MARKET = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
ALPHA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
DAYS = 60
# 지수는 날마다 1% 내리고, ALPHA는 날마다 0.5% 오른다(지수보다 하루 1.5%의 초과수익을 심음).
MARKET_DAILY = -0.01
ALPHA_DAILY = 0.005


class _Fixed(AllocationRule):
    """늘 같은 비중으로 정하는 규칙."""

    def __init__(self, shares: dict[str, float]) -> None:
        self.shares = shares

    @property
    def name(self) -> str:
        return "fixed"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        return _decision(self.shares)


def _decision(shares: dict[str, float]) -> AllocationDecision:
    """세 포트폴리오 모두에 비중을 준 결정(적지 않은 것은 0, 나머지는 현금)."""
    return AllocationDecision.from_shares({"market": 0.0, "alpha": 0.0, "still": 0.0} | shares)


def _series(daily: float, base: float = 10_000.0) -> list[tuple[int, int]]:
    found, level = [], base
    for _ in range(DAYS):
        found.append((round(level), round(level * (1 + daily))))
        level *= 1 + daily
    return found


def _world(market_data: Callable, strategy: Callable) -> tuple:
    index = [round(100_000 * (1 + MARKET_DAILY) ** (day + 1)) for day in range(DAYS)]
    data = market_data({MARKET: _series(MARKET_DAILY), ALPHA: _series(ALPHA_DAILY)}, index=index)

    def holding(instrument: Instrument) -> Callable:
        return lambda settings: [strategy(lambda market: {instrument: "1"})]

    specs = [
        PortfolioSpec(name="market", make=holding(MARKET)),
        PortfolioSpec(name="alpha", make=holding(ALPHA)),
        PortfolioSpec(name="still", make=lambda settings: [strategy(lambda market: {})]),
    ]
    end = data.days[-1]
    result = run_allocation(
        data=PastMarketData(data, end), portfolios=specs, rule=_Fixed({"market": 0.5, "alpha": 0.5}),
        start=data.days[1], end=end, initial_cash=Decimal(10**8), cost_model=ZeroCostModel(),
        market_index=None, keep_history=False, keep_snapshots=True,
    )  # fmt: skip
    return data, result


def _rollout(rewards: tuple[float, ...], **changes: object) -> Rollout:
    count = len(rewards)
    values = {
        "reward": math.fsum(rewards), "discount": 1.0,
        "days": tuple(date(2026, 1, 5) + timedelta(days=number) for number in range(count)),
        "rewards": rewards, "stock_shares": (1.0,) * count, "market_returns": (0.01,) * count,
        "risk_free": (0.0001,) * count, "cash": 0.0,
    } | changes  # fmt: skip
    return Rollout(**values)  # type: ignore[arg-type]


class TestRollout:
    """이어 굴리기: 손으로 계산한 할인 합, 다음 결정까지는 replay와 같음, 학습 구간 끝에서 멈춤, 사이 결정.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    def test_discounted_sum_and_daily_values(self, market_data: Callable, strategy: Callable) -> None:
        data, result = _world(market_data, strategy)
        snapshot = result.snapshots[2]
        decision = _decision({"market": 1.0})
        rolled = snapshot.rollout(decision, days=10, discount=0.9)
        assert len(rolled.rewards) == len(rolled.days) == len(rolled.stock_shares) == 10
        hand = sum(0.9**number * value for number, value in enumerate(rolled.rewards))
        assert rolled.reward == pytest.approx(hand, rel=1e-12)
        assert rolled.discount == 0.9 and rolled.cash == 0.0
        position = data.days.index(snapshot.day)
        assert rolled.days == tuple(data.days[position + 1 : position + 11])
        # 지수는 날마다 1% 내리고 계좌는 처음 날부터 MARKET만 든다.
        assert rolled.market_returns == pytest.approx([MARKET_DAILY] * 10, abs=2e-5)
        assert rolled.stock_shares == pytest.approx([1.0] * 10, abs=1e-3)
        assert rolled.risk_free == pytest.approx([daily_risk_free(Decimal("3.5"))] * 10)
        # w_t는 시가의 매매 뒤 비중이라 그날의 수익률이 들지 않는다: 첫날은 0.5, 그 뒤는 전날 장 마감의 비중.
        half = snapshot.rollout(_decision({"market": 0.5}), days=6)
        drifted = [0.5 * (1 + MARKET_DAILY) ** day / (0.5 * (1 + MARKET_DAILY) ** day + 0.5) for day in range(6)]
        assert half.stock_shares == pytest.approx(drifted, abs=3e-4)
        assert half.stock_shares[1] - 0.4975 == pytest.approx(0, abs=3e-4)
        # 보상 기간이 없으면 다음 결정 시점까지이고 replay와 같다.
        assert snapshot.rollout(decision).reward == snapshot.replay(decision)
        assert len(snapshot.rollout(decision).rewards) == 5
        cash = snapshot.rollout(_decision({}), days=3)
        assert cash.stock_shares == (0.0, 0.0, 0.0) and cash.cash == 1.0
        with pytest.raises(ValueError, match="discount"):
            snapshot.rollout(decision, days=3, discount=0)
        with pytest.raises(ValueError, match="days"):
            snapshot.rollout(decision, days=0)

    def test_stops_at_the_end_and_follows_the_rule(self, market_data: Callable, strategy: Callable) -> None:
        data, result = _world(market_data, strategy)
        late = result.snapshots[-2]
        rolled = late.rollout(_decision({"market": 1.0}), days=1000)
        # 계좌의 마지막 날(학습이면 학습 구간의 끝)을 넘지 않는다.
        assert rolled.days[-1] == data.days[-1]
        assert len(rolled.days) == len(data.days) - 1 - data.days.index(late.day)
        snapshot = result.snapshots[2]
        start = _decision({"market": 1.0})
        kept = snapshot.rollout(start, days=10)
        switched = snapshot.rollout(start, days=10, follow=_Fixed({"alpha": 1.0}))
        # 다음 결정 시점(5거래일 뒤)부터 follow가 ALPHA로 바꾼다. 그 전은 같다.
        assert switched.rewards[:5] == kept.rewards[:5]
        assert all(value < 0 for value in kept.rewards)
        assert all(value > 0 for value in switched.rewards[5:])


class TestBaselines:
    """기준값 후보: 손으로 계산한 값, B5는 B0과 같음, c_t는 과거만 봄, 심어 둔 초과수익을 찾음.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    def test_group_advantage_modes_by_hand(self) -> None:
        b0 = group_advantages((1.0, 2.0, 3.0), (0.0, 4.0), "B0")
        assert b0 == pytest.approx((-1 / math.sqrt(2), 0.0, 1 / math.sqrt(2)))
        assert group_advantages((1.0, 2.0, 3.0), (0.0, 4.0), "B1") == pytest.approx((-1.0, 0.0, 1.0))
        assert group_advantages((1.0, 2.0, 3.0), (0.0, 4.0), "B2") == pytest.approx((-1.25, 0.0, 1.25))
        assert group_advantages((0.5, 0.5), (0.5, 0.5)) == (0.0, 0.0)
        with pytest.raises(ValueError, match="mode"):
            group_advantages((1.0,), (), "B9")

    def test_adjusted_rewards_by_hand(self) -> None:
        rolled = _rollout(
            (0.01, -0.02), discount=0.9, reward=0.01 + 0.9 * -0.02, stock_shares=(0.5, 1.0),
            market_returns=(0.02, -0.01),
        )  # fmt: skip
        f = 0.0001
        floors = {rolled.days[0]: 0.004, rolled.days[1]: 0.006}
        expected = {
            "B0": 0.01 + 0.9 * -0.02,
            "B3": (0.01 - 0.5 * (0.02 - f - 0.0002)) + 0.9 * (-0.02 - 1.0 * (-0.01 - f - 0.0002)),
            "B4_0.5": (0.01 - 0.25 * (0.02 - f)) + 0.9 * (-0.02 - 0.5 * (-0.01 - f)),
            "B4_1": (0.01 - 0.5 * (0.02 - f)) + 0.9 * (-0.02 - 1.0 * (-0.01 - f)),
            "B5": (0.01 - (0.02 - f)) + 0.9 * (-0.02 - (-0.01 - f)),
            "B6": (0.01 - 0.5 * (0.02 - f - 0.004)) + 0.9 * (-0.02 - 1.0 * (0 - 0.006)),
            "B6_0": (0.01 - 0.5 * (0.02 - f)) + 0.9 * -0.02,
        }
        for kind, value in expected.items():
            found = adjusted_reward(rolled, kind, premium_per_day=0.0002, floors=floors)
            assert found == pytest.approx(value, abs=1e-15), kind
        with pytest.raises(ValueError, match="floors"):
            adjusted_reward(rolled, "B6")
        with pytest.raises(ValueError, match="kind"):
            adjusted_reward(rolled, "B7")

    def test_removing_the_market_from_everyone_keeps_b0(self) -> None:
        market = (0.03, -0.02, 0.01)
        samples = [
            _rollout(rewards, market_returns=market, stock_shares=shares)
            for rewards, shares in (((0.01, 0.0, 0.02), (1.0, 0.9, 0.8)), ((-0.01, 0.01, 0.0), (0.2, 0.2, 0.2)),
                                    ((0.0, 0.0, 0.005), (0.5, 0.5, 0.5)))
        ]  # fmt: skip
        rules = [_rollout((0.002, 0.001, 0.0), market_returns=market), _rollout((0.0, 0.0, 0.0), market_returns=market)]
        b0 = baseline_advantages("B0", samples, rules)
        assert baseline_advantages("B5", samples, rules) == pytest.approx(b0, abs=1e-12)
        assert baseline_advantages("B4_1", samples, rules) != pytest.approx(b0, abs=1e-6)

    def test_paired_with_group_mean(self) -> None:
        market = (0.03, -0.02, 0.01)
        samples = [_rollout((0.01, 0.0, 0.02), market_returns=market), _rollout((-0.01, 0.01, 0.0), market_returns=market)]
        rules = [_rollout((0.0, 0.0, 0.0), market_returns=market)]
        for kind in ("B3", "B4_0.5", "B4_1", "B6_0"):
            adjusted = [adjusted_reward(item, kind) for item in samples]
            ruled = [adjusted_reward(item, kind) for item in rules]
            assert baseline_advantages(f"{kind}+B1", samples, rules) == pytest.approx(
                group_advantages(adjusted, ruled, "B1")
            )
            assert f"{kind}+B1" in BASELINES
        with pytest.raises(ValueError, match="kind"):
            baseline_advantages("B5+B1", samples, rules)

    def test_floors_use_only_the_past(self, market_data: Callable) -> None:
        index = [100, 110, 99, 99, 120, 130]
        data = market_data({MARKET: [(100, 100)] * 6}, index=index, rates=["0"] * 6)
        floors = market_floors(PastMarketData(data, data.days[4]), data.days[0], data.days[4])
        assert list(floors) == list(data.days[:5])
        assert [floors[day] for day in data.days[:5]] == pytest.approx([0.0, 0.0, 0.1, 0.05, 0.1 / 3])
        changed = market_data({MARKET: [(100, 100)] * 6}, index=[*index[:4], 50, 10], rates=["0"] * 6)
        again = market_floors(PastMarketData(changed, changed.days[4]), changed.days[0], changed.days[4])
        assert again == floors

    def test_the_planted_excess_return_is_found(self, market_data: Callable, strategy: Callable) -> None:
        _, result = _world(market_data, strategy)
        snapshot = result.snapshots[2]
        decisions = [_decision(item) for item in ({"market": 1.0}, {"alpha": 1.0}, {})]
        rolled = [snapshot.rollout(decision, days=10, discount=0.9) for decision in decisions]
        rules = [snapshot.rollout(_decision({"market": 0.5, "alpha": 0.5}), days=10, discount=0.9)]
        weights = sum(0.9**number for number in range(10))
        # 지수를 뺀 B4(λ=1)의 보상: ALPHA는 하루 1.5%의 초과수익, MARKET은 현금과 거의 같다.
        market, alpha, cash = (adjusted_reward(item, "B4_1") for item in rolled)
        assert alpha == pytest.approx((ALPHA_DAILY - MARKET_DAILY) * weights, rel=0.05)
        assert abs(market - cash) < 0.001
        b4 = baseline_advantages("B4_1", rolled, rules)
        assert b4[1] == max(b4) and b4[1] > 0
        # B0에서는 내리는 지수 때문에 MARKET이 현금보다 크게 뒤진다.
        b0 = baseline_advantages("B0", rolled, rules)
        assert b0[0] < b0[2] < b0[1]


class _VersionTwo(_Fixed):
    """상태 판 2의 정책을 가진 것처럼 보이는 규칙(정책의 settings.state_version만 봄)."""

    def __init__(self, shares: dict[str, float], version: int = 2) -> None:
        super().__init__(shares)
        self.policy = SimpleNamespace(settings=SimpleNamespace(state_version=version))


class TestAccountState:
    """상태 판 2의 정책이면 계좌 금액, 실제 현금 비중, 못 산 비중을 채우고, 그 밖에는 비운다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    def _run(self, data: object, specs: list, rule: AllocationRule, cash: int = 10**8) -> object:
        return run_allocation(
            data=PastMarketData(data, data.days[-1]), portfolios=specs, rule=rule, start=data.days[1],
            end=data.days[-1], initial_cash=Decimal(cash), cost_model=ZeroCostModel(), market_index=None,
            keep_history=False, keep_snapshots=True,
        )  # fmt: skip

    def test_filled_only_for_version_two(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _specs(market_data, strategy)
        for rule in (_Fixed({"market": 0.5}), _VersionTwo({"market": 0.5}, version=1)):
            inputs = self._run(data, specs, rule).decisions[1].inputs
            assert (inputs.equity, inputs.held_cash, inputs.unbought) == (None, None, None)
        result = self._run(data, specs, _VersionTwo({"market": 0.5}))
        first = result.decisions[0].inputs
        assert (first.equity, first.held_cash, first.unbought) == (Decimal(10**8), Decimal(1), Decimal(0))
        later = result.decisions[1]
        line = next(item for item in result.lines if item.day == later.day)
        assert later.inputs.equity == line.equity
        assert later.inputs.held_cash == pytest.approx(Decimal("0.5"), abs=Decimal("0.01"))
        assert later.inputs.unbought == pytest.approx(Decimal(0), abs=Decimal("0.01"))
        # 다시 돌려도 결정 시점의 값을 그대로 낸다.
        snapshot = result.snapshots[1]
        assert snapshot.inputs == later.inputs
        assert snapshot.replay(_decision({"market": 0.5})) == snapshot.replay(_decision({"market": 0.5}))

    def test_unbought_share_when_money_is_short(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _specs(market_data, strategy)
        # 한 주가 1만 원 안팎인데 8,000원으로는 한 주도 사지 못한다.
        inputs = self._run(data, specs, _VersionTwo({"market": 1.0}), cash=8_000).decisions[1].inputs
        assert inputs.held_cash == Decimal(1)
        assert inputs.unbought == pytest.approx(Decimal(1), abs=Decimal("0.01"))


def _specs(market_data: Callable, strategy: Callable) -> tuple:
    data = market_data({MARKET: _series(0.0), ALPHA: _series(0.0)})

    def holding(instrument: Instrument) -> Callable:
        return lambda settings: [strategy(lambda market: {instrument: "1"})]

    return data, [
        PortfolioSpec(name="market", make=holding(MARKET)),
        PortfolioSpec(name="alpha", make=holding(ALPHA)),
        PortfolioSpec(name="still", make=lambda settings: [strategy(lambda market: {})]),
    ]


def _noise(period: int, horizon: int, *, seed: int, drift: float = 0.0, days: int = 1500) -> tuple:
    """신호 없는(drift가 0인) 날마다의 난수를 보상 기간만큼 겹쳐 더한 경사. 자리 40개, period일마다 결정."""
    chance = random.Random(seed)
    names = [f"d{number:05d}" for number in range(days + horizon + 1)]
    positions = {name: number for number, name in enumerate(names)}
    gradients = {}
    for slot in range(40):
        noise = [chance.gauss(drift, 1.0) for _ in names]
        gradients[slot] = {
            names[day]: [math.fsum(noise[day + 1 : day + 1 + horizon])] for day in range(0, days, period)
        }
    return gradients, positions


class TestOverlapScore:
    """경사의 신호 대 잡음: 겹친 보상 기간을 독립 표본으로 세지 않아 신호가 없으면 기간과 결정 주기에 따라 커지지
    않고, 신호는 찾으며, 같은 날이 여러 번 와도 같고, 묶음이 모자라면 None이다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    def test_no_signal_stays_flat(self) -> None:
        found = {}
        for period in (1, 5):
            for horizon in (5, 20, 60):
                values = [_snr(*_noise(period, horizon, seed=seed), horizon) for seed in range(4)]
                found[period, horizon] = statistics.fmean(values)
        # 신호가 없으면 |t|의 가운데값(약 0.67) 근처이고 기간에 따라 커지지 않는다(고치기 전: 0.72·1.45·2.94).
        assert all(0.5 < value < 0.9 for value in found.values()), found
        assert max(found.values()) - min(found.values()) < 0.25, found

    def test_signal_overlap_and_too_few_blocks(self) -> None:
        gradients, positions = _noise(5, 20, seed=1, drift=0.2)
        assert _snr(gradients, positions, 20) > 3
        plain, positions = _noise(5, 20, seed=2)
        # 에피소드끼리 같은 날이 겹치면 그날의 값은 먼저 평균하므로 같은 값을 두 번 넣어도 같다.
        doubled = {slot: {day: values * 2 for day, values in by_day.items()} for slot, by_day in plain.items()}
        assert _snr(doubled, positions, 20) == pytest.approx(_snr(plain, positions, 20))
        short, positions = _noise(5, 60, seed=3, days=150)
        assert _snr(short, positions, 60) is None


class TestNullReference:
    """신호 없는 기준값: 묶음이 4, 10, 30개면 가운데값이 줄고(적으면 0.67보다 큼), 같은 씨앗이면 같으며, 묶음 수를 셈.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    @staticmethod
    def _layout(blocks: int) -> tuple:
        days = [f"d{number:04d}" for number in range(blocks * 5)]
        positions = {day: number for number, day in enumerate(days)}
        return {slot: {day: [0.0] for day in days} for slot in ("a", "b", "cash")}, positions

    def test_reference_by_block_count(self) -> None:
        found = {}
        for blocks in (4, 10, 30):
            gradients, positions = self._layout(blocks)
            assert set(_block_counts(gradients, positions, 5).values()) == {blocks}
            reference = _null_reference(gradients, positions, 5)
            assert reference == _null_reference(gradients, positions, 5)
            assert reference["draws"] == 200 and reference["p95"] > reference["median"]
            found[blocks] = reference["median"]
        # 묶음이 적으면 신호가 없어도 0.67보다 크다(4개 약 0.87, 10개 약 0.78, 30개 약 0.68).
        assert found[4] > found[10] > found[30]
        assert 0.75 < found[4] < 1.1 and 0.65 < found[10] < 0.95 and 0.6 < found[30] < 0.8
        short, positions = self._layout(3)
        assert _null_reference(short, positions, 5) == {"median": None, "p95": None, "draws": 200}
