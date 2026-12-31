"""전환기 반반(50:50) 비중 합산과 전환 기간·소액 경고 시험.

@doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel, allocate
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.trading.transition_blend import (
    MAX_TRANSITION_DAYS,
    SMALL_ACCOUNT_WARNING_WON,
    TransitionWindow,
    blend_weights,
    canceled_share,
    small_account_warning,
)

AS_OF = datetime(2027, 1, 4, 0, 0, tzinfo=UTC)
A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
C = Instrument(market=Market.KR, symbol="000003", asset_class=AssetClass.STOCK)


def _target(weights: dict[Instrument, str], cash: str, *, as_of: datetime = AS_OF) -> TargetWeights:
    return TargetWeights(
        as_of=as_of,
        weights={key: Decimal(value) for key, value in weights.items()},
        cash={Currency.KRW: Decimal(cash)},
    )


def test_blend_weights_averages_half_and_half_and_sums_to_one() -> None:
    """기본 50:50 합산이 정확히 평균 비중을 내고 합이 1이다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    old = _target({A: "0.6", B: "0.2"}, "0.2")
    new = _target({B: "0.4", C: "0.5"}, "0.1")
    blended = blend_weights(old, new)
    assert blended.as_of == AS_OF
    assert dict(blended.weights) == {A: Decimal("0.300000000000"), B: Decimal("0.300000000000"), C: Decimal("0.250000000000")}
    assert dict(blended.cash) == {Currency.KRW: Decimal("0.150000000000")}
    assert sum((*blended.weights.values(), *blended.cash.values()), Decimal(0)) == Decimal(1)


def test_blend_weights_floors_to_12_places_and_puts_remainder_in_cash() -> None:
    """비율로 나눈 소수가 길어도 12자리에서 내리고 나머지를 기준 통화 현금에 더해 합을 정확히 1로 맞춘다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    old = _target({A: "1"}, "0")
    new = _target({B: "1"}, "0")
    blended = blend_weights(old, new, new_share=Decimal("0.3333333333333"))
    assert blended.weights[A] == Decimal("0.666666666666")
    assert blended.weights[B] == Decimal("0.333333333333")
    assert blended.cash[Currency.KRW] == Decimal("0.000000000001")
    assert sum((*blended.weights.values(), *blended.cash.values()), Decimal(0)) == Decimal(1)


def test_blend_weights_drops_zero_weights_and_rejects_bad_inputs() -> None:
    """0인 종목은 빼고, 시각 불일치나 0·1 경계 비중은 거절한다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    old = _target({A: "0", B: "1"}, "0")
    new = _target({A: "0", B: "0.5"}, "0.5")
    assert A not in blend_weights(old, new).weights

    with pytest.raises(ValueError, match="as_of"):
        blend_weights(old, _target({B: "1"}, "0", as_of=datetime(2027, 1, 5, 0, 0, tzinfo=UTC)))
    for bad in (Decimal(0), Decimal(1), Decimal("-0.1"), Decimal("1.1")):
        with pytest.raises(ValueError, match="new_share"):
            blend_weights(old, new, new_share=bad)


def test_blend_cancels_opposite_trades_before_allocation() -> None:
    """기존 모델은 매도, 새 모델은 매수하는 종목은 합산 단계에서 상쇄되어 불필요한 주문을 내지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    current = _target({A: "0.5"}, "0.5")
    old = _target({A: "0.0"}, "1.0")
    new = _target({A: "1.0"}, "0.0")
    saved = canceled_share(current, old, new)
    assert saved == Decimal("0.500000000000")
    blended = blend_weights(old, new)
    result = allocate(
        target=blended,
        holdings={A: 50},
        cash={Currency.KRW: Decimal(500_000)},
        prices={A: Decimal(10_000)},
        cost_model=ZeroCostModel(),
    )
    assert result.trades == {}


def test_transition_window_and_small_account_warning() -> None:
    """전환기는 1~3개월(최대 93일) 안에서만 만들고, 2,000만 원 미만이면 경고 글만 돌려준다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    window = TransitionWindow(start_day=date(2027, 1, 4), until_day=date(2027, 4, 4))
    assert window.old_share == Decimal("0.5")
    assert window.is_active(date(2027, 1, 4)) and window.is_active(date(2027, 4, 4))
    assert not window.is_active(date(2027, 1, 3)) and not window.is_active(date(2027, 4, 5))

    with pytest.raises(ValueError, match="transition window"):
        TransitionWindow(start_day=date(2027, 1, 4), until_day=date(2027, 1, 3))
    with pytest.raises(ValueError, match=str(MAX_TRANSITION_DAYS)):
        TransitionWindow(start_day=date(2027, 1, 1), until_day=date(2027, 4, 15))
    with pytest.raises(ValueError, match="new_share"):
        TransitionWindow(start_day=date(2027, 1, 4), until_day=date(2027, 2, 4), new_share=Decimal(1))

    assert small_account_warning(Decimal(3_000_000)) is not None
    assert small_account_warning(SMALL_ACCOUNT_WARNING_WON) is None
    with pytest.raises(ValueError, match="non-negative"):
        small_account_warning(Decimal(-1))


