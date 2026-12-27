"""합격한 코드 툴로 열 만들기(19.7): 값, 보내는 줄, 두 번 셈하기, 잇기, 실패.

docker를 쓰지 않는다. 시세와 부품은 이 파일과 test_tool_check가 지어낸 것이다.

@doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
"""

import datetime as dt
import json
import os
import random
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.agents import AgentPaths, tool_column
from roboframework.agents.tool_check import EXIT_UNAVAILABLE
from roboframework.agents.tool_code import make_versions, read_runner_code
from roboframework.agents.tool_column import ColumnOutcome, OpenMarket, main, make_column, open_market
from roboframework.agents.tool_files import ToolStatus, load_code_tool, read_records, tool_status, write_record
from roboframework.features import (
    tool_columns,
    DailySeries,
    PartChoice,
    PartKind,
    StockHistory,
    ToolColumnDay,
    ToolColumnInfo,
    find_part,
    read_tool_column,
    write_tool_column,
)
from roboframework.features.history import StockTrack
from roboframework.features.selected import universe_candidates
from roboframework.features.sequence import FloatSequence
from roboframework.features.series import Calendar, align_all
from roboframework.features.tool_columns import ToolColumn
from roboframework.isolation.errors import (
    SandboxCrashed,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxTimeout,
    SandboxUnavailable,
)
from roboframework.isolation.limits import SandboxSpec
from roboframework.market import AssetClass, Instrument, Market

from .test_tool_check import (
    BORROWED,
    CPU,
    IMAGE,
    MOMENTUM,
    PATH,
    VOLATILITY,
    FakeContainer,
    World,
    example,
)

UNIVERSE = PartChoice("top_trading_value", {"days": 3, "size": 2}).normalized(PartKind.UNIVERSE)
STOCKS = [Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(1, 8)]
DAY0 = dt.date(2024, 3, 4)
WINDOW = 26

type Respond = Callable[[Mapping[str, Any]], dict[str, Any]]


def make_market(count: int, *, changed: Mapping[tuple[int, int], int] | None = None) -> OpenMarket:
    """종목 일곱의 시세. 분할, 거래정지, 늦은 상장이 하나씩 있다. changed는 (종목, 날)의 종가를 바꾼다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    days = tuple(DAY0 + dt.timedelta(days=offset) for offset in range(count))
    series = {}
    for index, stock in enumerate(STOCKS):
        rng = random.Random(index)
        closes: list[Decimal | None] = []
        volumes: list[Decimal | None] = []
        price = 1000 * (index + 2)
        for day in range(count):
            price += rng.randrange(-30, 31)
            is_traded = not (index == 3 and 30 <= day < 33 or index == 5 and day < 10)
            close = (changed or {}).get((index, day), price)
            volume = rng.randrange(500, 1500)
            closes.append(Decimal(close) if is_traded else None)
            volumes.append(Decimal(volume) if is_traded else None)
        series[stock] = DailySeries(
            days=days, closes=closes, volumes=volumes,
            share_factors=[Fraction(2) if (index, day) == (6, 34) else Fraction(1) for day in range(count)],
            external={"credit_ratio": [Decimal(rng.randrange(1, 99)) / 10 for _ in range(count)]},
        )
    return OpenMarket(days, series)


class Maker:
    """합격한 툴로 열을 만드는 자리. 컨테이너는 World의 것이거나 정해 준 흉내다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """

    def __init__(self, root: Path) -> None:
        self.world = World(root)
        self.folder = root / "tool_columns"
        self.asked: list[list[dict[str, Any]]] = []

    @property
    def paths(self) -> AgentPaths:
        """에이전트 폴더."""
        return self.world.paths

    def add(self, source: str = MOMENTUM, item: Mapping[str, Any] | None = None, *, kind: str = "stock",
            image: str = IMAGE) -> str:
        """합격한 툴 하나."""
        tool_id = self.world.add(source, item or example(5), kind=kind)
        self.pass_check(tool_id, image)
        return tool_id

    def pass_check(self, tool_id: str, image: str = IMAGE) -> None:
        """그 이미지의 판으로 합격한 기록을 남긴다."""
        versions = make_versions(read_runner_code(), image, CPU)
        write_record(self.paths, tool_id, {
            "kind": "check", "result": "passed", "check_version": versions.check,
            "tool_sha256": load_code_tool(self.paths, tool_id).tool_sha256})

    def make(self, tool_id: str, market: OpenMarket, start: Respond | Callable[[], Respond] | None = None,
             *, image: str = IMAGE, turn: int = 4) -> ColumnOutcome:
        """열 하나. start는 컨테이너마다 새로 부르는, 답하는 함수를 만드는 함수다."""
        self.asked = []

        def open_container(spec: SandboxSpec) -> AbstractContextManager[Any]:
            if start is None:
                self.asked.append([])
                self.world.sent = self.asked
                return self.world.open(spec)
            respond = start()  # type: ignore[call-arg]
            log: list[dict[str, Any]] = []
            self.asked.append(log)

            def answer(message: Mapping[str, Any]) -> dict[str, Any]:
                log.append(json.loads(json.dumps(message)))
                return respond(message)

            return FakeContainer(answer)

        return make_column(self.paths, tool_id, 0, universe=UNIVERSE, folder=self.folder,
                           load_market=lambda external: market, image=image, cpu=CPU,
                           work_root=Path("/nonexistent"), open_container=open_container,
                           draw_start=lambda count: turn)

    def read(self, outcome: ColumnOutcome) -> ToolColumn:
        """만든 파일."""
        assert outcome.part is not None, outcome
        return read_tool_column(self.folder, outcome.part["params"]["sha256"])

    def files(self) -> set[str]:
        """폴더에 있는 이름."""
        return set(os.listdir(self.folder)) if self.folder.exists() else set()

    def status(self, tool_id: str) -> ToolStatus:
        """처음 판으로 본 상태."""
        return tool_status(self.paths, tool_id, make_versions(read_runner_code(), IMAGE, CPU).check)


@pytest.fixture
def maker(tmp_path: Path) -> Maker:
    """시험마다 새 자리.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return Maker(tmp_path)


