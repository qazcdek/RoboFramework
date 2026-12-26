"""LLM 비용 한도의 설정: 한도, 기본 모델, 환율, 다시 부르기, 모델마다의 값 표.

@doc: knowledge/semantic/design/Connectors.md#44-설정
"""

import datetime as dt
import enum
import re
import tomllib
import types
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

_MODEL_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_CALLER_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")


class ThinkingLevel(enum.StrEnum):
    """생각의 깊이. 모델마다 받는 값이 다르다(Connectors.md 4.1의 표).

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


class LLMTier(enum.StrEnum):
    """Gemini의 등급. 유료(PAID)가 기본이고 무료(FREE)는 부르는 쪽이 명시한 때만 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """

    PAID = "paid"
    FREE = "free"


def require_tier(value: object) -> LLMTier:
    """등급을 LLMTier로 읽는다. "paid"·"free"나 LLMTier만 받는다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    if isinstance(value, LLMTier):
        return value
    if isinstance(value, str) and value in LLMTier._value2member_map_:
        return LLMTier(value)
    raise ValueError("tier must be 'paid' or 'free'")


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


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupLimit:
    """부르는 곳 무리(caller의 앞부분) 하나의 원화 한도. None인 칸은 한도 없음.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """

    daily_limit_krw: Decimal | None = None
    monthly_limit_krw: Decimal | None = None
    free_shadow_daily_limit_krw: Decimal | None = None

    def __post_init__(self) -> None:
        values = (self.daily_limit_krw, self.monthly_limit_krw, self.free_shadow_daily_limit_krw)
        if all(value is None for value in values):
            raise ValueError("a caller group limit needs at least one amount")
        for name in ("daily_limit_krw", "monthly_limit_krw", "free_shadow_daily_limit_krw"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _money(value, name, positive=True))


