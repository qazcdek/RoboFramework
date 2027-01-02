"""터미널에서만 사람에게 묻는다. 파이프나 파일로 넘긴 답은 받지 않는다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

import sys


def is_terminal() -> bool:
    """입력과 출력이 모두 터미널인가. 실수를 막을 뿐 사람임을 증명하지는 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str) -> str:
    """묻고 앞뒤 빈칸을 뗀 답을 돌려준다. 터미널이 아니거나 입력이 끝나면 빈 답이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    if not is_terminal():
        return ""
    try:
        return input(question).strip()
    except EOFError:
        return ""
