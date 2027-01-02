"""PyTorch를 가져오는 계좌 크기 테스트. 이름이 test_로 시작하지 않아 test_allocation_account_size가 새 프로세스에서만 돌린다.

@doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
"""

import json
from decimal import Decimal

from roboframework.models import AllocationPolicy, GroupOutcome, GrpoSettings, limit_new_portfolio
from roboframework.models.allocation_policy import POLICY_FILE

from .allocation_policy_cases import _old_files
from .test_allocation_account_size import _run
from .test_allocation_policy import inputs


class TestTrainingWithAccountSize:
    """바퀴마다 뽑은 계좌 금액으로 몇 바퀴 배우고, 저장해 읽어도 같은 답. 옛 정책은 그대로 읽는다.

    @doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
    """

    def test_a_few_rounds_then_save_and_load(self) -> None:
        settings = GrpoSettings(state_version=2, starting_equity=(7_000_000, 30_000_000), learning_rate=0.01)
        policy = AllocationPolicy(settings, seed=3, device="cpu")
        for round_number in range(3):
            equity = Decimal(settings.draw_starting_equity(f"7:{round_number}"))
            policy.begin_round()
            given = inputs(equity=equity, held_cash=Decimal("0.1"), unbought=Decimal("0"))
            group = policy.sample_group(given, seed=round_number)
            # 보상은 그 금액의 계좌로 정수 주식을 담아 잰다. 남는 현금이 그대로 든다.
            rewards = tuple(
                1000.0 * float(_run(sample.decision, equity, Decimal("0.05"))[2]) for sample in group
            )
            policy.update([GroupOutcome(samples=group, rewards=rewards, rule_rewards=(0.0, 0.0))])
        files = policy.to_files()
        assert json.loads(files[POLICY_FILE])["settings"]["starting_equity"] == [7_000_000, 30_000_000]
        loaded = AllocationPolicy.from_files(files, device="cpu")
        assert loaded.settings == settings
        small = inputs(equity=Decimal("7000000"), held_cash=Decimal("0.2"), unbought=Decimal("0.05"))
        large = inputs(equity=Decimal("300000000"), held_cash=Decimal("0"), unbought=Decimal("0"))
        assert loaded.most_likely(small) == policy.most_likely(small)
        assert loaded.most_likely(small) != loaded.most_likely(large)
        # 새 후보의 몫은 정책의 출력 뒤에 자른다.
        limited = limit_new_portfolio(loaded.most_likely(small), "c", 0)
        assert Decimal("0.15") <= limited.weights["c"] <= Decimal("0.25")

    def test_saved_policy_without_the_setting_is_byte_identical(self) -> None:
        policy = AllocationPolicy(GrpoSettings(state_version=2), seed=3, device="cpu")
        files = policy.to_files()
        assert "starting_equity" not in json.loads(files[POLICY_FILE])["settings"]
        again = AllocationPolicy.from_files(files, device="cpu").to_files()
        assert again == files

    def test_old_policy_reads_and_decides_the_same(self) -> None:
        old = AllocationPolicy.from_files(_old_files(), device="cpu")
        assert old.settings.starting_equity is None
        again = AllocationPolicy.from_files(old.to_files(), device="cpu")
        assert "starting_equity" not in json.loads(old.to_files()[POLICY_FILE])["settings"]
        assert again.most_likely(inputs()) == old.most_likely(inputs())
        assert again.to_files() == old.to_files()

