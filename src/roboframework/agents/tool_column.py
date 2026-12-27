"""합격한 코드 툴로 열 파일 하나를 만드는 명령: `python -m roboframework.agents.tool_column <툴 ID> <설정값의 차례>`.

실제 시세의 하루치씩을 격리 안의 부품에 묻고, 모든 날을 한 번 더 물어 견준 뒤에만 파일을 쓴다. 부품을 이 프로세스에서
가져오거나 부르지 않고, 어느 날을 물을 때에도 그날 뒤의 값을 보내지 않는다. 제안 실행기가 계산 창 안에서 부른다.

@doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import secrets
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

from roboframework.agents.env import refuse_forbidden
from roboframework.agents.errors import AgentError, AgentRefused
from roboframework.agents.paths import AgentPaths, agents_root, check_folders
from roboframework.agents.tool_check import EXIT_UNAVAILABLE, OpenSession
from roboframework.agents.tool_code import (
    RUNNER_MODULE,
    cpu_name,
    make_versions,
    read_runner_code,
    write_code,
)
from roboframework.agents.tool_files import (
    ToolExample,
    ToolStatus,
    load_code_tool,
    tool_status,
    write_record,
)
from roboframework.agents.tool_judge import (
    PartRejected,
    Question,
    Value,
    check_description,
    describe_question,
    read_values,
)
from roboframework.features import (
    DailySeries,
    PartChoice,
    PartKind,
    ToolColumnDay,
    ToolColumnError,
    ToolColumnInfo,
    UniverseRule,
    find_part,
    read_tool_column,
    write_tool_column,
)
from roboframework.features.selected import universe_candidates
from roboframework.features.sequence import FeatureValue, FloatSequence
from roboframework.features.series import Calendar, align_all
from roboframework.features.tool_columns import FORMAT, FORMAT_VERSION, ToolColumn
from roboframework.isolation import (
    SandboxCrashed,
    SandboxLimits,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxSpec,
    SandboxTimeout,
    SandboxUnavailable,
    default_work_root,
    image_id,
    open_session,
    session_command,
)
from roboframework.market import Instrument, Market

# 컨테이너 하나의 한도. 열 하나에 많으면 둘이라 벽시계는 모두 30분이다.
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
COLUMN_LIMITS = SandboxLimits(
    wall_seconds=900.0,
    answer_seconds=60.0,
    memory_mb=2048,
    cpus=1.0,
    pids=64,
    tmp_mb=64,
    output_mb=16,
    file_mb=16,
    stdout_kb=64,
)
# 앞선 열 파일이 깨졌을 때의 까닭. 뒤에 `:<파일 이름>`이 붙는다.
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
BROKEN_COLUMN = "broken_column"
# 열 파일 하나의 한도(features/tool_columns.py가 읽고 쓰는 한도와 같다)와, 묻기 앞의 어림에서 값 하나의 글자 수.
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
COLUMN_MAX_BYTES = 2**30
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
VALUE_BYTES = 20
# 값 말고 종목 하나(코드와 기호)와 하루(날짜, 지문)에 드는 글자 수.
_STOCK_BYTES = 12
_DAY_BYTES = 128
_TOO_LARGE = "too_large"
# 종목군 크기의 몇 배까지 물을지.
_ASKED_TIMES = 2
_EXIT_REFUSED = 2
_MAX_HEADER_BYTES = 64 * 1024
_FAILURES = {
    SandboxTimeout: "timeout",
    SandboxMemoryExceeded: "memory",
    SandboxCrashed: "crashed",
    SandboxProtocolError: "bad_answer",
    SandboxOutputTooLarge: "too_much_output",
}


@dataclass(frozen=True)
class OpenMarket:
    """열린 구간의 끝까지만 담은 시세. 거래일은 시세의 첫 거래일부터다.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """

    days: tuple[dt.date, ...]
    series: Mapping[Instrument, DailySeries]


@dataclass(frozen=True)
class ColumnOutcome:
    """열 만들기의 결과. part는 실험 파일에 적을 통계량이고, 쓸 열이 없으면 None이다.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """

    tool: str
    example: int
    status: str
    reason: str | None = None
    part: dict[str, Any] | None = None
    # 첫 번째 셈에서 물은 날의 수와, 두 번째 셈을 시작한 자리(창이 찬 첫날이 0). 묻지 않았으면 0과 None.
    asked: int = 0
    start: int | None = None


class _Failed(Exception):
    """열을 만들지 못했다. 툴의 상태는 그대로다."""


class _Unstable(Exception):
    """같은 줄에 다른 답을 했다. 어긋난 날의 지문을 담는다."""


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """열 하나를 만들고 JSON 한 줄을 찍는다. 안에서 나온 글은 찍지 않는다. 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.tool_column")
    parser.add_argument("tool_id")
    parser.add_argument("example", type=int)
    parser.add_argument("--universe")
    for name in ("--data-dir", "--settings", "--tool-columns-dir"):
        parser.add_argument(name, type=Path, required=True)
    options = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    try:
        refuse_forbidden(env)
        paths = AgentPaths(agents_root(env))
        check_folders(paths)
        if paths.stopped():
            raise AgentRefused("the agents are stopped")
        outcome = make_column(
            paths,
            options.tool_id,
            options.example,
            universe=_read_universe(options.universe),
            folder=options.tool_columns_dir,
            load_market=lambda external: open_market(options.data_dir, options.settings, external),
            image=image_id(),
            cpu=cpu_name(),
            work_root=default_work_root(env),
        )
    except AgentError as error:
        print(f"refused: {error}", file=sys.stderr)
        return _EXIT_REFUSED
    except SandboxUnavailable as error:
        print(f"unavailable: {error}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    print(json.dumps(asdict(outcome)))
    return 1 if outcome.status == "failed" else 0


def open_market(data_dir: Path, settings_file: Path, external: Sequence[str]) -> OpenMarket:
    """저장소에서 열린 구간의 시세를 연다. 구간은 실험 명령과 같은 함수와 같은 연구 설정으로 정한다.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """
    # 이 모듈을 가져오는 제안 실행기가 잠긴 구간을 다루는 코드까지 가져오지 않게 여기서 가져온다.
    from roboframework.backtest import PastMarketData, ResearchSettings, StoredDailyMarketData, split_holdout

    settings = ResearchSettings.from_json(settings_file.read_text(encoding="utf-8"))
    today = dt.datetime.now(Market.KR.timezone).date()
    data = StoredDailyMarketData(data_dir, end=today)
    split = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days)
    past = PastMarketData(data, split.open_end)
    return OpenMarket(past.trading_days(), past.daily_series(external=external))


