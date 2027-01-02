"""LLM 비용 한도의 설정 roboframework.llm.settings를 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import DEFAULT_SETTINGS, LLMSettings, ModelPrice, load_settings


def test_defaults() -> None:
    """기본값: 하루 1,000원, 한 달 20,000원(R73), 기본 모델이 값 표에 있다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    assert DEFAULT_SETTINGS.daily_limit_krw == Decimal(1000)
    assert DEFAULT_SETTINGS.monthly_limit_krw == Decimal(20000)
    assert DEFAULT_SETTINGS.price_on(DEFAULT_SETTINGS.model, dt.date(2026, 12, 25)) is not None
    assert load_settings(None) is DEFAULT_SETTINGS
    assert load_settings(Path("/nonexistent/llm.toml")) is DEFAULT_SETTINGS


def test_price_by_date() -> None:
    """값은 since(KST 날짜)부터 쓰고, 시작 전이나 없는 모델은 None이다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    before = DEFAULT_SETTINGS.price_on("gemini-3.6-flash", dt.date(2026, 12, 31))
    after = DEFAULT_SETTINGS.price_on("gemini-3.6-flash", dt.date(2027, 1, 1))
    assert before is not None and before.output == Decimal("3.75")
    assert after is not None and after.output == Decimal("7.50")
    assert DEFAULT_SETTINGS.price_on("gemini-2.5-pro", dt.date(2026, 12, 25)) is None
    assert DEFAULT_SETTINGS.price_on("gemini-3.6-flash", dt.date(2025, 12, 31)) is None


def test_load_toml(tmp_path: Path) -> None:
    """TOML을 읽고, 값 표를 적으면 통째로 바꾼다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    path = tmp_path / "llm.toml"
    path.write_text(
        'model = "m-1"\ndaily_limit_krw = "500"\nmonthly_limit_krw = 9000\nkrw_per_usd = "1700"\n'
        'max_retries = 1\n\n[[prices]]\nmodel = "m-1"\nsince = "2026-01-01"\ninput = "0.1"\n'
        'cached_input = "0.01"\noutput = "0.4"\nthinking_reserve_tokens = 0\n'
    )
    settings = load_settings(path)
    assert settings.model == "m-1" and settings.daily_limit_krw == Decimal(500)
    assert settings.monthly_limit_krw == Decimal(9000) and settings.max_retries == 1
    assert settings.prices == (
        ModelPrice(model="m-1", since=dt.date(2026, 1, 1), input=Decimal("0.1"), cached_input=Decimal("0.01"), output=Decimal("0.4"), thinking_reserve_tokens=0),
    )


@pytest.mark.parametrize(
    "text",
    [
        "daily_limit_krw = 0.5\n",
        'daily_limit_krw = "0"\n',
        'daily_limit_krw = "-1"\n',
        'krw_per_usd = "abc"\n',
        "max_retries = -1\n",
        "max_retries = 99\n",
        'model = "a b"\n',
        "unknown = 1\n",
        "prices = []\n",
        '[[prices]]\nmodel = "m"\nsince = "2026-13-01"\ninput = "1"\ncached_input = "1"\noutput = "1"\n',
        '[[prices]]\nmodel = "m"\nsince = "2026-01-01"\ninput = "1"\noutput = "1"\n',
        '[[prices]]\nmodel = "m"\nsince = "2026-01-01"\ninput = "1"\ncached_input = "1"\noutput = "-1"\n',
        "not toml [",
    ],
)
def test_bad_settings(tmp_path: Path, text: str) -> None:
    """틀린 설정은 ValueError나 TypeError이다(실수 금액 포함).

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    path = tmp_path / "llm.toml"
    path.write_text(text)
    with pytest.raises((ValueError, TypeError)):
        load_settings(path)


def test_duplicate_price_rows() -> None:
    """같은 모델과 시작일의 줄이 둘이면 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    row = ModelPrice(model="m", since=dt.date(2026, 1, 1), input=1, cached_input=1, output=1)
    with pytest.raises(ValueError):
        LLMSettings(prices=(row, row))