def describe(message: Mapping[str, Any]) -> dict[str, Any]:
    """example(5)를 밝힌 답.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return {"kind": "stock", "window": WINDOW, "length": None, "external_inputs": [], "indexes": []}


def last_closes(message: Mapping[str, Any]) -> dict[str, Any]:
    """그날의 종가를 답하는 얌전한 흉내.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    if message["type"] == "describe":
        return describe(message)
    return {"values": [message["stocks"][index]["closes"][message["position"]] for index in message["order"]]}


def honest() -> Respond:
    """컨테이너마다 얌전한 흉내.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return last_closes


def _bend(is_bent: Callable[[int], bool], by: float = 1.0) -> Respond:
    # 몇 번째로 물은 날인지로 정해 답을 비튼다.
    count = iter(range(10_000))

    def respond(message: Mapping[str, Any]) -> dict[str, Any]:
        answer = last_closes(message)
        if message["type"] == "values" and is_bent(next(count)):
            answer["values"][0] += by
        return answer

    return respond


# 값


@pytest.mark.parametrize(("source", "item", "kind", "part"), [
    (VOLATILITY, example(5), "stock", None),
    (MOMENTUM, example(5), "stock", PartChoice("momentum", {"days": 5, "skip_days": 0})),
    (PATH, example(6, window=6, length=6), "sequence", None),
    (BORROWED, example(2, external_inputs=["credit_ratio"]), "stock", None),
], ids=["volatility", "momentum", "path", "borrowed"])
def test_the_column_has_the_values_of_the_part(
    maker: Maker, source: str, item: dict[str, Any], kind: str, part: PartChoice | None
) -> None:
    """진짜 안쪽 도우미가 낸 열이, 시세 전체를 둔 채 호스트에서 바로 계산한 값과 비트까지 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    market = make_market(42)
    outcome = maker.make(maker.add(source, item, kind=kind), market)
    assert (outcome.status, outcome.asked) == ("made", 42 - item["window"] + 1)
    column = maker.read(outcome)
    assert column.days == market.days
    calendar = Calendar(market.days)
    aligned = align_all(calendar, market.series)
    namespace: dict[str, Any] = {}
    exec(source, namespace)  # 이 파일이 지어낸 부품이다.
    own = namespace["Made"]()
    checked = 0
    for position, day in enumerate(market.days):
        traded = [stock for stock in STOCKS if aligned[stock].closes[position] is not None]
        if position < item["window"] - 1:
            assert all(column.value(day, stock) is None for stock in traded)
            continue
        asked = 0
        for stock in traded:
            history = StockHistory(StockTrack(aligned[stock]), position, item["window"])
            try:
                value = column.value(day, stock)
            except ValueError:
                continue
            asked += 1
            expected = own.compute(history, item["params"])
            if part is not None:
                base = find_part(PartKind.FEATURE, part.name)
                assert expected == base.compute(history, part.params)  # type: ignore[attr-defined]
            assert (list(value) if kind == "sequence" and value is not None else value) == (  # type: ignore[arg-type]
                list(FloatSequence(expected)) if kind == "sequence" and expected is not None else expected)
            checked += value is not None
        assert asked == 4  # 종목군 크기 둘의 두 배
    assert checked > 30
    assert outcome.part is not None
    assert outcome.part["name"] == ("tool_path" if kind == "sequence" else "tool_column")
    if kind == "sequence":
        assert outcome.part["params"]["needs_scaling"] is True


