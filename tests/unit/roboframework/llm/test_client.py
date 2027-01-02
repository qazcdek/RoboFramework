"""LLM 연결 roboframework.llm을 가짜 구현으로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import subprocess
import sys

import pytest

from roboframework.llm import Completion, LLMClient, LLMError, Message, Role, Usage

USAGE = Usage(input_tokens=12, output_tokens=3)


class FakeLLM(LLMClient):
    """정해 둔 결과를 돌려주고 받은 인자를 남기는 가짜 LLM.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[tuple[tuple[Message, ...], int]] = []

    def _complete(self, messages: tuple[Message, ...], max_output_tokens: int, options: object) -> Completion:
        self.calls.append((messages, max_output_tokens))
        return self.result  # type: ignore[return-value]


HELLO = [Message(role=Role.USER, content="hello")]


def test_message_requires_role_and_content() -> None:
    """메시지는 Role과 비지 않은 내용을 받는다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    assert Message(role=Role.SYSTEM, content=" ").role is Role.SYSTEM
    with pytest.raises(ValueError):
        Message(role=Role.USER, content="")
    with pytest.raises(TypeError):
        Message(role="user", content="hi")  # type: ignore[arg-type]


def test_usage_total_and_sum() -> None:
    """사용량의 합계와 두 사용량의 덧셈.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    total = USAGE + Usage(input_tokens=1, output_tokens=2)
    assert total == Usage(input_tokens=13, output_tokens=5)
    assert total.total_tokens == 18


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"input_tokens": -1, "output_tokens": 0}, ValueError),
        ({"input_tokens": 1.0, "output_tokens": 0}, TypeError),
        ({"input_tokens": True, "output_tokens": 0}, TypeError),
    ],
)
def test_usage_rejects_bad_counts(fields: dict[str, object], error: type) -> None:
    """음수는 ValueError, int가 아니거나 bool이면 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    with pytest.raises(error):
        Usage(**fields)  # type: ignore[arg-type]


def test_completion_requires_usage_and_model() -> None:
    """결과에는 사용량과 모델 이름이 있어야 한다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    assert Completion(text="", usage=USAGE, model="m").usage is USAGE
    with pytest.raises(TypeError):
        Completion(text="hi", usage=None, model="m")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Completion(text="hi", usage=USAGE, model="")


def test_llm_error_carries_usage() -> None:
    """실패에도 공급자가 센 사용량을 담을 수 있고, 없으면 None이다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    assert LLMError("boom", usage=USAGE).usage is USAGE
    assert LLMError("boom").usage is None


def test_complete_returns_completion_with_usage() -> None:
    """complete는 메시지를 튜플로 넘기고 구현의 결과를 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    completion = Completion(text="hi", usage=USAGE, model="fake-1")
    llm = FakeLLM(completion)

    assert llm.complete(HELLO, max_output_tokens=64) is completion
    assert llm.calls == [(tuple(HELLO), 64)]


@pytest.mark.parametrize(
    ("messages", "max_output_tokens", "error"),
    [
        ([], 64, ValueError),
        (["hello"], 64, TypeError),
        (HELLO, 0, ValueError),
        (HELLO, True, TypeError),
    ],
)
def test_complete_rejects_bad_input(
    messages: list[object], max_output_tokens: object, error: type
) -> None:
    """빈 메시지, 메시지가 아닌 항목, 0 이하·bool 출력 한도를 공급자를 부르기 전에 막는다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    llm = FakeLLM(Completion(text="hi", usage=USAGE, model="fake-1"))

    with pytest.raises(error):
        llm.complete(messages, max_output_tokens=max_output_tokens)  # type: ignore[arg-type]
    assert llm.calls == []


def test_complete_rejects_result_without_usage() -> None:
    """구현이 Completion이 아닌 값을 돌려주면 LLMError다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    with pytest.raises(LLMError):
        FakeLLM("hi").complete(HELLO, max_output_tokens=64)


def test_llm_package_does_not_import_broker() -> None:
    """LLM 패키지를 가져와도 증권사 연결은 올라오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#2-패키지-구조
    """
    code = "import sys, roboframework.llm; print('roboframework.broker' in sys.modules)"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False"


def test_llm_package_does_not_import_order_code() -> None:
    """LLM 패키지(Gemini, 비용 한도 포함)를 가져와도 증권사와 주문 코드는 올라오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    code = (
        "import sys, roboframework.llm, roboframework.llm.gemini, roboframework.llm.budget; "
        "print(sorted(m for m in sys.modules if m.split('.')[:2] in "
        "(['roboframework', 'broker'], ['roboframework', 'trading'], ['roboframework', 'risk'])))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_usage_cached_and_thought_tokens() -> None:
    """캐시와 생각 토큰은 각 전체의 일부이고 더하기에 들어간다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    usage = Usage(input_tokens=10, output_tokens=8, cached_input_tokens=4, thought_tokens=5)
    total = usage + Usage(input_tokens=1, output_tokens=1)
    assert (total.cached_input_tokens, total.thought_tokens, total.total_tokens) == (4, 5, 20)
    with pytest.raises(ValueError):
        Usage(input_tokens=1, output_tokens=1, cached_input_tokens=2)
    with pytest.raises(ValueError):
        Usage(input_tokens=1, output_tokens=1, thought_tokens=2)
    with pytest.raises(TypeError):
        Usage(input_tokens=1, output_tokens=1, thought_tokens=True)


def test_llm_error_kind_and_flags() -> None:
    """실패는 종류, 다시 불러도 되는지, 답을 잃었는지를 담는다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    from roboframework.llm import LLMBudgetError, LLMFailure

    error = LLMError("x", kind="rate_limit", retryable=True)
    assert error.kind is LLMFailure.RATE_LIMIT and error.retryable and not error.lost
    assert LLMError("x").kind is LLMFailure.UNKNOWN
    assert isinstance(LLMBudgetError("x", kind=LLMFailure.BUDGET), LLMError)
    with pytest.raises(ValueError):
        LLMError("x", kind="nonsense")
    with pytest.raises(TypeError):
        LLMError("x", usage="12")  # type: ignore[arg-type]
