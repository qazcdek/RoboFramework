"""모든 실험에 똑같이 쓰는 연구 설정.

@doc: knowledge/semantic/design/Backtest.md#65-researchsettings
"""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from roboframework.allocation import RateCostModel

from .runner import require_run_settings
from .splits import require_length

_FORMAT = "roboframework.research-settings"
# 기준 바구니나 성과의 계산을 바꾸면 올린다. 그래야 앞의 결과와 견주지 않는다.
_FORMAT_VERSION = 2
_RATES = ("buy_fee_rate", "sell_fee_rate", "sell_tax_rate")
_LENGTHS = (
    "gap_days",
    "comparison_days",
    "holding_count",
    "tranche_count",
    "holdout_limit",
    "annualization",
)
_AMOUNTS = ("initial_cash", "skip_threshold")
# 시장 영향을 빼는 회귀는 값이 셋은 있어야 나머지의 크기를 잴 수 있다.
_MIN_COMPARISON_DAYS = 3
# 사용자가 정한 상한이라 설정 파일로 늘릴 수 없다.
_MAX_HOLDOUT_LIMIT = 3


@dataclass(frozen=True, slots=True, kw_only=True)
class ResearchSettings:
    """비용, 간격, 비교 기간처럼 실험이 바꿀 수 없는 값.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """

    cost_model: RateCostModel
    initial_cash: Decimal
    gap_days: int = 210
    comparison_days: int = 252
    holding_count: int = 20
    tranche_count: int = 4
    holdout_limit: int = _MAX_HOLDOUT_LIMIT
    skip_threshold: Decimal = Decimal("0.005")
    annualization: int = 252

    def __post_init__(self) -> None:
        # 비율이 아닌 비용 모델은 파일로 남길 수 없어 어떤 비용이었는지 알 수 없게 된다.
        if type(self.cost_model) is not RateCostModel:
            raise TypeError(
                f"cost_model must be RateCostModel, got {type(self.cost_model).__name__}"
            )
        require_run_settings(
            self.initial_cash, self.cost_model, self.skip_threshold, self.annualization
        )
        for name in _LENGTHS:
            require_length(getattr(self, name), name)
        if self.comparison_days < _MIN_COMPARISON_DAYS:
            raise ValueError(
                f"comparison_days must be at least {_MIN_COMPARISON_DAYS}, "
                f"got {self.comparison_days}"
            )
        if self.holdout_limit > _MAX_HOLDOUT_LIMIT:
            raise ValueError(
                f"holdout_limit must be at most {_MAX_HOLDOUT_LIMIT}, got {self.holdout_limit}"
            )

    @property
    def id(self) -> str:
        """값 전체의 SHA-256. 이 값이 다른 결과는 서로 견주지 않는다."""
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    def to_json(self) -> str:
        """같은 설정이면 늘 같은 JSON 글."""
        return json.dumps(
            {
                "format": _FORMAT,
                "format_version": _FORMAT_VERSION,
                **{name: _plain(getattr(self.cost_model, name)) for name in _RATES},
                **{name: _plain(getattr(self, name)) for name in _AMOUNTS},
                **{name: getattr(self, name) for name in _LENGTHS},
            },
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str) -> "ResearchSettings":
        """JSON 글에서 읽는다. 모르는 키, 빠진 키, 틀린 값이면 ValueError."""
        content = json.loads(text)
        if not isinstance(content, dict):
            raise ValueError("research settings must be a JSON object")
        # 옛 파일이면 빠진 키보다 판이 다르다고 먼저 알린다.
        found = (content.get("format"), content.get("format_version"))
        if found != (_FORMAT, _FORMAT_VERSION) or isinstance(found[1], bool):
            raise ValueError(
                f"research settings must have format {(_FORMAT, _FORMAT_VERSION)}, got {found}"
            )
        names = {"format", "format_version", *_RATES, *_AMOUNTS, *_LENGTHS}
        if content.keys() != names:
            raise ValueError(f"research settings must have exactly the keys {sorted(names)}")
        try:
            return cls(
                cost_model=RateCostModel(**{name: _amount(content[name]) for name in _RATES}),
                **{name: _amount(content[name]) for name in _AMOUNTS},
                **{name: content[name] for name in _LENGTHS},
            )
        except TypeError as error:
            raise ValueError(f"invalid research settings: {error}") from error


def _plain(value: Decimal) -> str:
    """0.0050과 0.005가 같은 글이 되게 끝의 0을 뗀다."""
    text = format(value, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) if value else "0"


def _amount(value: object) -> Decimal:
    # JSON의 실수는 이미 반올림된 값이라 글만 받는다.
    if not isinstance(value, str):
        raise ValueError(f"amounts must be strings, got {value!r}")
    try:
        return Decimal(value)
    except InvalidOperation:
        raise ValueError(f"not a decimal number: {value!r}") from None
