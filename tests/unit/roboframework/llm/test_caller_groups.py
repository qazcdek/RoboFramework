"""부르는 곳 무리(caller의 앞부분)의 원화 한도와 무리의 합을 검증한다. 실제 Gemini는 부르지 않는다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import datetime as dt
import json
import multiprocessing
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import (
    DEFAULT_SETTINGS,
    CostLedger,
    GroupLimit,
    LLMBudgetError,
    LLMSettings,
    Usage,
)
from roboframework.llm.budget import FREE_TIER_CALLERS, KST
from roboframework.llm.settings import load_settings

NOON = dt.datetime(2026, 12, 25, 12, 0, tzinfo=KST)
MODEL = "gemini-3.5-flash-lite"
USAGE = Usage(input_tokens=1, output_tokens=1)
CONVERT_CALLERS = ("agent.convert.formula", "agent.convert.repair", "agent.convert.code", "agent.convert.code_repair")


def _reserve(
    ledger: CostLedger,
    caller: str,
    cost: str,
    *,
    tier: str = "paid",
    settings: LLMSettings = DEFAULT_SETTINGS,
    now: dt.datetime = NOON,
) -> str:
    free = tier == "free"
    return ledger.reserve(
        now=now,
        caller=caller,
        model=MODEL,
        usage=USAGE,
        cost=Decimal(0) if free else Decimal(cost),
        settings=settings,
        tier=tier,  # type: ignore[arg-type]
        shadow_cost=Decimal(cost) if free else Decimal(0),
    )


def test_default_groups_and_the_free_list_is_unchanged() -> None:
    """기본 무리 한도는 agent. 유료 500원/10,000원, agent.collect. 무료 600원, agent.convert. 무료 100원,
    agent.model. 유료 300원/5,000원, agent.trade. 유료 150원/3,000원이다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    groups = dict(DEFAULT_SETTINGS.caller_group_limits)
    assert groups == {
        "agent.": GroupLimit(daily_limit_krw=Decimal(500), monthly_limit_krw=Decimal(10000)),
        "agent.collect.": GroupLimit(free_shadow_daily_limit_krw=Decimal(600)),
        "agent.convert.": GroupLimit(free_shadow_daily_limit_krw=Decimal(100)),
        "agent.model.": GroupLimit(daily_limit_krw=Decimal(300), monthly_limit_krw=Decimal(5000)),
        "agent.trade.": GroupLimit(daily_limit_krw=Decimal(150), monthly_limit_krw=Decimal(3000)),
    }
    # 두 제안 에이전트의 몫의 합은 에이전트 전체의 몫 안이다(S69).
    model, trade, agent = groups["agent.model."], groups["agent.trade."], groups["agent."]
    assert model.daily_limit_krw + trade.daily_limit_krw <= agent.daily_limit_krw
    assert model.monthly_limit_krw + trade.monthly_limit_krw <= agent.monthly_limit_krw
    assert "agent.model.propose" not in FREE_TIER_CALLERS and "agent.trade.propose" not in FREE_TIER_CALLERS
    # 앞의 호출자의 하루 수는 그대로다.
    assert dict(DEFAULT_SETTINGS.caller_daily_limits) == {
        "feedback": 6,
        "agent.collect.read": 200,
        "agent.model.propose": 12,
        "agent.trade.propose": 6,
    }
    # 무료 허락 목록은 연결 시험과 공개 글을 읽는 에이전트의 이름 다섯이다(S69). 다섯은 무리 한도에 든다.
    assert frozenset(
        {"llm.connection-test", "agent.collect.read", *CONVERT_CALLERS}
    ) == FREE_TIER_CALLERS
    assert all(any(name.startswith(prefix) for prefix in groups) for name in FREE_TIER_CALLERS if name.startswith("agent."))


