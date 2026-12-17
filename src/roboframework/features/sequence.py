"""종목 하나의 여러 날의 흐름을 담는 값.

@doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
"""

import math
from array import array
from collections.abc import Iterable, Iterator, Sequence
from typing import overload


class FloatSequence(Sequence[float]):
    """바꿀 수 없는 단정밀도 실수의 묶음.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    __slots__ = ("_first", "_length", "_shared")

    def __init__(self, values: Iterable[float]) -> None:
        # 단정밀도에 담지 못할 만큼 큰 값은 무한대가 된다.
        packed = array("f", values)
        if not packed or not all(map(math.isfinite, packed)):
            raise ValueError("a sequence needs at least one value and only finite numbers")
        self._shared, self._first, self._length = packed, 0, len(packed)

    @classmethod
    def part_of(cls, shared: array[float], first: int, length: int) -> "FloatSequence":
        """여러 묶음이 함께 쓰는 값의 일부를 가리킨다. 넘긴 부분은 그 뒤로 바꾸지 않아야 한다."""
        end = first + length
        if shared.typecode != "f" or not 0 <= first < end <= len(shared):
            raise ValueError("need single precision values and a part inside them")
        if not all(map(math.isfinite, shared[first:end])):
            raise ValueError("a sequence needs only finite numbers")
        part = cls.__new__(cls)
        part._shared, part._first, part._length = shared, first, length
        return part

    def _values(self) -> array[float]:
        return self._shared[self._first : self._first + self._length]

    def __len__(self) -> int:
        return self._length

    @overload
    def __getitem__(self, index: int) -> float: ...
    @overload
    def __getitem__(self, index: slice) -> tuple[float, ...]: ...
    def __getitem__(self, index: int | slice) -> float | tuple[float, ...]:
        values = self._values()
        return tuple(values[index]) if isinstance(index, slice) else values[index]

    def __iter__(self) -> Iterator[float]:
        return iter(self._values())

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FloatSequence) and self.to_bytes() == other.to_bytes()

    def __hash__(self) -> int:
        return hash(self.to_bytes())

    def __repr__(self) -> str:
        return f"FloatSequence({list(self)})"

    def to_bytes(self) -> bytes:
        """이 기계의 바이트 순서로 이은 단정밀도 실수."""
        return self._values().tobytes()


type FeatureValue = float | FloatSequence