# 보내는 줄


def test_no_later_value_is_ever_sent(maker: Maker) -> None:
    """어느 날을 묻는 때에도 줄에는 그날에서 끝나는 창만 있고, 날짜와 종목 코드가 없다. 뒤의 시세를 바꿔도 앞날의 줄은 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    market = make_market(40)
    tool_id = maker.add()
    assert maker.make(tool_id, market, honest).status == "made"
    first, second = maker.asked
    aligned = align_all(Calendar(market.days), market.series)
    order = [*range(WINDOW - 1, 40)]
    assert len(first) == len(second) == len(order) + 1
    for position, message in zip(order, first[1:], strict=True):
        assert set(message) == {"type", "params", "window", "stocks", "position", "order"}
        assert message["position"] == WINDOW - 1 and len(message["stocks"]) == 4
        windows = [aligned[stock].closes[position - WINDOW + 1 : position + 1] for stock in STOCKS]
        for stock in message["stocks"]:
            assert len(stock["closes"]) == len(stock["volumes"]) == WINDOW and stock["closes"] in windows
            assert all(0 <= place < WINDOW for place, _, _ in stock["splits"])
    text = json.dumps(maker.asked)
    assert "2024" not in text and not any(stock.symbol in text for stock in STOCKS)
    # 두 번째는 정한 자리에서 시작해 끝까지, 이어 첫날부터다.
    assert second[1:] == [*first[5:], *first[1:5]]
    # 종목의 자리는 날마다 섞여, 점수의 차례를 알 수 없다.
    ranked = universe_candidates(market.days, market.series, market.days, universe=UNIVERSE, limit=4)
    places = set()
    for position, message in zip(order, first[1:], strict=True):
        closes = [aligned[stock].closes[position] for stock in ranked[market.days[position]]]
        places.add(tuple(closes.index(stock["closes"][-1]) for stock in message["stocks"]))
    assert len(places) > 5
    later = make_market(40, changed={(index, day): 9999 for index in range(7) for day in range(35, 40)})
    maker.make(tool_id, later, honest)
    assert maker.asked[1][1:] != second[1:]
    again = {json.dumps(message) for message in maker.asked[1]}
    assert all(json.dumps(message) in again for message in first[1:11])


def test_days_before_the_window_hold_every_traded_stock_empty(maker: Maker) -> None:
    """창이 차지 않은 날은 묻지 않고, 두 배가 아니라 그날 거래된 종목 모두를 빈값으로 담는다. 찬 날이 없으면 실패다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    market = make_market(40)
    column = maker.read(maker.make(tool_id, market, honest))
    # 종목군의 점수(사흘의 거래대금)가 나오는 날부터다.
    assert [stock.symbol for stock in STOCKS if _has(column, market.days[12], stock)] == [
        stock.symbol for stock in STOCKS]
    assert not _has(column, market.days[3], STOCKS[5])  # 아직 상장하지 않음
    assert sum(_has(column, market.days[30], stock) for stock in STOCKS) == 4
    files = maker.files()
    assert maker.make(tool_id, make_market(20), honest) == ColumnOutcome(tool_id, 0, "failed", "no_days")
    assert maker.asked == [] and maker.files() == files


def _has(column: ToolColumn, day: dt.date, stock: Instrument) -> bool:
    try:
        column.value(day, stock)
    except ValueError:
        return False
    return True


# 두 번 셈하기


def _once(place: int) -> Callable[[], Respond]:
    return lambda: _bend(lambda count: count == place)


def _remembers() -> Respond:
    seen: list[float] = []

    def respond(message: Mapping[str, Any]) -> dict[str, Any]:
        answer = last_closes(message)
        if message["type"] == "values":
            answer["values"][0] += seen[-1] if seen else 0
            seen.append(1.0)
        return answer

    return respond


def _draws() -> Respond:
    rng = random.Random(os.urandom(8))
    return lambda message: describe(message) if message["type"] == "describe" else {
        "values": [rng.random() for _ in message["order"]]}


@pytest.mark.parametrize("start", [_once(0), _once(3), _once(14), _remembers, _draws],
                         ids=["first", "fourth", "last", "memory", "random"])
