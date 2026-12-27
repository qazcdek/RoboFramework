"""세션 도우미: 줄마다 에이전트 코드의 정한 함수를 부르고 답을 한 줄로 쓴다.

샌드박스 이미지에 이 파일 하나를 넣고 `python -I <이 파일> <설정 JSON>`으로 돈다. 그래서 표준 라이브러리만 쓰고
우리 패키지를 가져오지 않는다. 고치면 이미지의 판을 올려 다시 만든다. 호스트의 테스트는 같은 파일을 호스트의 파이썬으로 돌려 본다.

@doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
"""

import importlib
import json
import os
import sys
from collections.abc import Sequence


def main(argv: Sequence[str]) -> int:
    """답 전용 기술자를 쥐고 표준 출력을 표준 오류로 돌린 뒤, 표준 입력이 닫힐 때까지 줄마다 답한다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    settings = json.loads(argv[1])
    sys.stdout.flush()
    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # 에이전트 코드, C 확장, 자식 프로세스가 1번에 쓴 것은 표준 오류로 간다
    sys.stdout = sys.stderr
    sys.path.insert(0, settings.get("path", "/code"))
    module = importlib.import_module(settings["module"])
    function = getattr(module, settings["function"])
    for raw in sys.stdin.buffer:
        message = json.loads(raw)
        ident = message.pop("id")
        message.pop("v", None)
        result = function(message)
        if not isinstance(result, dict):
            raise TypeError(f"{settings['function']} must return a dict, not {type(result).__name__}")
        answer = {**result, "v": 1, "id": ident}
        answers.write(json.dumps(answer, allow_nan=False, ensure_ascii=False).encode("utf-8") + b"\n")
        answers.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
