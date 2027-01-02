"""격리 안에서 계산한 통계량의 값을 담은 열 파일과, 그것을 읽는 부품.

@doc: knowledge/semantic/design/Features.md#13-격리-안에서-계산한-값을-읽는-통계량
"""

import hashlib
import json
import math
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, BinaryIO, Literal, Never

from roboframework.market import AssetClass, Instrument, Market

from .history import StockHistory
from .parts import (
    Parameters,
    ParameterSpec,
    ParameterValue,
    PartChoice,
    PartKind,
    SequenceFeature,
    StockFeature,
    find_part,
    register_part,
)
from .sequence import FeatureValue, FloatSequence

FORMAT = "roboframework.tool-column"
FORMAT_VERSION = 1

_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_LINE_BYTES = 4 * 2**20
_MAX_FILE_BYTES = 2**30
_HEADER_KEYS = {
    "format",
    "format_version",
    "key",
    "tool",
    "params",
    "calculation",
    "universe",
    "universe_revision",
    "market",
    "window",
    "length",
    "needs_scaling",
}


class ToolColumnError(ValueError):
    """열 파일이 없거나 깨졌거나, 물은 날이나 종목이 들어 있지 않음.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """


class ToolColumnTooLarge(ValueError):
    """쓰려는 열이 크기의 한도를 넘음. limit은 넘은 한도로, 한 줄("line")이나 파일("file")이다.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """

    def __init__(self, limit: Literal["line", "file"]) -> None:
        super().__init__("the column is too large")
        self.limit = limit

    def __reduce__(self) -> tuple[type["ToolColumnTooLarge"], tuple[str]]:
        # 예외는 글로 다시 만들어지므로, 프로세스를 건너도 limit이 남게 한다.
        return type(self), (self.limit,)


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolColumnInfo:
    """열 하나가 무엇을 어떻게 계산한 것인지.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """

    tool: str
    params: Mapping[str, ParameterValue]
    calculation: str
    universe: PartChoice
    universe_revision: int
    market: Market
    window: int
    # 흐름을 내는 툴이면 흐름의 길이. 숫자 하나를 내면 None이다.
    length: int | None = None
    needs_scaling: bool = False

    def __post_init__(self) -> None:
        for name in ("tool", "calculation"):
            _require_sha256(getattr(self, name), name)
        if not isinstance(self.universe, PartChoice) or not isinstance(self.universe.name, str):
            raise TypeError("universe must be PartChoice")
        if not isinstance(self.market, Market):
            raise TypeError(f"market must be Market, got {type(self.market).__name__}")
        for name in ("universe_revision", "window"):
            _require_count(getattr(self, name), name)
        if self.length is not None:
            _require_count(self.length, "length")
        if type(self.needs_scaling) is not bool:
            raise TypeError("needs_scaling must be bool")
        if self.needs_scaling and self.length is None:
            raise ValueError("only a column of sequences can need scaling")
        params = _copy_params(self.params, "params")
        universe = PartChoice(
            self.universe.name, _copy_params(self.universe.params, "universe params")
        )
        object.__setattr__(self, "params", params)
        object.__setattr__(self, "universe", universe)

    @property
    def key(self) -> str:
        """열의 열쇠. 날을 이어도 그대로다."""
        document = self.to_document()
        for name in ("window", "length", "needs_scaling"):
            del document[name]
        return hashlib.sha256(_to_line(document)).hexdigest()

    def choice(self, sha256: str) -> PartChoice:
        """이 열의 파일을 읽는 통계량. 실험 파일에 적는 것이다."""
        params: dict[str, ParameterValue] = {
            "tool": self.tool,
            "key": self.key,
            "sha256": sha256,
            "window": self.window,
        }
        name = ToolColumnFeature.name
        if self.length is not None:
            name = ToolPathFeature.name
            params |= {"length": self.length, "needs_scaling": self.needs_scaling}
        return PartChoice(name, params).normalized(PartKind.FEATURE)

    def to_document(self) -> dict[str, Any]:
        """머리에 적는 칸들."""
        return {
            "tool": self.tool,
            "params": dict(self.params),
            "calculation": self.calculation,
            "universe": {"name": self.universe.name, "params": dict(self.universe.params)},
            "universe_revision": self.universe_revision,
            "market": self.market.value,
            "window": self.window,
            "length": self.length,
            "needs_scaling": self.needs_scaling,
        }