def test_a_part_that_answers_differently_is_unstable(maker: Maker, start: Callable[[], Respond]) -> None:
    """정한 횟수에만(하루뿐이어도) 다르게 답하거나, 앞 날을 기억하거나, 난수를 쓰면 `unstable`이고 파일이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    outcome = maker.make(tool_id, make_market(40), start)
    assert (outcome.status, outcome.part) == ("unstable", None) and maker.files() == set()
    assert maker.status(tool_id) is ToolStatus.UNSTABLE
    record = read_records(maker.paths, tool_id)[-1]
    assert (record["kind"], record["result"], record["second_start"]) == ("column", "unstable", 4)
    assert len(record["fingerprint"]) == 64 and len(record["key"]) == 64
    # 그 뒤로는 만들지 않는다.
    assert maker.make(tool_id, make_market(40), honest).status == "not_registered" and maker.asked == []


def test_the_second_start_is_drawn(maker: Maker, monkeypatch: pytest.MonkeyPatch) -> None:
    """두 번째 셈의 시작은 뽑은 자리이고 첫날이 아니다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    monkeypatch.setattr(tool_column.secrets, "randbelow", lambda count: count - 1)
    draw = make_column.__kwdefaults__["draw_start"]
    assert draw(2) == 1 and draw(15) == 14
    monkeypatch.setattr(tool_column.secrets, "randbelow", lambda count: 0)
    assert draw(15) == 1


# 잇기


def _by_clock(clock: list[int]) -> Callable[[], Respond]:
    return lambda: _bend(lambda count: clock[0] > 0)


def test_a_part_that_reads_the_date_is_unstable_when_days_are_added(maker: Maker) -> None:
    """오늘 날짜로 답이 달라지는 부품은 첫 열은 만들지만, 날을 이을 때 옛 값과 달라 `unstable`이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id, clock = maker.add(), [0]
    assert maker.make(tool_id, make_market(40), _by_clock(clock)).status == "made"
    files = maker.files()
    clock[0] = 1
    assert maker.make(tool_id, make_market(43), _by_clock(clock)).status == "unstable"
    assert maker.files() == files


def test_an_honest_part_goes_on(maker: Maker) -> None:
    """멀쩡한 부품은 날을 이어도, 하루가 바로잡혀도 쓸 수 있다. 바뀌는 값은 그 하루를 창에 둔 날뿐이고 옛 파일은 남는다.

    같은 자료면 상자를 띄우지 않고 그 파일을 쓰고, 계산 판이 바뀌면 새 열이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    first = maker.make(tool_id, make_market(70), honest)
    assert (first.status, first.asked, first.start) == ("made", 45, 4)
    same = maker.make(tool_id, make_market(70), honest)
    assert (same.status, same.part, same.asked) == ("reused", first.part, 0) and maker.asked == []

    longer = maker.make(tool_id, make_market(73), honest)
    assert (longer.status, longer.asked) == ("made", 3)
    # 첫 번째는 새 날 셋만, 두 번째는 모든 날이다.
    assert [len(sent) - 1 for sent in maker.asked] == [3, 48]
    old, new = maker.read(first), maker.read(longer)
    assert new.info.key == old.info.key and new.sha256 != old.sha256
    assert new.days[:70] == old.days and all(new.fingerprint(day) == old.fingerprint(day) for day in old.days)

    days = make_market(73).days
    fixed = maker.make(tool_id, make_market(73, changed={(6, 40): 8123}), honest)
    assert fixed.status == "made" and maker.status(tool_id) is ToolStatus.REGISTERED
    changed = maker.read(fixed)
    moved = [index for index, day in enumerate(days) if changed.fingerprint(day) != new.fingerprint(day)]
    assert moved and set(moved) <= set(range(40, 40 + WINDOW)) and fixed.asked == len(moved)
    values = [index for index, day in enumerate(days) if any(
        _value(changed, day, stock) != _value(new, day, stock) for stock in STOCKS)]
    assert values and set(values) <= set(moved)
    assert len(maker.files()) == 3

    other = "sha256:" + "b" * 64
    maker.pass_check(tool_id, other)
    remade = maker.make(tool_id, make_market(73), honest, image=other)
    assert (remade.status, remade.asked) == ("made", 48)
    assert maker.read(remade).info.key != new.info.key


