"""운용 설정에 시험 중인 새 후보를 적는 모양과, 후보가 들어온 날부터만 돈을 맡기는 운용 규칙.

@doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationRule,
    ExplorationSlotRule,
    TrialPortfolio,
)

from .portfolio_choice import PortfolioChoice

# 운용 설정에 두는 포트폴리오의 한도(Portfolio.md 12.8, 건너뛰기 기준 0.5%에서).
# @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
MAX_PORTFOLIOS = 4
# 2층의 잠근 시험과 비용 견딤을 아직 지나지 않은 후보의 표시.
# @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
BEFORE_LOCKED_TEST = "관문 4·5 전"
# 확인한 예측과 지금 운용이 쓰는 예측이 다른데, 새 예측의 다시 보기를 아직 지나지 않은 후보의 표시.
# @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
PREDICTIONS_CHANGED = "예측 바뀜"
_ID = re.compile(r"[0-9a-f]{64}")
_LINE_KEYS = {"passed_on", "chosen_on", "entered_on", "review", "trial_count", "provisional"}


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioLine:
    """합격한 후보의 줄에 더하는 값(Portfolio.md 12.8). 들어오기 앞이면 entered_on이 None이다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    passed_on: date
    chosen_on: date
    review_id: str
    review_version: int
    trial_count: int
    provisional: str | None = None
    entered_on: date | None = None

    def __post_init__(self) -> None:
        for name in ("passed_on", "chosen_on", "entered_on"):
            value = getattr(self, name)
            if value is None and name == "entered_on":
                continue
            if type(value) is not date:
                raise ValueError(f"{name} must be a date, got {value!r}")
        if self.chosen_on > self.passed_on:
            raise ValueError(f"chosen_on {self.chosen_on} is after passed_on {self.passed_on}")
        if self.entered_on is not None and self.entered_on < self.passed_on:
            raise ValueError(f"entered_on {self.entered_on} is before passed_on {self.passed_on}")
        if not (isinstance(self.review_id, str) and _ID.fullmatch(self.review_id)):
            raise ValueError(f"review id must be 64 hex digits, got {self.review_id!r}")
        for name, least in (("review_version", 1), ("trial_count", 0)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < least:
                raise ValueError(f"{name} must be an integer of at least {least}, got {value!r}")
        if self.provisional is not None and not (
            isinstance(self.provisional, str) and self.provisional.strip()
        ):
            raise ValueError(f"provisional must be a non-empty str or null, got {self.provisional!r}")

    @property
    def is_before_locked_test(self) -> bool:
        """관문 4·5를 아직 지나지 않아, 사람이 알고 받아들여야 들어올 수 있으면 참."""
        return self.provisional is not None and BEFORE_LOCKED_TEST in self.provisional.split(", ")

    def marked(self, mark: str, present: bool) -> "PortfolioLine":
        """provisional에 mark를 두거나 뺀 줄. 다른 표시는 그대로다."""
        marks = [] if self.provisional is None else self.provisional.split(", ")
        if present is (mark in marks):
            return self
        marks = [*marks, mark] if present else [item for item in marks if item != mark]
        return replace(self, provisional=", ".join(marks) or None)

    def to_document(self) -> dict[str, object]:
        """운용 설정과 기다리는 줄에 적는 JSON 값."""
        return {
            "passed_on": self.passed_on.isoformat(),
            "chosen_on": self.chosen_on.isoformat(),
            "entered_on": None if self.entered_on is None else self.entered_on.isoformat(),
            "review": {"id": self.review_id, "version": self.review_version},
            "trial_count": self.trial_count,
            "provisional": self.provisional,
        }

    @classmethod
    def from_document(cls, document: object) -> "PortfolioLine":
        """JSON 값에서 만든다. 모르는 키나 빠진 키면 ValueError."""
        if not isinstance(document, Mapping) or set(document) != _LINE_KEYS:
            raise ValueError(f"a portfolio line must have keys {sorted(_LINE_KEYS)}, got {document!r}")
        review = document["review"]
        if not isinstance(review, Mapping) or set(review) != {"id", "version"}:
            raise ValueError(f"review must have keys ['id', 'version'], got {review!r}")
        entered = document["entered_on"]
        return cls(
            passed_on=read_day(document["passed_on"], "passed_on"),
            chosen_on=read_day(document["chosen_on"], "chosen_on"),
            entered_on=None if entered is None else read_day(entered, "entered_on"),
            review_id=review["id"],
            review_version=review["version"],
            trial_count=document["trial_count"],
            provisional=document["provisional"],
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Exploration:
    """운용 설정의 탐색 자리: 새로 들어온 포트폴리오의 줄, 시험 중인 후보, 그 후보 때문에 나간 포트폴리오.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    lines: Mapping[str, PortfolioLine]
    trial: str | None = None
    left: str | None = None
    left_portfolio: PortfolioChoice | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.lines, Mapping) or not self.lines:
            raise ValueError("exploration must have at least one line")
        for name, line in self.lines.items():
            if not isinstance(name, str) or not isinstance(line, PortfolioLine):
                raise ValueError(f"line {name!r} must be a PortfolioLine")
        object.__setattr__(self, "lines", MappingProxyType(dict(sorted(self.lines.items()))))
        if (self.left is None) != (self.left_portfolio is None):
            raise ValueError("left and left_portfolio must be given together")
        if self.trial is None:
            if self.left is not None:
                raise ValueError("a portfolio leaves only while a candidate is tested")
        elif self.trial not in self.lines or self.lines[self.trial].entered_on is None:
            raise ValueError(f"the tested candidate {self.trial!r} needs a line with entered_on")

    @property
    def entered_on(self) -> date | None:
        """시험 중인 후보가 들어온 날. 없으면 None."""
        return None if self.trial is None else self.lines[self.trial].entered_on

    def check(self, portfolios: Mapping[str, PortfolioChoice]) -> None:
        """운용 설정의 포트폴리오와 맞는지 본다. 아니면 ValueError."""
        unknown = set(self.lines) - set(portfolios) - {self.left}
        if unknown:
            raise ValueError(f"exploration has lines for unknown portfolios {sorted(unknown)}")
        if self.left in portfolios:
            raise ValueError(f"{self.left} left but is still in the portfolios")
        if self.trial is not None:
            if self.trial not in portfolios:
                raise ValueError(f"the tested candidate {self.trial} is not in the portfolios")
            if len(portfolios) < 2:
                raise ValueError("a candidate cannot be tested alone")
        if len(portfolios) > MAX_PORTFOLIOS:
            raise ValueError(f"at most {MAX_PORTFOLIOS} portfolios, got {len(portfolios)}")

    def to_document(self) -> dict[str, object]:
        """운용 설정의 `exploration` 칸의 JSON 값."""
        return {
            "lines": {name: line.to_document() for name, line in self.lines.items()},
            "trial": self.trial,
            "left": None
            if self.left is None or self.left_portfolio is None
            else {"name": self.left, "portfolio": self.left_portfolio.to_document()},
        }

    @classmethod
    def from_document(cls, document: object) -> "Exploration":
        """JSON 값에서 만든다. 모르는 키나 빠진 키면 ValueError."""
        if not isinstance(document, Mapping) or set(document) != {"lines", "trial", "left"}:
            raise ValueError("exploration must have keys ['left', 'lines', 'trial']")
        lines, left = document["lines"], document["left"]
        if not isinstance(lines, Mapping):
            raise ValueError(f"lines must be an object, got {type(lines).__name__}")
        if left is not None and (not isinstance(left, Mapping) or set(left) != {"name", "portfolio"}):
            raise ValueError("left must have keys ['name', 'portfolio']")
        return cls(
            lines={name: PortfolioLine.from_document(line) for name, line in lines.items()},
            trial=document["trial"],
            left=None if left is None else left["name"],
            left_portfolio=None if left is None else PortfolioChoice.from_document(left["portfolio"]),
        )


class EnteringRule(AllocationRule):
    """시험 중인 후보가 들어온 날부터만 후보에게 맡기는 규칙. 그 앞은 뺀 쪽의 포트폴리오만으로 정한다.

    한 번 굴릴 때 들고 나는 포트폴리오를 모두 넣고, 결정하는 날마다 그날의 포트폴리오만 안의 규칙에 보인다.
    보이지 않은 것의 비중은 0이다. 그래서 `entered_on` 앞의 결정은 뺀 쪽과 같다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    def __init__(
        self,
        rule: AllocationRule,
        exploration: Exploration,
        portfolios: Sequence[str],
        trading_days: Sequence[date],
        today: Callable[[], date],
    ) -> None:
        if exploration.trial is None or exploration.entered_on is None:
            raise ValueError("no candidate is being tested")
        self._after = frozenset(portfolios)
        self._before = (self._after - {exploration.trial}) | ({exploration.left} - {None})
        self._entered_on = exploration.entered_on
        # 거래일이 아닌 날이 적혔으면 그 뒤 첫 거래일에 들어온 것으로 센다. 그 까닭으로 목표가 막히지 않게 한다.
        entered_on = min((day for day in trading_days if day >= self._entered_on), default=self._entered_on)
        self._rule = rule
        self._slot = ExplorationSlotRule(
            rule, TrialPortfolio(name=exploration.trial, entered_on=entered_on), trading_days, today
        )
        self._today = today

    @property
    def name(self) -> str:
        """안의 규칙의 이름."""
        return self._rule.name

    @property
    def policy(self) -> Any:
        """안의 규칙이 정책이면 그 정책. 백테스트가 상태의 판을 볼 때 읽는다. 단순한 규칙이면 None."""
        return getattr(self._rule, "policy", None)

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        entered = self._today() >= self._entered_on
        names = self._after if entered else self._before
        portfolios = {name: item for name, item in inputs.portfolios.items() if name in names}
        cash = 1 - sum((item.weight for item in portfolios.values()), Decimal(0))
        rule = self._slot if entered else self._rule
        decision = rule.decide(replace(inputs, portfolios=portfolios, cash=cash))
        return AllocationDecision(
            weights={name: decision.weights.get(name, Decimal(0)) for name in inputs.portfolios},
            cash=decision.cash,
            settings=decision.settings,
        )


def read_day(value: object, name: str) -> date:
    """ISO 날짜 글을 읽는다. 아니면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO date, got {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{name} must be an ISO date, got {value!r}") from error
