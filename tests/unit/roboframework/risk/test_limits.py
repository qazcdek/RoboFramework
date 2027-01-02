"""위험 관리 한도와 설정 파일 읽기의 단위 테스트.

@doc: knowledge/semantic/design/EngineRisk.md#3-설정-파일
"""

from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.broker import AccountMode
from roboframework.risk import RiskLimits, RiskSettingsError, load_settings


def _write(tmp_path: Path, text: str | bytes) -> Path:
    path = tmp_path / "risk.toml"
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def test_defaults() -> None:
    """기본값은 문서의 잠정 값이다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    limits = RiskLimits()

    assert limits.max_daily_loss == Decimal("0.03")
    assert limits.max_total_loss == Decimal("0.15")
    assert limits.max_order_value == Decimal(10_000_000)
    assert limits.max_daily_order_value == Decimal(100_000_000)
    assert limits.max_position_weight == Decimal("0.20")
    assert limits.max_daily_order_count == 100
    assert limits.max_price_deviation == Decimal("0.05")


@pytest.mark.parametrize("value", [0.03, 1, True])
def test_limits_reject_non_decimal(value: object) -> None:
    """float, int, bool 한도 값은 TypeError다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    with pytest.raises(TypeError):
        RiskLimits(max_daily_loss=value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"max_daily_loss": Decimal(0)},
        {"max_total_loss": Decimal("1.01")},
        {"max_position_weight": Decimal("-0.1")},
        {"max_order_value": Decimal(0)},
        {"max_daily_order_value": Decimal("NaN")},
        {"max_daily_order_count": 0},
    ],
)
def test_limits_reject_out_of_range(changes: dict[str, object]) -> None:
    """범위 밖 값은 ValueError다. 비율 1은 받는다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    assert RiskLimits(max_daily_loss=Decimal(1)).max_daily_loss == 1
    with pytest.raises(ValueError):
        RiskLimits(**changes)  # type: ignore[arg-type]


def test_count_rejects_bool() -> None:
    """주문 수가 bool이면 TypeError다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    with pytest.raises(TypeError):
        RiskLimits(max_daily_order_count=True)


def test_empty_file_is_all_defaults(tmp_path: Path) -> None:
    """빈 파일은 모든 기본값이고, 긴급 정지 파일은 같은 폴더의 HALT다.

    @doc: knowledge/semantic/design/EngineRisk.md#31-위치와-형식
    """
    settings = load_settings(_write(tmp_path, ""))

    assert settings.limits == RiskLimits()
    assert settings.halt_file == tmp_path / "HALT"


def test_reads_strings_and_integers(tmp_path: Path) -> None:
    """금액과 비율은 문자열이나 정수로 적는다. 상대 halt_file은 설정 폴더 기준이다.

    @doc: knowledge/semantic/design/EngineRisk.md#31-위치와-형식
    """
    path = _write(
        tmp_path,
        'max_daily_loss = "0.02"\nmax_total_loss = 1\nmax_order_value = 5000000\n'
        'max_daily_order_value = "30000000.5"\nmax_position_weight = "0.1"\n'
        'max_daily_order_count = 7\nmax_price_deviation = "0.1"\nhalt_file = "stop/NOW"\n',
    )

    settings = load_settings(path)

    assert settings.limits == RiskLimits(
        max_daily_loss=Decimal("0.02"),
        max_total_loss=Decimal(1),
        max_order_value=Decimal(5_000_000),
        max_daily_order_value=Decimal("30000000.5"),
        max_position_weight=Decimal("0.1"),
        max_daily_order_count=7,
        max_price_deviation=Decimal("0.1"),
    )
    assert settings.halt_file == tmp_path / "stop" / "NOW"


def test_absolute_halt_file(tmp_path: Path) -> None:
    """절대 halt_file은 그대로다.

    @doc: knowledge/semantic/design/EngineRisk.md#31-위치와-형식
    """
    target = tmp_path / "elsewhere" / "HALT"

    settings = load_settings(_write(tmp_path, f'halt_file = "{target}"\n'))

    assert settings.halt_file == target