def test_a_path_goes_on_too(maker: Maker) -> None:
    """흐름은 단정밀도로 적고 견주므로, 날을 이어도 옛 값과 같다. 단정밀도를 넘는 값은 열이 되지 못한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add(PATH, example(6, window=6, length=6), kind="sequence")
    first = maker.make(tool_id, make_market(12))
    longer = maker.make(tool_id, make_market(14))
    assert (first.status, longer.status, longer.asked) == ("made", "made", 2)
    assert maker.make(tool_id, make_market(14)).status == "reused"
    answers = {"describe": {"kind": "sequence", "window": 6, "length": 6, "external_inputs": [], "indexes": []},
               "values": {"values": [[1e300] * 6] * 4}}
    outcome = maker.make(tool_id, make_market(15), lambda: lambda message: answers[message["type"]])
    assert (outcome.status, outcome.reason) == ("failed", "bad_value")


def _value(column: ToolColumn, day: dt.date, stock: Instrument) -> object:
    return column.value(day, stock) if _has(column, day, stock) else "none"


def _copy(maker: Maker, column: ToolColumn, change: Callable[[float], float], *, age: int,
          universe: PartChoice | None = None, calculation: str | None = None) -> str:
    """열의 마지막 날의 값 하나만 바꾼 파일을 앞서 만든 것처럼 둔다."""
    info = replace(column.info, universe=universe or column.info.universe,
                   calculation=calculation or column.info.calculation)
    days = []
    for day in column.days:
        values = {stock: column.value(day, stock) for stock in STOCKS if _has(column, day, stock)}
        if day == column.days[-1]:
            stock = next(iter(values))
            values[stock] = change(values[stock])  # type: ignore[arg-type]
        days.append(ToolColumnDay(day, column.fingerprint(day), values))
    sha = write_tool_column(maker.folder, info, days, expected_days=column.days)
    moment = (maker.folder / f"{column.sha256}.jsonl").stat().st_mtime - age
    os.utime(maker.folder / f"{sha}.jsonl", (moment, moment))
    return sha


WIDE = PartChoice("top_trading_value", {"days": 3, "size": 3}).normalized(PartKind.UNIVERSE)


@pytest.mark.parametrize("age", [100, -100], ids=["older", "newest"])
def test_any_earlier_file_with_other_bits_stops_the_new_one(maker: Maker, age: int) -> None:
    """툴, 설정값, 계산 판이 같은 앞선 파일은 가장 새것이 아니어도 겹치는 날을 비트까지 견준다. 다르면 새 파일을 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    column = maker.read(maker.make(tool_id, make_market(40), honest))
    _copy(maker, column, lambda value: value * (1 + 2**-52), age=age)
    files = maker.files()
    assert maker.make(tool_id, make_market(41), honest).status == "unstable"
    assert maker.files() == files and maker.status(tool_id) is ToolStatus.UNSTABLE


def test_a_minus_zero_is_another_answer(maker: Maker) -> None:
    """`-0.0`과 `0.0`은 같은 수지만 비트가 달라 두 번째 셈에서 걸린다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    signs = iter((0.0, -0.0))

    def start() -> Respond:
        zero = next(signs)
        return lambda message: describe(message) if message["type"] == "describe" else {
            "values": [zero for _ in message["order"]]}

    assert maker.make(maker.add(), make_market(40), start).status == "unstable"


def test_files_of_another_calculation_are_not_compared(maker: Maker) -> None:
    """계산 판이 다른 파일은 끝자리가 달라도 부품 탓으로 보지 않는다. 종목군만 다른 파일은 같은 줄이면 견준다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    column = maker.read(maker.make(tool_id, make_market(40), honest))
    _copy(maker, column, lambda value: value + 1, age=100, calculation="c" * 64)
    assert maker.make(tool_id, make_market(41), honest).status == "made"
    wide = PartChoice("top_trading_value", {"days": 3, "size": 3}).normalized(PartKind.UNIVERSE)
    _copy(maker, column, lambda value: value + 1, age=100, universe=wide)
    assert maker.make(tool_id, make_market(42), honest).status == "unstable"


def test_a_broken_earlier_file_is_not_skipped(maker: Maker) -> None:
    """앞선 파일이 깨져 견줄 수 없으면 새로 뽑지 않고 실패로 끝난다. 툴의 상태는 그대로다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    made = maker.make(tool_id, make_market(40), honest)
    assert made.part is not None
    path = maker.folder / f"{made.part['params']['sha256']}.jsonl"
    path.write_bytes(path.read_bytes()[:-5])
    outcome = maker.make(tool_id, make_market(41), honest)
    assert (outcome.status, outcome.reason) == ("failed", f"broken_column:{path.stem}")
    assert maker.status(tool_id) is ToolStatus.REGISTERED and len(maker.files()) == 1


def test_a_broken_older_body_stops_before_any_question(maker: Maker) -> None:
    """가장 새것이 아닌 파일의 몸이 깨져도 상자에 묻기 앞에 멈춘다. 새로 만들 것이 없으면 그대로 쓴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    column = maker.read(maker.make(tool_id, make_market(40), honest))
    path = maker.folder / f"{_copy(maker, column, lambda value: value, age=100, universe=WIDE)}.jsonl"
    path.write_bytes(path.read_bytes()[:-5])
    outcome = maker.make(tool_id, make_market(41), honest)
    assert (outcome.status, outcome.reason) == ("failed", f"broken_column:{path.stem}") and maker.asked == []
    assert maker.make(tool_id, make_market(40), honest).status == "reused"


