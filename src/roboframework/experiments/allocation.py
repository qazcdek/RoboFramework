"""운용 설정 파일, 운용 시도의 이름, 운용 시도의 결과와 깎은 평균.

@doc: knowledge/semantic/design/Experiments.md#55-운용-시도
"""

import hashlib
import json
import math
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Any

from roboframework.backtest import (
    TRAINING_BASELINES,
    AccountLine,
    AllocationResult,
    BacktestResult,
    DailyMarketData,
    FillModel,
    HoldoutSplit,
    PerformanceMetrics,
    compute_metrics,
    estimate_rewards,
    measure_spread,
)
from roboframework.models import (
    PORTFOLIO_RULES_VERSION,
    AllocationRule,
    EqualWeightRule,
    GrpoSettings,
    InverseVolatilityRule,
)

from .exploration import EnteringRule, Exploration
from .portfolio_choice import (
    PortfolioChoice,
    require_rules_version,
    rules_version_of,
    with_rules_version,
)

SETTING_FORMAT = "roboframework.allocation-setting"
TRIAL_FORMAT = "roboframework.allocation-trial"
RESEARCH_TRIAL_FORMAT = "roboframework.research-allocation-trial"
_FORMAT_VERSION = 1
_KEYS = {
    "format",
    "format_version",
    "rule",
    "values",
    "portfolios",
    "rebalance_days",
    "settings_days",
    "risk_aversion",
    "seed",
}
_ID = re.compile(r"[0-9a-f]{64}")
# 규칙의 이름과, 규칙마다 받는 설정값의 기본값. grpo는 학습해야 규칙이 되므로 클래스가 없다.
_GRPO_DEFAULTS = {
    "group_size": "16",
    "clip": "0.2",
    "kl": "0.02",
    "entropy": "0.01",
    "steps": "4",
    "learning_rate": "0.0003",
    "hidden": "32",
    "rounds": "50",
    "choose_settings": "false",
    "episode_days": "120",
    "validation_days": "60",
    "validation_starts": "5",
    "patience": "10",
    "folds": "3",
}
_RULES: dict[str, tuple[type[AllocationRule] | None, dict[str, str]]] = {
    "equal_weight": (EqualWeightRule, {"cash_share": "0"}),
    "inverse_volatility": (InverseVolatilityRule, {"cash_share": "0"}),
    "grpo": (None, _GRPO_DEFAULTS),
}
# grpo의 장기 보상과 학습 자료 늘리기(I74). 기본값과 같으면 values에 적지 않아 옛 설정의 id가 그대로다.
_LONG_DEFAULTS = {
    "reward_days": "0",
    "discount": "1",
    "baseline": "B0",
    "premium_per_day": "0.0002",
    "cash_low": "0",
    "cash_high": "0",
    "reward_scale": "1",
    "advantage": "group_std",
    "state_version": "1",
    "equity_low": "0",
    "equity_high": "0",
}
# 글로 적는 장기 보상 값과 받는 값. models의 AdvantageMode와 같은 이름이다.
_WORD_VALUES = {
    "baseline": TRAINING_BASELINES,
    "advantage": ("group_std", "group_mean", "leave_one_out"),
}
# 학습 고리와 워크포워드 시험의 수(E796). 모두 1 이상의 정수다.
_COUNTS = ("rounds", "episode_days", "validation_days", "validation_starts", "patience", "folds")

