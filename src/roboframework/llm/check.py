"""LLM 연결 시험 명령. 정해 둔 글 하나만 보내 키와 등급과 비용 기록이 도는지 본다.

@doc: knowledge/semantic/design/Connectors.md#49-연결-시험
"""

import argparse
import sys
from collections.abc import Sequence

from roboframework.llm.budget import create_llm
from roboframework.llm.client import LLMError, Message, Role
from roboframework.llm.settings import LLMTier

# 연결 시험의 caller. 무료 등급의 허락 목록에 처음부터 있는 단 하나의 이름이다.
# @doc: knowledge/semantic/design/Connectors.md#49-연결-시험
CONNECTION_TEST_CALLER = "llm.connection-test"
# 보내는 글은 이것뿐이다. 계좌, 주문, 사용자 글을 보내는 길이 없다.
_PROMPT = "Reply with the single word OK."
# 생각하는 모델은 생각 토큰도 이 안에서 쓴다. 작으면 늘 잘린다(gemini-3.8-flash는 생각에 45~81토큰).
_MAX_OUTPUT_TOKENS = 512


def main(argv: Sequence[str] | None = None, **testing: object) -> int:
    """python -m roboframework.llm check [--tier paid|free] [--model <모델>] [--no-fallback].

    testing(environ, lookup, http, clock)은 테스트만 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#49-연결-시험
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.llm")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="send one fixed prompt to test the LLM connection")
    check.add_argument("--tier", choices=[str(tier) for tier in LLMTier], default=str(LLMTier.PAID))
    check.add_argument("--model")
    check.add_argument("--no-fallback", action="store_true", help="free tier: do not try other free models")
    arguments = parser.parse_args(argv)
    unknown = set(testing) - {"environ", "lookup", "http", "clock"}
    if unknown:
        raise TypeError(f"unknown arguments: {', '.join(sorted(unknown))}")
    try:
        llm = create_llm(
            CONNECTION_TEST_CALLER,
            tier=arguments.tier,
            model=arguments.model,
            fallback=not arguments.no_fallback,
            **testing,  # type: ignore[arg-type]
        )
        result = llm.complete(
            [Message(role=Role.USER, content=_PROMPT)], max_output_tokens=_MAX_OUTPUT_TOKENS
        )
        spent = llm.spent()
    except LLMError as error:
        print(f"error: {type(error).__name__} {error.kind}: {error}", file=sys.stderr)
        return 1
    usage = result.usage
    if llm.tier is LLMTier.FREE:
        money = f"free (paid-equivalent today {spent.free_shadow_day_krw:.2f} KRW)"
    else:
        money = f"paid (today {spent.day_krw:.2f} KRW)"
    print(
        f"ok tier={llm.tier} model={result.model} input_tokens={usage.input_tokens} "
        f"output_tokens={usage.output_tokens} {money}"
    )
    return 0
