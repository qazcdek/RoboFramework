"""값을 하나씩 더하며 이어 셈하는 평균, 표준편차, 묶음 오차.

합을 반올림하지 않은 정수로 두므로, 모든 값을 모아 statistics.fmean과 statistics.stdev로 잰 것과 바이트까지 같다.

@doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
"""

import math
import statistics
from collections import deque
from fractions import Fraction

# 가장 작은 float가 2^-1074라, 이만큼 밀면 어떤 float도 정수다.
_SHIFT = 1074
# 제곱근의 정수 몫에 두는 비트: 2 × 53(float의 유효 비트) + 3.
_ROOT_BITS = 109


class RunningSpread:
    """이어 셈하는 평균과 표본 표준편차.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """

    def __init__(self) -> None:
        self.count = 0
        self._sum = 0
        self._squares = 0

    def add(self, value: float) -> None:
        """값 하나를 더한다. 유한한 수여야 한다."""
        numerator, denominator = value.as_integer_ratio()
        # denominator는 2의 거듭제곱이다.
        exact = numerator << (_SHIFT - denominator.bit_length() + 1)
        self.count += 1
        self._sum += exact
        self._squares += exact * exact

    def mean(self) -> float:
        """statistics.fmean과 같다. 값이 없으면 ZeroDivisionError."""
        # 정수끼리의 나눗셈은 math.fsum처럼 정확한 합을 한 번만 반올림한다.
        return self._sum / (1 << _SHIFT) / self.count

    def stdev(self) -> float:
        """statistics.stdev와 같다. 값이 둘보다 적으면 ZeroDivisionError."""
        above = self.count * self._squares - self._sum * self._sum
        return _root(Fraction(above, self.count * (self.count - 1) << 2 * _SHIFT))


class RunningBlocks:
    """이어 셈하는 평균과 묶음 오차. 묶음은 마지막 날에서 거꾸로 나누고 앞에서 남는 날은 버린다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """

    def __init__(self, size: int) -> None:
        self._size = size
        self._all = RunningSpread()
        self._recent: deque[float] = deque(maxlen=size)
        # 날이 하루 늘면 묶음의 경계도 하루 밀린다. 날 수를 묶음의 길이로 나눈 나머지마다 묶음 평균을 따로 모은다.
        self._blocks = [RunningSpread() for _ in range(size)]

    @property
    def count(self) -> int:
        """더한 값의 수."""
        return self._all.count

    def add(self, value: float) -> None:
        """값 하나를 더한다."""
        self._all.add(value)
        self._recent.append(value)
        if len(self._recent) == self._size:
            self._blocks[self.count % self._size].add(statistics.fmean(self._recent))

    def mean(self) -> float:
        """모든 값의 평균."""
        return self._all.mean()

    def error(self) -> float | None:
        """묶음 평균이 흩어진 정도로 잰 평균의 표준오차. 묶음이 둘보다 적으면 값으로 재고, 값이 하나면 None."""
        count = self.count // self._size
        if count >= 2:
            return self._blocks[self.count % self._size].stdev() / math.sqrt(count)
        if self.count < 2:
            return None
        return self._all.stdev() / math.sqrt(self.count)


def _root(value: Fraction) -> float:
    """한 번만 반올림한 제곱근. statistics.stdev와 같은 방법(홀수로 반올림한 정수 제곱근)이다."""
    top, bottom = value.numerator, value.denominator
    shift = (top.bit_length() - bottom.bit_length() - _ROOT_BITS) // 2
    if shift >= 0:
        return (_odd_root(top, bottom << 2 * shift) << shift) / 1
    return _odd_root(top << -2 * shift, bottom) / (1 << -shift)


def _odd_root(top: int, bottom: int) -> int:
    root = math.isqrt(top // bottom)
    return root | (root * root * bottom != top)
