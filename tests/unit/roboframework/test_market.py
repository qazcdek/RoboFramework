"""공통 시장 타입 roboframework.market을 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import copy
import dataclasses
import pickle
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Currency,
    Instrument,
    InstrumentInfo,
    Market,
    OptionRight,
    require_aware,
    require_decimal,
    require_text,
)

SEOUL = ZoneInfo("Asia/Seoul")
SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)


def test_require_decimal_accepts_finite_decimal() -> None:
    """유한한 Decimal은 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    value = Decimal("1.5")
    assert require_decimal(value, "x") is value


@pytest.mark.parametrize("value", [1, 1.5, True, "1"])
def test_require_decimal_rejects_other_types(value: object) -> None:
    """Decimal이 아니면 int와 float도 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    with pytest.raises(TypeError, match="x"):
        require_decimal(value, "x")


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity")])
def test_require_decimal_rejects_non_finite(value: Decimal) -> None:
    """NaN과 무한대는 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    with pytest.raises(ValueError):
        require_decimal(value, "x")


def test_require_aware_accepts_aware_datetime() -> None:
    """시간대가 있는 datetime은 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    value = datetime(2026, 1, 2, 9, 0, tzinfo=SEOUL)
    assert require_aware(value, "t") is value


def test_require_aware_rejects_naive_and_non_datetime() -> None:
    """시간대 없는 datetime은 ValueError, datetime이 아니면 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    with pytest.raises(ValueError):
        require_aware(datetime(2026, 1, 2, 9, 0), "t")
    with pytest.raises(TypeError):
        require_aware(date(2026, 1, 2), "t")


def test_require_text_accepts_identifier() -> None:
    """비지 않고 앞뒤 공백이 없는 문자열은 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    assert require_text("AAPL", "s") == "AAPL"


@pytest.mark.parametrize("value", ["", " AAPL", "AAPL\n"])
def test_require_text_rejects_empty_or_padded(value: str) -> None:
    """빈 문자열과 앞뒤 공백은 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    with pytest.raises(ValueError):
        require_text(value, "s")


def test_require_text_rejects_non_string() -> None:
    """문자열이 아니면 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    with pytest.raises(TypeError):
        require_text(5930, "s")


def test_market_timezone_and_currency() -> None:
    """국내는 서울 시간과 원화, 미국은 뉴욕 시간과 달러다.

    @doc: knowledge/semantic/design/Connectors.md#32-시장과-통화
    """
    assert Market.KR.timezone == ZoneInfo("Asia/Seoul")
    assert Market.KR.currency is Currency.KRW
    assert Market.US.timezone == ZoneInfo("America/New_York")
    assert Market.US.currency is Currency.USD


@pytest.mark.parametrize("market", list(Market))
def test_every_market_has_timezone_and_currency(market: Market) -> None:
    """시간대나 통화를 정하지 않은 시장이 없다.

    @doc: knowledge/semantic/design/Connectors.md#32-시장과-통화
    """
    assert isinstance(market.timezone, ZoneInfo)
    assert isinstance(market.currency, Currency)


def test_stock_instrument_is_hashable_identity() -> None:
    """같은 필드의 종목은 같고 딕셔너리 키로 쓸 수 있으며 통화는 시장을 따른다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    same = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
    assert same == SAMSUNG
    assert {SAMSUNG: 1}[same] == 1
    assert SAMSUNG.currency is Currency.KRW
    assert not SAMSUNG.asset_class.is_derivative


def _field_tuple_hash(instrument: Instrument) -> int:
    return hash(tuple(getattr(instrument, f.name) for f in dataclasses.fields(instrument)))