@pytest.mark.parametrize(
    "text",
    [
        "max_daily_loss = 0.03\n",
        'max_daily_loss = "abc"\n',
        'max_daily_loss = "0"\n',
        "max_daily_loss = true\n",
        "max_order_value = -1\n",
        'max_daily_order_count = "5"\n',
        "max_daily_order_count = 5.0\n",
        "max_daily_order_count = 0\n",
        "max_daily_los = \"0.03\"\n",
        "[limits]\nmax_daily_loss = \"0.03\"\n",
        'halt_file = ""\n',
        "halt_file = 3\n",
        "max_daily_loss = \n",
    ],
)
def test_broken_settings(tmp_path: Path, text: str) -> None:
    """실수, 수가 아닌 값, 범위 밖, 모르는 키, 문법 오류는 RiskSettingsError다.

    @doc: knowledge/semantic/design/EngineRisk.md#33-설정-읽기
    """
    with pytest.raises(RiskSettingsError):
        load_settings(_write(tmp_path, text))


def test_missing_and_undecodable_files(tmp_path: Path) -> None:
    """없는 파일과 UTF-8이 아닌 파일은 RiskSettingsError다.

    @doc: knowledge/semantic/design/EngineRisk.md#33-설정-읽기
    """
    with pytest.raises(RiskSettingsError, match="cannot read"):
        load_settings(tmp_path / "missing.toml")
    with pytest.raises(RiskSettingsError, match="broken"):
        load_settings(_write(tmp_path, b"\xff\xfe = 1"))


LIVE = {
    "account": '"live"', "max_daily_loss": '"0.03"', "max_total_loss": '"0.15"', "max_order_value": "1000000",
    "max_daily_order_value": "6000000", "max_position_weight": '"0.2"', "max_daily_order_count": "10",
    "max_price_deviation": '"0.05"', "max_account_value": "3600000",
}  # fmt: skip


def _toml(values: dict[str, str]) -> str:
    return "".join(f"{name} = {value}\n" for name, value in values.items())


def test_live_settings_need_the_name_and_every_limit(tmp_path: Path) -> None:
    """실전은 이름과 한도가 하나라도 빠지면 오류이고 기본값으로 채우지 않는다. 계좌를 묻지 않으면 정지 명령이 듣는다.

    @doc: knowledge/semantic/design/EngineRisk.md#34-계좌의-이름과-실전의-한도
    """
    settings = load_settings(_write(tmp_path, _toml(LIVE)), AccountMode.LIVE)
    assert settings.account is AccountMode.LIVE and settings.limits.max_account_value == Decimal(3_600_000)
    for name in LIVE:
        path = _write(tmp_path, _toml({key: value for key, value in LIVE.items() if key != name}))
        with pytest.raises(RiskSettingsError, match="no account" if name == "account" else name):
            load_settings(path, AccountMode.LIVE)
        assert load_settings(path).halt_file == tmp_path / "HALT"


def test_paper_settings_refuse_the_live_name(tmp_path: Path) -> None:
    """이름이 없는 파일은 모의의 것이고 기본값을 쓴다. 다른 이름과 0 이하의 총자산은 오류다.

    @doc: knowledge/semantic/design/EngineRisk.md#34-계좌의-이름과-실전의-한도
    """
    for text in ("", 'account = "paper"\n'):
        assert load_settings(_write(tmp_path, text), AccountMode.PAPER).limits == RiskLimits()
    with pytest.raises(RiskSettingsError):
        load_settings(_write(tmp_path, _toml(LIVE)), AccountMode.PAPER)
    for text in ('account = "real"\n', "account = 1\n", "account = []\n", "max_account_value = 0\n"):
        with pytest.raises(RiskSettingsError):
            load_settings(_write(tmp_path, text))
