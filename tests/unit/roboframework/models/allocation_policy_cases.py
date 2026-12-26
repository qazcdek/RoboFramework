"""PyTorch를 가져오는 GRPO 정책 테스트. 이름이 test_로 시작하지 않아 test_allocation_policy가 새 프로세스에서만 돌린다.

@doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest
import torch
from safetensors.torch import load, save

from roboframework.models import (
    AdvantageMode,
    AllocationPolicy,
    GroupOutcome,
    GrpoRule,
    GrpoSettings,
    ModelError,
)
from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE

from .test_allocation_policy import inputs



def _policy(**changes: object) -> AllocationPolicy:
    return AllocationPolicy(GrpoSettings(**changes), seed=3, device="cpu")  # type: ignore[arg-type]


class TestPolicy:
    """정책: 뽑기, 가장 그럴듯한 배분, 이름과 자리, 하이퍼파라미터 머리.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def test_group_is_valid_and_repeatable(self) -> None:
        policy = _policy()
        group = policy.sample_group(inputs(), seed=5)
        assert len(group) == 16
        assert group == policy.sample_group(inputs(), seed=5)
        assert group != policy.sample_group(inputs(), seed=6)
        for sample in group:
            assert sum(sample.decision.weights.values(), sample.decision.cash) == 1
            assert len(sample.logits) == 4 and not sample.chooses_settings and sample.choices == ()

    def test_names_and_places_do_not_matter(self) -> None:
        policy = _policy(choose_settings=True)
        first, other = inputs(), inputs(("x", "y", "z"), (2, 0, 1))
        rename = {"a": "x", "b": "y", "c": "z"}
        one, two = policy.most_likely(first), policy.most_likely(other)
        assert {rename[name]: value for name, value in one.weights.items()} == dict(two.weights)
        assert one.cash == two.cash
        assert {rename[name]: dict(value) for name, value in one.settings.items()} == {
            name: dict(value) for name, value in two.settings.items()
        }
        for a, b in zip(policy.sample_group(first, seed=1), policy.sample_group(other, seed=1), strict=True):
            assert {rename[name]: value for name, value in a.decision.weights.items()} == dict(
                b.decision.weights
            )
            assert a.log_prob == pytest.approx(b.log_prob)

    def test_half_of_the_group_chooses_settings(self) -> None:
        policy = _policy(choose_settings=True)
        group = policy.sample_group(inputs(), seed=2)
        assert [sample.chooses_settings for sample in group] == [False] * 8 + [True] * 8
        for sample in group:
            if not sample.chooses_settings:
                assert sample.choices == () and dict(sample.decision.settings) == {}
                continue
            # 잠긴 b와 하이퍼파라미터를 밝히지 않은 c는 고르지 않는다.
            assert {(name, word) for name, word, _ in sample.choices} == {
                ("a", "rebalance"),
                ("a", "speed"),
            }
            settings = sample.decision.settings["a"]
            assert settings["rebalance"] in ("never", "band", "always")
            assert settings["speed"] in (0.05, 0.2875, 0.525, 0.7625, 1.0)
        # 결정의 검사(잠금 포함)를 통과한다.
        assert GrpoRule(policy).decide(inputs()).settings["b"] == {"band_upper": 2.0}

    def test_better_allocation_becomes_more_likely(self) -> None:
        """보상이 a의 비중인 합성 그룹을 거듭하면 a에 많이 주는 배분이 더 자주 뽑힌다."""
        policy = _policy(learning_rate=0.01)
        given = inputs()
        before = policy.most_likely(given)
        start = _share_of_a(policy, given)
        for round_number in range(25):
            policy.begin_round()
            group = policy.sample_group(given, seed=round_number)
            rewards = tuple(float(sample.decision.weights["a"]) for sample in group)
            report = policy.update(
                [GroupOutcome(samples=group, rewards=rewards, rule_rewards=(0.2, 0.25))]
            )
            assert report.kl >= 0
        after = policy.most_likely(given)
        assert after.weights["a"] > before.weights["a"] + Decimal("0.1")
        # 같은 씨앗으로 뽑은 그룹에서 a의 비중이 0.5를 넘는 것이 늘어난다.
        assert _share_of_a(policy, given) > start + 0.2

    def test_equal_rewards_move_nothing_but_the_spread(self) -> None:
        policy = _policy(entropy=0.0, kl=0.0)
        given = inputs()
        before = policy.most_likely(given)
        group = policy.sample_group(given, seed=1)
        report = policy.update([GroupOutcome(samples=group, rewards=(1.0,) * 16, rule_rewards=(1.0, 1.0))])
        assert report.loss == pytest.approx(0.0)
        assert policy.most_likely(given) == before

    def test_rejects(self) -> None:
        policy = _policy()
        group = policy.sample_group(inputs(), seed=1)
        mixed = (*group[:2], *policy.sample_group(inputs(("x", "y", "z")), seed=1)[:1])
        with pytest.raises(ValueError):
            policy.update([GroupOutcome(samples=mixed, rewards=(0.0, 0.0, 0.0), rule_rewards=())])
        with pytest.raises(TypeError):
            policy.update([])
        with pytest.raises(TypeError):
            policy.sample_group(inputs(), seed=True)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            GrpoRule("policy")  # type: ignore[arg-type]


