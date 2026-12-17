"""연구 설정: 글로 바꾸고 되돌리기, ID, 틀린 값.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import json
from collections.abc import Callable
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import ResearchSettings
from roboframework.features import PartChoice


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
    one = ResearchSettings(
        cost_model=settings().cost_model, initial_cash=Decimal(1), calibrated_architectures=()
    )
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
        {"format_version": 2},
        {"format_version": True},
        {"initial_cash": 100.5},
        {"initial_cash": "many"},
        {"gap_days": "210"},
        {"gap_days": 0},
        {"comparison_days": 2},
        {"holdout_limit": 4},
        {"tranche_count": 0},
        {"calibrated_architectures": "rank_linear"},
        {"calibrated_architectures": [1]},
        {"calibrated_architectures": ["no_such_model"]},
        {"calibrated_architectures": ["rank_linear", "rank_linear"]},
    ):
        with pytest.raises(ValueError):
            ResearchSettings.from_json(json.dumps(good | change))
    del good["gap_days"]
    for text in (json.dumps(good), "[]", "{"):
        with pytest.raises(ValueError):
            ResearchSettings.from_json(text)
    with pytest.raises(TypeError):
        settings(cost_model=ZeroCostModel())


def test_calibration_follows_the_list(settings: Callable, experiment: Callable) -> None:
    """목록에 있는 구조를 끄거나 없는 구조를 켜면 거부하고, 목록의 순서는 ID를 바꾸지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """
    names = ("small_cnn", "rank_linear_with_average")
    listed, empty = settings(calibrated_architectures=names), settings()
    assert listed.calibrated_architectures == ("rank_linear_with_average", "small_cnn")
    assert listed.id == settings(calibrated_architectures=names[::-1]).id != empty.id
    assert ResearchSettings.from_json(listed.to_json()) == listed

    plain = experiment(training_days=90)
    calibrated = experiment(training_days=90, calibration="evidence")
    listed.require_calibration_choice(calibrated)
    empty.require_calibration_choice(plain)
    with pytest.raises(ValueError, match="turn calibration on for rank_linear_with_average"):
        listed.require_calibration_choice(plain)
    with pytest.raises(ValueError, match="turn calibration off"):
        empty.require_calibration_choice(calibrated)
    # 켤 수 없는, 매매할 수 없는 예측 대상은 목록과 관계없다.
    untradable = experiment(
        target=PartChoice("forward_excess_return", {"horizon_days": 5}),
        architecture=PartChoice("rank_linear", {}),
    )
    settings(calibrated_architectures=("rank_linear",)).require_calibration_choice(untradable)