def make_column(
    paths: AgentPaths,
    tool_id: str,
    number: int,
    *,
    universe: PartChoice,
    folder: Path,
    load_market: Callable[[Sequence[str]], OpenMarket],
    image: str,
    cpu: str,
    work_root: Path,
    open_container: OpenSession = open_session,
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    draw_start: Callable[[int], int] = lambda count: 1 + secrets.randbelow(count - 1),
) -> ColumnOutcome:
    """툴의 number번째 설정값으로 열 파일을 만들거나, 그대로 쓸 수 있는 파일을 찾는다.

    같은 줄에 다른 답을 한 툴은 `unstable`로 기록하고 파일을 쓰지 않는다. draw_start는 날의 수를 받아 두 번째 셈을
    시작할 자리(1부터)를 준다. 기계 탓(SandboxUnavailable)은 그대로 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """
    code = read_runner_code()
    versions = make_versions(code, image, cpu)
    if tool_status(paths, tool_id, versions.check) is not ToolStatus.REGISTERED:
        return ColumnOutcome(tool_id, number, "not_registered")
    tool = load_code_tool(paths, tool_id)
    if not 0 <= number < len(tool.examples):
        raise AgentRefused(f"the tool has no example {number}")
    example = tool.examples[number]
    rule = cast(UniverseRule, find_part(PartKind.UNIVERSE, universe.name))
    info = ToolColumnInfo(
        tool=tool_id,
        params=example.params,
        calculation=versions.compute,
        universe=universe,
        universe_revision=rule.revision,
        market=Market.KR,
        window=example.window,
        length=example.length,
        # 부품의 말을 믿지 않고 늘 학습 자료로 크기를 맞추게 한다.
        needs_scaling=example.length is not None,
    )
    folder.mkdir(parents=True, exist_ok=True)
    try:
        files = _earlier_files(folder, info)
    except _Failed as error:
        return ColumnOutcome(tool_id, number, "failed", str(error))
    lines = _Lines(tool_id, example, load_market(example.external_inputs), universe)
    start: int | None = None
    with tempfile.TemporaryDirectory(prefix="tool-column-") as inside:
        write_code(Path(inside), code, tool.part)
        spec = SandboxSpec(
            image=image,
            command=session_command(RUNNER_MODULE, "answer"),
            code_source=Path(inside),
            work_root=work_root,
            limits=COLUMN_LIMITS,
        )
        asker = _Asker(spec, tool.feature_kind, example, open_container)
        try:
            if not lines.full:
                raise _Failed("no_days")
            newest = next((sha for sha, key in files if key == info.key), None)
            days, kept_bytes = {}, 0
            if newest is not None:
                column = _read(folder, newest)
                days = _kept_days(column, lines)
                # 이을 날의 몫만 센다. 달라진 날은 아래에서 새로 물을 날로 센다.
                kept_bytes = (folder / f"{newest}.jsonl").stat().st_size * len(days) // len(column.days)
            fresh = [position for position in range(len(lines.days)) if position not in days]
            if newest is not None and not fresh and _has_same_days(folder, newest, lines):
                return ColumnOutcome(tool_id, number, "reused", part=_to_part(info, newest))
            days |= {place: lines.empty_day(place) for place in fresh if place < lines.first}
            asked = [place for place in fresh if place >= lines.first]
            if kept_bytes + sum(lines.size(place) for place in fresh) > COLUMN_MAX_BYTES:
                raise _Failed(_TOO_LARGE)
            for sha, _ in files:
                if sha != newest:
                    _read(folder, sha)  # 깨졌으면 셈하기 앞에 멈춘다
            days |= asker.ask(lines, asked)
            start = draw_start(len(lines.full)) if len(lines.full) > 1 else 0
            turned = [*lines.full[start:], *lines.full[:start]]
            asker.ask(lines, turned, days)
            for sha, _ in files:
                if sha != newest:
                    _require_same(_read(folder, sha), days.values())
            made = _write(folder, info, [days[place] for place in range(len(lines.days))], lines.days)
        except _Failed as error:
            return ColumnOutcome(tool_id, number, "failed", str(error))
        except _Unstable as error:
            write_record(
                paths,
                tool_id,
                {
                    "kind": "column",
                    "result": "unstable",
                    "key": info.key,
                    "example": number,
                    "fingerprint": str(error),
                    "second_start": start,
                    "compute_version": versions.compute,
                    "finished_at": now().isoformat(),
                },
            )
            return ColumnOutcome(tool_id, number, "unstable", "different_answer", start=start)
    return ColumnOutcome(tool_id, number, "made", part=_to_part(info, made), asked=len(asked), start=start)


