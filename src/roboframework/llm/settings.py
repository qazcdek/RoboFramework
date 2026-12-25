"""LLM 비용 한도의 설정: 한도, 기본 모델, 환율, 다시 부르기, 모델마다의 값 표.

@doc: knowledge/semantic/design/Connectors.md#44-설정
"""

import datetime as dt
import re
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

_MODEL_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")


def require_model_name(value: object, name: str = "model") -> str:
    """모델 이름이 영숫자와 . - _ 로만 된 100자 이하의 글인지 검사한다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if _MODEL_NAME.fullmatch(value) is None:
        raise ValueError(f"{name} must use letters, digits, '.', '-', '_' only")
    return value


def _money(value: object, name: str, *, positive: bool = False) -> Decimal:
    # 실수는 반올림 오차가 들어가므로 받지 않는다.
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"{name} must be a string or int, got {type(value).__name__}")
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, (str, int)):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            raise ValueError(f"{name} is not a number") from None
    else:
        raise TypeError(f"{name} must be a string or int, got {type(value).__name__}")
    if not amount.is_finite() or amount < 0 or (positive and amount == 0):
        raise ValueError(f"{name} must be {'positive' if positive else 'non-negative'}")
    return amount


def _count(value: object, name: str, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelPrice:
    """모델 하나의 100만 토큰당 달러 값. since(KST 날짜)부터 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """

    model: str
    since: dt.date
    input: Decimal
    cached_input: Decimal
    output: Decimal
    # 최악의 비용에 더하는 출력 토큰의 여유. 생각 토큰은 maxOutputTokens 안에 들므로(공식 문서) 기본은 0이다.
    thinking_reserve_tokens: int = 0

    def __post_init__(self) -> None:
        require_model_name(self.model)
        if not isinstance(self.since, dt.date) or isinstance(self.since, dt.datetime):
            raise TypeError("since must be date")
        for name in ("input", "cached_input", "output"):
            object.__setattr__(self, name, _money(getattr(self, name), name))
        _count(self.thinking_reserve_tokens, "thinking_reserve_tokens")


def _default_prices() -> tuple[ModelPrice, ...]:
    # 가격 표(2026-12-25에 봄): https://aistudio.google.com/docs/pricing
    start = dt.date(2026, 1, 1)
    # (모델, 시작일, 입력, 캐시 입력, 출력)
    table = [
        ("gemini-3.5-flash-lite", start, "0.30", "0.03", "2.50"),
        ("gemini-3.1-flash-lite", start, "0.25", "0.025", "1.50"),
        ("gemini-3.6-flash", start, "0.75", "0.075", "3.75"),
        ("gemini-3.6-flash", dt.date(2027, 1, 1), "1.50", "0.15", "7.50"),
        ("gemini-3.8-flash", start, "0.75", "0.075", "3.75"),
        ("gemini-3.8-flash", dt.date(2027, 1, 1), "1.50", "0.15", "7.50"),
    ]
    return tuple(
        ModelPrice(
            model=model,
            since=since,
            input=Decimal(rate_in),
            cached_input=Decimal(rate_cached),
            output=Decimal(rate_out),
        )
        for model, since, rate_in, rate_cached, rate_out in table
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class LLMSettings:
    """LLM 비용 한도의 설정. 금액은 원(KRW)이고 값 표는 달러다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """

    model: str = "gemini-3.5-flash-lite"
    daily_limit_krw: Decimal = Decimal("1000")
    monthly_limit_krw: Decimal = Decimal("20000")
    # 원·달러 환율의 고정값. 넉넉히 잡는다(추정: 2026-12의 환율보다 높다).
    krw_per_usd: Decimal = Decimal("1600")
    max_retries: int = 2
    retry_base_seconds: Decimal = Decimal("2")
    prices: tuple[ModelPrice, ...] = field(default_factory=_default_prices)

    def __post_init__(self) -> None:
        require_model_name(self.model)
        for name in ("daily_limit_krw", "monthly_limit_krw", "krw_per_usd"):
            object.__setattr__(self, name, _money(getattr(self, name), name, positive=True))
        retry = _money(self.retry_base_seconds, "retry_base_seconds")
        object.__setattr__(self, "retry_base_seconds", retry)
        _count(self.max_retries, "max_retries")
        if self.max_retries > 10:
            raise ValueError("max_retries must be at most 10")
        prices = tuple(self.prices)
        if not all(isinstance(price, ModelPrice) for price in prices):
            raise TypeError("prices must hold ModelPrice")
        seen = set()
        for price in prices:
            key = (price.model, price.since)
            if key in seen:
                raise ValueError(f"prices has two rows for {price.model} since {price.since}")
            seen.add(key)
        object.__setattr__(self, "prices", prices)

    def price_on(self, model: str, day: dt.date) -> ModelPrice | None:
        """그날(KST) 쓰는 모델의 값. 값 표에 없거나 아직 시작하지 않았으면 None."""
        rows = [price for price in self.prices if price.model == model and price.since <= day]
        return max(rows, key=lambda price: price.since) if rows else None


# 설정 파일이 없을 때 쓰는 기본값(하루 1,000원, 한 달 20,000원, R73).
# @doc: knowledge/semantic/design/Connectors.md#44-설정
DEFAULT_SETTINGS = LLMSettings()

_KEYS = {
    "model",
    "daily_limit_krw",
    "monthly_limit_krw",
    "krw_per_usd",
    "max_retries",
    "retry_base_seconds",
    "prices",
}
_PRICE_REQUIRED = {"model", "since", "input", "cached_input", "output"}
_PRICE_KEYS = _PRICE_REQUIRED | {"thinking_reserve_tokens"}


def load_settings(path: Path | None) -> LLMSettings:
    """TOML 설정 파일을 읽는다. 경로가 None이거나 파일이 없으면 기본값이다. 틀리면 ValueError나 TypeError.

    값 표(prices)를 적으면 기본 값 표를 통째로 바꾼다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    if path is None or not path.exists():
        return DEFAULT_SETTINGS
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"cannot parse LLM settings: {error}") from None
    unknown = set(data) - _KEYS
    if unknown:
        raise ValueError(f"unknown LLM settings: {', '.join(sorted(unknown))}")
    options: dict[str, object] = {key: value for key, value in data.items() if key != "prices"}
    if "prices" in data:
        rows = data["prices"]
        if not isinstance(rows, list) or not rows:
            raise ValueError("prices must be a non-empty array of tables")
        prices = []
        for row in rows:
            if not isinstance(row, dict):
                raise TypeError("prices must hold tables")
            extra = set(row) - _PRICE_KEYS
            missing = _PRICE_REQUIRED - set(row)
            if extra or missing:
                raise ValueError(f"price row has unknown {sorted(extra)} or missing {sorted(missing)}")
            since = row["since"]
            if isinstance(since, str):
                try:
                    since = dt.date.fromisoformat(since)
                except ValueError:
                    raise ValueError("since must be a YYYY-MM-DD date") from None
            prices.append(ModelPrice(**row | {"since": since}))
        options["prices"] = tuple(prices)
    return LLMSettings(**options)  # type: ignore[arg-type]