class TestFiles:
    """저장과 읽기.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def test_round_trip(self) -> None:
        policy = _policy(choose_settings=True, learning_rate=0.01)
        given = inputs()
        group = policy.sample_group(given, seed=4)
        policy.update([GroupOutcome(samples=group, rewards=tuple(range(16)), rule_rewards=(0.0, 1.0))])
        files = policy.to_files()
        loaded = AllocationPolicy.from_files(files, device="cpu")
        assert loaded.settings == policy.settings
        assert loaded.most_likely(given) == policy.most_likely(given)
        assert loaded.sample_group(given, seed=8) == policy.sample_group(given, seed=8)
        assert GrpoRule(loaded).name == "grpo"

    def test_broken_files(self) -> None:
        files = dict(_policy().to_files())
        with pytest.raises(ValueError):
            AllocationPolicy.from_files({POLICY_FILE: files[POLICY_FILE]}, device="cpu")
        with pytest.raises(ValueError):
            AllocationPolicy.from_files({**files, WEIGHTS_FILE: b"nonsense"}, device="cpu")
        other = dict(_policy(hidden=8).to_files())
        with pytest.raises(ValueError):
            AllocationPolicy.from_files({**files, WEIGHTS_FILE: other[WEIGHTS_FILE]}, device="cpu")
        with pytest.raises(ValueError):
            AllocationPolicy.from_files({**files, POLICY_FILE: b'{"format_version": 99}'}, device="cpu")


def _learn(policy: AllocationPolicy, rounds: range) -> None:
    given = inputs()
    for number in rounds:
        policy.begin_round()
        group = policy.sample_group(given, seed=number)
        rewards = tuple(float(sample.decision.weights["a"]) for sample in group)
        policy.update([GroupOutcome(samples=group, rewards=rewards, rule_rewards=(0.2, 0.25))])


class TestTrainingState:
    """학습 상태(Adam)를 내고 되돌린다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    @pytest.mark.parametrize("choose_settings", [False, True])
    def test_resumed_learning_is_the_same_to_the_byte(self, choose_settings: bool) -> None:
        changes = {"choose_settings": choose_settings, "learning_rate": 0.01}
        whole = _policy(**changes)
        _learn(whole, range(3))
        files, state = whole.to_files(), load(save(whole.training_state()))
        kept = {name: value.clone() for name, value in state.items()}
        _learn(whole, range(3, 6))

        resumed = AllocationPolicy.from_files(files, device="cpu")
        resumed.load_training_state(state)
        assert resumed.to_files() == files
        assert save(resumed.training_state()) == save(kept)
        _learn(resumed, range(3, 6))
        assert resumed.to_files() == whole.to_files()
        assert save(resumed.training_state()) == save(whole.training_state())
        # 이어 배워도 넘긴 값은 그대로다.
        assert save(state) == save(kept)

        fresh = AllocationPolicy.from_files(files, device="cpu")
        _learn(fresh, range(3, 6))
        assert fresh.to_files() != whole.to_files()

    def test_same_as_the_numbers_already_written(self) -> None:
        """운용 시도의 training.safetensors를 쓴 방식(grpo.py)과 바이트까지 같다."""
        policy = _policy(choose_settings=True)
        _learn(policy, range(2))
        written = {
            f"adam.{number}.{name}": value.detach().cpu().contiguous()
            for number, values in policy._optimizer.state_dict()["state"].items()
            for name, value in values.items()
        }
        state = policy.training_state()
        assert list(state) == list(written)
        assert save(state) == save(written)
        # 낸 값은 복사본이다.
        before = save(state)
        _learn(policy, range(2, 3))
        assert save(state) == before != save(policy.training_state())

    def test_only_learned_weights_have_a_state(self) -> None:
        policy = _policy()
        assert policy.training_state() == {}
        _learn(policy, range(1))
        state = policy.training_state()
        assert {int(name.split(".")[1]) for name in state} == set(range(13))
        assert float(state["adam.0.step"]) == policy.settings.steps
        # 빈 상태를 되돌리면 새로 시작한다.
        policy.load_training_state({})
        assert policy.training_state() == {}

    def test_rejects_a_state_of_another_policy(self) -> None:
        policy = _policy()
        _learn(policy, range(1))
        good = policy.training_state()
        other = _policy(hidden=8)
        _learn(other, range(1))
        without = {name: value for name, value in good.items() if name != "adam.3.exp_avg"}
        no_weight = {name: value for name, value in good.items() if not name.startswith("adam.12.")}
        half_head = {name.replace("adam.0.", "adam.13."): good[name] for name in good if name.startswith("adam.0.")}
        half_head["adam.13.exp_avg"] = half_head["adam.13.exp_avg_sq"] = torch.zeros(
            policy._parameters["head_1.weight"].shape, dtype=torch.float64
        )
        bad = [
            other.training_state(),
            without,
            no_weight,
            {**good, **half_head},
            {**good, "adam.99.step": good["adam.0.step"]},
            {**good, "adam.0.max_exp_avg_sq": good["adam.0.exp_avg_sq"]},
            {**good, "weight.log_sigma": good["adam.12.exp_avg"]},
            {**good, "adam.0.step": torch.tensor(1.5)},
            {**good, "adam.0.step": torch.tensor(0.0)},
            {**good, "adam.12.exp_avg": torch.tensor([float("nan")])},
            {**good, "adam.12.exp_avg": torch.tensor([1])},
            {**good, "adam.12.exp_avg_sq": torch.tensor([-1.0])},
        ]
        for state in bad:
            with pytest.raises(ValueError):
                policy.load_training_state(state)
        for wrong in ([], {**good, "adam.0.step": 4.0}):
            with pytest.raises(TypeError):
                policy.load_training_state(wrong)  # type: ignore[arg-type]
        assert save(policy.training_state()) == save(good)