# policy_id를 셈하는 방법의 판. 방법을 바꾸면 끝의 수를 올린다. 그러면 모든 ID가 바뀐다.
_POLICY_ID_FORMAT = "roboframework.policy-setting-id/1"


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationSetting:
    """운용 설정 하나: 규칙과 그 설정값, 함께 굴릴 포트폴리오들, 주기와 보상의 γ, 씨앗.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """

    rule: str
    portfolios: Mapping[str, PortfolioChoice]
    values: Mapping[str, str] = MappingProxyType({})
    rebalance_days: int = 5
    settings_days: int = 20
    risk_aversion: float = 2.0
    seed: int | None = None
    # 탐색 자리(5.8). 없으면 파일과 ID가 이 칸이 생기기 전과 같다.
    exploration: Exploration | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.rule, str) or self.rule not in _RULES:
            raise ValueError(f"rule must be one of {sorted(_RULES)}, got {self.rule!r}")
        if not isinstance(self.values, Mapping):
            raise ValueError(f"values must be a mapping, got {type(self.values).__name__}")
        defaults = _RULES[self.rule][1]
        optional = _LONG_DEFAULTS if self.rule == "grpo" else {}
        unknown = set(self.values) - set(defaults) - set(optional)
        if unknown:
            raise ValueError(f"{self.rule} takes no values {sorted(unknown)}")
        values = {
            name: _flag_text(self.values.get(name, default), name)
            if name == "choose_settings"
            else _decimal_text(self.values.get(name, default), name)
            for name, default in defaults.items()
        }
        for name, default in optional.items():
            if name not in self.values:
                continue
            given = self.values[name]
            if name in _WORD_VALUES:
                if given not in _WORD_VALUES[name]:
                    raise ValueError(f"{name} must be one of {_WORD_VALUES[name]}, got {given!r}")
                text, normal = str(given), default
            else:
                text, normal = _decimal_text(given, name), _decimal_text(default, name)
            if text != normal:
                values[name] = text
        object.__setattr__(self, "values", MappingProxyType(dict(sorted(values.items()))))
        if not isinstance(self.portfolios, Mapping) or not self.portfolios:
            raise ValueError("portfolios must be a non-empty mapping")
        for name, choice in self.portfolios.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"portfolio names must be non-empty str, got {name!r}")
            if not isinstance(choice, PortfolioChoice):
                raise ValueError(f"portfolio {name} must be PortfolioChoice, got {type(choice).__name__}")
        object.__setattr__(self, "portfolios", MappingProxyType(dict(sorted(self.portfolios.items()))))
        for name in ("rebalance_days", "settings_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        aversion = self.risk_aversion
        if isinstance(aversion, bool) or not isinstance(aversion, int | float) or not math.isfinite(aversion):
            raise ValueError(f"risk_aversion must be a finite number, got {aversion!r}")
        if aversion < 0:
            raise ValueError(f"risk_aversion must not be negative, got {aversion}")
        object.__setattr__(self, "risk_aversion", float(aversion))
        if self.seed is not None and (isinstance(self.seed, bool) or not isinstance(self.seed, int)):
            raise ValueError(f"seed must be an integer or null, got {self.seed!r}")
        if self.exploration is not None:
            if not isinstance(self.exploration, Exploration):
                raise ValueError(f"exploration must be Exploration, got {type(self.exploration).__name__}")
            self.exploration.check(self.portfolios)
        # 틀린 값은 시도로 적기 전에 알린다.
        if self.rule == "grpo":
            self.grpo_settings()
            self.training_counts()
            self.long_reward()
        else:
            self.build_rule()

    @property
    def id(self) -> str:
        """씨앗을 뺀 내용으로 계산한 64자 16진수."""
        content = self.to_document()
        del content["seed"]
        return _digest(content)

    @property
    def policy_id(self) -> str:
        """포트폴리오의 이름과 차례, 값을 적은 법, 쓰이지 않는 값, 씨앗, 탐색 자리의 줄을 뺀 내용으로 계산한 64자 16진수.

        @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
        """
        values = dict(self.values)
        if values.get("baseline") != "B3":
            # B3의 μ̂라 다른 기준값에서는 쓰이지 않는다.
            values.pop("premium_per_day", None)
        content = {
            "format": _POLICY_ID_FORMAT,
            "rule": self.rule,
            "values": values,
            "portfolios": sorted((choice.resolved() for choice in self.portfolios.values()), key=_canonical),
            "rebalance_days": self.rebalance_days,
            "settings_days": self.settings_days,
            "risk_aversion": self.risk_aversion,
        }
        return _digest(content)

    def build_rule(
        self, trading_days: Sequence[date] | None = None, today: Callable[[], date] | None = None
    ) -> AllocationRule:
        """설정값을 넣어 단순한 규칙을 만든다. grpo는 학습해야 하므로 ValueError.

        거래일과 오늘을 알리는 함수를 주면, 시험 중인 후보가 있을 때 탐색 자리의 규칙으로 감싼다.
        """
        kind = _RULES[self.rule][0]
        if kind is None:
            raise ValueError(f"{self.rule} is trained, not built")
        try:
            rule = kind(cash_share=Decimal(self.values["cash_share"]))
        except (TypeError, ValueError) as error:
            raise ValueError(f"{self.rule}: {error}") from error
        if trading_days is None or today is None:
            return rule
        return self.wrap_rule(rule, trading_days, today)

    @property
    def trial(self) -> str | None:
        """시험 중인 후보의 이름. 없으면 None."""
        return None if self.exploration is None else self.exploration.trial

    @property
    def run_portfolios(self) -> Mapping[str, PortfolioChoice]:
        """함께 굴릴 포트폴리오. 시험 중이면 후보 때문에 나간 것도 든다(들어오기 앞의 날에 쓴다)."""
        found = self.exploration
        if found is None or found.left is None or found.left_portfolio is None:
            return self.portfolios
        return MappingProxyType(dict(sorted({**self.portfolios, found.left: found.left_portfolio}.items())))

    def choices(self) -> dict[str, dict[str, object]]:
        """포트폴리오마다 전략과 모든 값, 2층 확인을 거쳐 들어왔으면 그 후보 ID(처음부터 있던 것은 None).

        @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
        """
        lines = {} if self.exploration is None else self.exploration.lines
        return {
            name: {**choice.resolved(), "candidate_id": lines[name].review_id if name in lines else None}
            for name, choice in self.portfolios.items()
        }

    def without_trial(self) -> "AllocationSetting":
        """뺀 쪽: 후보가 들어오기 바로 앞의 운용 설정. 시험 중이 아니면 이 설정 그대로다."""
        found = self.exploration
        if found is None or found.trial is None:
            return self
        lines = {name: line for name, line in found.lines.items() if name != found.trial}
        return replace(
            self,
            portfolios={name: item for name, item in self.run_portfolios.items() if name != found.trial},
            exploration=Exploration(lines=lines) if lines else None,
        )

    def wrap_rule(
        self, rule: AllocationRule, trading_days: Sequence[date], today: Callable[[], date]
    ) -> AllocationRule:
        """시험 중인 후보가 있으면 탐색 자리의 규칙으로 감싼다. 없으면 받은 규칙 그대로다."""
        if self.exploration is None or self.exploration.trial is None:
            return rule
        return EnteringRule(rule, self.exploration, tuple(self.portfolios), trading_days, today)

    def grpo_settings(self) -> GrpoSettings:
        """grpo의 값으로 만든 models의 GrpoSettings. grpo가 아니거나 값이 틀리면 ValueError."""
        if self.rule != "grpo":
            raise ValueError(f"{self.rule} has no GRPO settings")
        values = self.values
        try:
            low, high = (_integer(values.get(name, "0"), name) for name in ("equity_low", "equity_high"))
            return GrpoSettings(
                group_size=_integer(values["group_size"], "group_size"),
                clip=float(values["clip"]),
                kl=float(values["kl"]),
                entropy=float(values["entropy"]),
                steps=_integer(values["steps"], "steps"),
                learning_rate=float(values["learning_rate"]),
                hidden=_integer(values["hidden"], "hidden"),
                choose_settings=values["choose_settings"] == "true",
                advantage=values.get("advantage", _LONG_DEFAULTS["advantage"]),
                state_version=_integer(values.get("state_version", _LONG_DEFAULTS["state_version"]), "state_version"),
                # 하나만 준 것과 순서가 틀린 것은 GrpoSettings가 거부한다.
                starting_equity=None if low == high == 0 else (low, high),
            )
        except (TypeError, ValueError) as error:
            raise ValueError(f"grpo: {error}") from error

    @property
    def rounds(self) -> int:
        """grpo의 바퀴 수의 상한. grpo가 아니면 ValueError."""
        return self.training_counts()["rounds"]

    def training_counts(self) -> dict[str, int]:
        """grpo의 rounds, episode_days, validation_days, validation_starts, patience, folds.

        grpo가 아니거나 1 이상의 정수가 아니면 ValueError.
        """
        if self.rule != "grpo":
            raise ValueError(f"{self.rule} is not trained")
        found = {name: _integer(self.values[name], name) for name in _COUNTS}
        for name, value in found.items():
            if value < 1:
                raise ValueError(f"{name} must be at least 1, got {value}")
        return found

    def long_reward(self) -> dict[str, Any]:
        """grpo의 장기 보상과 학습 자료 늘리기: reward_scale, reward_days(0이면 None), discount, baseline,
        premium_per_day, cash_range(없으면 None). advantage, state_version, equity_low, equity_high는 grpo_settings()가
        넘긴다. grpo가 아니거나 값이 틀리면 ValueError.

        @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
        """
        if self.rule != "grpo":
            raise ValueError(f"{self.rule} is not trained")
        values = {**_LONG_DEFAULTS, **{name: self.values[name] for name in _LONG_DEFAULTS if name in self.values}}
        days = _integer(values["reward_days"], "reward_days")
        if days < 0:
            raise ValueError(f"reward_days must not be negative, got {days}")
        discount = float(values["discount"])
        if not 0 < discount <= 1:
            raise ValueError(f"discount must be in (0, 1], got {values['discount']}")
        low, high = Decimal(values["cash_low"]), Decimal(values["cash_high"])
        if (low == 0) != (high == 0) or (low != 0 and not 0 < low <= high):
            raise ValueError(f"cash_low and cash_high must both be 0 or 0 < low <= high, got {low}, {high}")
        if low != 0 and self.grpo_settings().starting_equity is not None:
            raise ValueError("cash_low and equity_low both draw the starting cash; give one of the two ranges")
        scale = float(values["reward_scale"])
        if not scale > 0:
            raise ValueError(f"reward_scale must be positive, got {values['reward_scale']}")
        return {
            "reward_scale": scale,
            "reward_days": days or None,
            "discount": discount,
            "baseline": values["baseline"],
            "premium_per_day": float(values["premium_per_day"]),
            "cash_range": None if low == 0 else (low, high),
        }

    def to_document(self) -> dict[str, object]:
        """운용 설정 파일의 JSON 값."""
        document: dict[str, object] = {
            "format": SETTING_FORMAT,
            "format_version": _FORMAT_VERSION,
            "rule": self.rule,
            "values": dict(self.values),
            "portfolios": {name: choice.to_document() for name, choice in self.portfolios.items()},
            "rebalance_days": self.rebalance_days,
            "settings_days": self.settings_days,
            "risk_aversion": self.risk_aversion,
            "seed": self.seed,
        }
        if self.exploration is not None:
            document["exploration"] = self.exploration.to_document()
        return document

    @classmethod
    def from_document(cls, document: object) -> "AllocationSetting":
        """JSON 값에서 만든다. 모르는 키나 빠진 키, 틀린 판이면 ValueError."""
        if not isinstance(document, Mapping):
            raise ValueError(f"an allocation setting must be an object, got {type(document).__name__}")
        if set(document) - {"exploration"} != _KEYS:
            raise ValueError(f"an allocation setting must have keys {sorted(_KEYS)}, got {sorted(document)}")
        if (document["format"], document["format_version"]) != (SETTING_FORMAT, _FORMAT_VERSION):
            raise ValueError(
                f"unknown format {document['format']!r} version {document['format_version']!r}"
            )
        portfolios = document["portfolios"]
        if not isinstance(portfolios, Mapping):
            raise ValueError(f"portfolios must be an object, got {type(portfolios).__name__}")
        return cls(
            rule=document["rule"],
            values=document["values"],
            portfolios={name: PortfolioChoice.from_document(value) for name, value in portfolios.items()},
            rebalance_days=document["rebalance_days"],
            settings_days=document["settings_days"],
            risk_aversion=document["risk_aversion"],
            seed=document["seed"],
            exploration=Exploration.from_document(document["exploration"]) if "exploration" in document else None,
        )


def read_setting(path: str | os.PathLike[str]) -> AllocationSetting:
    """운용 설정 파일을 읽는다. 내용이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not JSON: {error}") from error
    return AllocationSetting.from_document(document)


# 첫 분기의 숨긴 표를 낸 쪽의 이름. 이 이름의 시도만 ID에 낸 쪽이 든다.
# @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
TABLE_PROPOSER = "table"


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationTrial:
    """운용 시도 하나: 예측을 빌려 온 시도와 그 실험 ID, 운용 설정.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """

    number: int
    experiment_id: str
    setting: AllocationSetting
    rules_version: int = PORTFOLIO_RULES_VERSION
    is_table: bool = False
    research_evidence: str | None = None

    def __post_init__(self) -> None:
        require_rules_version(self.rules_version)
        if isinstance(self.number, bool) or not isinstance(self.number, int):
            raise TypeError(f"number must be int, got {type(self.number).__name__}")
        if not (isinstance(self.experiment_id, str) and _ID.fullmatch(self.experiment_id)):
            raise ValueError(f"experiment_id must be 64 hex digits, got {self.experiment_id!r}")
        if not isinstance(self.setting, AllocationSetting):
            raise TypeError(f"setting must be AllocationSetting, got {type(self.setting).__name__}")
        if self.research_evidence is not None:
            if not isinstance(self.research_evidence, str) or not _ID.fullmatch(self.research_evidence):
                raise ValueError("research evidence must be a SHA-256 digest")
            if self.is_table or self.setting.rule != "grpo":
                raise ValueError("open research evidence belongs to a research GRPO attempt")

    @property
    def id(self) -> str:
        """예측의 실험 ID, 설정의 ID, 규칙의 판으로 계산한 64자 16진수. 시도 번호와 씨앗은 보지 않는다.

        숨긴 표의 시도(is_table)면 낸 쪽도 넣어, 같은 설정의 다른 시도와 서로 찾아지지 않게 한다.
        """
        content = {"format": self._format(), "predictions": self.experiment_id, "setting": self.setting.id}
        return _digest(with_rules_version(content | self._source(), self.rules_version))

    def _format(self) -> str:
        return TRIAL_FORMAT if self.research_evidence is None else RESEARCH_TRIAL_FORMAT

    def _source(self) -> dict[str, str]:
        if self.research_evidence is not None:
            return {"gate1_evidence": self.research_evidence}
        return {"proposed_by": TABLE_PROPOSER} if self.is_table else {}

    def to_document(self) -> dict[str, object]:
        """운용 시도 기록에 실험 대신 적을 값."""
        return {
            "format": self._format(),
            "format_version": _FORMAT_VERSION,
            "predictions": {"number": self.number, "experiment_id": self.experiment_id},
            "setting": self.setting.to_document(),
            "rules_version": self.rules_version,
            **self._source(),
        }


def is_allocation_document(document: Mapping[str, object]) -> bool:
    """시도 기록의 실험 칸이 운용 시도이면 참.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    return document.get("format") == TRIAL_FORMAT


def is_research_allocation_document(document: object) -> bool:
    """열린 연구에만 쓸 운용 시도이면 참.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    return isinstance(document, Mapping) and document.get("format") == RESEARCH_TRIAL_FORMAT


def summarize_allocation(
    result: AllocationResult,
    *,
    split: HoldoutSplit,
    rule: str,
    block_days: int,
    since: date | None = None,
    annualization: int = 252,
) -> dict[str, object]:
    """운용 시도의 결과. 순위에 서지 않으므로 comparison과 whole은 비운다.

    since를 주면 그날부터의 계좌의 줄과 결정, 성과 지표만 쓴다(GRPO의 평가 구간).

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    lines = tuple(line for line in result.lines if since is None or line.day >= since)
    if not lines:
        raise ValueError(f"no account lines from {since}")
    decisions = [item for item in result.decisions if since is None or item.day >= since]
    rewards = estimate_rewards(lines, block_days=block_days)
    last = lines[-1]
    market = decisions[-1].inputs.market if decisions else None
    account = result.account.metrics if since is None else _metrics_since(result.account, since, annualization)
    portfolios = {
        name: backtest.metrics if since is None else _metrics_since(backtest, since, annualization)
        for name, backtest in result.portfolios.items()
    }
    return {
        "split": {
            name: value.isoformat() if hasattr(value, "isoformat") else value
            for name, value in asdict(split).items()
        },
        "comparison": None,
        "whole": None,
        "folds": [],
        "allocation": {
            "rule": rule,
            "start": lines[0].day.isoformat(),
            "end": last.day.isoformat(),
            "day_count": len(lines),
            "decision_count": len(decisions),
            "reward": rewards["reward"],
            "net_return": rewards["net_return"],
            "metrics": asdict(account),
            "cost": str(sum((line.cost for line in lines), Decimal(0))),
            "cost_before_netting": str(sum((line.cost_before_netting for line in lines), Decimal(0))),
            "saved_cost": str(sum((line.saved_cost for line in lines), Decimal(0))),
            "weights": {name: str(value) for name, value in last.weights.items()},
            "cash_weight": str(last.cash_weight),
            "market": None if market is None else asdict(market),
            "portfolios": {name: {"metrics": asdict(metrics)} for name, metrics in portfolios.items()},
        },
    }


def add_fill_spread(
    allocation: dict[str, object],
    fills: Sequence[FillModel],
    line_sets: Sequence[Sequence[AccountLine]],
    *,
    block_days: int,
) -> None:
    """체결 씨앗마다의 계좌의 줄로 allocation에 fills를 더하고, reward와 net_return의 mean을 씨앗의 평균으로 바꾼다.

    error와 나머지 값은 첫 씨앗의 것 그대로다. 씨앗이 하나(시가)면 fills는 null이다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    found = [estimate_rewards(lines, block_days=block_days) for lines in line_sets]
    spread = measure_spread(
        fills, {name: [item[name]["mean"] for item in found] for name in ("reward", "net_return")}
    )
    allocation["fills"] = None if spread is None else spread.to_document()
    if spread is None:
        return
    for name in ("reward", "net_return"):
        allocation[name] = {**allocation[name], "mean": spread.values[name].mean}  # type: ignore[dict-item]


def measure_index_excess(
    line_sets: Sequence[Sequence[AccountLine]], data: DailyMarketData, *, block_days: int
) -> dict[str, float | None]:
    """계좌의 날마다 수익률에서 지수의 그날 수익률을 뺀 것의 평균과 묶음 오차. 체결 씨앗마다의 줄은 날마다 평균한다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    days = data.trading_days()
    before = dict(zip(days[1:], days, strict=False))
    lines = []
    for row in zip(*line_sets, strict=True):
        day = row[0].day
        index = float(data.index_close(day) / data.index_close(before[day]) - 1) if day in before else 0.0
        own = math.fsum(line.daily_return for line in row) / len(row)
        lines.append(replace(row[0], reward=own - index))
    return estimate_rewards(lines, block_days=block_days)["reward"]


def _metrics_since(backtest: BacktestResult, since: date, annualization: int) -> PerformanceMetrics:
    """since부터의 날만으로 잰 성과 지표. 그 전날의 총자산과 지수를 처음 값으로 쓴다."""
    records = backtest.records
    first = next(number for number, record in enumerate(records) if record.day >= since)
    before = records[first - 1] if first > 0 else None
    return compute_metrics(
        records[first:],
        initial_equity=backtest.initial_equity if before is None else before.equity,
        initial_index=backtest.initial_index if before is None else before.index_value,
        annualization=annualization,
    )


def line_document(line: AccountLine) -> dict[str, object]:
    """계좌의 하루를 lines.jsonl에 적을 값. 금액과 비중은 Decimal의 문자열이다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    return {
        "day": line.day.isoformat(),
        "equity": str(line.equity),
        "daily_return": line.daily_return,
        "risk_free": line.risk_free,
        "reward": line.reward,
        "cost": str(line.cost),
        "cost_before_netting": str(line.cost_before_netting),
        "saved_cost": str(line.saved_cost),
        "weights": {name: str(value) for name, value in line.weights.items()},
        "cash_weight": str(line.cash_weight),
        "decided": line.decided,
    }


def deflate(mean: float | None, error: float | None, count: int) -> float | None:
    """운용 시도 수 count로 깎은 평균: max(0, 평균 − 오차 × √(2 ln count)). 평균이 0 이하면 그대로다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    if mean is None:
        return None
    if mean <= 0:
        return mean
    if error is None:
        return None
    return max(0.0, mean - error * math.sqrt(2 * math.log(max(count, 1))))


def excess_t(mean: object, error: object) -> float | None:
    """기준과의 날마다 차이의 t값: 평균 ÷ 묶음 오차. 값이 없거나 오차가 0이면 None.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    if any(isinstance(value, bool) or not isinstance(value, int | float) for value in (mean, error)) or not error:
        return None
    return mean / error  # type: ignore[operator]


def view_allocation(attempt: object, count: int) -> dict[str, object]:
    """운용 시도 하나를 지금의 운용 시도 수로 깎은 평균과 함께 보이는 값.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    document = attempt.experiment
    found = None if attempt.result is None else attempt.result["allocation"]
    view: dict[str, object] = {
        "number": attempt.number,
        "status": attempt.status.value,
        "rule": document["setting"]["rule"],
        "rules_version": rules_version_of(document),
        "experiment_id": document["predictions"]["experiment_id"],
    }
    for name in ("reward", "net_return"):
        values = None if found is None else found[name]
        view[name] = None if values is None else {
            **values,
            "deflated": deflate(values["mean"], values["error"], count),
        }
    return view


def _decimal_text(value: object, name: str) -> str:
    """소수의 문자열을 정규형으로. 0.10과 0.1은 같은 글이 된다."""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a decimal string, got {type(value).__name__}")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"{name} must be a decimal string, got {value!r}") from error
    if not number.is_finite():
        raise ValueError(f"{name} must be finite, got {value!r}")
    return format(number.normalize(), "f")


def _flag_text(value: object, name: str) -> str:
    """참·거짓의 글. "true"나 "false"가 아니면 ValueError."""
    if value not in ("true", "false"):
        raise ValueError(f"{name} must be \"true\" or \"false\", got {value!r}")
    return str(value)


def _integer(text: str, name: str) -> int:
    """정수인 소수의 글을 정수로. 정수가 아니면 ValueError."""
    number = Decimal(text)
    if number != number.to_integral_value():
        raise ValueError(f"{name} must be an integer, got {text!r}")
    return int(number)


def _canonical(content: Mapping[str, object]) -> str:
    return json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(content: Mapping[str, object]) -> str:
    return hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()
