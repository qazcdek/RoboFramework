"""상한가나 하한가로 잠겨 한쪽 주문이 체결되지 않는 종목 찾기.

@doc: knowledge/semantic/design/Backtest.md#52-run_backtest
"""

from collections.abc import Mapping
from dataclasses import dataclass

# 예측 대상과 백테스트의 판단이 갈라지지 않게 기준 값을 함께 쓴다.
from roboframework.features.future import LOCKED_RISE
from roboframework.market import Instrument

from .market_data import DailyQuote


@dataclass(frozen=True, slots=True, kw_only=True)
class LockedInstruments:
    """하루 내내 한 가격에 묶여, 살 수 없던 종목(up)과 팔 수 없던 종목(down).

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """

    up: frozenset[Instrument] = frozenset()
    down: frozenset[Instrument] = frozenset()


def find_locked(
    quotes: Mapping[Instrument, DailyQuote], before: Mapping[Instrument, DailyQuote]
) -> LockedInstruments:
    """그날의 시세와 바로 전 거래일의 시세로 잠긴 종목을 찾는다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """
    up, down = set(), set()
    for instrument, quote in quotes.items():
        bar = quote.bar
        if bar is None or bar.high != bar.low:
            continue
        previous = before.get(instrument)
        if previous is None or previous.bar is None:
            continue
        # 예측 대상과 같은 순서의 float 계산이라야 경계에서도 판단이 같다.
        change = float(bar.open) * float(quote.share_factor) / float(previous.bar.close) - 1
        if change >= LOCKED_RISE:
            up.add(instrument)
        elif change <= -LOCKED_RISE:
            down.add(instrument)
    return LockedInstruments(up=frozenset(up), down=frozenset(down))