def test_blend_target_documents_and_cli(tmp_path: object, capsys: pytest.CaptureFixture[str]) -> None:
    """두 daily-targets(v1) 문서를 합산해 CLI로 저장하고, load_target_file로 그대로 읽힌다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    import json
    from pathlib import Path

    from roboframework.trading.cli import main as trading_main
    from roboframework.trading.prices import MarketView
    from roboframework.trading.targets import load_target_file
    from roboframework.trading.transition_blend import blend_target_documents

    root = Path(str(tmp_path))
    old_doc = {
        "format": "roboframework.daily-targets",
        "format_version": 1,
        "account": "live",
        "day": "2027-03-02",
        "close_day": "2027-03-01",
        "target": {
            "weights": [
                {"market": "KR", "asset_class": "stock", "symbol": "000001", "weight": "0.600000000000"},
                {"market": "KR", "asset_class": "stock", "symbol": "000002", "weight": "0.400000000000"},
            ],
            "cash": "0.000000000000",
        },
    }
    new_doc = {
        **old_doc,
        "target": {
            "weights": [
                {"market": "KR", "asset_class": "stock", "symbol": "000002", "weight": "0.500000000000"},
                {"market": "KR", "asset_class": "stock", "symbol": "000003", "weight": "0.300000000000"},
            ],
            "cash": "0.200000000000",
        },
    }
    window = TransitionWindow(start_day=date(2027, 3, 1), until_day=date(2027, 5, 30))
    blended = blend_target_documents(old_doc, new_doc, window=window)
    assert blended["account"] == "live"
    assert blended["target"]["cash"] == "0.100000000000"
    assert blended["transition"]["new_share"] == "0.5"

    with pytest.raises(ValueError, match="outside transition window"):
        blend_target_documents(
            old_doc,
            new_doc,
            window=TransitionWindow(start_day=date(2027, 4, 1), until_day=date(2027, 5, 1)),
        )
    with pytest.raises(ValueError, match="account mismatch"):
        blend_target_documents(old_doc, {**new_doc, "account": "paper"}, window=window)

    old_path, new_path, out_path = root / "old.json", root / "new.json", root / "blended.json"
    old_path.write_text(json.dumps(old_doc), encoding="utf-8")
    new_path.write_text(json.dumps(new_doc), encoding="utf-8")
    code = trading_main(
        [
            "blend-targets",
            "--old", str(old_path),
            "--new", str(new_path),
            "--output", str(out_path),
            "--start-day", "2027-03-01",
            "--until-day", "2027-05-30",
            "--account-value", "5000000",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "warning:" in captured.err
    assert "blended targets:" in captured.out
    market = MarketView(
        last_day=date(2027, 3, 1),
        instruments={"000001": A, "000002": B, "000003": C},
        prices={A: Decimal(10_000), B: Decimal(10_000), C: Decimal(10_000)},
    )
    loaded = load_target_file(out_path, market, day=date(2027, 3, 2))
    assert loaded.account is not None and loaded.account.value == "live"
    assert loaded.target.weights[A] == Decimal("0.300000000000")
    assert loaded.target.weights[B] == Decimal("0.450000000000")
    assert loaded.target.weights[C] == Decimal("0.150000000000")
    assert loaded.cash == Decimal("0.100000000000")
