"""모델 패키지 안에서 함께 쓰는 값 검사 함수.

@doc: knowledge/semantic/design/Models.md#3-값-검사
"""

import math
import re
from collections.abc import Iterable

_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*")


def require_real(value: object, name: str) -> float:
    """값이 유한한 int나 float인지 검사하고 float로 돌려준다.

    @doc: knowledge/semantic/design/Models.md#3-값-검사
    """
    # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 숫자로 섞이지 않는다.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be int or float, got {type(value).__name__}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite, got {value}")
    return result


def require_name(value: object, name: str) -> str:
    """값이 소문자·숫자·밑줄로 된 이름인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Models.md#3-값-검사
    """
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if not _NAME_PATTERN.fullmatch(value):
        raise ValueError(f"{name} must match [a-z][a-z0-9_]*, got {value!r}")
    return value


def to_tuple(value: object, name: str) -> tuple:
    """문자열이 아닌 반복 가능한 값을 튜플로 바꾼다.

    @doc: knowledge/semantic/design/Models.md#3-값-검사
    """
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TypeError(f"{name} must be a collection, got {type(value).__name__}")
    return tuple(value)
