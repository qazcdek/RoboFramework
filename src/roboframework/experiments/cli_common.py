"""명령줄이 함께 쓰는 것: 오류와 JSON의 출력, 환경 변수.

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import json
import os
import sys
from collections.abc import Callable


def fail(error: Exception) -> int:
    """오류를 표준 오류로 알리고 종료 코드 2를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    print(f"error: {error}", file=sys.stderr)
    return 2


def read_environment[T](name: str, convert: Callable[[str], T]) -> T | None:
    """비었으면 None. 값이 틀리면 변수 이름을 담은 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    text = os.environ.get(name, "").strip()
    if not text:
        return None
    try:
        return convert(text)
    except ValueError as error:
        raise ValueError(f"{name}={text!r} is not valid: {error}") from None


def print_json(content: object) -> None:
    """JSON 값을 표준 출력에 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    print(json.dumps(content, ensure_ascii=False, indent=2))