@dataclass(frozen=True, slots=True)
class ToolColumnDay:
    """하루의 값. 값이 None이면 물었더니 계산할 수 없다고 답한 종목이다.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """

    day: date
    # 그날 격리 안에 보낸 줄의 SHA-256
    fingerprint: str
    values: Mapping[Instrument, float | Sequence[float] | None]


class ToolColumn:
    """해시까지 맞춰 읽은 열 하나.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """

    __slots__ = ("_days", "info", "sha256")

    def __init__(
        self,
        info: ToolColumnInfo,
        sha256: str,
        days: Mapping[date, tuple[str, Mapping[str, FeatureValue | None]]],
    ) -> None:
        self.info = info
        self.sha256 = sha256
        self._days = days

    @property
    def days(self) -> tuple[date, ...]:
        """든 날. 이른 날부터다."""
        return tuple(self._days)

    def fingerprint(self, day: date) -> str:
        """그날의 지문. 없는 날이면 ToolColumnError."""
        self.require_day(day)
        return self._days[day][0]

    def require_day(self, day: date) -> None:
        """그날이 들어 있지 않으면 ToolColumnError."""
        if day not in self._days:
            raise ToolColumnError(f"the column {self.sha256[:12]} has no day {day}")

    def value(self, day: date, instrument: Instrument) -> FeatureValue | None:
        """그날 그 종목의 값. None은 계산할 수 없다는 답이고, 묻지 않은 날과 종목은 ToolColumnError."""
        self.require_day(day)
        values = self._days[day][1]
        is_ours = instrument.market is self.info.market
        if (
            not is_ours
            or instrument.asset_class is not AssetClass.STOCK
            or instrument.symbol not in values
        ):
            raise ToolColumnError(
                f"the column {self.sha256[:12]} was not computed for {instrument.symbol} on {day}"
            )
        return values[instrument.symbol]


def write_tool_column(
    folder: str | os.PathLike[str],
    info: ToolColumnInfo,
    days: Iterable[ToolColumnDay],
    *,
    expected_days: Sequence[date],
) -> str:
    """열 파일을 쓰고 그 SHA-256을 준다. 날이 expected_days와 다르면 쓰지 않고 ValueError.

    크기의 한도를 넘으면 ToolColumnTooLarge.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """
    if not isinstance(info, ToolColumnInfo):
        raise TypeError(f"info must be ToolColumnInfo, got {type(info).__name__}")
    if not expected_days:
        raise ValueError("a column needs at least one day")
    folder = Path(folder)
    descriptor, temporary = tempfile.mkstemp(prefix=".tool-column-", suffix=".tmp", dir=folder)
    try:
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(descriptor, "wb") as handle:
            for line in _column_lines(info, days, expected_days):
                size += len(line)
                if len(line) > _MAX_LINE_BYTES:
                    raise ToolColumnTooLarge("line")
                if size > _MAX_FILE_BYTES:
                    raise ToolColumnTooLarge("file")
                digest.update(line)
                handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        # 다 쓴 뒤에만 읽는 이름이 된다. 이름이 내용의 해시라 다른 열을 덮지 않는다.
        os.chmod(temporary, 0o644)
        os.replace(temporary, folder / _file_name(digest.hexdigest()))
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    _sync_folder(folder)
    return digest.hexdigest()


