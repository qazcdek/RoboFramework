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

    __slots__ = ("_bytes", "_values")

    def __init__(self, values: Iterable[float]) -> None:
        # 단정밀도에 담지 못할 만큼 큰 값은 무한대가 된다.
        packed = array("f", values)
        if not packed or not all(map(math.isfinite, packed)):
            raise ValueError("a sequence needs at least one value and only finite numbers")
        self._bytes = packed.tobytes()
        self._values = memoryview(self._bytes).cast("f")

    def __len__(self) -> int:
        return len(self._values)

    @overload
    def __getitem__(self, index: int) -> float: ...
    @overload
    def __getitem__(self, index: slice) -> tuple[float, ...]: ...
    def __getitem__(self, index: int | slice) -> float | tuple[float, ...]:
        return tuple(self._values[index]) if isinstance(index, slice) else self._values[index]

    def __iter__(self) -> Iterator[float]:
        return iter(self._values)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FloatSequence) and self._bytes == other._bytes

    def __hash__(self) -> int:
        return hash(self._bytes)

    def __repr__(self) -> str:
        return f"FloatSequence({list(self._values)})"

    def to_bytes(self) -> bytes:
        """이 기계의 바이트 순서로 이은 단정밀도 실수."""
        return self._bytes


type FeatureValue = float | FloatSequence
