"""에이전트의 코드가 계산한 열의 파일 가운데 같은 계산(열쇠)의 것에서 검사 기간을 담은 가장 새 것을 찾는다.

@doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
"""

import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from os import PathLike
from pathlib import Path

from roboframework.features import PartChoice, ToolColumn, ToolColumnError, read_tool_columns
from roboframework.features.tool_columns import is_tool_column, read_tool_column

from .screening import screening_features

_NAME = re.compile(r"([0-9a-f]{64})\.jsonl")
# 머리 한 줄은 몇백 바이트다. 더 길면 열의 파일이 아니다.
_HEADER_LIMIT = 64 * 1024


def newest_columns(
    folder: str | PathLike[str],
    alphas: Sequence[PartChoice],
    references: Sequence[Mapping[str, object]],
    find_days: Callable[[], Sequence[date]],
) -> tuple[Mapping[str, object], ...]:
    """비교용 알파의 정의가 읽는 열을 같은 열쇠의 가장 새 파일로 바꾼다. 후보(alphas)가 읽는 열이면 후보의 파일이다.

    검사 기간의 거래일(find_days, 견줄 파일이 있을 때만 부름)을 모두 담은 파일이 먼저다. 지문이 같은 날의 값이 비트까지 같지 않으면 ToolColumnError. 열을 읽는 정의가 없으면 받은 그대로이고 폴더를 보지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    used = [choice for choice in screening_features((), references) if is_tool_column(choice)]
    if not used:
        return tuple(references)
    own = {str(choice.params["key"]): str(choice.params["sha256"]) for choice in alphas if is_tool_column(choice)}
    files = _files_by_key(Path(folder))
    # 열쇠마다 가장 새 파일을 한 번만 찾는다. 같은 열쇠의 옛 파일이 풀에 둘일 수 있다.
    chosen: dict[str, str] = {}
    period: frozenset[date] | None = None
    for choice in used:
        old, key = str(choice.params["sha256"]), str(choice.params["key"])
        if old in chosen:
            continue
        before = read_tool_columns(folder, [choice])[old]
        found = own.get(key)
        if found is None:
            others = [sha256 for sha256 in files.get(key, ()) if sha256 != old]
            if others and period is None:
                period = frozenset(find_days())
            found = _newest(Path(folder), before, others, period or frozenset())
        if found != old:
            _require_same(before, read_tool_column(folder, found), choice)
        chosen[old] = found
    return tuple(
        {**item, "features": [_replaced(feature, chosen) for feature in item["features"]]}  # type: ignore[attr-defined]
        for item in references
    )


def _replaced(feature: Mapping[str, object], chosen: Mapping[str, str]) -> dict[str, object]:
    params = dict(feature["params"])  # type: ignore[call-overload]
    if params.get("sha256") in chosen:
        params["sha256"] = chosen[params["sha256"]]
    return {**feature, "params": params}


def _files_by_key(folder: Path) -> dict[str, list[str]]:
    """머리를 읽을 수 있는 파일의 SHA-256을 열쇠마다. 내용은 고른 뒤에 해시까지 본다."""
    found: dict[str, list[str]] = {}
    for path in sorted(folder.iterdir()):
        name = _NAME.fullmatch(path.name)
        if name is None or path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                key = json.loads(stream.readline(_HEADER_LIMIT))["key"]
        except (LookupError, OSError, RecursionError, TypeError, ValueError):
            continue
        if isinstance(key, str):
            found.setdefault(key, []).append(name.group(1))
    return found


def _newest(folder: Path, before: ToolColumn, others: Sequence[str], period: frozenset[date]) -> str:
    """before까지 견주어 period를 다 담은 것, 마지막 날, 날의 수, 쓴 때의 차례로 고른 파일."""

    def rank(column: ToolColumn) -> tuple[bool, date, int, int, str]:
        written = os.stat(folder / f"{column.sha256}.jsonl").st_mtime_ns
        return period.issubset(column.days), column.days[-1], len(column.days), written, column.sha256

    best = rank(before)
    for sha256 in others:
        best = max(best, rank(read_tool_column(folder, sha256)))
    return best[-1]


def _require_same(old: ToolColumn, new: ToolColumn, choice: PartChoice) -> None:
    said = f"the newer column {new.sha256[:12]} of the same calculation as {old.sha256[:12]} ({choice.params['tool'][:16]})"  # type: ignore[index]
    if new.info.choice(old.sha256) != choice:
        raise ToolColumnError(f"{said} has another header")
    for day in sorted(set(old.days) & set(new.days)):
        # 시세가 바로잡힌 날은 지문이 다르다. 그날은 새 값을 쓴다.
        if old.fingerprint(day) == new.fingerprint(day) and _values(old, day) != _values(new, day):
            raise ToolColumnError(f"{said} has other values from the same input on {day}; the screening uses neither")


def _values(column: ToolColumn, day: date) -> str:
    """그날의 종목마다의 값을 비트까지 가르는 글. -0.0과 0.0도 다르다."""
    return json.dumps(column._days[day][1], sort_keys=True, default=list)
