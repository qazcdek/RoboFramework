"""분기 재무 통계량(Features.md 12절)이 받는 바깥 입력의 이름과, 자료가 채워지기 전의 막음.

계산하는 부품은 fundamental_parts에 있다. 이 모듈은 일별 자료(series)도 읽으므로 아무것도 가져오지 않는다.

@doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
"""

from types import MappingProxyType

# @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
# 통계량마다 (분자 입력, 분모 입력, 뺄 값). 값은 분자 ÷ 분모 − 뺄 값이다.
FUNDAMENTAL_STATISTICS = MappingProxyType(
    {
        "e1": ("fundamental_e1_numerator", "fundamental_e1_denominator", 0),
        "e2": ("fundamental_e2_numerator", "fundamental_e2_denominator", 0),
        "g1": ("fundamental_g1_numerator", "fundamental_g1_denominator", 1),
        "p1": ("fundamental_p1_numerator", "fundamental_p1_denominator", 0),
        "p2": ("fundamental_p2_numerator", "fundamental_p2_denominator", 0),
    }
)
# @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
# DailySeries.external이 받는 분기 재무의 입력 열 개. 식(9절)의 입력은 아니다.
FUNDAMENTAL_INPUTS = frozenset(
    name for numerator, denominator, _ in FUNDAMENTAL_STATISTICS.values() for name in (numerator, denominator)
)
# @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
# None이 아니면 부품 fundamental의 설정값 검사가 이 까닭으로 거절한다. 자료가 채워지면 None으로 바꾼다.
FUNDAMENTALS_BLOCKED: str | None = (
    "the quarterly financial statistics are blocked until the data is filled (Features.md 12.8)"
)


def fundamentals_blocked() -> str | None:
    """막은 까닭. 막지 않았으면 None.

    @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
    """
    return FUNDAMENTALS_BLOCKED