def test_spent_by_prefix_adds_only_that_group(tmp_path: Path) -> None:
    """spent_by_prefix는 caller가 그 앞부분으로 시작하는 줄만 더하고, 앞부분은 '.'로 끝나야 한다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    ledger = CostLedger(tmp_path / "c.jsonl")
    _reserve(ledger, "agent.collect.news", "100")
    _reserve(ledger, "agent.convert.x", "50")
    _reserve(ledger, "agentx", "7")
    _reserve(ledger, "feedback", "30")
    _reserve(ledger, "agent.collect.news", "40", tier="free")
    assert ledger.spent_by_prefix(NOON, "agent.").day_krw == Decimal(150)
    collect = ledger.spent_by_prefix(NOON, "agent.collect.")
    assert (collect.day_krw, collect.month_krw, collect.free_shadow_day_krw) == (Decimal(100), Decimal(100), Decimal(40))
    assert ledger.spent(NOON).day_krw == Decimal(187)
    for bad in ("agent", "", "agent .", 5):
        with pytest.raises(ValueError):
            ledger.spent_by_prefix(NOON, bad)  # type: ignore[arg-type]


def test_paid_group_daily_and_monthly_limits(tmp_path: Path) -> None:
    """유료는 무리의 오늘과 이번 달 합에 이번 최악 값을 더해 견주고, 넘으면 잡지 않는다. 무리 밖 caller는 전과 같다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "c.jsonl"
    ledger = CostLedger(path)
    _reserve(ledger, "agent.a", "300")
    with pytest.raises(LLMBudgetError) as caught:
        _reserve(ledger, "agent.b", "250")
    assert caught.value.kind == "budget" and "caller group agent. daily limit 500" in str(caught.value)
    _reserve(ledger, "agent.b", "200")
    _reserve(ledger, "feedback", "250")
    rows = path.read_text().splitlines()
    assert len(rows) == 3
    # 한 달 한도: 다른 날에 쓴 것도 센다.
    settings = LLMSettings(caller_group_limits={"agent.": {"monthly_limit_krw": "600"}})
    month = CostLedger(tmp_path / "m.jsonl")
    _reserve(month, "agent.a", "400", settings=settings, now=NOON - dt.timedelta(days=3))
    with pytest.raises(LLMBudgetError, match="monthly limit 600"):
        _reserve(month, "agent.a", "250", settings=settings)
    _reserve(month, "agent.a", "250", settings=settings, now=NOON + dt.timedelta(days=7))


def test_the_four_convert_callers_share_one_free_amount(tmp_path: Path) -> None:
    """변환의 이름 넷은 무료 그림자 값 하루 100원을 함께 쓰고, 이름마다의 하루 수는 없다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    assert not set(CONVERT_CALLERS) & set(DEFAULT_SETTINGS.caller_daily_limits)
    ledger = CostLedger(tmp_path / "c.jsonl")
    for caller in CONVERT_CALLERS:
        _reserve(ledger, caller, "25", tier="free")
    for caller in CONVERT_CALLERS:
        with pytest.raises(LLMBudgetError, match="agent.convert. free shadow daily limit 100"):
            _reserve(ledger, caller, "1", tier="free")
    # 수집의 몫은 따로다.
    _reserve(ledger, "agent.collect.read", "25", tier="free")


def test_free_group_shadow_limit_and_every_group_is_kept(tmp_path: Path) -> None:
    """무료는 무리의 그림자 값 하루 합을 지키고, 여러 무리에 드는 caller는 모든 무리의 한도를 지킨다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    ledger = CostLedger(tmp_path / "c.jsonl")
    _reserve(ledger, "agent.collect.news", "550", tier="free")
    with pytest.raises(LLMBudgetError, match="agent.collect. free shadow daily limit 600"):
        _reserve(ledger, "agent.collect.news", "60", tier="free")
    _reserve(ledger, "agent.convert.x", "90", tier="free")
    with pytest.raises(LLMBudgetError, match="agent.convert."):
        _reserve(ledger, "agent.convert.x", "20", tier="free")
    # 유료는 agent.의 한도를 함께 쓴다: agent.collect.의 유료 호출도 agent.에 든다.
    _reserve(ledger, "agent.collect.news", "400")
    with pytest.raises(LLMBudgetError, match="caller group agent. daily"):
        _reserve(ledger, "agent.other", "200")
    # 위 무리의 한도가 더 좁으면 아래 무리 안에서도 그것이 막는다.
    settings = LLMSettings(
        caller_group_limits={
            "agent.": {"free_shadow_daily_limit_krw": "100"},
            "agent.collect.": {"free_shadow_daily_limit_krw": "200"},
        }
    )
    tight = CostLedger(tmp_path / "t.jsonl")
    with pytest.raises(LLMBudgetError, match="caller group agent. free shadow"):
        _reserve(tight, "agent.collect.news", "120", tier="free", settings=settings)