def test_a_column_over_the_limit_is_not_asked(maker: Maker, monkeypatch: pytest.MonkeyPatch) -> None:
    """파일이 한도를 넘을 것이면 묻지 않고, 어림을 지났는데 쓰다 넘어도 답이 있는 실패다. 이을 때는 옛 파일의 크기도 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    assert tool_column.COLUMN_MAX_BYTES == tool_columns._MAX_FILE_BYTES
    tool_id = maker.add()
    size = (maker.folder / f"{maker.read(maker.make(tool_id, make_market(40), honest)).sha256}.jsonl").stat().st_size
    files = maker.files()
    monkeypatch.setattr(tool_column, "COLUMN_MAX_BYTES", size)
    outcome = maker.make(tool_id, make_market(41), honest)
    assert (outcome.status, outcome.reason) == ("failed", "too_large") and maker.asked == []
    # 지문이 달라진 날을 옛 파일의 크기와 새로 물을 날의 어림에 두 번 세지 않는다.
    changed = make_market(40, changed={(6, day): 9000 for day in range(15, 40)})
    monkeypatch.setattr(tool_column, "COLUMN_MAX_BYTES", size * 6 // 5)
    assert maker.make(tool_id, changed, honest).status == "made"
    files = maker.files()
    monkeypatch.setattr(tool_column, "COLUMN_MAX_BYTES", 2**30)
    monkeypatch.setattr(tool_columns, "_MAX_FILE_BYTES", size)
    outcome = maker.make(tool_id, make_market(41), honest)
    assert (outcome.status, outcome.reason) == ("failed", "too_large") and len(maker.asked) == 2
    # 한 줄이 넘은 것도 같다. 크기가 아닌 까닭의 ValueError는 글이 같아도 삼키지 않는다.
    errors: list[ValueError] = [ValueError("the column is too large"), tool_columns.ToolColumnTooLarge("line")]

    def refuse(*_: object, **__: object) -> str:
        raise errors.pop()

    monkeypatch.setattr(tool_columns, "_MAX_FILE_BYTES", 2**30)
    monkeypatch.setattr(tool_column, "write_tool_column", refuse)
    assert maker.make(tool_id, make_market(41), honest).reason == "too_large"
    with pytest.raises(ValueError, match="too large"):
        maker.make(tool_id, make_market(41), honest)
    assert maker.files() == files and maker.status(tool_id) is ToolStatus.REGISTERED


@pytest.mark.parametrize("length", [None, 6])
def test_the_estimate_is_near_the_file(maker: Maker, monkeypatch: pytest.MonkeyPatch, length: int | None) -> None:
    """어림은 실제 파일보다 작지 않고 두 배를 넘지 않는다. 흐름은 길이만큼 는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    sizes: list[int] = []
    real = tool_column._Lines.size
    monkeypatch.setattr(tool_column._Lines, "size", lambda self, place: sizes.append(real(self, place)) or sizes[-1])
    third = [1 / 3 + 2**-25] * 6

    def answer(message: Mapping[str, Any]) -> dict[str, Any]:
        if message["type"] == "describe":
            return {"kind": "sequence", "window": 6, "length": 6, "external_inputs": [], "indexes": []} if length else describe(message)
        return {"values": [third if length else 0.1234567890123456 for _ in message["order"]]}

    tool_id = maker.add(PATH, example(6, window=6, length=6), kind="sequence") if length else maker.add()
    made = maker.read(maker.make(tool_id, make_market(200), lambda: answer))
    real_size = (maker.folder / f"{made.sha256}.jsonl").stat().st_size
    assert real_size * 0.9 < sum(sizes) < real_size * 2


def _change_header(**changes: Any) -> Callable[[bytes], bytes]:
    def change(raw: bytes) -> bytes:
        head, _, body = raw.partition(b"\n")
        header = {name: value for name, value in (json.loads(head) | changes).items() if value != "gone"}
        return json.dumps(header).encode() + b"\n" + body

    return change