def test_instrument_hash_is_cached_with_dataclass_value() -> None:
    """해시는 데이터클래스의 필드 튜플 해시와 같고, 같은 값이면 같으며, 한 번 세어 둔다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    first = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
    second = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
    assert first is not second
    assert hash(first) == hash(second) == _field_tuple_hash(first)
    assert hash(first) == hash(first)
    assert [f.name for f in dataclasses.fields(first)] == [
        "market",
        "symbol",
        "asset_class",
        "underlying",
        "expiry",
        "strike",
        "right",
        "multiplier",
    ]
    assert "_hash_value" not in repr(first)
    assert "_hash_value" not in dataclasses.asdict(first)


def test_instrument_hash_cache_cannot_be_assigned() -> None:
    """얼린 종목은 필드도 세어 둔 해시도 보통의 대입으로 바꿀 수 없다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    instrument = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
    expected = hash(instrument)
    with pytest.raises(dataclasses.FrozenInstanceError):
        instrument.symbol = "000660"  # type: ignore[misc]
    with pytest.raises(TypeError):
        instrument._hash_value = 1  # type: ignore[misc]
    assert hash(instrument) == expected


def test_instrument_hash_survives_pickle_and_copy() -> None:
    """pickle과 복사는 필드만 옮기고 해시는 받는 쪽에서 다시 센다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    option = Instrument(
        market=Market.KR,
        symbol="201W1340",
        asset_class=AssetClass.OPTION,
        underlying="KOSPI200",
        expiry=date(2024, 1, 11),
        strike=Decimal("340"),
        right=OptionRight.CALL,
        multiplier=Decimal(250000),
    )
    expected = hash(option)
    assert option.__getstate__() == [getattr(option, f.name) for f in dataclasses.fields(option)]
    for restored in (
        pickle.loads(pickle.dumps(option)),
        copy.copy(option),
        copy.deepcopy(option),
    ):
        assert restored == option
        assert hash(restored) == expected
        assert {option: 1}[restored] == 1


def test_instrument_replace_gets_new_hash() -> None:
    """dataclasses.replace로 만든 종목은 바뀐 값의 해시를 새로 센다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    original = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
    hash(original)
    changed = dataclasses.replace(original, symbol="000660")
    assert changed != original
    assert hash(changed) == _field_tuple_hash(changed)
    assert hash(changed) != hash(original)
    same = dataclasses.replace(original)
    assert same == original
    assert hash(same) == hash(original)


def test_option_and_future_instruments() -> None:
    """옵션과 선물은 계약 조건을 담는다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    option = Instrument(
        market=Market.US,
        symbol="AAPL261218C00200000",
        asset_class=AssetClass.OPTION,
        underlying="AAPL",
        expiry=date(2026, 12, 18),
        strike=Decimal("200"),
        right=OptionRight.CALL,
        multiplier=Decimal("100"),
    )
    future = Instrument(
        market=Market.KR,
        symbol="101V3000",
        asset_class=AssetClass.FUTURE,
        underlying="KOSPI200",
        expiry=date(2026, 3, 12),
        multiplier=Decimal("250000"),
    )
    assert option.asset_class.is_derivative
    assert future.strike is None


@pytest.mark.parametrize(
    "fields",
    [
        {"asset_class": AssetClass.STOCK, "expiry": date(2026, 1, 1)},
        {"asset_class": AssetClass.ETF, "multiplier": Decimal("10")},
        {
            "asset_class": AssetClass.OPTION,
            "underlying": "AAPL",
            "expiry": date(2026, 1, 1),
            "strike": Decimal("100"),
        },
        {
            "asset_class": AssetClass.OPTION,
            "underlying": "AAPL",
            "expiry": date(2026, 1, 1),
            "strike": Decimal("0"),
            "right": OptionRight.PUT,
        },
        {"asset_class": AssetClass.FUTURE, "underlying": "ES"},
        {
            "asset_class": AssetClass.FUTURE,
            "underlying": "ES",
            "expiry": date(2026, 1, 1),
            "right": OptionRight.CALL,
        },
        {"asset_class": AssetClass.STOCK, "multiplier": Decimal("0")},
    ],
)
def test_instrument_rejects_wrong_terms(fields: dict[str, object]) -> None:
    """자산 종류에 맞지 않는 계약 조건은 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    with pytest.raises(ValueError):
        Instrument(market=Market.US, symbol="X", **fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "fields",
    [
        {"market": "KR", "asset_class": AssetClass.STOCK},
        {"market": Market.KR, "asset_class": "stock"},
        {
            "market": Market.KR,
            "asset_class": AssetClass.FUTURE,
            "underlying": "KOSPI200",
            "expiry": datetime(2026, 3, 12, tzinfo=UTC),
        },
        {"market": Market.KR, "asset_class": AssetClass.STOCK, "multiplier": 1},
    ],
)
def test_instrument_rejects_wrong_types(fields: dict[str, object]) -> None:
    """필드 타입이 틀리면 TypeError다. 만기일에 시각이 있으면 안 된다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    with pytest.raises(TypeError):
        Instrument(symbol="X", **fields)  # type: ignore[arg-type]


def test_instrument_info_defaults() -> None:
    """종목 설명은 주문 단위 1과 거래소 없음이 기본이다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    info = InstrumentInfo(instrument=SAMSUNG, name="삼성전자")
    assert info.lot_size == Decimal(1)
    assert info.exchange is None


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"name": " "}, ValueError),
        ({"name": "A", "lot_size": Decimal("0")}, ValueError),
        ({"name": "A", "exchange": ""}, ValueError),
        ({"name": "A", "lot_size": 1}, TypeError),
    ],
)
def test_instrument_info_rejects_bad_fields(fields: dict[str, object], error: type) -> None:
    """빈 이름, 0 이하 주문 단위, 빈 거래소, Decimal이 아닌 주문 단위를 막는다.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """
    with pytest.raises(error):
        InstrumentInfo(instrument=SAMSUNG, **fields)  # type: ignore[arg-type]