def _process_reserve(path: str, results: "multiprocessing.Queue[str]") -> None:
    try:
        _reserve(CostLedger(Path(path)), "agent.race", "100")
        results.put("ok")
    except LLMBudgetError:
        results.put("budget")


def test_two_processes_never_pass_the_group_limit(tmp_path: Path) -> None:
    """잠금 안에서 세고 잡으므로 여러 프로세스가 함께 불러도 무리의 한도를 넘지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "c.jsonl"
    context = multiprocessing.get_context("fork")
    results: multiprocessing.Queue[str] = context.Queue()
    processes = [context.Process(target=_process_reserve, args=(str(path), results)) for _ in range(8)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(30)
    outcomes = sorted(results.get(timeout=5) for _ in processes)
    assert outcomes.count("ok") == 5 and outcomes.count("budget") == 3
    assert CostLedger(path).spent_by_prefix(NOON, "agent.").day_krw == Decimal(500)


def test_group_settings_from_toml_and_old_files(tmp_path: Path) -> None:
    """TOML의 무리 표를 읽고, 이 키가 없는 옛 설정은 기본 무리를 쓰며, 틀린 무리는 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    path = tmp_path / "llm.toml"
    path.write_text('[caller_group_limits."agent.collect."]\nfree_shadow_daily_limit_krw = "50"\n')
    assert dict(load_settings(path).caller_group_limits) == {
        "agent.collect.": GroupLimit(free_shadow_daily_limit_krw=Decimal(50))
    }
    path.write_text("caller_group_limits = {}\n")
    assert dict(load_settings(path).caller_group_limits) == {}
    path.write_text('daily_limit_krw = "900"\n')
    assert load_settings(path).caller_group_limits == DEFAULT_SETTINGS.caller_group_limits
    assert load_settings(tmp_path / "none.toml") is DEFAULT_SETTINGS
    for bad in (
        {"agent": {"daily_limit_krw": "1"}},
        {"agent.": {}},
        {"agent.": {"daily_limit_krw": "0"}},
        {"agent.": {"weekly_limit_krw": "1"}},
        {"agent.": {"daily_limit_krw": 1.5}},
    ):
        with pytest.raises((ValueError, TypeError)):
            LLMSettings(caller_group_limits=bad)  # type: ignore[arg-type]


def test_model_and_trade_groups_and_no_free_count_rule(tmp_path: Path) -> None:
    """두 무리는 제 몫과 agent.의 몫을 함께 지킨다. 무료의 답이 없어도 몫 안의 유료는 잡힌다(S73은 걸리지 않음).

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    path = tmp_path / "c.jsonl"
    ledger = CostLedger(path)
    # 무료 호출이 하나도 없는데 유료가 잡힌다: S73의 셈이 이 둘에는 없다.
    _reserve(ledger, "agent.model.propose", "250")
    with pytest.raises(LLMBudgetError, match="caller group agent.model. daily limit 300"):
        _reserve(ledger, "agent.model.propose", "60")
    _reserve(ledger, "agent.trade.propose", "140")
    with pytest.raises(LLMBudgetError, match="caller group agent.trade. daily limit 150"):
        _reserve(ledger, "agent.trade.propose", "20")
    # agent.의 하루 500원이 두 무리와 다른 에이전트를 함께 막는다(250 + 140 = 390).
    with pytest.raises(LLMBudgetError, match="caller group agent. daily limit 500"):
        _reserve(ledger, "agent.convert.code", "120")
    _reserve(ledger, "agent.convert.code", "100")
    # 비용 기록의 줄 모양은 앞과 같다(무리 이름 칸이 따로 생기지 않는다).
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 3
    assert all("group" not in row and "answered" not in row for row in rows)
    # 한 달 몫: 다른 날에 쓴 것도 센다.
    month = CostLedger(tmp_path / "m.jsonl")
    # 12월 8일~24일의 17일에 290원씩 4,930원, 26일에 290원을 더하면 5,000원을 넘는다(agent.의 10,000원 안).
    for day in range(1, 18):
        _reserve(month, "agent.model.propose", "290", now=NOON - dt.timedelta(days=day))
    with pytest.raises(LLMBudgetError, match="agent.model. monthly limit 5000"):
        _reserve(month, "agent.model.propose", "290", now=NOON + dt.timedelta(days=1))