# 고치기 전의 코드로 배워 저장한 옛 판(설정에 advantage, state_version이 없음)의 정책 파일.
OLD_POLICY = Path(__file__).with_name("data") / "allocation_policy_v1"


def _old_files() -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in OLD_POLICY.iterdir() if path.is_file()}


def _weights(decision) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {name: str(value) for name, value in decision.weights.items()}


class TestOldPolicies:
    """옛 판의 정책 파일(운용 시도 3과 같은 모양)이 고치기 전과 똑같은 결정을 낸다(I74).

    아래의 값은 고치기 전의 코드로 잰 것이다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def test_old_file_has_no_new_settings(self) -> None:
        settings = json.loads(_old_files()[POLICY_FILE])["settings"]
        assert "advantage" not in settings and "state_version" not in settings

    def test_old_file_decides_as_before(self) -> None:
        policy = AllocationPolicy.from_files(_old_files(), device="cpu")
        assert policy.settings.advantage is AdvantageMode.GROUP_STD
        assert policy.settings.state_version == 1
        given = inputs()
        decision = policy.most_likely(given)
        assert _weights(decision) == {"a": "0.656741", "b": "0.244147", "c": "0.076936"}
        assert decision.cash == Decimal("0.022176")
        assert {name: dict(value) for name, value in decision.settings.items()} == {
            "a": {"rebalance": "never", "speed": 0.2875}
        }
        # 계좌 상태를 넘겨도 판 1은 읽지 않는다.
        richer = inputs(equity=Decimal("7000000"), held_cash=Decimal("0.4"), unbought=Decimal("0.1"))
        assert policy.most_likely(richer) == decision
        group = policy.sample_group(given, seed=11)
        assert _weights(group[0].decision) == {"a": "0.928498", "b": "0.032695", "c": "0.037069"}
        assert group[0].decision.cash == Decimal("0.001738")
        assert group[0].log_prob == pytest.approx(-6.471643360048239, abs=1e-12)
        assert _weights(group[-1].decision) == {"a": "0.659746", "b": "0.291970", "c": "0.019325"}
        assert group[-1].choices == (("a", "rebalance", 0), ("a", "speed", 1))
        assert group[-1].log_prob == pytest.approx(-6.4506508155349325, abs=1e-12)

    def test_new_default_policy_starts_as_before(self) -> None:
        policy = _policy()
        decision = policy.most_likely(inputs())
        assert _weights(decision) == {"a": "0.249113", "b": "0.249195", "c": "0.247962"}
        assert decision.cash == Decimal("0.253730")
        sample = policy.sample_group(inputs(), seed=5)[0]
        assert _weights(sample.decision) == {"a": "0.147106", "b": "0.154039", "c": "0.164608"}
        assert sample.log_prob == pytest.approx(-4.3550621854474985, abs=1e-12)

    def test_saved_again_reads_the_same(self) -> None:
        policy = AllocationPolicy.from_files(_old_files(), device="cpu")
        again = AllocationPolicy.from_files(policy.to_files(), device="cpu")
        assert again.most_likely(inputs()) == policy.most_likely(inputs())


class TestNewOptions:
    """어드밴티지의 방식과 상태 판 2로 배우고 저장하고 읽는다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def test_each_mode_learns_the_better_allocation(self) -> None:
        given = inputs()
        for mode in AdvantageMode:
            policy = _policy(learning_rate=0.01, advantage=mode)
            before = _share_of_a(policy, given)
            for round_number in range(5):
                policy.begin_round()
                group = policy.sample_group(given, seed=round_number)
                # 크기를 맞추려 1000을 곱한다(11.11).
                rewards = tuple(1000.0 * float(sample.decision.weights["a"]) for sample in group)
                policy.update([GroupOutcome(samples=group, rewards=rewards, rule_rewards=(250.0, 250.0))])
            assert _share_of_a(policy, given) > before, mode

    def test_version_two_reads_the_account(self) -> None:
        policy = _policy(state_version=2)
        known = inputs(equity=Decimal("5000000"), held_cash=Decimal("0.3"), unbought=Decimal("0.1"))
        assert policy.most_likely(known) != policy.most_likely(inputs())
        # 모르는 값도 받는다.
        assert sum(policy.most_likely(inputs()).weights.values(), Decimal(0)) <= 1
        group = policy.sample_group(known, seed=2)
        policy.update([GroupOutcome(samples=group, rewards=tuple(range(16)), rule_rewards=(0.0, 1.0))])
        files = policy.to_files()
        document = json.loads(files[POLICY_FILE])
        assert document["overall_size"] == 16
        assert document["settings"]["state_version"] == 2
        loaded = AllocationPolicy.from_files(files, device="cpu")
        assert loaded.settings == policy.settings
        assert loaded.most_likely(known) == policy.most_likely(known)

    def test_mode_is_saved(self) -> None:
        policy = _policy(advantage="leave_one_out")
        files = policy.to_files()
        assert json.loads(files[POLICY_FILE])["settings"]["advantage"] == "leave_one_out"
        assert AllocationPolicy.from_files(files, device="cpu").settings.advantage is AdvantageMode.LEAVE_ONE_OUT

    def test_wrong_state_size_is_rejected(self) -> None:
        files = dict(_policy(state_version=2).to_files())
        document = json.loads(files[POLICY_FILE])
        document["settings"]["state_version"] = 1
        with pytest.raises(ValueError):
            AllocationPolicy.from_files({**files, POLICY_FILE: json.dumps(document).encode()}, device="cpu")
        document["settings"]["advantage"] = "median"
        with pytest.raises(ValueError):
            AllocationPolicy.from_files({**files, POLICY_FILE: json.dumps(document).encode()}, device="cpu")


def _share_of_a(policy: AllocationPolicy, given) -> float:  # type: ignore[no-untyped-def]
    """씨앗을 고정한 그룹 넷에서 a의 비중이 0.5를 넘는 것의 비율."""
    samples = [sample for seed in range(1000, 1004) for sample in policy.sample_group(given, seed=seed)]
    return sum(sample.decision.weights["a"] > Decimal("0.5") for sample in samples) / len(samples)


def test_model_error_is_raised_for_a_bad_decision() -> None:
    """GrpoRule도 AllocationRule의 검사를 받는다: 잠긴 포트폴리오의 값을 바꾸면 ModelError.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    class Broken(GrpoRule):
        def _decide(self, inputs):  # type: ignore[no-untyped-def]
            decision = super()._decide(inputs)
            from roboframework.models import AllocationDecision

            return AllocationDecision(
                weights=decision.weights,
                cash=decision.cash,
                settings={"b": {"band_upper": 3.0}},
            )

    with pytest.raises(ModelError):
        Broken(_policy()).decide(inputs())
