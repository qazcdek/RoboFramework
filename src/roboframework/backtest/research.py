"""모든 실험에 똑같이 쓰는 연구 설정.

@doc: knowledge/semantic/design/Backtest.md#65-researchsettings
"""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from roboframework.allocation import KisCostModel, RateCostModel
from roboframework.features import PartKind, find_part
from roboframework.models import Experiment, TradeCosts

from .fills import FILL_KINDS, OPEN_FILL, FillModel
from .runner import require_run_settings
from .splits import require_length

_FORMAT = "roboframework.research-settings"
# 기준 바구니나 성과의 계산을 바꾸면 올린다. 그래야 앞의 결과와 견주지 않는다.
_FORMAT_VERSION = 3
# 한국투자증권 비용(E830)은 비용의 계산이 달라 판을 올린다. 비율 설정은 3 그대로라 옛 id가 같다.
_KIS_FORMAT_VERSION = 4
_KIS = "kis"
_RATE = "rate"
_RATES = ("buy_fee_rate", "sell_fee_rate", "sell_tax_rate")
_LENGTHS = (
    "gap_days",
    "comparison_days",
    "holding_count",
    "tranche_count",
    "holdout_limit",
    "annualization",
)
_CALIBRATED = "calibrated_architectures"
_AMOUNTS = ("initial_cash", "skip_threshold")
# 체결 모델(E799). open이면 적지 않아 앞의 파일과 글과 id가 같다.
_FILLS = ("fill_model", "fill_seeds")
# 시장 영향을 빼는 회귀는 값이 셋은 있어야 나머지의 크기를 잴 수 있다.
_MIN_COMPARISON_DAYS = 3
# 사용자가 정한 상한이라 설정 파일로 늘릴 수 없다.
_MAX_HOLDOUT_LIMIT = 3