def column_header(folder: Path, sha256: str) -> dict[str, Any] | None:
    """열 파일의 머리만 읽는다. 읽을 수 없으면 None. 내용의 해시는 보지 않으므로 값을 쓸 때는 read_tool_column으로 읽는다.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """
    try:
        with open(folder / f"{sha256}.jsonl", "rb") as handle:
            header = json.loads(handle.readline(_MAX_HEADER_BYTES))
    except (OSError, ValueError, RecursionError):
        return None
    return header if isinstance(header, dict) and header.get("format") == FORMAT else None


class _Lines:
    """날의 자리마다 물을 종목과 줄. 그날에서 끝나는 창만 줄에 담는다."""

    def __init__(self, tool_id: str, example: ToolExample, market: OpenMarket, universe: PartChoice) -> None:
        self.days = market.days
        # 창이 찬 첫날의 자리
        self.first = example.window - 1
        self.full = range(self.first, len(self.days))
        self._tool_id = tool_id
        self._example = example
        rule = cast(UniverseRule, find_part(PartKind.UNIVERSE, universe.name))
        self._limit = _ASKED_TIMES * rule.size(universe.params)
        self._candidates = universe_candidates(
            self.days, market.series, self.days, universe=universe, limit=max(len(market.series), 1)
        )
        calendar = Calendar(self.days)
        self._stocks = align_all(calendar, market.series)
        self._splits: dict[Instrument, dict[int, Fraction]] = {
            stock: {
                calendar.position(day): factor
                for day, factor in zip(series.days, series.share_factors, strict=True)
                if factor != 1
            }
            for stock, series in market.series.items()
        }

    def size(self, position: int) -> int:
        """그날의 줄이 열 파일에서 차지할 크기의 어림."""
        count = len(self._candidates[self.days[position]])
        if position < self.first:
            return _DAY_BYTES + count * _STOCK_BYTES
        return _DAY_BYTES + min(count, self._limit) * (_STOCK_BYTES + VALUE_BYTES * (self._example.length or 1))

    def question(self, position: int) -> tuple[Question, str]:
        """그날의 물음과 지문."""
        day = self.days[position]
        stocks = list(self._candidates[day][: self._limit])
        # 툴과 날짜로만 정해, 날이 늘어도 옛 날의 줄이 그대로다.
        seed = hashlib.sha256(f"{self._tool_id}:{day.isoformat()}".encode()).hexdigest()
        random.Random(seed).shuffle(stocks)
        message = {
            "type": "values",
            "params": dict(self._example.params),
            "window": self._example.window,
            "stocks": [self._stock(stock, position) for stock in stocks],
            "position": self._example.window - 1,
            "order": list(range(len(stocks))),
        }
        return Question(message, tuple(stocks)), _sha256(message)

    def empty_day(self, position: int) -> ToolColumnDay:
        """창이 차지 않은 날. 그날 거래된 종목 모두가 빈값이다."""
        day = self.days[position]
        stocks = self._candidates[day]
        return ToolColumnDay(day, _sha256(sorted(stock.symbol for stock in stocks)), dict.fromkeys(stocks))

    def _stock(self, stock: Instrument, position: int) -> dict[str, Any]:
        first, stop = position + 1 - self._example.window, position + 1
        aligned = self._stocks[stock]
        return {
            "closes": aligned.closes[first:stop],
            "volumes": aligned.volumes[first:stop],
            "splits": [
                [place - first, factor.numerator, factor.denominator]
                for place, factor in sorted(self._splits[stock].items())
                if first <= place < stop
            ],
            "external": {
                name: aligned.external[name][first:stop] for name in self._example.external_inputs
            },
        }


