"""장세 지표가 쓰는 시장 전체의 요약 값. 날마다 그날의 순위 종목으로 계산한다.

종목 코드도 다른 종목 하나하나의 값도 주지 않고, 종목들을 모은 값만 준다.

@doc: knowledge/semantic/design/Features.md#10-장세-지표
"""

import math
import statistics
from collections.abc import Callable
from typing import TYPE_CHECKING

from .windows import MAX_STALE_DAYS, RANK_DAYS, require_day_counts

if TYPE_CHECKING:
    from .market_track import MarketTrack

# 하루 제한폭 30%를 호가 단위로 내린 값에 닿았다고 보는 수익률.
LIMIT_RETURN = 0.29
_MIN_SHARE = 2 / 3


class MarketView:
    """한 종목의 창(그날에서 끝나는 window거래일) 안에서 본 시장 전체.

    @doc: knowledge/semantic/design/Features.md#101-시장의-요약-값
    """

    __slots__ = ("_market", "_position", "window")

    def __init__(self, market: "MarketTrack", position: int, window: int) -> None:
        self._market = market
        self._position = position
        self.window = window

    def equal_weight_returns(self, days: int) -> list[float | None]:
        """마지막 days일의 같은 비중 일수익률(그날 순위 종목의 평균). 이른 날부터.

        창은 days + 60일이 있어야 한다.
        """
        self._require(days + RANK_DAYS)
        return [self._cached(("equal", position), self._equal_return, position)
                for position in self._last(days)]

    def index_returns(self, name: str, days: int) -> list[float | None]:
        """마지막 days일의 지수 name의 일수익률(종가 ÷ 앞 거래일 종가 − 1). 이른 날부터.

        두 날 가운데 하나라도 종가가 없으면 그날은 None이다. 창은 days + 1일이 있어야 하고,
        그 지수의 종가를 받지 않았으면 ValueError.
        """
        self._require(days + 1)
        if name not in self._market.indexes:
            raise ValueError(f"no closes of the index {name}")
        closes = self._market.indexes[name]
        result: list[float | None] = []
        for position in self._last(days):
            before = closes[position - 1] if position >= 1 else None
            close = closes[position] if position >= 0 else None
            result.append(None if before is None or close is None else close / before - 1)
        return result

    def dispersion(self, days: int) -> list[float | None]:
        """마지막 days일의 횡단면 절대편차(CSAD): 순위 종목의 수익률과 그 평균의 차이의 절댓값 평균."""
        self._require(days + RANK_DAYS)
        return [self._cached(("csad", position), self._dispersion, position)
                for position in self._last(days)]

    def limit_balance(self, days: int) -> list[float | None]:
        """마지막 days일의 (상한가 종목 수 − 하한가 종목 수) ÷ 수익률이 있는 순위 종목 수."""
        self._require(days + RANK_DAYS)
        return [self._cached(("limit", position), self._limit_balance, position)
                for position in self._last(days)]

    def share_above_average(self, days: int) -> float | None:
        """그날 순위 종목 가운데 종가가 days일 평균 종가보다 높은 것의 비율."""
        require_day_counts(days)
        self._require(max(days, RANK_DAYS))
        return self._cached(("above", days, self._position), self._share_above, days)

    def average_correlation(self, days: int) -> float | None:
        """그날 순위 종목의 days일 일수익률로 구한 종목 쌍 상관의 평균(같은 비중)."""
        require_day_counts(days)
        self._require(max(days + MAX_STALE_DAYS + 1, RANK_DAYS))
        return self._cached(("correlation", days, self._position), self._correlation, days)

    def turnover_change(self, short_days: int, long_days: int) -> float | None:
        """그날 순위 종목마다 ln(거래대금 ÷ 종가)의 short_days일 평균 − long_days일 평균, 그 평균.

        주식 수가 그대로인 동안 회전율의 로그 변화와 같다.
        """
        require_day_counts(short_days, long_days)
        self._require(max(long_days, RANK_DAYS))
        key = ("turnover", short_days, long_days, self._position)
        return self._cached(key, self._turnover, short_days, long_days)

    def _require(self, needed: int) -> None:
        # 창 밖의 자료로 순위 종목을 고르면 넣어 준 자료의 길이에 따라 값이 달라진다.
        if needed > self.window:
            raise ValueError(f"a window of {self.window} days is too short; need {needed}")

    def _last(self, days: int) -> range:
        require_day_counts(days)
        if days < 1:
            raise ValueError(f"days must be at least 1, got {days}")
        return range(self._position + 1 - days, self._position + 1)

    def _cached[T](self, key: tuple, compute: Callable[..., T], *args: object) -> T:
        store = self._market.statistics
        if key not in store:
            store[key] = compute(*args)
        return store[key]

    def _member_returns(self, position: int) -> list[float]:
        if position < 0:
            return []
        tracks = self._market.tracks
        values = (tracks[index].returns[position] for index in self._market.members(position))
        return [value for value in values if value is not None]

    def _equal_return(self, position: int) -> float | None:
        returns = self._member_returns(position)
        return math.fsum(returns) / len(returns) if returns else None

    def _dispersion(self, position: int) -> float | None:
        returns = self._member_returns(position)
        if not returns:
            return None
        mean = math.fsum(returns) / len(returns)
        return math.fsum(abs(value - mean) for value in returns) / len(returns)

    def _limit_balance(self, position: int) -> float | None:
        returns = self._member_returns(position)
        if not returns:
            return None
        up = sum(value >= LIMIT_RETURN for value in returns)
        down = sum(value <= -LIMIT_RETURN for value in returns)
        return (up - down) / len(returns)

    def _share_above(self, days: int) -> float | None:
        today = self._position
        if today + 1 < days:
            return None
        above = counted = 0
        for index in self._market.members(today):
            aligned = self._market.tracks[index].aligned
            # 그날 종가를 1로 맞춘 값이라 분할이 있어도 이어진다.
            closes = [
                1 / (1 + aligned.return_between(position, today))
                for position in range(today + 1 - days, today + 1)
                if aligned.closes[position] is not None
            ]
            if len(closes) < _MIN_SHARE * days:
                continue
            counted += 1
            above += 1 > math.fsum(closes) / len(closes)
        return above / counted if counted else None

    def _correlation(self, days: int) -> float | None:
        today = self._position
        if today + 1 < days:
            return None
        days_range = range(today + 1 - days, today + 1)
        paths = []
        for index in self._market.members(today):
            returns = self._market.tracks[index].returns
            path = [returns[position] for position in days_range]
            if None not in path:
                paths.append(path)
        if len(paths) < 2 or days < 3:
            return None
        weight = 1 / len(paths)
        spreads = [statistics.stdev(path) for path in paths]
        portfolio = statistics.stdev(
            [math.fsum(path[k] for path in paths) * weight for k in range(days)]
        )
        own = math.fsum((weight * spread) ** 2 for spread in spreads)
        bottom = math.fsum(weight * spread for spread in spreads) ** 2 - own
        return (portfolio**2 - own) / bottom if bottom > 0 else None

    def _turnover(self, short_days: int, long_days: int) -> float | None:
        today = self._position
        if today + 1 < long_days:
            return None
        changes = []
        for index in self._market.members(today):
            aligned = self._market.tracks[index].aligned
            values: list[float | None] = []
            for position in range(today + 1 - long_days, today + 1):
                traded = aligned.trading_values[position]
                if aligned.closes[position] is None or traded <= 0:
                    values.append(None)
                    continue
                close = 1 / (1 + aligned.return_between(position, today))
                values.append(math.log(traded / close))
            recent = [value for value in values[-short_days:] if value is not None]
            known = [value for value in values if value is not None]
            if len(recent) < _MIN_SHARE * short_days or len(known) < _MIN_SHARE * long_days:
                continue
            changes.append(math.fsum(recent) / len(recent) - math.fsum(known) / len(known))
        return math.fsum(changes) / len(changes) if changes else None
