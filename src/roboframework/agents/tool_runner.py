"""격리 안에서 코드 툴의 값을 계산하는 안쪽 도우미. 받은 줄로 가짜 날짜의 시세를 만들고, `part.py`의 부품을 불러
숫자만 돌려준다. 판정은 하지 않는다. 답은 믿지 않으며 밖(tool_judge)이 다시 본다.

컨테이너의 `/code`에 `tool_runner.py`라는 이름으로 들어가므로, 함께 넣는 파일(tool_code의 ENGINE_FILES)과 표준
라이브러리만 가져온다. 호스트에서는 부르지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
"""

import importlib
import math
from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

from roboframework.features import DailySeries, SequenceFeature, StockFeature, UniverseFeature
from roboframework.features.history import StockHistory, StockTrack
from roboframework.features.series import AlignedSeries, Calendar

_KINDS = {"stock": StockFeature, "sequence": SequenceFeature, "universe": UniverseFeature}
_PART_MODULE = "part"
# 진짜 날짜는 받지 않는다. 자리마다 붙이는 가짜 날짜의 첫날이다.
_FIRST_DAY = date(2000, 1, 1)


def answer(message: Mapping[str, Any]) -> dict[str, Any]:
    """줄 하나에 답한다. `describe`면 부품이 밝힌 것을, `values`면 물은 차례의 값을 돌려준다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    kind, part = _make_part()
    params = part.normalize(message["params"])
    if message["type"] == "describe":
        return {
            "kind": kind,
            "window": part.window(params),
            "length": part.length(params) if kind == "sequence" else None,
            "external_inputs": list(part.external_inputs(params)),
            "indexes": list(part.indexes(params)),
        }
    tracks = _make_tracks(message["stocks"])
    position, window = message["position"], message["window"]
    histories = [StockHistory(tracks[index], position, window) for index in message["order"]]
    if kind == "universe":
        ready = [history for history in histories if part.is_ready(history, params)]
        return {"values": [_to_number(part.compute(ready, params)) if ready else None]}
    convert = _to_path if kind == "sequence" else _to_number
    return {"values": [convert(part.compute(history, params)) for history in histories]}


def _make_part() -> tuple[str, Any]:
    module = importlib.import_module(_PART_MODULE)
    found = {
        value: kind
        for value in vars(module).values()
        if isinstance(value, type) and value.__module__ == _PART_MODULE
        for kind, base in _KINDS.items()
        if issubclass(value, base)
    }
    ((part, kind),) = found.items()
    return kind, part()


def _make_tracks(stocks: list[Mapping[str, Any]]) -> list[StockTrack]:
    days = [_FIRST_DAY + timedelta(days=offset) for offset in range(len(stocks[0]["closes"]))]
    calendar = Calendar(days)
    tracks = []
    for stock in stocks:
        factors = [Fraction(1)] * len(days)
        for position, numerator, denominator in stock["splits"]:
            factors[position] = Fraction(numerator, denominator)
        series = DailySeries(
            days=days,
            closes=_to_decimals(stock["closes"]),
            volumes=_to_decimals(stock["volumes"]),
            share_factors=factors,
            external={name: _to_decimals(values) for name, values in stock["external"].items()},
        )
        tracks.append(StockTrack(AlignedSeries(calendar, series)))
    return tracks


def _to_decimals(values: list[float | None]) -> list[Decimal | None]:
    # Decimal은 배정밀도 값을 그대로 담으므로 오가며 값이 바뀌지 않는다.
    return [None if value is None else Decimal(value) for value in values]


def _to_number(value: object) -> float | list[float] | None:
    # 수가 아닌 것은 JSON에 담지 못하거나 다른 뜻이 되므로 빈 묶음으로 알린다.
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return []
    try:
        number = float(value)
    except OverflowError:
        return []
    return number if math.isfinite(number) else []


def _to_path(values: Any) -> list[Any] | None:
    if values is None:
        return None
    path = [_to_number(value) for value in values]
    return path if all(isinstance(number, float) for number in path) else []
