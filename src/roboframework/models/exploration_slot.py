"""3층의 탐색 자리(Portfolio.md 12.8): 기다리는 줄, 들어온 날, 처음 60거래일의 몫, 252거래일의 판단, 내보낼 것.

운용 설정을 읽고 쓰는 일은 experiments가 한다. 여기는 그 값으로 정하는 계산만 둔다. 강화학습을 다시
배우지 않는다(S64): 판단은 주어진 두 계좌의 날마다 수익률 차이로만 한다.

@doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .allocation_layer import AllocationDecision, AllocationInputs, AllocationRule, limit_new_portfolio

# @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
# 12.8의 값: 같은 것으로 보는 상관, 하한을 두는 날, 판단하는 날, 내보낼 것을 보는 날, 판단의 문턱과 지연.
TOO_SIMILAR = 0.9
FLOOR_DAYS = 60
JUDGE_DAYS = 252
LOOKBACK_DAYS = 126
DROP_BELOW_T = -1.0
NEWEY_WEST_LAG = 5


@dataclass(frozen=True, slots=True, kw_only=True)
class WaitingCandidate:
    """기다리는 줄의 후보 하나. `correlation`은 들어올 차례에 잰 지금 포트폴리오와의 초과수익 상관의 가장 큰 값.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    name: str
    passed_on: date
    correlation: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    """줄에서 들어올 후보와, 상관 때문에 줄에서 지운 후보.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    entering: WaitingCandidate | None
    removed: tuple[WaitingCandidate, ...]


def next_entry(queue: Sequence[WaitingCandidate], *, testing: bool) -> Entry:
    """시험 중인 후보가 없을 때 합격한 날이 빠른 순(같으면 이름 순)으로 첫 후보를 들인다.

    상관이 TOO_SIMILAR 이상인 후보는 차례가 왔을 때 지우고 다음을 본다. 차례가 온 후보의 상관을 재지 않았으면
    (None이나 NaN 같은 유한하지 않은 수) 재지 않은 채 들이지 않도록 ValueError다. 시험 중이면 아무도 들어오지 않는다.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """
    if testing:
        return Entry(entering=None, removed=())
    removed = []
    for candidate in sorted(queue, key=lambda item: (item.passed_on, item.name)):
        correlation = candidate.correlation
        if correlation is None or not math.isfinite(correlation):
            raise ValueError(f"the correlation of {candidate.name} is not measured, got {correlation!r}")
        if correlation >= TOO_SIMILAR:
            removed.append(candidate)
            continue
        return Entry(entering=candidate, removed=tuple(removed))
    return Entry(entering=None, removed=tuple(removed))


def days_entered(trading_days: Sequence[date], entered_on: date, today: date) -> int:
    """`entered_on`부터 오늘까지 지난 거래일 수(들어온 날이 0). 두 날이 거래일 목록에 없으면 ValueError.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """
    try:
        first, last = trading_days.index(entered_on), trading_days.index(today)
    except ValueError as error:
        raise ValueError("entered_on and today must be trading days") from error
    if last < first:
        raise ValueError(f"today {today} is before entered_on {entered_on}")
    return last - first


@dataclass(frozen=True, slots=True, kw_only=True)
class TrialPortfolio:
    """시험 중인 후보: 운용 설정의 이름과 들어온 날.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    name: str
    entered_on: date