def read_tool_column(folder: str | os.PathLike[str], sha256: str) -> ToolColumn:
    """폴더에서 그 해시의 열 파일을 읽는다. 없거나 깨졌거나 해시가 다르면 ToolColumnError.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """
    _require_sha256(sha256, "sha256")
    path = Path(folder) / _file_name(sha256)
    # 링크를 따라가지 않고, 이름 있는 파이프에서 멈추지 않는다.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if path.is_symlink():
            raise ToolColumnError(f"{path} must not be a link")
        with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ToolColumnError(f"{path} must be a regular file")
            return _parse(handle, sha256)
    except ToolColumnError:
        raise
    except (OSError, LookupError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise ToolColumnError(f"cannot read the column {path}: {error}") from error


def required_tool_columns(features: Iterable[PartChoice]) -> tuple[str, ...]:
    """통계량들이 읽는 열 파일의 SHA-256. 이름순이고 겹치지 않으며, 없으면 빈 튜플이다.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """
    return tuple(sorted({str(choice.params["sha256"]) for choice in features if is_tool_column(choice)}))


def is_tool_column(choice: PartChoice) -> bool:
    """열 파일을 읽는 통계량이면 참.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """
    return isinstance(
        find_part(PartKind.FEATURE, choice.name), ToolColumnFeature | ToolPathFeature
    )


def read_tool_columns(
    folder: str | os.PathLike[str], features: Iterable[PartChoice]
) -> dict[str, ToolColumn]:
    """통계량들이 쓰는 열을 모두 읽어 SHA-256마다 준다. 쓰는 열이 없으면 폴더를 보지 않는다.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """
    columns: dict[str, ToolColumn] = {}
    for choice in features:
        if is_tool_column(choice):
            sha256 = str(choice.params["sha256"])
            if sha256 not in columns:
                columns[sha256] = read_tool_column(folder, sha256)
            find_tool_column(columns, choice)
    return columns


def find_tool_column(columns: Mapping[str, ToolColumn] | None, choice: PartChoice) -> ToolColumn:
    """통계량이 읽을 열. 넘기지 않았거나 머리가 설정값과 다르면 ToolColumnError.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """
    sha256 = str(choice.params["sha256"])
    column = (columns or {}).get(sha256)
    if column is None:
        raise ToolColumnError(f"{choice.name} needs the column file {sha256}, which was not given")
    if column.sha256 != sha256 or column.info.choice(sha256) != choice:
        raise ToolColumnError(f"the column {sha256[:12]} is not the one that {choice.name} names")
    return column


def _canonical_sha256(value: str) -> str:
    return _require_sha256(value, "value")


_HASH = ParameterSpec(type=str, to_canonical=_canonical_sha256)
_WINDOW = ParameterSpec(type=int, minimum=1, maximum=100_000)
_PARAMETERS = {"tool": _HASH, "key": _HASH, "sha256": _HASH, "window": _WINDOW}


def _column_name(params: Parameters) -> str:
    return f"tool_{str(params['tool'])[:16]}_{str(params['key'])[:8]}"


def _refuse_compute(name: str) -> Never:
    raise ToolColumnError(f"{name} has no code to run; its values come from a column file")


class ToolColumnFeature(StockFeature):
    """격리 안에서 계산해 둔 종목마다의 숫자.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """

    name = "tool_column"
    parameters = MappingProxyType(_PARAMETERS)

    def column(self, params: Parameters) -> str:
        """툴 ID와 열쇠의 앞자리로 만든 이름."""
        return _column_name(params)

    def window(self, params: Parameters) -> int:
        """툴이 밝힌 창."""
        return int(params["window"])

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """늘 거절한다. 값은 실행기가 열 파일에서 꺼낸다."""
        _refuse_compute(self.name)


class ToolPathFeature(SequenceFeature):
    """격리 안에서 계산해 둔 종목마다의 흐름.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """

    name = "tool_path"
    parameters = MappingProxyType(
        {
            **_PARAMETERS,
            "length": ParameterSpec(type=int, minimum=1, maximum=100_000),
            "needs_scaling": ParameterSpec(type=bool),
        }
    )

    def column(self, params: Parameters) -> str:
        """툴 ID와 열쇠의 앞자리로 만든 이름."""
        return _column_name(params)

    def window(self, params: Parameters) -> int:
        """툴이 밝힌 창."""
        return int(params["window"])

    def length(self, params: Parameters) -> int:
        """툴이 밝힌 흐름의 길이."""
        return int(params["length"])

    def needs_scaling(self, params: Parameters) -> bool:
        """툴이 밝힌 것."""
        return bool(params["needs_scaling"])

    def compute(self, history: StockHistory, params: Parameters) -> Sequence[float] | None:
        """늘 거절한다. 값은 실행기가 열 파일에서 꺼낸다."""
        _refuse_compute(self.name)


register_part(ToolColumnFeature())
register_part(ToolPathFeature())


def _column_lines(
    info: ToolColumnInfo, days: Iterable[ToolColumnDay], expected_days: Sequence[date]
) -> Iterator[bytes]:
    header = {"format": FORMAT, "format_version": FORMAT_VERSION, "key": info.key}
    yield _to_line(header | info.to_document())
    count = 0
    previous: date | None = None
    for item in days:
        if not isinstance(item, ToolColumnDay):
            raise TypeError(f"days must hold ToolColumnDay, got {type(item).__name__}")
        if not isinstance(item.day, date) or isinstance(item.day, datetime):
            raise TypeError(f"day must be date, got {type(item.day).__name__}")
        if previous is not None and item.day <= previous:
            raise ValueError(f"days must be strictly increasing, got {item.day} after {previous}")
        if count >= len(expected_days) or item.day != expected_days[count]:
            raise ValueError(f"the column must have exactly the expected days, got {item.day}")
        _require_sha256(item.fingerprint, "fingerprint")
        values = {}
        for instrument, value in item.values.items():
            if (
                not isinstance(instrument, Instrument)
                or instrument.market is not info.market
                or instrument.asset_class is not AssetClass.STOCK
            ):
                raise ValueError(f"{instrument} is not a stock of {info.market}")
            if value is not None and info.length is not None:
                value = list(value) if isinstance(value, Sequence) else value
            values[instrument.symbol] = _require_value(value, info.length)
        yield _to_line(
            {"date": item.day.isoformat(), "fingerprint": item.fingerprint, "values": values}
        )
        previous = item.day
        count += 1
    if count != len(expected_days):
        raise ValueError(f"the column has no day {expected_days[count]}")
    yield _to_line({"days": count})


def _parse(handle: BinaryIO, sha256: str) -> ToolColumn:
    digest = hashlib.sha256()
    size = 0

    def next_line() -> dict[str, Any]:
        nonlocal size
        line = handle.readline(_MAX_LINE_BYTES + 1)
        size += len(line)
        if len(line) > _MAX_LINE_BYTES or size > _MAX_FILE_BYTES:
            raise ToolColumnError("the column is too large")
        if not line.endswith(b"\n"):
            raise ToolColumnError("the column file is cut off")
        digest.update(line)
        document = json.loads(
            line.decode("utf-8"), object_pairs_hook=_without_repeats, parse_constant=_refuse_constant
        )
        if not isinstance(document, dict):
            raise ToolColumnError("every line must be a JSON object")
        return document

    info = _info_from_document(next_line())
    days: dict[date, tuple[str, Mapping[str, FeatureValue | None]]] = {}
    previous: date | None = None
    while True:
        document = next_line()
        if set(document) == {"days"}:
            if type(document["days"]) is not int or document["days"] != len(days) or not days:
                raise ToolColumnError(f"the column has {len(days)} days, not {document['days']}")
            break
        if set(document) != {"date", "fingerprint", "values"}:
            raise ToolColumnError(f"a day must not have the keys {sorted(document)}")
        day = date.fromisoformat(document["date"])
        if day.isoformat() != document["date"]:
            raise ToolColumnError(f"the date must be YYYY-MM-DD, got {document['date']}")
        if previous is not None and day <= previous:
            raise ToolColumnError(f"days must be strictly increasing, got {day} after {previous}")
        if not isinstance(document["values"], dict):
            raise ToolColumnError(f"values on {day} must be a JSON object")
        values: dict[str, FeatureValue | None] = {}
        for symbol, value in document["values"].items():
            checked = _require_value(value, info.length)
            values[symbol] = FloatSequence(checked) if isinstance(checked, list) else checked
        days[day] = (_require_sha256(document["fingerprint"], "fingerprint"), values)
        previous = day
    if handle.read(1):
        raise ToolColumnError("the column file goes on after its last line")
    if digest.hexdigest() != sha256:
        raise ToolColumnError(f"the content does not match its hash {sha256}")
    return ToolColumn(info, sha256, days)


def _info_from_document(document: dict[str, Any]) -> ToolColumnInfo:
    if document.get("format") != FORMAT:
        raise ToolColumnError(f"format must be {FORMAT!r}, got {document.get('format')!r}")
    version = document.get("format_version")
    if type(version) is not int or version != FORMAT_VERSION:
        raise ToolColumnError(f"format_version must be {FORMAT_VERSION}, got {version!r}")
    if set(document) != _HEADER_KEYS:
        raise ToolColumnError(f"the first line must have the keys {sorted(_HEADER_KEYS)}")
    universe = document["universe"]
    if not isinstance(universe, dict) or set(universe) != {"name", "params"}:
        raise ToolColumnError("universe must have a name and params")
    fields = {
        name: document[name]
        for name in _HEADER_KEYS - {"format", "format_version", "key", "universe", "market"}
    }
    info = ToolColumnInfo(
        **fields,
        universe=PartChoice(universe["name"], universe["params"]),
        market=Market(document["market"]),
    )
    if document["key"] != info.key:
        raise ToolColumnError("the key does not match the first line")
    return info


def _require_value(value: object, length: int | None) -> float | list[float] | None:
    """값 하나를 검사한다. 정수와 참·거짓은 실수로 바꾸지 않고 거절한다."""
    if value is None:
        return None
    if length is None:
        if type(value) is not float or not math.isfinite(value):
            raise ValueError(f"a value must be a finite float or null, got {value!r}")
        return value
    if not isinstance(value, list) or len(value) != length:
        raise ValueError(f"a value must be a list of {length} floats or null")
    for item in value:
        if type(item) is not float or not math.isfinite(item):
            raise ValueError(f"a value must be a finite float, got {item!r}")
    return value


def _require_sha256(value: object, name: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{name} must be 64 lowercase hex digits, got {value!r}")
    return value


def _require_count(value: object, name: str) -> None:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive int, got {value!r}")


def _copy_params(params: object, name: str) -> Parameters:
    if not isinstance(params, Mapping):
        raise TypeError(f"{name} must be a mapping, got {type(params).__name__}")
    for key, value in params.items():
        if not isinstance(key, str) or type(value) not in (bool, int, float, str):
            raise TypeError(f"{name} must map names to plain values, got {key!r}: {value!r}")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{name} must be finite, got {key!r}: {value!r}")
    return MappingProxyType({key: params[key] for key in sorted(params)})


def _file_name(sha256: str) -> str:
    return f"{sha256}.jsonl"


def _to_line(document: Mapping[str, Any]) -> bytes:
    text = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return text.encode("utf-8") + b"\n"


def _without_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ToolColumnError("a line has a repeated key")
    return result


def _refuse_constant(text: str) -> Never:
    raise ToolColumnError(f"a value must be finite, got {text}")


def _sync_folder(folder: Path) -> None:
    # 바꾼 이름까지 디스크에 남긴다. 폴더를 열 수 없는 운영체제에서는 건너뛴다.
    if os.name != "posix":
        return
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
