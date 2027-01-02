"""긴 기간을 공급원의 창으로 나눠, 창마다 따로 실패를 처리하며 부르는 부품.

@doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기
"""

from collections.abc import Callable, Iterator
from datetime import date, timedelta


def split_windows(first: date, last: date, days: int) -> list[tuple[date, date]]:
    """first부터 last까지(양 끝 포함)를 달력 days일씩 나눈 창을 오랜 것부터 돌려준다.

    @doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기
    """
    if days < 1:
        raise ValueError(f"days must be at least 1, got {days}")
    windows: list[tuple[date, date]] = []
    start = first
    while start <= last:
        end = min(start + timedelta(days=days - 1), last)
        windows.append((start, end))
        start = end + timedelta(days=1)
    return windows


def call_by_window[T](
    windows: list[tuple[date, date]],
    fetch: Callable[[date, date], T],
    call: Callable[[Callable[[], T], date, date], T],
) -> Iterator[tuple[date, date, T]]:
    """창마다 call(창 하나를 부르는 함수, 첫날, 끝날)로 부르고 받은 것을 차례로 낸다.

    call이 그 창의 다시 시도와 멈춤을 맡는다. 받은 창은 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기
    """
    for start, end in windows:
        result = call(lambda first=start, until=end: fetch(first, until), start, end)
        yield start, end, result