@dataclass
class _Asker:
    spec: SandboxSpec
    kind: str
    example: ToolExample
    open_container: OpenSession

    def ask(
        self, lines: _Lines, positions: Sequence[int], expected: Mapping[int, ToolColumnDay] | None = None
    ) -> dict[int, ToolColumnDay]:
        """새 컨테이너 하나에 받은 차례대로 하루씩 묻는다. expected를 주면 그 값과 다른 첫 날에 _Unstable."""
        found: dict[int, ToolColumnDay] = {}
        if not positions:
            return found
        try:
            with self.open_container(self.spec) as session:
                check_description(session.ask(describe_question(self.example)), self.kind, self.example)
                for position in positions:
                    question, fingerprint = lines.question(position)
                    values: dict[Any, FeatureValue | None] = {}
                    if question.keys:
                        answer = session.ask(question.message)
                        found_values = read_values(answer, question, self.example.length)
                        values = {key: _to_stored(value) for key, value in found_values.items()}
                    day = ToolColumnDay(lines.days[position], fingerprint, values)
                    if expected is None:
                        found[position] = day
                    elif not _is_same(day, expected[position].values):
                        raise _Unstable(fingerprint)
        except PartRejected as error:
            raise _Failed(error.reason) from None
        except tuple(_FAILURES) as error:
            raise _Failed(_FAILURES[type(error)]) from None
        return found


def _to_stored(value: Value) -> FeatureValue | None:
    """열에서 읽는 모양으로 바꾼다. 흐름은 실험이 단정밀도로 읽으므로, 옛 파일과 견줄 수 있게 여기서 맞춘다."""
    if not isinstance(value, tuple):
        return value
    try:
        return FloatSequence(value)
    except (OverflowError, ValueError):
        raise PartRejected("bad_value") from None


def _read_universe(text: str | None) -> PartChoice:
    if text is None:
        # 검사 파일에는 종목군이 없고, 검사는 늘 기본 종목군을 쓴다.
        from roboframework.backtest.base_universe import BASE_UNIVERSE

        return BASE_UNIVERSE
    try:
        content = json.loads(text)
        return PartChoice(content["name"], content["params"]).normalized(PartKind.UNIVERSE)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as error:
        raise AgentRefused(f"the universe is wrong: {type(error).__name__}") from None