@dataclass(frozen=True, slots=True, kw_only=True)
class ResearchSettings:
    """비용, 간격, 비교 기간처럼 실험이 바꿀 수 없는 값.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """

    cost_model: RateCostModel | KisCostModel
    initial_cash: Decimal
    calibrated_architectures: tuple[str, ...]
    gap_days: int = 210
    comparison_days: int = 252
    holding_count: int = 20
    tranche_count: int = 4
    holdout_limit: int = _MAX_HOLDOUT_LIMIT
    skip_threshold: Decimal = Decimal("0.005")
    annualization: int = 252
    fill_model: str = "open"
    fill_seeds: int = 5

    def __post_init__(self) -> None:
        # 글로 남길 수 없는 비용 모델은 어떤 비용이었는지 알 수 없게 된다.
        if type(self.cost_model) is KisCostModel:
            if self.cost_model != KisCostModel.bankis():
                raise ValueError(
                    "a KisCostModel in research settings must be KisCostModel.bankis() "
                    "with no trade day and no boards"
                )
        elif type(self.cost_model) is not RateCostModel:
            raise TypeError(
                "cost_model must be RateCostModel or KisCostModel, "
                f"got {type(self.cost_model).__name__}"
            )
        require_run_settings(
            self.initial_cash, self.cost_model, self.skip_threshold, self.annualization
        )
        object.__setattr__(self, _CALIBRATED, _sorted_names(self.calibrated_architectures))
        for name in _LENGTHS:
            require_length(getattr(self, name), name)
        if self.comparison_days < _MIN_COMPARISON_DAYS:
            raise ValueError(
                f"comparison_days must be at least {_MIN_COMPARISON_DAYS}, "
                f"got {self.comparison_days}"
            )
        if self.fill_model not in FILL_KINDS:
            raise ValueError(f"fill_model must be one of {FILL_KINDS}, got {self.fill_model!r}")
        require_length(self.fill_seeds, "fill_seeds")
        if self.holdout_limit > _MAX_HOLDOUT_LIMIT:
            raise ValueError(
                f"holdout_limit must be at most {_MAX_HOLDOUT_LIMIT}, got {self.holdout_limit}"
            )

    @property
    def id(self) -> str:
        """값 전체의 SHA-256. 이 값이 다른 결과는 서로 견주지 않는다."""
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    def fills(self) -> tuple[FillModel, ...]:
        """평가에 쓸 체결 모델들. open이면 하나, 아니면 씨앗 0부터 fill_seeds - 1까지."""
        if self.fill_model == "open":
            return (OPEN_FILL,)
        return tuple(FillModel(kind=self.fill_model, seed=seed) for seed in range(self.fill_seeds))

    @property
    def cost_model_kind(self) -> str:
        """비용 모델의 종류: 비율이면 "rate", 한국투자증권이면 "kis"."""
        return _KIS if isinstance(self.cost_model, KisCostModel) else _RATE

    @property
    def trade_costs(self) -> TradeCosts:
        """포트폴리오 전략에 넘길 비용: 사는 수수료율과, 파는 수수료율에 세율을 더한 것."""
        model = self.cost_model
        if isinstance(model, KisCostModel):
            buy, sell = model.trade_rates()
            return TradeCosts(buy=float(buy), sell=float(sell))
        return TradeCosts(
            buy=float(model.buy_fee_rate), sell=float(model.sell_fee_rate + model.sell_tax_rate)
        )

    def require_calibration_choice(self, experiment: Experiment) -> None:
        """예측의 크기를 맞추는지가 구조마다 정한 것과 다르면 ValueError."""
        if not experiment.is_tradable:
            return
        architecture = experiment.architecture.name
        wanted = architecture in self.calibrated_architectures
        if wanted is not (experiment.calibration is not None):
            raise ValueError(
                f"the research settings turn calibration {'on' if wanted else 'off'} for "
                f"{architecture}; change the experiment's calibration to match"
            )

    def to_json(self) -> str:
        """같은 설정이면 늘 같은 JSON 글."""
        if isinstance(self.cost_model, KisCostModel):
            costs: dict[str, object] = {"format_version": _KIS_FORMAT_VERSION, "cost_model": _KIS}
        else:
            costs = {
                "format_version": _FORMAT_VERSION,
                **{name: _plain(getattr(self.cost_model, name)) for name in _RATES},
            }
        return json.dumps(
            {
                "format": _FORMAT,
                **costs,
                **{name: _plain(getattr(self, name)) for name in _AMOUNTS},
                **{name: getattr(self, name) for name in _LENGTHS},
                _CALIBRATED: list(self.calibrated_architectures),
                **(
                    {}
                    if self.fill_model == "open"
                    else {"fill_model": self.fill_model, "fill_seeds": self.fill_seeds}
                ),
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
        versions = ((_FORMAT, _FORMAT_VERSION), (_FORMAT, _KIS_FORMAT_VERSION))
        if found not in versions or isinstance(found[1], bool):
            raise ValueError(f"research settings must have format one of {versions}, got {found}")
        # 판 3은 비율, 판 4는 한국투자증권 비용만 적는다. 같은 설정의 글이 둘이 되지 않게.
        is_kis = found[1] == _KIS_FORMAT_VERSION
        costs = ("cost_model",) if is_kis else _RATES
        if is_kis and content.get("cost_model") != _KIS:
            raise ValueError(f'format_version {_KIS_FORMAT_VERSION} needs "cost_model": "{_KIS}"')
        names = {"format", "format_version", *costs, *_AMOUNTS, *_LENGTHS, _CALIBRATED}
        if not names <= content.keys() <= names | set(_FILLS):
            raise ValueError(
                f"research settings must have exactly the keys {sorted(names)}, and may have {list(_FILLS)}"
            )
        # open인데 씨앗 수를 적으면 같은 설정의 글이 둘이 된다.
        if content.get("fill_model", "open") == "open" and "fill_seeds" in content:
            raise ValueError("fill_seeds is only for a fill_model other than open")
        fills = {name: content[name] for name in _FILLS if name in content}
        try:
            return cls(
                cost_model=KisCostModel.bankis()
                if is_kis
                else RateCostModel(**{name: _amount(content[name]) for name in _RATES}),
                **{name: _amount(content[name]) for name in _AMOUNTS},
                **{name: content[name] for name in _LENGTHS},
                calibrated_architectures=content[_CALIBRATED],
                **fills,
            )
        except TypeError as error:
            raise ValueError(f"invalid research settings: {error}") from error


def _sorted_names(names: object) -> tuple[str, ...]:
    if not isinstance(names, tuple | list) or not all(isinstance(name, str) for name in names):
        raise TypeError(f"{_CALIBRATED} must be a list of names, got {names!r}")
    if len(set(names)) != len(names):
        raise ValueError(f"{_CALIBRATED} must not repeat, got {list(names)}")
    for name in names:
        # 이름을 잘못 적으면 그 구조가 조용히 꺼진 채로 돈다.
        find_part(PartKind.ARCHITECTURE, name)
    return tuple(sorted(names))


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