@pytest.mark.parametrize("change", [
    lambda raw: raw[5:], lambda raw: b"", lambda raw: b"[]\n" + raw, lambda raw: b"\xff" + raw,
    _change_header(format="other"), _change_header(format_version=2), _change_header(tool="0" * 64),
    _change_header(calculation="0" * 64), _change_header(params={"days": 6}), _change_header(params=3),
    _change_header(universe="gone"), _change_header(universe=3), _change_header(market="US"), _change_header(key="0" * 64),
], ids=["cut", "empty", "list", "not_text", "format", "version", "tool", "calculation", "params", "params_number", "no_universe",
        "universe_number", "market", "key"])
def test_a_file_with_a_broken_header_stops_every_column(maker: Maker, change: Callable[[bytes], bytes]) -> None:
    """머리를 읽을 수 없거나 칸이 열쇠와 맞지 않으면 조용히 빼지 않고 멈춘다. 어느 툴의 것인지 몰라 다른 툴도 멈추고, 시세도 열지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    made = maker.make(tool_id, make_market(40), honest)
    assert made.part is not None
    path = maker.folder / f"{made.part['params']['sha256']}.jsonl"
    whole = path.read_bytes()
    path.write_bytes(change(whole))
    for tool in (tool_id, maker.add(MOMENTUM + "# other\n")):
        outcome = maker.make(tool, None, honest)  # type: ignore[arg-type]
        assert (outcome.status, outcome.reason) == ("failed", f"broken_column:{path.stem}")
        assert maker.asked == [] and maker.status(tool) is ToolStatus.REGISTERED and len(maker.files()) == 1
    path.write_bytes(whole)
    assert maker.make(tool_id, make_market(41), honest).status == "made"


# 실패


@pytest.mark.parametrize(("error", "reason"), [
    (SandboxTimeout("late"), "timeout"), (SandboxMemoryExceeded("big"), "memory"),
    (SandboxCrashed(1, "secret"), "crashed"), (SandboxProtocolError("odd"), "bad_answer"),
    (SandboxOutputTooLarge("long"), "too_much_output"),
], ids=lambda value: value if isinstance(value, str) else "")
@pytest.mark.parametrize("which", [0, 1])
def test_a_stopped_container_leaves_no_column(maker: Maker, error: Exception, reason: str, which: int) -> None:
    """첫 번째든 두 번째든 셈이 끊기면 파일도 기록도 없고 툴은 합격한 채다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    turns = iter(range(2))

    def start() -> Respond:
        is_bad = next(turns) == which
        count = iter(range(100))

        def respond(message: Mapping[str, Any]) -> dict[str, Any]:
            if is_bad and next(count) == 9:
                raise error
            return last_closes(message)

        return respond

    tool_id = maker.add()
    assert maker.make(tool_id, make_market(40), start) == ColumnOutcome(tool_id, 0, "failed", reason)
    assert maker.files() == set() and maker.status(tool_id) is ToolStatus.REGISTERED
    assert len(read_records(maker.paths, tool_id)) == 1


@pytest.mark.parametrize(("answer", "reason"), [
    ({"values": [1.0, 2.0, 3.0]}, "bad_answer"), ({"values": [1.0, 2.0, 3.0, "4"]}, "bad_answer"),
    ({"values": [1.0, 2.0, 3.0, [4.0]]}, "bad_value"), ({"kind": "stock"}, "bad_answer"),
])
def test_a_missing_or_odd_value_leaves_no_column(maker: Maker, answer: dict[str, Any], reason: str) -> None:
    """종목이 하나라도 빠지거나 수가 아닌 답이 있으면 열이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    outcome = maker.make(tool_id, make_market(40), lambda: lambda message: (
        describe(message) if message["type"] == "describe" else answer))
    assert (outcome.status, outcome.reason) == ("failed", reason) and maker.files() == set()


def test_a_part_that_describes_itself_otherwise_leaves_no_column(maker: Maker) -> None:
    """밝힌 창이 검사 때와 다르면 묻지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    outcome = maker.make(maker.add(), make_market(40), lambda: lambda message: {**describe(message), "window": 3})
    assert (outcome.status, outcome.reason) == ("failed", "describe_mismatch") and len(maker.asked[0]) == 1


