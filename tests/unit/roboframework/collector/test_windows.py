"""창마다 다시 부르는 부품의 테스트.

@doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기
"""

from datetime import date

import pytest

from roboframework.collector.windows import call_by_window, split_windows


def test_split_windows_from_the_oldest() -> None:
    """@doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기"""
    assert split_windows(date(2020, 1, 1), date(2020, 1, 5), 2) == [
        (date(2020, 1, 1), date(2020, 1, 2)),
        (date(2020, 1, 3), date(2020, 1, 4)),
        (date(2020, 1, 5), date(2020, 1, 5)),
    ]
    assert split_windows(date(2020, 1, 2), date(2020, 1, 1), 50) == []
    with pytest.raises(ValueError):
        split_windows(date(2020, 1, 1), date(2020, 1, 5), 0)


def test_each_window_gets_its_own_call() -> None:
    """@doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기"""
    windows = split_windows(date(2020, 1, 1), date(2020, 1, 4), 2)
    tries: list[date] = []

    def call(one, start: date, _end: date) -> int:  # type: ignore[no-untyped-def]
        tries.append(start)
        if start == date(2020, 1, 3) and tries.count(start) == 1:
            tries.append(start)  # 한 번 거부된 뒤 그 창만 다시 부른다.
        return one()

    results = list(call_by_window(windows, lambda first, last: (last - first).days, call))
    assert [value for _, _, value in results] == [1, 1]
    assert tries == [date(2020, 1, 1), date(2020, 1, 3), date(2020, 1, 3)]
