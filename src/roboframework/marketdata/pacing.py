"""시장 데이터 구현들이 함께 쓰는 호출 간격.

@doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
"""

import time
from collections.abc import Callable
from datetime import timedelta

from roboframework.marketdata.http import require_callable


def require_duration(value: object, name: str) -> timedelta:
    """음수가 아닌 기간인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    if not isinstance(value, timedelta):
        raise TypeError(f"{name} must be timedelta, got {type(value).__name__}")
    if value < timedelta(0):
        raise ValueError(f"{name} must not be negative, got {value}")
    return value


class CallPacer:
    """호출 사이를 정한 간격 이상 띄운다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    def __init__(
        self,
        interval: timedelta,
        *,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._interval = require_duration(interval, "call_interval")
        self._monotonic = require_callable(monotonic, "monotonic") or time.monotonic
        self._sleep = require_callable(sleep, "sleep") or time.sleep
        self._last_call: float | None = None

    def wait(self) -> None:
        """앞 호출 뒤 간격이 지나지 않았으면 남은 시간만큼 기다린다. 호출 직전에 부른다."""
        if self._last_call is not None:
            remaining = self._last_call + self._interval.total_seconds() - self._monotonic()
            if remaining > 0:
                self._sleep(remaining)
        self._last_call = self._monotonic()