def test_bar_interval_is_intraday() -> None:
    """분봉만 is_intraday가 참이다.

    @doc: knowledge/semantic/design/Connectors.md#34-봉
    """
    assert BarInterval.MINUTE_1.is_intraday
    assert not BarInterval.DAY.is_intraday


def _bar(**overrides: object) -> Bar:
    fields: dict[str, object] = {
        "instrument": SAMSUNG,
        "interval": BarInterval.MINUTE_1,
        "start": datetime(2026, 1, 2, 9, 0, tzinfo=SEOUL),
        "open": Decimal("100"),
        "high": Decimal("110"),
        "low": Decimal("90"),
        "close": Decimal("105"),
        "volume": Decimal("1000"),
    }
    fields.update(overrides)
    return Bar(**fields)  # type: ignore[arg-type]


def test_bar_accepts_consistent_prices() -> None:
    """가격 관계가 맞는 분봉과 시장 0시에 시작하는 일봉을 만든다.

    @doc: knowledge/semantic/design/Connectors.md#34-봉
    """
    assert _bar().close == Decimal("105")
    # 서울 0시는 UTC 전날 15시다. 시장 시간대로 바꿔 0시면 받는다.
    daily = _bar(interval=BarInterval.DAY, start=datetime(2026, 1, 1, 15, 0, tzinfo=UTC))
    assert daily.start.astimezone(SEOUL).hour == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"high": Decimal("104")},
        {"low": Decimal("101")},
        {"volume": Decimal("-1")},
        {"interval": BarInterval.DAY, "start": datetime(2026, 1, 2, 0, 0, tzinfo=UTC)},
    ],
)
def test_bar_rejects_inconsistent_values(overrides: dict[str, object]) -> None:
    """고가·저가 관계, 음수 거래량, 시장 0시가 아닌 일봉은 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#34-봉
    """
    with pytest.raises(ValueError):
        _bar(**overrides)


def test_bar_rejects_float_price_and_naive_start() -> None:
    """float 가격은 TypeError, 시간대 없는 시각은 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#34-봉
    """
    with pytest.raises(TypeError):
        _bar(close=105.0)
    with pytest.raises(ValueError):
        _bar(start=datetime(2026, 1, 2, 9, 0))