def test_a_missing_sandbox_is_not_an_outcome(maker: Maker) -> None:
    """기계 탓은 결과로 바꾸지 않고 그대로 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    def start() -> Respond:
        raise SandboxUnavailable("no docker")

    with pytest.raises(SandboxUnavailable):
        maker.make(maker.add(), make_market(40), start)


# 명령


@pytest.fixture
def command(maker: Maker, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., int]]:
    """가짜 상자로 도는 명령줄.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    real = make_column
    monkeypatch.setattr(tool_column, "image_id", lambda: IMAGE)
    monkeypatch.setattr(tool_column, "cpu_name", lambda: CPU)
    monkeypatch.setattr(tool_column, "open_market", lambda data, settings, external: make_market(40))
    monkeypatch.setattr(tool_column, "make_column", lambda *args, **named: real(
        *args, **named, open_container=lambda spec: FakeContainer(last_closes), draw_start=lambda count: 1))

    def run(*argv: str, **env: str) -> int:
        return main([*argv, "--data-dir", "/none", "--settings", "/none", "--tool-columns-dir", str(maker.folder)],
                    environ={"ROBOFRAMEWORK_AGENTS_DIR": str(maker.paths.root), "HOME": str(maker.folder.parent), **env})

    yield run


def test_the_command_prints_one_line(
    maker: Maker, command: Callable[..., int], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """명령은 결과 한 줄을 찍는다. 종목군이 없으면 기본 종목군이다. `STOP`, 금지한 변수, 틀린 종목군이나 차례는 2, 기계 탓은 75, 실패는 1이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = maker.add()
    universe = json.dumps({"name": "top_trading_value", "params": {"days": 3, "size": 2}})
    assert command(tool_id, "0", "--universe", universe) == 0
    printed = json.loads(capsys.readouterr().out)
    assert set(printed) == {"tool", "example", "status", "reason", "part", "asked", "start"}
    header = tool_column.column_header(maker.folder, printed["part"]["params"]["sha256"])
    assert header is not None and header["universe"]["params"] == {"days": 3, "size": 2}
    assert command(tool_id, "0") == 0
    printed = json.loads(capsys.readouterr().out)
    header = tool_column.column_header(maker.folder, printed["part"]["params"]["sha256"])
    assert header is not None and header["universe"]["params"] == {"days": 60, "size": 200}
    assert command(tool_id, "1") == 2 and command(tool_id, "0", "--universe", "{}") == 2
    assert command(tool_id, "0", ROBOFRAMEWORK_HOLDOUT_DIR="/x") == 2
    monkeypatch.setattr(tool_column, "open_market", lambda *args: make_market(10))
    assert command(tool_id, "0") == 1
    maker.paths.stop_file.write_text("")
    assert command(tool_id, "0") == 2
    maker.paths.stop_file.unlink()

    def missing() -> str:
        raise SandboxUnavailable("no docker")

    monkeypatch.setattr(tool_column, "image_id", missing)
    assert command(tool_id, "0") == EXIT_UNAVAILABLE


def test_the_market_ends_with_the_open_period(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """시세는 실험과 같은 함수로 정한 열린 구간의 끝에서 잘린다. 잠긴 구간의 날은 읽어 온 것에 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    import roboframework.backtest as backtest

    days = make_market(40).days
    seen: dict[str, Any] = {}

    class Past:
        def __init__(self, data: object, last_day: dt.date) -> None:
            seen["last"] = last_day

        def trading_days(self) -> tuple[dt.date, ...]:
            return tuple(day for day in days if day <= seen["last"])

        def daily_series(self, *, external: object) -> dict[str, object]:
            seen["external"] = external
            return {}

    def split(trading_days: object, *, as_of: dt.date, gap_days: int) -> SimpleNamespace:
        seen.update(as_of=as_of, gap=gap_days, days=trading_days)
        return SimpleNamespace(open_end=days[20])

    monkeypatch.setattr(backtest, "StoredDailyMarketData", lambda folder, end: SimpleNamespace(
        trading_days=lambda: days))
    monkeypatch.setattr(backtest, "PastMarketData", Past)
    monkeypatch.setattr(backtest, "split_holdout", split)
    monkeypatch.setattr(backtest.ResearchSettings, "from_json", lambda text: SimpleNamespace(gap_days=int(text)))
    (tmp_path / "settings.json").write_text("7")
    market = open_market(tmp_path, tmp_path / "settings.json", ["credit_ratio"])
    assert market.days == days[:21]
    assert (seen["gap"], seen["days"], seen["external"]) == (7, days, ["credit_ratio"])


def test_the_info_is_what_the_reader_expects(maker: Maker) -> None:
    """실험 파일에 적을 통계량이 열의 머리와 맞고, 다른 툴의 열쇠와 다르다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    outcome = maker.make(maker.add(), make_market(40), honest)
    column = maker.read(outcome)
    assert isinstance(column.info, ToolColumnInfo) and outcome.part is not None
    choice = column.info.choice(column.sha256)
    assert (choice.name, dict(choice.params)) == (outcome.part["name"], outcome.part["params"])
