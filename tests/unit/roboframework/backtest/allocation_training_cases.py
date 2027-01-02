"""PyTorch를 가져오는 GRPO 학습 고리 테스트. 이름이 test_로 시작하지 않아 test_allocation_training이 새 프로세스에서만 돌린다.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    BASELINES,
    EPISODE_VERSION,
    PastMarketData,
    PortfolioSpec,
    TrainingRound,
    best_round,
    diagnose_episode,
    estimate_rewards,
    plan_episodes,
    run_allocation,
    should_stop,
    summarize_diagnosis,
    train_allocation,
)
from roboframework.backtest.allocation_run import Snapshot
from roboframework.backtest.allocation_training import _seed
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import AllocationPolicy, GrpoRule, GrpoSettings

UP = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
DOWN = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
DAYS = 75
TRAINING_END = 39
VALIDATION = (45, 56)
EVALUATION_START = 61


def _world(market_data: Callable, strategy: Callable, *, crash: int | None = None) -> tuple:
    """날마다 1% 오르는 종목만 담는 포트폴리오, 1% 내리는 종목만 담는 포트폴리오, 현금만 두는 포트폴리오.

    포트폴리오가 둘이면 바퀴의 절반쯤은 하나만 뽑혀(내리는 것만 있으면 현금이 답) 배우는 것이 흔들린다.
    crash를 주면 그 전에는 둘 다 오르고(1%, 0.5%) 그날부터 둘 다 1% 내린다(학습에서 배운 것이 검증에서 틀림).
    """
    rising, falling, high, low = [], [], 10_000.0, 10_000.0
    for day in range(DAYS):
        first, second = (0.01, -0.01) if crash is None else (0.01, 0.005) if day < crash else (-0.01, -0.01)
        rising.append((round(high), round(high * (1 + first))))
        falling.append((round(low), round(low * (1 + second))))
        high, low = high * (1 + first), low * (1 + second)
    data = market_data({UP: rising, DOWN: falling})

    def holding(instrument: Instrument) -> Callable:
        return lambda settings: [strategy(lambda market: {instrument: "1"})]

    specs = [
        PortfolioSpec(name="up", make=holding(UP)),
        PortfolioSpec(name="down", make=holding(DOWN)),
        PortfolioSpec(name="still", make=lambda settings: [strategy(lambda market: {})]),
    ]
    return data, specs


def _policy(**changes: object) -> AllocationPolicy:
    values = {"group_size": 4, "learning_rate": 0.01} | changes
    return AllocationPolicy(GrpoSettings(**values), seed=1, device="cpu")  # type: ignore[arg-type]


def _train(data: object, specs: list, policy: AllocationPolicy, **options: object) -> tuple[TrainingRound, ...]:
    arguments = {
        "data": PastMarketData(data, data.days[VALIDATION[1]]),
        "portfolios": specs,
        "policy": policy,
        "start": data.days[1],
        "end": data.days[TRAINING_END],
        "validation_start": data.days[VALIDATION[0]],
        "validation_end": data.days[VALIDATION[1]],
        "rounds": 3,
        "seed": 7,
        "initial_cash": Decimal(10**8),
        "cost_model": ZeroCostModel(),
        "market_index": None,
    } | options
    return train_allocation(**arguments)


def _evaluate(data: object, specs: list, policy: AllocationPolicy) -> float:
    """검증 구간 뒤의 날들의 보상의 평균(학습한 정책의 가장 그럴듯한 결정으로 굴림)."""
    result = run_allocation(
        data=PastMarketData(data, data.days[-1]),
        portfolios=specs,
        rule=GrpoRule(policy),
        start=data.days[1],
        end=data.days[-1],
        initial_cash=Decimal(10**8),
        cost_model=ZeroCostModel(),
        market_index=None,
        keep_history=False,
    )
    lines = [line for line in result.lines if line.day >= data.days[EVALUATION_START]]
    return estimate_rewards(lines)["reward"]["mean"]


def _without_time(rounds: tuple[TrainingRound, ...]) -> list[TrainingRound]:
    return [replace(item, seconds=0.0) for item in rounds]


class TestTraining:
    """바퀴가 돌고 기록되며, 같은 씨앗이면 같고, 저장한 것에서 이어 가며, 분명한 상황에서 배운다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """

    def test_rounds_are_recorded_and_repeat(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        called = []
        policy = _policy()
        rounds = _train(
            data, specs, policy, episode_days=20, on_round=lambda found, trained: called.append((found, trained))
        )
        assert [item.number for item in rounds] == [1, 2, 3]
        assert [found for found, _ in called] == list(rounds)
        assert all(trained is policy for _, trained in called)
        for item in rounds:
            assert item.decision_count >= 3
            assert set(item.portfolios) <= {"up", "down", "still"} and len(item.portfolios) >= 2
            # 에피소드는 학습 구간 안의 연속한 20거래일이다.
            first, last = data.days.index(item.start), data.days.index(item.end)
            assert 1 <= first and last <= TRAINING_END and last - first == 19
            assert item.seconds >= 0 and 0 <= item.clipped_share <= 1
            assert item.validation_reward == item.validation_reward and item.validation_error >= 0
            assert TrainingRound.from_document(item.to_document()) == item
        assert len({item.start for item in rounds}) > 1
        _check_best(rounds)
        again = _policy()
        assert _without_time(_train(data, specs, again, episode_days=20)) == _without_time(rounds)
        assert again.to_files() == policy.to_files()
        # 학습 구간이 에피소드보다 짧으면 학습 구간 전체다.
        whole = _train(data, specs, _policy(), rounds=1)
        assert (whole[0].start, whole[0].end) == (data.days[1], data.days[TRAINING_END])
        with pytest.raises(ValueError, match="validation"):
            _train(data, specs, _policy(), validation_start=data.days[TRAINING_END])

    def test_without_validation_runs_the_fixed_rounds(self, market_data: Callable, strategy: Callable) -> None:
        """검증 구간을 주지 않으면 patience로 멈추지 않고 정한 바퀴를 다 돌며, 마지막 바퀴가 결과다(6.15.4)."""
        data, specs = _world(market_data, strategy)
        rounds = _train(
            data, specs, _policy(), validation_start=None, validation_end=None, rounds=4, patience=1,
            episode_days=20,
        )  # fmt: skip
        assert [item.number for item in rounds] == [1, 2, 3, 4]
        assert all(item.is_best and item.validation_reward == 0.0 == item.validation_error for item in rounds)
        assert best_round(rounds) == rounds[-1]
        with pytest.raises(ValueError, match="validation"):
            _train(data, specs, _policy(), validation_start=None)

    def test_training_resumes_from_the_saved_round(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        saved = {}

        def keep(found: TrainingRound, trained: AllocationPolicy) -> None:
            saved[found.number] = (found, trained.to_files())

        whole = _train(data, specs, _policy(), episode_days=30, on_round=keep)
        first, files = saved[1]
        resumed = _train(
            data, specs, AllocationPolicy.from_files(files, device="cpu"), history=(first,), episode_days=30
        )
        assert [item.number for item in resumed] == [1, 2, 3]
        assert resumed[0] == first
        # 바퀴의 난수는 번호로 정하므로 이어 간 바퀴도 같은 날과 포트폴리오를 뽑는다.
        assert [(item.start, item.end, item.portfolios) for item in resumed] == [
            (item.start, item.end, item.portfolios) for item in whole
        ]
        # 다 끝낸 기록을 주면 더 돌지 않는다.
        assert _train(data, specs, _policy(), history=whole) == whole
        with pytest.raises(ValueError, match="rounds"):
            _train(data, specs, _policy(), rounds=0)
        # 다른 씨앗으로 배운 바퀴는 이어 가지 않는다.
        with pytest.raises(ValueError, match="seed 7"):
            _train(data, specs, AllocationPolicy.from_files(files, device="cpu"), history=(first,), seed=8)

    def test_every_round_takes_at_least_two_portfolios(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data, specs = _world(market_data, strategy)
        two = specs[:2]
        rounds = _train(data, two, _policy(), rounds=6, episode_days=5)
        assert all(sorted(item.portfolios) == ["down", "up"] for item in rounds)
        assert all(item.seed == 7 for item in rounds)
        # 셋이면 둘이나 셋이다. 하나뿐이면 그 하나다.
        assert all(len(item.portfolios) >= 2 for item in _train(data, specs, _policy(), rounds=6, episode_days=5))
        assert all(item.portfolios == ("up",) for item in _train(data, specs[:1], _policy(), rounds=2, episode_days=5))

    def test_learning_beats_the_first_policy(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        first = _evaluate(data, specs, _policy(group_size=8, learning_rate=0.003))
        policy = _policy(group_size=8, learning_rate=0.003)
        _train(data, specs, policy, rounds=8, patience=100)
        trained = _evaluate(data, specs, policy)
        # 오르는 포트폴리오에 맡기면 하루 보상이 약 0.0098이다. 처음 정책은 셋에 고르게 나눠 0 근처다.
        assert trained > first + 0.005


def _check_best(rounds: tuple[TrainingRound, ...]) -> None:
    """첫 바퀴는 최선이고, 그 뒤는 최선의 검증 보상 + 오차를 넘을 때만 최선이다."""
    best = None
    for item in rounds:
        expected = best is None or item.validation_reward > best.validation_reward + best.validation_error
        assert item.is_best == expected
        if expected:
            best = item


class TestChoosing:
    """검증 구간으로 최선 정책을 고르고 멈추며, 배운 정책은 포트폴리오 수가 달라도 굴린다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """

    def test_the_best_policy_stays_when_validation_gets_worse(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # 학습 구간에서는 둘 다 오르고 검증 구간에서는 둘 다 내린다. 더 배워도 검증 보상이 나아지지 않는다.
        data, specs = _world(market_data, strategy, crash=TRAINING_END + 3)
        saved = {}

        def keep(found: TrainingRound, trained: AllocationPolicy) -> None:
            if found.is_best:
                saved["best"] = (found, trained.to_files())

        policy = _policy(group_size=8, learning_rate=0.003)
        rounds = _train(data, specs, policy, rounds=12, patience=3, on_round=keep)
        _check_best(rounds)
        best = best_round(rounds)
        assert best is not None and saved["best"][0] == best
        later = rounds[best.number :]
        assert not any(item.is_best for item in later)
        assert min(item.validation_reward for item in later) < best.validation_reward
        # 최선이 3바퀴 동안 바뀌지 않아 12바퀴 전에 멈춘다.
        assert len(rounds) == best.number + 3 < 12
        assert should_stop(rounds, 3)
        # 최선 정책은 그 바퀴 뒤의 것이고, 더 배운 마지막 정책과 다르다.
        assert saved["best"][1] != policy.to_files()

    def test_a_policy_trained_on_three_runs_five(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        policy = _policy(group_size=8, learning_rate=0.003)
        _train(data, specs, policy, rounds=4, patience=100)

        def holding(instrument: Instrument) -> Callable:
            return lambda settings: [strategy(lambda market: {instrument: "1"})]

        five = [
            *specs,
            PortfolioSpec(name="up_too", make=holding(UP)),
            PortfolioSpec(name="down_too", make=holding(DOWN)),
        ]
        result = run_allocation(
            data=PastMarketData(data, data.days[-1]),
            portfolios=five,
            rule=GrpoRule(policy),
            start=data.days[1],
            end=data.days[-1],
            initial_cash=Decimal(10**8),
            cost_model=ZeroCostModel(),
            market_index=None,
            keep_history=False,
        )
        assert result.decisions and all(len(item.decision.weights) == 5 for item in result.decisions)
        assert set(result.lines[-1].weights) == {spec.name for spec in five}
        # 둘씩 같은 포트폴리오는 같은 입력이라 같은 몫을 받는다(Deep Sets는 순서와 이름을 보지 않음).
        last = result.decisions[-1].decision.weights
        assert abs(float(last["up"]) - float(last["up_too"])) < 1e-9


class TestLongReward:
    """장기 보상과 학습 자료 늘리기: 기본값은 그대로, 같은 씨앗이면 같음, 에피소드만 굴림, 시작 금액 뽑기, 틀린 값.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    def test_defaults_keep_the_old_training(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        old, explicit = _policy(), _policy()
        rounds = _train(data, specs, old, episode_days=20, rounds=2)
        same = _train(
            data, specs, explicit, episode_days=20, rounds=2, reward_days=None, discount=1.0, baseline="B0",
            cash_range=None,
        )  # fmt: skip
        assert _without_time(same) == _without_time(rounds)
        assert explicit.to_files() == old.to_files()
        # 지금 방식은 에피소드의 첫날부터 학습 구간 끝까지 굴린다(5일마다 결정).
        for item in rounds:
            assert item.decision_count == math.ceil((TRAINING_END - data.days.index(item.start) + 1) / 5)

    def test_long_rewards_repeat_and_stay_in_the_episode(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        options = {
            "episode_days": 20, "rounds": 2, "reward_days": 20, "discount": 0.95, "baseline": "B4_1",
            "cash_range": (Decimal(5_000_000), Decimal(100_000_000)),
        }  # fmt: skip
        first, second = _policy(), _policy()
        rounds = _train(data, specs, first, **options)
        assert _without_time(_train(data, specs, second, **options)) == _without_time(rounds)
        assert first.to_files() == second.to_files()
        # 장기 보상은 에피소드의 20거래일만 굴린다(5일마다 결정하니 넷).
        assert all(item.decision_count == 4 for item in rounds)
        for baseline in ("B0", "B3", "B4_0.5", "B6"):
            assert len(_train(data, specs, _policy(), **(options | {"baseline": baseline, "rounds": 1}))) == 1
        plain = _train(data, specs, _policy(), **(options | {"baseline": "B0", "rounds": 1}))
        assert plain[0].reward == plain[0].reward

    def test_advantage_modes_scale_and_state_version_two(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        options = {"episode_days": 20, "rounds": 1, "cash_range": (Decimal(5_000_000), Decimal(100_000_000))}
        for mode in ("group_mean", "leave_one_out"):
            small, large = _policy(advantage=mode), _policy(advantage=mode)
            _train(data, specs, small, **options)
            _train(data, specs, large, **options, reward_scale=1000.0)
            # 보상 단위의 어드밴티지는 곱한 수만큼 커져 다르게 배운다.
            assert small.to_files() != large.to_files()
        # 상태 판 2의 정책은 계좌 금액, 실제 현금 비중, 못 산 비중을 받아 배우고, 같은 씨앗이면 같다.
        first, second = _policy(state_version=2), _policy(state_version=2)
        rounds = _train(data, specs, first, **options, reward_days=10)
        assert _without_time(_train(data, specs, second, **options, reward_days=10)) == _without_time(rounds)
        assert first.to_files() == second.to_files()
        with pytest.raises(ValueError, match="reward_scale"):
            _train(data, specs, _policy(), reward_scale=0)

    def test_the_account_starts_with_the_drawn_equity(
        self, market_data: Callable, strategy: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """바퀴마다 정책의 starting_equity에서 뽑은 금액으로 시작하고, 그룹은 모두 결정 시점의 계좌에서 다시 돈다."""
        data, specs = _world(market_data, strategy)
        options = {"episode_days": 10, "rounds": 3, "validation_start": None, "validation_end": None}
        # 다시 돌리기마다: 결정 시점, 입력, 다시 도는 계좌의 (총자산, 현금, 보유).
        replays: list[tuple] = []
        real = Snapshot.rollout

        def rollout(snapshot: Snapshot, *arguments: object, **given: object) -> object:
            started = snapshot._account._portfolio
            before = (started.equity(), started.cash, dict(started.holdings))
            found = real(snapshot, *arguments, **given)
            # 다시 돌려도 저장한 계좌는 그대로여서 다음 조합도 같은 데서 시작한다.
            assert (started.equity(), started.cash, dict(started.holdings)) == before
            replays.append((snapshot.position, snapshot.inputs, before))
            return found

        monkeypatch.setattr(Snapshot, "rollout", rollout)

        def learn(starting: tuple[int, int] | None, **changes: object) -> tuple:
            replays.clear()
            policy = _policy(state_version=2, starting_equity=starting)
            rounds = _train(data, specs, policy, **(options | changes))
            starts = [inputs.equity for position, inputs, _ in replays if position == 0][:: 4 + 2]
            return policy, rounds, starts

        low, high = 40_000, 300_000
        policy, rounds, starts = learn((low, high))
        assert starts == [policy.settings.draw_starting_equity(_seed(7, "equity", item)) for item in (1, 2, 3)]
        assert len(set(starts)) == 3 and all(low <= item <= high for item in starts)
        # 결정마다 정책이 뽑은 넷과 규칙 둘이 같은 계좌에서 돈다.
        assert len(replays) == 6 * sum(item.decision_count for item in rounds)
        for first in range(0, len(replays), 6):
            position, inputs, (equity, cash, holdings) = replays[first]
            assert all(item == replays[first] for item in replays[first : first + 6])
            assert inputs.equity == equity and inputs.held_cash == cash / equity
            assert bool(holdings) or position == 0 or inputs.held_cash == 1
            assert (inputs.held_cash, inputs.unbought) == (1, 0) or position > 0
        # 한 주가 1만 원쯤이라 작은 계좌는 다 사지 못한다.
        assert any(inputs.unbought > 0 for _, inputs, _ in replays)
        # 이어 간 바퀴도 같은 금액이다.
        assert learn((low, high), history=rounds[:2])[2] == starts[2:]
        # 뽑지 않으면 받은 시작 금액이고, 그 금액 하나만 주면 배운 것까지 같다.
        plain, plain_rounds, given = learn(None, rounds=2)
        assert given == [10**8, 10**8]
        same, same_rounds, _ = learn((10**8, 10**8), rounds=2)
        assert _without_time(same_rounds) == _without_time(plain_rounds)
        assert same.to_files()["weights.safetensors"] == plain.to_files()["weights.safetensors"]
        with pytest.raises(ValueError, match="give one"):
            learn((low, high), cash_range=(Decimal(5), Decimal(6)))
        assert not replays

    def test_starting_cash_is_drawn_log_uniformly(self) -> None:
        from roboframework.backtest.allocation_training import _draw_cash

        low, high = Decimal(5_000_000), Decimal(100_000_000)
        drawn = [_draw_cash((low, high), _seed(7, "cash", number)) for number in range(1, 201)]
        assert all(low <= value <= high and value == value.to_integral_value() for value in drawn)
        assert drawn == [_draw_cash((low, high), _seed(7, "cash", number)) for number in range(1, 201)]
        # 로그 균등이면 기하 평균(약 2,236만 원) 아래와 위가 반쯤씩이다.
        below = sum(value < Decimal(22_360_680) for value in drawn)
        assert 70 < below < 130
        assert _draw_cash((low, low), 1) == low

    def test_wrong_values_are_refused(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        for changes, message in (
            ({"reward_days": 0}, "reward_days"),
            ({"discount": 0}, "discount"),
            ({"discount": 1.5}, "discount"),
            ({"baseline": "B5"}, "baseline"),
            ({"cash_range": (Decimal(10), Decimal(5))}, "cash_range"),
        ):
            with pytest.raises(ValueError, match=message):
                _train(data, specs, _policy(), **changes)


class TestDiagnosis:
    """진단: 에피소드 계획, 같은 씨앗이면 같음, 학습 구간 끝에서 멈춤, 정책은 그대로, 요약, B5와 B0이 같음.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    def _episode(self, data: object, specs: list, policy: AllocationPolicy, plan: object, period: int = 5) -> dict:
        return diagnose_episode(
            data=PastMarketData(data, data.days[VALIDATION[1]]), portfolios=specs, policy=policy, plan=plan,
            training_start=data.days[1], training_end=data.days[TRAINING_END], cost_model=ZeroCostModel(),
            horizons=(5, 20), discount=0.95, seed=3, market_index=None, rebalance_days=period,
        )  # fmt: skip

    def test_plans_episodes_and_summary(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        arguments = {
            "start": data.days[1], "end": data.days[TRAINING_END], "count": 2, "seed": 3, "episode_days": 15,
            "cash_range": (Decimal(5_000_000), Decimal(100_000_000)), "initial_cash": Decimal(10**8),
        }  # fmt: skip
        plans = plan_episodes(data.days, **arguments)
        assert plans == plan_episodes(data.days, **arguments)
        assert [plan.number for plan in plans] == [1, 2]
        for plan in plans:
            first, last = data.days.index(plan.start), data.days.index(plan.last)
            assert 1 <= first and last <= TRAINING_END and last - first == 14
        policy = _policy()
        before = policy.to_files()
        found = self._episode(data, specs, policy, plans[0])
        # 정책은 얼려 두므로 바뀌지 않고, 같은 씨앗이면 같은 기록이다.
        assert policy.to_files() == before
        assert found == self._episode(data, specs, _policy(), plans[0])
        assert found["points"] and len(found["points"][0]["samples"]) == 4 and len(found["points"][0]["rules"]) == 2
        end = data.days[TRAINING_END].isoformat()
        for point in found["points"]:
            assert point["day"] <= _plan_last(plans[0])
            for item in [*point["samples"], *point["rules"]]:
                for rolled in item["rollouts"].values():
                    # 학습 구간의 끝을 넘지 않는다.
                    assert rolled["days"][-1] <= end and len(rolled["floors"]) == len(rolled["days"])
        assert (found["format_version"], found["rebalance_days"]) == (EPISODE_VERSION, 5)
        # 결정 주기를 받아 날마다 결정하는 학습의 신호도 잰다.
        short = replace(plans[0], last=data.days[data.days.index(plans[0].start) + 3])
        daily = self._episode(data, specs, _policy(), short, period=1)
        # 계좌의 첫 결정은 시작 날 앞의 거래일 장 마감이라, 4거래일 에피소드면 날마다 5번 정한다.
        assert daily["rebalance_days"] == 1 and len(daily["points"]) == 5
        episodes = [found, *(self._episode(data, specs, _policy(), plan) for plan in plans[1:])]
        with pytest.raises(ValueError, match="versions"):
            summarize_diagnosis([*episodes, {**episodes[0], "format_version": 1}])
        summary = summarize_diagnosis(episodes)
        assert (summary["episode_version"], summary["rebalance_days"]) == (EPISODE_VERSION, [5])
        assert set(summary["baselines"]) == set(BASELINES)
        assert summary["decision_count"] == sum(len(item["points"]) for item in episodes)
        b0, b5 = summary["baselines"]["B0"], summary["baselines"]["B5"]
        # 자리마다 묶음 수와 신호 없는 기준값을 함께 내고, 기준값은 후보와 관계없이 같다.
        for horizon in ("5", "20"):
            assert set(b0["horizons"][horizon]["block_count"]) == {"down", "still", "up", "cash"}
            assert b0["horizons"][horizon]["null_snr"] == b5["horizons"][horizon]["null_snr"]
            assert b0["horizons"][horizon]["null_snr"]["draws"] == 200
        # 옛 판의 에피소드도 그대로 요약을 다시 낸다(같은 판끼리면).
        old = [{key: value for key, value in item.items() if key != "format_version"} for item in episodes]
        assert summarize_diagnosis(old)["episode_version"] == 1
        assert set(b0["horizons"]) == {"5", "20"} and set(b0["flips"]) == {"5-20"}
        # 지수 상수를 모두에게서 빼면 B0과 같다.
        assert b5["flips"] == b0["flips"]
        for horizon in ("5", "20"):
            one, other = b0["horizons"][horizon]["snr"], b5["horizons"][horizon]["snr"]
            # 짧은 가짜 시세에서는 묶음이 모자라 None일 수 있다. 그래도 둘은 같다.
            assert (one is None and other is None) or other == pytest.approx(one, rel=1e-6)
            assert b5["horizons"][horizon]["market_sign_share"] == b0["horizons"][horizon]["market_sign_share"]


def _plan_last(plan: object) -> str:
    """에피소드의 마지막 결정 날의 글."""
    return plan.last.isoformat()  # type: ignore[attr-defined]
