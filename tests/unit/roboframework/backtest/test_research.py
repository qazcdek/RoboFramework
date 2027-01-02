"""연구 설정: 글로 바꾸고 되돌리기, ID, 틀린 값.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import json
from collections.abc import Callable
from decimal import Decimal

import pytest

from roboframework.allocation import KisCostModel, RateCostModel, ZeroCostModel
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


_REAL_RATES = RateCostModel(
    buy_fee_rate=Decimal("0.00015"), sell_fee_rate=Decimal("0.00015"), sell_tax_rate=Decimal("0.002")
)
# 비용 모델의 종류가 생기기 전(M3-T7 앞)에 같은 설정이 낸 글과 id.
_OLD_TEXT = (
    '{"annualization": 252, "buy_fee_rate": "0.00015", "calibrated_architectures": [], '
    '"comparison_days": 40, "format": "roboframework.research-settings", "format_version": 3, '
    '"gap_days": 35, "holding_count": 3, "holdout_limit": 3, "initial_cash": "100000000", '
    '"sell_fee_rate": "0.00015", "sell_tax_rate": "0.002", "skip_threshold": "0.005", "tranche_count": 1}'
)
_OLD_ID = "55865aba9cd7488fda6ca8f0b5272f1a48d584390e6912739e3f3277af2bcc9a"


def test_rate_costs_keep_the_old_text_and_id(settings: Callable) -> None:
    """비율 비용은 판 3의 글과 id가 종류가 생기기 전과 같다.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """
    one = settings(cost_model=_REAL_RATES)
    assert one.cost_model_kind == "rate"
    assert one.to_json() == _OLD_TEXT
    assert one.id == _OLD_ID
    assert ResearchSettings.from_json(_OLD_TEXT) == one


def test_kis_costs_raise_the_version_and_change_the_id(settings: Callable) -> None:
    """kis는 판 4로 적고 비율을 적지 않으며 id가 달라지고, 되돌리면 같다.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """
    kis = settings(cost_model=KisCostModel.bankis())
    content = json.loads(kis.to_json())
    assert kis.cost_model_kind == "kis"
    assert (content["format_version"], content["cost_model"]) == (4, "kis")
    assert not {"buy_fee_rate", "sell_fee_rate", "sell_tax_rate"} & content.keys()
    assert kis.id != settings(cost_model=_REAL_RATES).id
    assert ResearchSettings.from_json(kis.to_json()) == kis
    assert kis.trade_costs.buy == pytest.approx(0.000140527)
    assert kis.trade_costs.sell == pytest.approx(0.002140527)
    # 판과 비용 키가 맞지 않는 글은 같은 설정의 두 번째 글이라 거부한다.
    rates = json.loads(settings(cost_model=_REAL_RATES).to_json())
    for text in (
        content | {"cost_model": "rate"},
        content | {"buy_fee_rate": "0"},
        rates | {"cost_model": "kis"},
        rates | {"format_version": 4},
        {k: v for k, v in content.items() if k != "cost_model"},
    ):
        with pytest.raises(ValueError):
            ResearchSettings.from_json(json.dumps(text))
    # 글로 남길 수 없는 한국투자증권 모델(체결일, 시장 표, 다른 수수료)은 받지 않는다.
    from datetime import date

    for model in (
        KisCostModel.bankis(trade_day=date(2026, 1, 2)),
        KisCostModel(stock_fee_rate=Decimal("0.00147"), etf_fee_rate=Decimal("0.00147")),
    ):
        with pytest.raises(ValueError):
            settings(cost_model=model)
