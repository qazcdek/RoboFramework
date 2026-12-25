"""에이전트의 실행기가 llm의 안쪽 이름 없이 쓰는 공개 함수(키 이름 집합, 읽기 전용 비용 기록)를 검증한다.

@doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
"""

import datetime as dt
import os
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import (
    DEFAULT_SETTINGS,
    CostLedger,
    LLMBudgetError,
    Usage,
    agent_key_names,
    open_spend_source,
)
from roboframework.llm.budget import KST, LEDGER_FILE_NAME, LLM_DIR_ENV

NOON = dt.datetime(2026, 12, 25, 12, 0, tzinfo=KST)


def _reserve(ledger: CostLedger, caller: str, cost: str) -> None:
    ledger.reserve(
        now=NOON,
        caller=caller,
        model="gemini-3.5-flash-lite",
        usage=Usage(input_tokens=1, output_tokens=1),
        cost=Decimal(cost),
        settings=DEFAULT_SETTINGS,
    )


def test_agent_key_names_are_the_paid_and_free_names_only() -> None:
    """키 이름 집합은 유료와 무료 Gemini 키의 이름 둘이고 값은 담지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    names = agent_key_names()
    assert names == frozenset({"GEMINI_API_KEY", "GEMINI_FREE_API_KEY"})
    assert isinstance(names, frozenset)


def test_spend_source_reads_the_same_ledger_as_create_llm(tmp_path: Path) -> None:
    """create_llm과 같은 폴더의 비용 기록에서 무리의 합만 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    ledger = CostLedger(tmp_path / LEDGER_FILE_NAME)
    _reserve(ledger, "agent.collect.news", "100")
    _reserve(ledger, "feedback", "30")
    source = open_spend_source({LLM_DIR_ENV: str(tmp_path)})
    spent = source.spent_by_prefix(NOON, "agent.")
    assert (spent.day_krw, spent.month_krw) == (Decimal(100), Decimal(100))
    assert not hasattr(source, "reserve") and not hasattr(source, "settle")
    with pytest.raises(AttributeError):
        source.path = tmp_path  # type: ignore[attr-defined]
    with pytest.raises(ValueError):
        source.spent_by_prefix(NOON, "agent")


def test_spend_source_without_ledger_is_zero_and_creates_nothing(tmp_path: Path) -> None:
    """비용 기록이 없으면 0이고, 파일이나 잠금 파일을 만들지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    spent = open_spend_source({LLM_DIR_ENV: str(tmp_path)}).spent_by_prefix(NOON, "agent.")
    assert (spent.day_krw, spent.month_krw, spent.free_shadow_day_krw) == (0, 0, 0)
    assert list(tmp_path.iterdir()) == []


def test_spend_source_does_not_change_the_ledger(tmp_path: Path) -> None:
    """줄바꿈 없이 끝난 마지막 줄도 고치지 않는다. 온전하면 세고 끊긴 것이면 뺀다. 가운데 줄이 깨졌으면 ledger 실패다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    path = tmp_path / LEDGER_FILE_NAME
    ledger = CostLedger(path)
    _reserve(ledger, "agent.collect.news", "100")
    _reserve(ledger, "agent.collect.news", "20")
    whole = path.read_bytes()
    source = open_spend_source({LLM_DIR_ENV: str(tmp_path)})
    path.write_bytes(whole[:-1])
    assert source.spent_by_prefix(NOON, "agent.").day_krw == Decimal(120)
    assert path.read_bytes() == whole[:-1]
    path.write_bytes(whole[:-10])
    assert source.spent_by_prefix(NOON, "agent.").day_krw == Decimal(100)
    assert path.read_bytes() == whole[:-10]
    path.write_bytes(b"{broken\n" + whole)
    with pytest.raises(LLMBudgetError) as raised:
        source.spent_by_prefix(NOON, "agent.")
    assert raised.value.kind.value == "ledger"


def test_spend_source_refuses_bad_folders_and_a_symlinked_lock(tmp_path: Path) -> None:
    """폴더 규칙은 create_llm과 같고(없음, 상대 경로는 ledger 실패), 잠금 파일이 심볼릭 링크면 따라가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    for environ in ({}, {LLM_DIR_ENV: "relative"}, {LLM_DIR_ENV: str(tmp_path / "missing")}):
        with pytest.raises(LLMBudgetError):
            open_spend_source(environ)
    target = tmp_path / "elsewhere"
    target.write_text("")
    os.symlink(target, tmp_path / (LEDGER_FILE_NAME + ".lock"))
    with pytest.raises(LLMBudgetError):
        open_spend_source({LLM_DIR_ENV: str(tmp_path)}).spent_by_prefix(NOON, "agent.")
