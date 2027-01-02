"""분기 재무로 만드는 통계량 다섯(Features.md 12절)의 부품 fundamental.

@doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
"""

from types import MappingProxyType

from .fundamental_inputs import FUNDAMENTAL_STATISTICS, fundamentals_blocked
from .history import StockHistory
from .parts import DataKind, Parameters, ParameterSpec, StockFeature, register_part


class Fundamental(StockFeature):
    """그날 알던 분기 재무의 분자와 분모로 낸 비율(P1, P2, E1, E2, G1).

    채우는 쪽(backtest)이 12.2~12.4대로 그날 쓸 수 있는 분자와 분모를 넘기고, 이 부품은 그날의 두 값만 읽어
    나눈다. 분모가 0 이하이거나 둘 가운데 하나가 비면 None이다.

    @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
    """

    name = "fundamental"
    parameters = MappingProxyType(
        {"name": ParameterSpec(type=str, choices=tuple(sorted(FUNDAMENTAL_STATISTICS)))}
    )
    data = frozenset({DataKind.DAILY_BARS, DataKind.QUARTERLY_FINANCIALS})

    def column(self, params: Parameters) -> str:
        """통계량마다 다른 이름."""
        return f"fundamental_{params['name']}"

    def window(self, params: Parameters) -> int:
        """그날 하루. 채우는 쪽이 이미 그날 알던 값으로 맞춘다."""
        return 1

    def external_inputs(self, params: Parameters) -> tuple[str, ...]:
        """분자와 분모의 입력 이름(이름순)."""
        numerator, denominator, _ = FUNDAMENTAL_STATISTICS[str(params["name"])]
        return tuple(sorted((numerator, denominator)))

    def check_params(self, params: Parameters) -> None:
        """자료가 채워지기 전에는 거절한다(12.8)."""
        reason = fundamentals_blocked()
        if reason is not None:
            raise ValueError(reason)

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """분자 ÷ 분모 − 뺄 값. 분모가 0 이하거나 빈값이면 None이고 0으로 채우지 않는다."""
        numerator_name, denominator_name, offset = FUNDAMENTAL_STATISTICS[str(params["name"])]
        numerator = history.external_value(numerator_name)
        denominator = history.external_value(denominator_name)
        if numerator is None or denominator is None or denominator <= 0:
            return None
        if offset and numerator <= 0:
            # G1의 분자도 자산총계라 0 이하면 뜻이 없다(12.4).
            return None
        return numerator / denominator - offset


register_part(Fundamental())
