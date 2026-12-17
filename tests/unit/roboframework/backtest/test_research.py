"""연구 설정: 글로 바꾸고 되돌리기, ID, 틀린 값.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import json
from collections.abc import Callable
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import ResearchSettings


def test_settings_survive_json(settings: Callable) -> None:
    """되돌린 설정이 같고, 같은 값의 다른 표기는 ID가 같고, 값이 다르면 ID도 다르다.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """
    one = settings(skip_threshold=Decimal("0.0050"))
    assert ResearchSettings.from_json(one.to_json()) == one
    assert settings(skip_threshold=Decimal("0.005")).id == one.id
    assert settings(initial_cash=Decimal("1E+8")).id == settings().id
    assert settings(holdout_limit=1).holdout_limit == 1
    assert settings(tranche_count=4).id != settings(tranche_count=1).id
    assert settings(holding_count=4).id != settings().id


def test_defaults_are_the_decided_values(settings: Callable) -> None:
    """정해 둔 간격 210일, 비교 기간 252일, 20종목, 분기마다 3번.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """
    one = ResearchSettings(cost_model=settings().cost_model, initial_cash=Decimal(1))
    assert one.tranche_count == 4
    assert (one.gap_days, one.comparison_days, one.holding_count, one.holdout_limit) == (
        210,
        252,
        20,
        3,
    )


def test_wrong_settings_are_rejected(settings: Callable) -> None:
    """모르는 키, 빠진 키, 실수로 적은 돈, 범위를 벗어난 값.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """
    good = json.loads(settings().to_json())
    for change in (
        {"extra": 1},
        {"format_version": 1},
        {"format_version": True},
        {"initial_cash": 100.5},
        {"initial_cash": "many"},
        {"gap_days": "210"},
        {"gap_days": 0},
        {"comparison_days": 2},
        {"holdout_limit": 4},
        {"tranche_count": 0},
    ):
        with pytest.raises(ValueError):
            ResearchSettings.from_json(json.dumps(good | change))
    del good["gap_days"]
    for text in (json.dumps(good), "[]", "{"):
        with pytest.raises(ValueError):
            ResearchSettings.from_json(text)
    with pytest.raises(TypeError):
        settings(cost_model=ZeroCostModel())