def _earlier_files(folder: Path, info: ToolColumnInfo) -> list[tuple[str, str]]:
    """툴, 설정값, 계산 판이 같은 파일의 (해시, 열쇠). 새것부터다. 머리를 읽을 수 없는 파일이 있으면 _Failed."""
    wanted = info.to_document()
    names = ("tool", "params", "calculation", "market")
    found = []
    for path in folder.glob("*.jsonl"):
        header = column_header(folder, path.stem)
        if header is None or not _is_whole(header):
            # 어느 툴의 것인지 모르는 채로 빼면 견줄 파일을 조용히 놓친다.
            raise _Failed(f"{BROKEN_COLUMN}:{path.stem[:64]}")
        if all(_text(header.get(name)) == _text(wanted[name]) for name in names):
            found.append((path.stat().st_mtime_ns, path.stem, str(header.get("key"))))
    return [(sha, key) for _, sha, key in sorted(found, reverse=True)]


def _is_whole(header: Mapping[str, Any]) -> bool:
    """머리의 칸이 모두 있고, 칸에서 셈한 열쇠가 적힌 열쇠와 같은가."""
    try:
        universe = header["universe"]
        info = ToolColumnInfo(
            tool=header["tool"],
            params=header["params"],
            calculation=header["calculation"],
            universe=PartChoice(universe["name"], universe["params"]),
            universe_revision=header["universe_revision"],
            market=Market(header["market"]),
            window=header["window"],
            length=header["length"],
            needs_scaling=header["needs_scaling"],
        )
        return header["format_version"] == FORMAT_VERSION and info.key == header["key"]
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _read(folder: Path, sha256: str) -> ToolColumn:
    try:
        return read_tool_column(folder, sha256)
    except ToolColumnError:
        # 견줄 수 없는 채로 새로 뽑지 않는다. 사람이 보게 한다.
        raise _Failed(f"{BROKEN_COLUMN}:{sha256}") from None


def _write(folder: Path, info: ToolColumnInfo, days: Sequence[ToolColumnDay], expected: Sequence[dt.date]) -> str:
    try:
        return write_tool_column(folder, info, days, expected_days=expected)
    except ValueError as error:
        if str(error) != "the column is too large":
            raise
        raise _Failed(_TOO_LARGE) from None


def _kept_days(column: ToolColumn, lines: _Lines) -> dict[int, ToolColumnDay]:
    """옛 파일에서 지문이 같아 그대로 쓸 날."""
    known = set(column.days)
    kept = {}
    for position, day in enumerate(lines.days):
        if day not in known:
            continue
        if position < lines.first:
            now = lines.empty_day(position)
            stocks, fingerprint = tuple(now.values), now.fingerprint
        else:
            question, fingerprint = lines.question(position)
            stocks = cast(tuple[Instrument, ...], question.keys)
        if column.fingerprint(day) != fingerprint:
            continue
        try:
            values = {stock: column.value(day, stock) for stock in stocks}
        except ToolColumnError:
            continue
        kept[position] = ToolColumnDay(day, fingerprint, values)
    return kept


def _has_same_days(folder: Path, sha256: str, lines: _Lines) -> bool:
    return _read(folder, sha256).days == tuple(lines.days)


def _require_same(column: ToolColumn, days: Iterable[ToolColumnDay]) -> None:
    """지문이 같은 날의 값이 앞선 파일과 비트까지 같은지 본다."""
    known = set(column.days)
    for day in days:
        if day.day not in known or column.fingerprint(day.day) != day.fingerprint:
            continue
        try:
            earlier = {stock: column.value(day.day, stock) for stock in day.values}
        except ToolColumnError:
            continue
        if not _is_same(day, earlier):
            raise _Unstable(day.fingerprint)


def _is_same(day: ToolColumnDay, values: Mapping[Instrument, Any]) -> bool:
    if day.values.keys() != values.keys():
        return False
    return all(_bits(value) == _bits(values[stock]) for stock, value in day.values.items())


def _bits(value: Any) -> object:
    # -0.0과 0.0은 같다고 하므로 글자로 견준다. 실수의 글자는 하나로 되돌아간다.
    if value is None:
        return None
    if isinstance(value, float):
        return repr(value)
    return tuple(repr(float(item)) for item in value)


def _to_part(info: ToolColumnInfo, sha256: str) -> dict[str, Any]:
    choice = info.choice(sha256)
    return {"name": choice.name, "params": dict(choice.params)}


def _sha256(content: object) -> str:
    return hashlib.sha256(_text(content).encode("utf-8")).hexdigest()


def _text(content: object) -> str:
    return json.dumps(content, sort_keys=True, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    sys.exit(main())
