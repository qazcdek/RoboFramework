"""시장 데이터 구현이 함께 쓰는 roboframework.marketdata.pacing을 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

from datetime import timedelta

import pytest

from roboframework.marketdata.pacing import CallPacer, require_duration


def test_pacer_waits_only_for_the_remaining_time() -> None:
    """첫 호출은 기다리지 않고, 다음 호출은 남은 시간만큼만 기다린다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    now = [10.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    pacer = CallPacer(timedelta(seconds=1), monotonic=lambda: now[0], sleep=sleep)
    pacer.wait()
    assert sleeps == []
    now[0] += 0.25
    pacer.wait()
    assert sleeps == [pytest.approx(0.75)]
    now[0] += 5
    pacer.wait()
    assert len(sleeps) == 1


@pytest.mark.parametrize(("value", "error"), [(1, TypeError), (timedelta(-1), ValueError)])
def test_require_duration_rejects_bad_values(value: object, error: type[Exception]) -> None:
    """기간이 아니거나 음수면 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    with pytest.raises(error):
        require_duration(value, "call_interval")