class ExplorationSlotRule(AllocationRule):
    """3층의 규칙(단순 규칙이든 강화학습이든) 뒤에 시험 중인 후보의 몫을 자르는 규칙.

    그날은 `today`(부르는 쪽이 결정할 때마다 정하는 함수)로 알고, 거래일은 `trading_days`로 센다. 후보가 없으면
    안의 규칙의 결정을 그대로 낸다.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    def __init__(
        self,
        rule: AllocationRule,
        trial: TrialPortfolio | None,
        trading_days: Sequence[date],
        today: Callable[[], date],
    ) -> None:
        if not isinstance(rule, AllocationRule):
            raise TypeError(f"rule must be AllocationRule, got {type(rule).__name__}")
        self._rule = rule
        self._trial = trial
        self._trading_days = tuple(trading_days)
        self._today = today

    @property
    def name(self) -> str:
        """안의 규칙의 이름. 후보의 자름은 이름을 바꾸지 않는다(같은 운용 시도의 규칙)."""
        return self._rule.name

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        decision = self._rule.decide(inputs)
        if self._trial is None:
            return decision
        days = days_entered(self._trading_days, self._trial.entered_on, self._today())
        return limit_new_portfolio(decision, self._trial.name, days, floor_days=FLOOR_DAYS)



def least_allocated(
    shares: Mapping[str, Sequence[Decimal | None]],
    entered_order: Sequence[str],
    fallback: Mapping[str, Sequence[Decimal]] | None = None,
) -> str:
    """최근 LOOKBACK_DAYS일에 3층이 가장 적게 맡긴 포트폴리오(나갈 것).

    `shares`는 포트폴리오마다 최근 날들의 맡긴 비중이고 운용에 없던 날은 None이다. 평균은 있던 날만으로 낸다.
    그 날들에 한 번도 없던 것은 `fallback`(뺀 쪽 계좌에서 맡긴 비중)으로 낸다. 평균이 같으면 `entered_order`에서
    먼저 들어온 것이다. 마지막 LOOKBACK_DAYS일만 본다.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """
    if not shares:
        raise ValueError("shares must have at least one portfolio")
    order = {name: position for position, name in enumerate(entered_order)}
    missing = [name for name in shares if name not in order]
    if missing:
        raise ValueError(f"entered_order lacks {missing}")
    averages: dict[str, Decimal] = {}
    for name, values in shares.items():
        known = [value for value in list(values)[-LOOKBACK_DAYS:] if value is not None]
        if not known:
            extra = list((fallback or {}).get(name, ()))[-LOOKBACK_DAYS:]
            if not extra:
                raise ValueError(f"{name} has no share in the last {LOOKBACK_DAYS} days and no fallback")
            known = extra
        averages[name] = sum(known, Decimal(0)) / len(known)
    return min(averages, key=lambda name: (averages[name], order[name]))


@dataclass(frozen=True, slots=True, kw_only=True)
class Judgment:
    """252거래일의 판단: 날 수, 차이 평균의 t값, 남길지.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    days: int
    mean: float
    t: float
    keep: bool


def judge(differences: Sequence[float]) -> Judgment | None:
    """`entered_on`부터의 날마다 차이(넣은 쪽 − 뺀 쪽 수익률)로 판단한다. JUDGE_DAYS일이 안 되면 None.

    처음 JUDGE_DAYS일만 쓴다. t값은 지연 NEWEY_WEST_LAG의 Newey-West(바틀렛 가중) 표준오차로 내고, DROP_BELOW_T보다
    작으면 뺀다. 차이가 모두 같아 오차가 0이면 평균이 0 아래일 때만 뺀다.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """
    values = [float(value) for value in differences]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("differences must be finite")
    if len(values) < JUDGE_DAYS:
        return None
    values = values[:JUDGE_DAYS]
    count = len(values)
    mean = math.fsum(values) / count
    centered = [value - mean for value in values]
    variance = math.fsum(value * value for value in centered) / count
    for lag in range(1, NEWEY_WEST_LAG + 1):
        weight = 1 - lag / (NEWEY_WEST_LAG + 1)
        cross = math.fsum(centered[i] * centered[i - lag] for i in range(lag, count)) / count
        variance += 2 * weight * cross
    if variance <= 0:
        t = -math.inf if mean < 0 else (math.inf if mean > 0 else 0.0)
    else:
        t = mean / math.sqrt(variance / count)
    return Judgment(days=count, mean=mean, t=t, keep=not t < DROP_BELOW_T)
