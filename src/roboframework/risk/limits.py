"""위험 관리 한도와 사용자 설정 파일 읽기.

@doc: knowledge/semantic/design/EngineRisk.md#3-설정-파일
"""

import tomllib
from dataclasses import dataclass, fields
from decimal import Decimal, InvalidOperation
from pathlib import Path

from roboframework.broker import AccountMode
from roboframework.market import require_decimal

# @doc: knowledge/semantic/design/EngineRisk.md#31-위치와-형식
SETTINGS_ENV = "ROBOFRAMEWORK_RISK_SETTINGS"
# @doc: knowledge/semantic/design/EngineRisk.md#31-위치와-형식
DEFAULT_HALT_FILE_NAME = "HALT"
_HALT_FILE_KEY = "halt_file"
_COUNT_KEY = "max_daily_order_count"
_RATIO_KEYS = ("max_daily_loss", "max_total_loss", "max_position_weight", "max_price_deviation")
_AMOUNT_KEYS = ("max_order_value", "max_daily_order_value")
_ACCOUNT_VALUE_KEY = "max_account_value"
_ACCOUNT_KEY = "account"


class RiskSettingsError(Exception):
    """설정 파일이 없거나 읽을 수 없거나 망가졌다.

    @doc: knowledge/semantic/design/EngineRisk.md#33-설정-읽기
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskLimits:
    """위험 관리 한도 묶음. 기본값은 잠정이다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """

    max_daily_loss: Decimal = Decimal("0.03")
    max_total_loss: Decimal = Decimal("0.15")
    max_order_value: Decimal = Decimal("10000000")
    max_daily_order_value: Decimal = Decimal("100000000")
    max_position_weight: Decimal = Decimal("0.20")
    max_daily_order_count: int = 100
    max_price_deviation: Decimal = Decimal("0.05")
    max_account_value: Decimal | None = None

    def __post_init__(self) -> None:
        for name in _RATIO_KEYS:
            value = require_decimal(getattr(self, name), name)
            if not 0 < value <= 1:
                raise ValueError(f"{name} must be in (0, 1], got {value}")
        for name in (*_AMOUNT_KEYS, _ACCOUNT_VALUE_KEY):
            if name == _ACCOUNT_VALUE_KEY and self.max_account_value is None:
                continue
            value = require_decimal(getattr(self, name), name)
            if value <= 0:
                raise ValueError(f"{name} must be positive, got {value}")
        count = self.max_daily_order_count
        if not isinstance(count, int) or isinstance(count, bool):
            raise TypeError(f"{_COUNT_KEY} must be int, got {type(count).__name__}")
        if count < 1:
            raise ValueError(f"{_COUNT_KEY} must be at least 1, got {count}")


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskSettings:
    """설정 파일에서 읽은 한도, 긴급 정지 파일의 절대 경로, 파일에 적힌 계좌(칸이 없으면 None).

    @doc: knowledge/semantic/design/EngineRisk.md#33-설정-읽기
    """

    limits: RiskLimits
    halt_file: Path
    account: AccountMode | None = None


def load_settings(path: Path, account: AccountMode | None = None) -> RiskSettings:
    """설정 파일을 읽는다. 문제가 있으면 모두 RiskSettingsError다. account를 주면 그 계좌의 파일인지도 본다.

    @doc: knowledge/semantic/design/EngineRisk.md#33-설정-읽기
    """
    path = Path(path).absolute()
    try:
        data = tomllib.loads(path.read_bytes().decode("utf-8"))
    except OSError as error:
        raise RiskSettingsError(f"cannot read risk settings {path}: {error}") from error
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise RiskSettingsError(f"broken risk settings {path}: {error}") from error
    unknown = sorted(set(data) - {*_RATIO_KEYS, *_AMOUNT_KEYS, _ACCOUNT_VALUE_KEY, _COUNT_KEY, _HALT_FILE_KEY, _ACCOUNT_KEY})
    if unknown:
        raise RiskSettingsError(f"unknown keys in risk settings {path}: {', '.join(unknown)}")
    try:
        values: dict[str, object] = {
            name: _decimal_value(data[name], name)
            for name in (*_RATIO_KEYS, *_AMOUNT_KEYS, _ACCOUNT_VALUE_KEY)
            if name in data
        }
        if _COUNT_KEY in data:
            values[_COUNT_KEY] = _count_value(data[_COUNT_KEY])
        limits = RiskLimits(**values)  # type: ignore[arg-type]
        halt_file = _halt_file(data.get(_HALT_FILE_KEY), path.parent)
        owner = AccountMode(data[_ACCOUNT_KEY]) if _ACCOUNT_KEY in data else None
        if account is not None:
            _require_account(account, owner, data)
    except (TypeError, ValueError) as error:
        raise RiskSettingsError(f"broken risk settings {path}: {error}") from error
    return RiskSettings(limits=limits, halt_file=halt_file, account=owner)


def _require_account(account: AccountMode, owner: AccountMode | None, data: dict[str, object]) -> None:
    # 칸이 없는 파일은 모의의 것이다. 실전은 이름과 모든 한도가 있어야 하고 기본값으로 채우지 않는다.
    if (owner or AccountMode.PAPER) is not account:
        raise ValueError(f"the settings name {'no account' if owner is None else owner.value}, not {account.value}")
    if account is AccountMode.LIVE:
        missing = [item.name for item in fields(RiskLimits) if item.name not in data]
        if missing:
            raise ValueError(f"a live account needs every limit written; missing: {', '.join(missing)}")


def _decimal_value(value: object, name: str) -> Decimal:
    # TOML 실수는 이진 부동소수라 받지 않는다.
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation as error:
            raise ValueError(f"{name} must be a number, got {value!r}") from error
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    raise TypeError(f"{name} must be a string or integer, got {type(value).__name__}")


def _count_value(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise TypeError(f"{_COUNT_KEY} must be an integer, got {type(value).__name__}")


def _halt_file(value: object, folder: Path) -> Path:
    if value is None:
        return folder / DEFAULT_HALT_FILE_NAME
    if not isinstance(value, str):
        raise TypeError(f"{_HALT_FILE_KEY} must be a string, got {type(value).__name__}")
    if not value.strip():
        raise ValueError(f"{_HALT_FILE_KEY} must not be empty")
    return folder / value