def require_group_prefix(value: object) -> str:
    """무리의 앞부분: caller의 모양이고 '.'로 끝난다. 아니면 ValueError.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    if not isinstance(value, str) or _CALLER_NAME.fullmatch(value) is None or not value.endswith("."):
        raise ValueError("a caller group prefix must use letters, digits, '.', '-', '_' and end with '.'")
    return value


def _default_group_limits() -> Mapping[str, GroupLimit]:
    return types.MappingProxyType(
        {
            "agent.": GroupLimit(daily_limit_krw=Decimal(500), monthly_limit_krw=Decimal(10000)),
            "agent.collect.": GroupLimit(free_shadow_daily_limit_krw=Decimal(600)),
            "agent.convert.": GroupLimit(free_shadow_daily_limit_krw=Decimal(100)),
            # 유료만 쓰는 두 에이전트(M5-T5, EngineAgents.md 17.6·18절). 합이 agent.의 몫 안이다.
            "agent.model.": GroupLimit(daily_limit_krw=Decimal(300), monthly_limit_krw=Decimal(5000)),
            "agent.trade.": GroupLimit(daily_limit_krw=Decimal(150), monthly_limit_krw=Decimal(3000)),
        }
    )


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


# 무료 등급이 "Free of charge"로 확인되고(가격 표, 2026-12-25에 원문으로 봄) 유료 값 표에도 있는 글 모델.
_DEFAULT_FREE_MODELS = (
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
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
    # 무료 등급(Connectors.md 4.8). 모델 표는 값 표와 따로 둔다.
    free_model: str = "gemini-3.5-flash-lite"
    free_models: tuple[str, ...] = _DEFAULT_FREE_MODELS
    # 무료 키가 사실은 결제가 이어진 프로젝트의 것이면 돈이 들 수 있어, 유료였다면 들었을 값의 하루 합을 묶는다.
    free_shadow_daily_limit_krw: Decimal = Decimal("800")
    # 숫자를 모르는 무료 모델의 분(지난 60초)과 하루(태평양 날짜) 호출 수의 한도. 모델마다 따로 센다.
    free_default_requests_per_minute: int = 5
    free_default_requests_per_day: int = 20
    # 부르는 쪽이 주지 않을 때의 생각 수준(S66). 받지 않는 모델에는 보내지 않는다. 빈 글이면 보내지 않는다.
    thinking_level: str | None = "low"
    # 무료의 다시 부르기와 모델 넘기기(Connectors.md 4.8.1).
    free_attempt_timeout_seconds: float = 45.0
    free_total_timeout_seconds: float = 180.0
    # 분 한도면 기다리기를 켠 부르는 쪽이 한 호출에서 기다리는 합의 최대(초, Connectors.md 4.8.1).
    free_minute_wait_seconds: float = 65.0
    free_max_retries: int = 3
    # 무료 모델마다 분과 하루의 호출 수 한도. gemini-3.8-flash의 하루 20은 공급자의 429 원문(quotaValue),
    # gemini-3.5-flash-lite는 AI Studio 화면의 1분 15번, 하루 500번에 여유를 둔 값이다.
    free_model_requests_per_minute: Mapping[str, int] = field(
        default_factory=lambda: types.MappingProxyType({"gemini-3.5-flash-lite": 12})
    )
    free_model_requests_per_day: Mapping[str, int] = field(
        default_factory=lambda: types.MappingProxyType({"gemini-3.5-flash-lite": 450, "gemini-3.8-flash": 20})
    )
    # 무료 모델마다 다시 부르는 최대 횟수. 503과 시간 초과도 공급자의 하루 수에 들어 다시 부르기가 그것을 쓴다.
    free_model_max_retries: Mapping[str, int] = field(
        default_factory=lambda: types.MappingProxyType({"gemini-3.8-flash": 2})
    )
    # caller마다 하루(KST) 부르는 수의 한도. 없는 caller는 수의 한도가 없다(Connectors.md 4.3).
    # 부르는 곳 무리마다의 원화 한도(M5-T3). 앞부분은 '.'로 끝난다.
    caller_group_limits: Mapping[str, GroupLimit] = field(default_factory=_default_group_limits)
    caller_daily_limits: Mapping[str, int] = field(
        default_factory=lambda: types.MappingProxyType(
            # 제안하는 에이전트는 하루에 이만큼만 부른다(EngineAgents.md 10절). 다시 부른 시도도 한 번씩
            # 세므로 하루 제안 6번과 3번에 시도마다 한 번의 다시 부름을 감안해 두 배로 둔다. 수집은 하루 200번이다.
            {"feedback": 6, "agent.collect.read": 200, "agent.model.propose": 12, "agent.trade.propose": 6}
        )
    )

    def __post_init__(self) -> None:
        require_model_name(self.model)
        require_model_name(self.free_model, "free_model")
        if isinstance(self.free_models, str) or not isinstance(self.free_models, (tuple, list)):
            raise TypeError("free_models must be a list of model names")
        free_models = tuple(require_model_name(name, "free_models") for name in self.free_models)
        if self.free_model not in free_models:
            raise ValueError("free_model must be one of free_models")
        object.__setattr__(self, "free_models", free_models)
        shadow = _money(self.free_shadow_daily_limit_krw, "free_shadow_daily_limit_krw", positive=True)
        object.__setattr__(self, "free_shadow_daily_limit_krw", shadow)
        _count(self.free_default_requests_per_minute, "free_default_requests_per_minute", minimum=1)
        _count(self.free_default_requests_per_day, "free_default_requests_per_day", minimum=1)
        if self.thinking_level in (None, ""):
            object.__setattr__(self, "thinking_level", None)
        else:
            try:
                object.__setattr__(self, "thinking_level", ThinkingLevel(self.thinking_level))
            except ValueError:
                raise ValueError(
                    f"thinking_level must be one of {', '.join(level.value for level in ThinkingLevel)} or empty"
                ) from None
        for name in ("free_attempt_timeout_seconds", "free_total_timeout_seconds", "free_minute_wait_seconds"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{name} must be a number of seconds")
            if not 0 < value <= 3600:
                raise ValueError(f"{name} must be more than 0 and at most 3600 seconds")
            object.__setattr__(self, name, float(value))
        _count(self.free_max_retries, "free_max_retries")
        if self.free_max_retries > 10:
            raise ValueError("free_max_retries must be at most 10")
        for name in ("free_model_requests_per_minute", "free_model_requests_per_day"):
            table = getattr(self, name)
            if not isinstance(table, Mapping):
                raise TypeError(f"{name} must be a table of model = count")
            per_model = {}
            for model, limit in table.items():
                require_model_name(model, name)
                per_model[model] = _count(limit, f"{name}.{model}", minimum=1)
            object.__setattr__(self, name, types.MappingProxyType(per_model))
        if not isinstance(self.free_model_max_retries, Mapping):
            raise TypeError("free_model_max_retries must be a table of model = count")
        retries = {}
        for model, count in self.free_model_max_retries.items():
            require_model_name(model, "free_model_max_retries")
            retries[model] = _count(count, f"free_model_max_retries.{model}")
            if retries[model] > 10:
                raise ValueError(f"free_model_max_retries.{model} must be at most 10")
        object.__setattr__(self, "free_model_max_retries", types.MappingProxyType(retries))
        if not isinstance(self.caller_daily_limits, Mapping):
            raise TypeError("caller_daily_limits must be a table of caller = count")
        limits = {}
        for caller, limit in self.caller_daily_limits.items():
            if not isinstance(caller, str) or _CALLER_NAME.fullmatch(caller) is None:
                raise ValueError("caller_daily_limits names must use letters, digits, '.', '-', '_' (up to 64)")
            limits[caller] = _count(limit, f"caller_daily_limits.{caller}", minimum=1)
        object.__setattr__(self, "caller_daily_limits", types.MappingProxyType(limits))
        if not isinstance(self.caller_group_limits, Mapping):
            raise TypeError("caller_group_limits must be a table of prefix = limits")
        groups = {}
        for prefix, limit in self.caller_group_limits.items():
            require_group_prefix(prefix)
            if isinstance(limit, Mapping):
                unknown = set(limit) - {"daily_limit_krw", "monthly_limit_krw", "free_shadow_daily_limit_krw"}
                if unknown:
                    raise ValueError(f"unknown caller group limit: {', '.join(sorted(unknown))}")
                limit = GroupLimit(**limit)
            if not isinstance(limit, GroupLimit):
                raise TypeError(f"caller_group_limits.{prefix} must be a table of limits")
            groups[prefix] = limit
        object.__setattr__(self, "caller_group_limits", types.MappingProxyType(groups))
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
    "free_model",
    "free_models",
    "free_shadow_daily_limit_krw",
    "free_default_requests_per_minute",
    "free_default_requests_per_day",
    "caller_daily_limits",
    "caller_group_limits",
    "free_attempt_timeout_seconds",
    "thinking_level",
    "free_total_timeout_seconds",
    "free_minute_wait_seconds",
    "free_max_retries",
    "free_model_requests_per_minute",
    "free_model_requests_per_day",
    "free_model_max_retries",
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
    if "free_models" in options and isinstance(options["free_models"], list):
        options["free_models"] = tuple(options["free_models"])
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
