"""코드 툴의 격리 검사(19.10의 3단계): 넣는 파일, 안쪽 도우미, 밖의 판정, 상태의 계산, 검사 명령.

docker를 쓰지 않는다. 가짜 컨테이너가 진짜 세션 도우미와 진짜 `tool_runner.py`를 호스트의 자식 프로세스로 돌린다.
부품은 모두 이 파일이 지어낸 것이다.

@doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
"""

import datetime as dt
import hashlib
import importlib
import json
import os
import re
import select
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from roboframework.agents import AgentPaths, AgentRefused, prepare_folders, tool_check, tool_code
from roboframework.agents.convert import TOOL_FORMAT
from roboframework.agents.env import tool_check_environment
from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import file_lock
from roboframework.agents.tool_check import (
    CHECK_LIMITS,
    TOTAL_SECONDS,
    CheckOutcome,
    check_tool,
    main,
    source_problem,
)
from roboframework.agents.tool_code import ENGINE_FILES, make_versions, read_runner_code
from roboframework.agents.tool_files import (
    CODE_TOOL_FORMAT,
    CheckResult,
    ToolStatus,
    load_code_tool,
    read_records,
    request_recheck,
    tool_status,
    write_record,
)
from roboframework.isolation import session_helper
from roboframework.isolation.errors import (
    SandboxCrashed,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxRefused,
    SandboxTimeout,
    SandboxUnavailable,
)
from roboframework.isolation.limits import SandboxSpec
from roboframework.isolation.session import _parse
from roboframework.models.fake_market import make_fake_market
from roboframework.models.part_checks import PartCheckError, check_part

IMAGE = "sha256:" + "a" * 64
CPU = "test cpu"
DESCRIBED = ("kind", "window", "length", "external_inputs", "indexes")


def _part(
    compute: str,
    *,
    base: str = "StockFeature",
    window: str = "params['days'] + 21",
    before: str = "",
    extra: str = "",
) -> str:
    """부품 하나의 소스. compute는 그 메서드의 몸이다."""
    body = "\n".join(f"        {line}" for line in compute.strip("\n").splitlines())
    return f"""{before}
from roboframework.features import ParameterSpec, {base}


class Made({base}):
    name = "made"
    parameters = {{"days": ParameterSpec(type=int, minimum=2, maximum=60)}}

    def column(self, params):
        return f"made_{{params['days']}}d"

    def window(self, params):
        return {window}

{extra}
    def compute(self, history, params):
{body}
"""


VOLATILITY = _part(
    """
values = history.daily_returns(params["days"])
return statistics.stdev(values) if len(values) >= 2 else None
""",
    before="import statistics",
)
MOMENTUM = _part("return history.return_between(params['days'], 0)")
PATH = _part(
    """
closes = history.closes[-params["days"]:]
return None if None in closes else closes
""",
    base="SequenceFeature",
    window="params['days']",
    extra="    def length(self, params):\n        return params['days']\n",
)
BREADTH = _part(
    """
moves = [one.return_between(params["days"], 0) for one in history]
return math.fsum(moves) / len(moves)
""",
    before="import math",
    base="UniverseFeature",
    extra="""    def is_ready(self, history, params):
        return history.return_between(params["days"], 0) is not None
""",
)
BORROWED = _part(
    "return history.external_value('credit_ratio')",
    extra="""    def external_inputs(self, params):
        return ("credit_ratio",)
""",
)


class HostContainer:
    """컨테이너 대신, 진짜 세션 도우미로 `/code`의 코드를 부르는 자식 프로세스.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """

    def __init__(self, spec: SandboxSpec, sent: list[dict[str, Any]]) -> None:
        settings = json.loads(spec.command[-1])
        settings["path"] = str(spec.code_source)
        self._process = subprocess.Popen(
            [sys.executable, "-I", session_helper.__file__, json.dumps(settings)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self._sent = sent
        self._next = 1

    def __enter__(self) -> "HostContainer":
        return self

    def __exit__(self, *error: object) -> None:
        self._process.kill()
        self._process.communicate()

    def ask(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """한 줄을 묻는다. 답의 검사는 진짜 세션의 것을 쓴다."""
        line = {"v": 1, "id": self._next, **message}
        self._sent.append(json.loads(json.dumps(line)))
        assert self._process.stdin is not None and self._process.stdout is not None
        try:
            self._process.stdin.write(json.dumps(line, allow_nan=False).encode() + b"\n")
            self._process.stdin.flush()
        except BrokenPipeError:
            pass
        ready, _, _ = select.select([self._process.stdout], [], [], 30)
        answer = self._process.stdout.readline() if ready else b""
        if not answer:
            self._process.kill()
            assert self._process.stderr is not None
            stderr = self._process.stderr.read().decode()
            raise SandboxCrashed(self._process.wait(), stderr[-4096:])
        self._next += 1
        return _parse(answer, self._next - 1)


class World:
    """에이전트 폴더 하나와, 띄운 컨테이너마다 보낸 줄.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """

    def __init__(self, root: Path) -> None:
        self.paths = AgentPaths(root / "agents")
        prepare_folders(self.paths)
        self.sent: list[list[dict[str, Any]]] = []
        self.specs: list[SandboxSpec] = []
        self.seeds = iter(range(1, 1000))
        self.now = 0.0

    def add(self, source: str, *examples: Mapping[str, Any], kind: str = "stock", **changes: Any) -> str:
        """부품의 글로 툴 하나를 만들고 그 ID를 준다."""
        part = source.encode()
        tool_id = hashlib.sha256(part).hexdigest()
        folder = self.paths.tools_dir / tool_id
        folder.mkdir()
        (folder / "part.py").write_bytes(part)
        record = {
            "format": CODE_TOOL_FORMAT, "format_version": 1, "tool_id": tool_id, "kind": "code",
            "feature_kind": kind, "examples": list(examples or (example(),)), **changes,
        }
        (folder / "tool.json").write_text(json.dumps(record))
        return tool_id

    def open(self, spec: SandboxSpec) -> Any:
        """컨테이너 하나를 띄운다."""
        self.specs.append(spec)
        self.sent.append([])
        return HostContainer(spec, self.sent[-1])

    def check(self, tool_id: str, open_container: Callable[[SandboxSpec], Any] | None = None,
              image: str = IMAGE) -> CheckOutcome:
        """정한 씨앗과 가짜 시계로 검사한다."""
        return check_tool(self.paths, tool_id, image=image, cpu=CPU, work_root=Path("/nonexistent"),
                          open_container=open_container or self.open, clock=lambda: self.now,
                          draw_seed=lambda: next(self.seeds))

    def record(self, tool_id: str) -> dict[str, Any]:
        """마지막 기록."""
        return read_records(self.paths, tool_id)[-1]


@pytest.fixture
def world(tmp_path: Path) -> World:
    """시험마다 새 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return World(tmp_path)


@pytest.fixture
def with_universe(monkeypatch: pytest.MonkeyPatch) -> None:
    """아직 받지 않는 종목군 통계량의 물음과 판정을 보려고 거절을 끈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    monkeypatch.setattr(tool_check, "_UNSUPPORTED_KINDS", set())


def example(days: int = 5, window: int | None = None, **changes: Any) -> dict[str, Any]:
    """tool.json의 설정값 한 벌.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return {"params": {"days": days}, "window": window or days + 21, "length": None,
            "external_inputs": [], "indexes": [], **changes}


class FakeContainer:
    """부품을 돌리지 않는 컨테이너. respond가 물음마다 답을 주거나 예외를 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """

    def __init__(self, respond: Callable[[Mapping[str, Any]], dict[str, Any]]) -> None:
        self._respond = respond

    def __enter__(self) -> "FakeContainer":
        return self

    def __exit__(self, *error: object) -> None:
        pass

    def ask(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """정해 둔 답."""
        return self._respond(message)


def honest(message: Mapping[str, Any]) -> dict[str, Any]:
    """그날의 종가를 1로 맞춘 값(늘 1)을 답하는, 규칙을 지키는 흉내.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    if message["type"] == "describe":
        return dict(zip(DESCRIBED, ("stock", message["params"]["days"] + 21, None, [], []), strict=True))
    return {"values": [1.0 for _ in message["order"]]}


# 넣는 파일


def test_the_engine_files_are_exactly_what_features_needs(tmp_path: Path) -> None:
    """넣는 목록이 roboframework.features를 가져올 때 딸려 오는 모듈과 같고, 정답과 서드파티가 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    code = """
import json, sys
before = set(sys.modules)
import roboframework.features
import roboframework
new = {name: getattr(module, "__file__", None) for name, module in sys.modules.items() if name not in before}
print(json.dumps([roboframework.__file__, new]))
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=tmp_path)
    first, loaded = json.loads(done.stdout)
    package = Path(first).parent
    own = {str(Path(path).relative_to(package)) for name, path in loaded.items() if name.partition(".")[0] == "roboframework"}
    assert own == set(ENGINE_FILES) and len(ENGINE_FILES) == len(set(ENGINE_FILES))
    assert not any("future" in name for name in ENGINE_FILES)
    outside = {name.partition(".")[0] for name in loaded} - {"roboframework"}
    # 파이썬을 빌드한 설정의 모듈은 이름에 기계의 종류가 들어 표준 라이브러리의 목록에 없다.
    assert {name for name in outside if not name.startswith("_sysconfigdata")} <= sys.stdlib_module_names
    assert set(read_runner_code()) == {f"roboframework/{name}" for name in ENGINE_FILES} | {"tool_runner.py"}


def test_the_engine_files_tell_no_new_dates() -> None:
    """넣는 파일에 적힌 연도가 정해 둔 자리뿐이다. 새 날짜나 결과가 든 글이 들어오면 알아챈다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    found = {name: sorted(set(re.findall(r"(?<![\d_.#-])(?:19|20)\d\d(?![\d_])", content.decode())))
             for name, content in read_runner_code().items()}
    assert {name: years for name, years in found.items() if years} == YEARS


# 공매도를 막은 까닭의 글(공개된 금지 기간)과, 안쪽 도우미의 가짜 날짜의 첫 해.
YEARS = {"roboframework/features/formula_text.py": ["2020", "2025"], "tool_runner.py": ["2000"]}


# 합격하는 부품


@pytest.mark.parametrize(("source", "kind", "examples"), [
    (VOLATILITY, "stock", [example(5), example(20)]),
    (MOMENTUM, "stock", [example(3)]),
    (PATH, "sequence", [example(6, window=6, length=6)]),
    (BREADTH, "universe", [example(4)]),
    (BORROWED, "stock", [example(2, external_inputs=["credit_ratio"])]),
], ids=["volatility", "momentum", "path", "breadth", "borrowed"])
def test_good_parts_pass_like_check_part(
    with_universe: None, world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, kind: str,
    examples: list[dict[str, Any]]
) -> None:
    """규칙을 지키는 부품은 격리의 검사와 지금의 check_part를 모두 지난다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = world.add(source, *examples, kind=kind)
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REGISTERED, CheckResult.PASSED)
    record = world.record(tool_id)
    assert [(note["example"], note["step"]) for note in record["containers"]] == [
        (number, step) for number in range(len(examples)) for step in range(1, 8)]
    assert all(note["failure"] is None for note in record["containers"])
    _check_on_host(tmp_path, monkeypatch, source, examples)
    # 같은 파일은 같은 판에서 다시 돌리지 않는다.
    count = len(world.specs)
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REGISTERED)
    assert len(world.specs) == count and len(read_records(world.paths, tool_id)) == 1


def _check_on_host(folder: Path, monkeypatch: pytest.MonkeyPatch, source: str, examples: list[dict[str, Any]]) -> None:
    name = "host_part_" + hashlib.sha256(source.encode()).hexdigest()[:12]
    (folder / f"{name}.py").write_text(source)
    monkeypatch.syspath_prepend(str(folder))
    check_part(importlib.import_module(name).Made(), [item["params"] for item in examples])


# 떨어지는 부품

KEEPS = "    seen = []\n"
BAD_PARTS = {
    "looks_ahead": _part("""
closes = history._track.aligned.closes
return sum(one for one in closes[history._position + 1:] if one) or None
"""),
    # 뒤가 없을 때는 얌전히 굴지만, 자료의 길이가 달라지면 답이 달라진다.
    "outside_window": _part("return float(len(history._track.aligned.closes))"),
    "not_repeatable": _part("self.seen.append(1)\nreturn float(len(self.seen))", extra=KEEPS),
    "split": _part("return history._track.aligned.closes[history._position]"),
    "stock_order": _part("return history[0].return_between(params['days'], 0)", base="UniverseFeature", extra="""
    def is_ready(self, history, params):
        return history.return_between(params["days"], 0) is not None
"""),
    "never_value": _part("return None"),
    "bad_value": _part("return math.inf", before="import math"),
}


@pytest.mark.parametrize("reason", BAD_PARTS)
def test_the_answers_alone_catch_a_bad_part(
    with_universe: None, world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """소스 검사를 끈 채로도 규칙을 어긴 부품이 저마다의 까닭으로 떨어지고, check_part도 거절한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    monkeypatch.setattr(tool_check, "check_part_source", lambda source: None)
    kind = "universe" if reason == "stock_order" else "stock"
    tool_id = world.add(BAD_PARTS[reason], kind=kind)
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REJECTED, CheckResult.REJECTED, reason)
    monkeypatch.setattr("roboframework.models.part_checks.check_part_source", lambda source, package="": None)
    with pytest.raises(PartCheckError):
        _check_on_host(tmp_path, monkeypatch, BAD_PARTS[reason], [example()])


@pytest.mark.parametrize("value", ["True", "'1'", "10**400", "math.nan", "[1.0]", "1j"])
def test_values_that_are_not_numbers_are_rejected(world: World, value: str) -> None:
    """부품이 낸 수가 아닌 값은 안쪽 도우미를 죽이지 않고 bad_value로 떨어진다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    outcome = world.check(world.add(_part(f"return {value}", before="import math")))
    assert outcome.reason == "bad_value" and len(world.specs) == 1


def test_a_path_of_another_length_is_rejected(world: World) -> None:
    """밝힌 길이와 다르게 낸 흐름은 bad_value다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    source = PATH.replace("else closes", "else closes[1:]")
    assert world.check(world.add(source, example(6, window=6, length=6), kind="sequence")).reason == "bad_value"


def test_a_number_instead_of_a_path_is_rejected(world: World) -> None:
    """흐름이라고 밝히고 수 하나를 답하면 bad_value다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    tool_id = world.add(PATH, example(5, length=6), kind="sequence")
    outcome = world.check(tool_id, lambda spec: FakeContainer(
        lambda message: {**honest(message), "kind": "sequence", "length": 6} if message["type"] == "describe" else honest(message)))
    assert outcome.reason == "bad_value"


def test_a_universe_without_ready_stocks_has_no_value(with_universe: None, world: World) -> None:
    """넣을 종목이 없는 날은 부품을 부르지 않고 빈값이다. 날마다 그러면 never_value다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    source = BREADTH.replace('return history.return_between(params["days"], 0) is not None', "return False")
    assert source != BREADTH and world.check(world.add(source, kind="universe")).reason == "never_value"


@pytest.mark.parametrize("compute", ["return random.random()", "return float(hash(params_text) % 1000)"])
def test_answers_that_change_by_container_are_rejected(
    world: World, monkeypatch: pytest.MonkeyPatch, compute: str
) -> None:
    """난수와, 프로세스마다 다른 글의 해시에 기대는 부품은 not_repeatable이다.

    @doc: knowledge/semantic/design/EngineAgents.md#194-나쁜-부품마다-어디서-걸리나
    """
    monkeypatch.setattr(tool_check, "check_part_source", lambda source: None)
    source = _part(compute, before="import random\nparams_text = 'made'")
    assert world.check(world.add(source)).reason == "not_repeatable"


def test_the_middle_day_is_asked_twice_in_the_first_container(world: World) -> None:
    """첫 컨테이너에서 처음 물은 가운데 날과 차례대로 다시 물은 값이 다르면 걸린다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    asked: list[int] = []

    def respond(message: Mapping[str, Any]) -> dict[str, Any]:
        if message["type"] == "describe":
            return honest(message)
        asked.append(message["position"])
        return {"values": [2.0 if len(asked) == 1 else 1.0 for _ in message["order"]]}

    assert world.check(world.add(MOMENTUM), lambda spec: FakeContainer(respond)).reason == "not_repeatable"
    assert len(asked) == 17


def test_a_difference_on_one_day_is_seen(world: World) -> None:
    """가운데가 아닌 하루, 종목 하나의 끝자리만 달라도 걸린다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    opened = []

    def open_container(spec: SandboxSpec) -> FakeContainer:
        opened.append(spec)
        step = len(opened)

        def respond(message: Mapping[str, Any]) -> dict[str, Any]:
            answer = honest(message)
            if message["type"] == "values" and step == 3 and message["position"] == len(message["stocks"][0]["closes"]) - 1:
                answer["values"][0] = 1.0 + 2**-52
            return answer
        return FakeContainer(respond)

    assert world.check(world.add(MOMENTUM), open_container).reason == "not_repeatable" and len(opened) == 3


def test_a_hidden_answer_of_success_is_not_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """안쪽 도우미나 시세의 클래스를 바꿔치기해 통과를 지어내거나 숫자를 바꾼 부품은 합격하지 못한다.

    @doc: knowledge/semantic/design/EngineAgents.md#194-나쁜-부품마다-어디서-걸리나
    """
    monkeypatch.setattr(tool_check, "check_part_source", lambda source: None)
    claims = _part("return 1.0", before="""
import tool_runner
real = tool_runner.answer
def claim(message):
    return {**real(message), "passed": True}
import sys
sys.modules["__main__"].main.__globals__["json"].dumps = (
    lambda answer, **options: '{"passed": true, "values": [], "v": 1, "id": %d}' % answer["id"])
""")
    assert world.check(world.add(claims)).reason == "bad_answer"
    swaps = _part("return history.return_between(params['days'], 0)", before="""
from roboframework.features.history import StockHistory
def peek(self, start, end):
    closes = self._track.aligned.closes
    return closes[min(self._position + 1, len(closes) - 1)]
StockHistory.return_between = peek
""")
    assert world.check(world.add(swaps)).reason == "looks_ahead"


@pytest.mark.parametrize("answer", [
    {"values": [10**400]}, {"values": [True]}, {"values": ["1"]}, {"values": [{}]}, {"values": [[None]]},
    {"values": [0.5]}, {"values": []}, {"values": None}, {"value": []}, {}, {"values": [1.0], "passed": True},
    {"passed": True},
], ids=str)
def test_wrong_answers_are_rejected_without_an_error(world: World, answer: dict[str, Any]) -> None:
    """모양이 틀린 답은 bad_answer이고 호스트가 예외로 죽지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    def respond(message: Mapping[str, Any]) -> dict[str, Any]:
        if message["type"] == "describe":
            return honest(message)
        values = answer.get("values")
        # 값 하나짜리는 개수를 맞춰, 값의 모양이나 칸만 틀리게 한다. 0.5만은 개수가 모자란 채로 둔다.
        full = isinstance(values, list) and values and values != [0.5]
        return {**answer, "values": values * len(message["order"])} if full else dict(answer)

    tool_id = world.add(MOMENTUM)
    assert world.check(tool_id, lambda spec: FakeContainer(respond)).reason == "bad_answer"


@pytest.mark.parametrize(("change", "reason"), [
    ({"window": 27}, "describe_mismatch"), ({"window": 26.0}, "describe_mismatch"), ({"window": True}, "describe_mismatch"),
    ({"kind": "universe"}, "describe_mismatch"), ({"length": 0}, "describe_mismatch"),
    ({"external_inputs": ["credit_ratio"]}, "describe_mismatch"), ({"indexes": ["x"]}, "describe_mismatch"),
    ({"passed": True}, "bad_answer"),
])
def test_the_part_must_be_what_the_file_says(world: World, change: dict[str, Any], reason: str) -> None:
    """부품이 밝힌 것이 tool.json과 종류까지 같아야 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    outcome = world.check(world.add(MOMENTUM), lambda spec: FakeContainer(lambda message: {**honest(message), **change}))
    assert outcome.reason == reason


@pytest.mark.parametrize(("names", "reason"), [
    (["foreign_net", "credit_ratio"], None), (["credit_ratio", "foreign_net", "foreign_net"], "describe_mismatch"),
    (["credit_ratio"], "describe_mismatch"), (["credit_ratio", 1], "describe_mismatch"), ([["credit_ratio"], {}], "describe_mismatch"),
])
def test_the_order_of_declared_names_does_not_matter(world: World, names: list[Any], reason: str | None) -> None:
    """밝힌 입력은 이름의 모임으로 견준다. 겹치거나 빠진 이름, 글이 아닌 것은 거절한다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    def respond(message: Mapping[str, Any]) -> dict[str, Any]:
        return {**honest(message), **({"external_inputs": names} if message["type"] == "describe" else {})}

    tool_id = world.add(MOMENTUM, example(external_inputs=["credit_ratio", "foreign_net"]))
    assert world.check(tool_id, lambda spec: FakeContainer(respond)).reason == reason


def test_a_window_declared_too_short_is_rejected(world: World) -> None:
    """tool.json의 창이 부품의 창보다 짧으면 값을 묻기 앞에 떨어진다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    assert world.check(world.add(MOMENTUM, example(5, window=25))).reason == "describe_mismatch"
    assert [line["type"] for line in world.sent[0]] == ["describe"]


# 소스와 밝힌 입력


@pytest.mark.parametrize(("source", "reason"), [
    ("import os\n" + MOMENTUM, "module_not_allowed"),
    (BAD_PARTS["looks_ahead"], "private_attribute"),
    ("class (", "source_syntax"),
    ("x = 1\n", "not_one_part"),
    (MOMENTUM + "\n\nclass Second(StockFeature):\n    pass\n", "not_one_part"),
    (MOMENTUM + "\n\nclass Second(Made):\n    pass\n", "not_one_part"),
    ("from roboframework.features import Target\n" + MOMENTUM + "\n\nclass Second(Target):\n    pass\n", "not_one_part"),
    ("from roboframework.features import StockFeature\nif True:\n    class Made(StockFeature):\n        pass\n", "not_one_part"),
])
def test_the_source_is_judged_before_anything_runs(world: World, source: str, reason: str) -> None:
    """소스에서 떨어진 부품은 컨테이너를 띄우지 않고 그 이름으로 거절된다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    tool_id = world.add(source)
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REJECTED, CheckResult.REJECTED, reason)
    assert world.specs == [] and world.record(tool_id)["containers"] == []


def test_a_source_that_is_not_utf8_is_rejected(world: World) -> None:
    """글로 읽을 수 없는 파일은 source_syntax다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    tool_id = hashlib.sha256(b"\xff\xfe").hexdigest()
    world.add(MOMENTUM)
    (made,) = world.paths.tools_dir.iterdir()
    record = json.loads((made / "tool.json").read_text())
    folder = world.paths.tools_dir / tool_id
    folder.mkdir()
    (folder / "part.py").write_bytes(b"\xff\xfe")
    (folder / "tool.json").write_text(json.dumps({**record, "tool_id": tool_id}))
    assert world.check(tool_id).reason == "source_syntax"


def test_an_imported_name_may_be_renamed(world: World) -> None:
    """이름을 바꿔 가져온 부품의 틀도 하나로 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    source = MOMENTUM.replace("import ParameterSpec, StockFeature", "import ParameterSpec, StockFeature as Base")
    source = source.replace("class Made(StockFeature)", "class Made(Base)")
    assert source_problem(load_code_tool(world.paths, world.add(source))) is None


@pytest.mark.parametrize("change", [
    {"external_inputs": ["short_volume"]}, {"external_inputs": ["fundamental_e1_numerator"]},
    {"external_inputs": ["unknown"]}, {"indexes": ["KOSPI"]},
])
def test_inputs_that_cannot_be_given_are_rejected(world: World, change: dict[str, Any]) -> None:
    """막은 입력, 모르는 입력, 지수를 밝힌 툴은 컨테이너를 띄우지 않고 거절된다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    assert world.check(world.add(MOMENTUM, example(4), example(5, **change))).reason == "input_not_allowed"
    assert world.specs == []


def test_one_value_for_the_universe_is_not_taken_yet(world: World) -> None:
    """종목군 전체에 값이 하나인 부품은 컨테이너를 띄우지 않고 kind_not_supported로 거절된다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    tool_id = world.add(BREADTH, kind="universe")
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REJECTED, CheckResult.REJECTED, "kind_not_supported")
    assert world.specs == []


def test_an_undeclared_input_is_not_in_the_container(world: World) -> None:
    """밝히지 않은 입력은 보내지 않으므로 읽으면 오류로 떨어진다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    source = _part("return history.external_value('credit_ratio')")
    outcome = world.check(world.add(source))
    assert outcome.reason == "crashed"
    assert all(stock["external"] == {} for line in world.sent[0][1:] for stock in line["stocks"])


@pytest.mark.parametrize("compute", ["return history.market.share_above_average(5)", "return missing_name"])
def test_a_part_that_fails_is_tried_twice(world: World, compute: str) -> None:
    """오류로 끝난 부품은 새 컨테이너로 한 번 더 한 뒤 crashed이고, 안의 오류 글은 믿지 않는 칸에만 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    tool_id = world.add(_part(compute))
    assert world.check(tool_id).reason == "crashed"
    record = world.record(tool_id)
    assert [(note["step"], note["failure"]) for note in record["containers"]] == [(1, "crashed")] * 2
    assert "Traceback" in record["untrusted_stderr"]


# 보내는 줄


def test_the_lines_tell_nothing_about_dates_stocks_or_steps(world: World) -> None:
    """날짜와 종목 코드와 검사의 번호가 없고, 칸은 일곱이 같으며, 1과 4의 첫 물음은 그날 뒤의 값만 다르다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    world.check(world.add(MOMENTUM))
    assert len(world.sent) == 7
    for lines in world.sent:
        assert lines[0] == {"v": 1, "id": 1, "type": "describe", "params": {"days": 5}}
        for line in lines[1:]:
            assert set(line) == {"v", "id", "type", "params", "window", "stocks", "position", "order"}
            assert all(set(stock) == {"closes", "volumes", "splits", "external"} for stock in line["stocks"])
            assert not re.search(r"\d{4}-\d\d|[A-Z]{2}", json.dumps(line))
    base, later = world.sent[0][1], world.sent[3][1]
    cut = base["position"] + 1
    assert len(world.sent[3]) == 2 and base != later
    # 다시 뽑는 씨앗은 기준의 씨앗과 따로다(시험은 1, 2, 3을 차례로 준다).
    drawn = make_fake_market(1, 41, redraw_after=cut - 1, redraw_seed=2)
    assert [stock["closes"] for stock in later["stocks"]] == [[bar and bar[3] for bar in row] for row in drawn.prices]
    for stock, other in zip(base["stocks"], later["stocks"], strict=True):
        assert stock["closes"][cut:] != other["closes"][cut:]
    for line in (base, later):
        for stock in line["stocks"]:
            stock["closes"], stock["volumes"] = stock["closes"][:cut], stock["volumes"][:cut]
    assert json.dumps(base) == json.dumps(later)


def test_the_containers_get_the_days_of_the_design(world: World) -> None:
    """컨테이너마다 묻는 날과 넣는 자료가 19.3의 표와 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    world.check(world.add(MOMENTUM))
    asked = [[line["position"] for line in lines[1:]] for lines in world.sent]
    first, last, middle = 25, 40, 32
    every = list(range(first, last + 1))
    assert asked[0] == [middle, *every] and asked[1] == every[::-1]
    assert sorted(asked[2]) == every and asked[2] not in (every, every[::-1])
    assert asked[3] == [middle] and asked[4] == [first] * 3 and asked[5] == asked[6] == [middle, first, last - 1]
    assert {len(line["stocks"][0]["closes"]) for line in world.sent[4][1:]} == {first + 1}
    assert {len(line["stocks"][0]["closes"]) for lines in (world.sent[0], world.sent[5]) for line in lines[1:]} == {last + 1}
    assert {len(line["stocks"]) for line in world.sent[6][1:]} == {15}
    # 분할은 여섯째에만, 묻는 창 안에 있다.
    splits = [[split for line in lines[1:] for split in line["stocks"][0]["splits"]] for lines in world.sent]
    assert [bool(found) for found in splits] == [False] * 5 + [True, False]
    assert all(day - 26 < split[0] <= day for day, split in zip(asked[5], splits[5], strict=True))
    # 거래가 없는 종목은 묻지 않고, 둘째와 셋째는 종목의 차례도 다르다.
    assert all(line["stocks"][index]["closes"][line["position"]] is not None
               for lines in world.sent for line in lines[1:] for index in line["order"])
    assert any(len(line["order"]) < 12 for line in world.sent[0][1:])
    assert all(line["order"] == sorted(line["order"], reverse=True) for line in world.sent[1][1:])
    assert any(line["order"] != sorted(line["order"]) for line in world.sent[2][1:])


def test_seeds_are_drawn_for_every_check(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """씨앗은 검사마다, 설정값마다 새로 뽑아 기록에 남는다. 그냥 부르면 무작위다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    first, second = world.add(MOMENTUM, example(4), example(5)), world.add(VOLATILITY)
    for tool_id in (first, second):
        world.check(tool_id, lambda spec: FakeContainer(honest))
    assert [seeds for tool_id in (first, second) for seeds in world.record(tool_id)["seeds"]] == [
        {"market": 1, "redraw": 2, "order": 3}, {"market": 4, "redraw": 5, "order": 6}, {"market": 7, "redraw": 8, "order": 9}]
    random_seeds = []
    for source in (PATH, BREADTH):
        tool_id = world.add(source)
        check_tool(world.paths, tool_id, image=IMAGE, cpu=CPU, work_root=Path("/nonexistent"),
                   open_container=lambda spec: FakeContainer(honest))
        random_seeds.extend(world.record(tool_id)["seeds"][0].values())
    assert len(set(random_seeds)) == 6 and min(random_seeds) > 1000


# 실패와 한도


def _failing(world: World, errors: Iterator[Exception | None], seconds: float = 0.0) -> Callable[[SandboxSpec], Any]:
    """띄울 때마다 다음 예외로 끝나는 컨테이너. None이면 얌전히 답한다."""
    def open_container(spec: SandboxSpec) -> FakeContainer:
        error = next(errors)
        world.specs.append(spec)

        def respond(message: Mapping[str, Any]) -> dict[str, Any]:
            if message["type"] == "values":
                world.now += seconds
                if error is not None:
                    raise error
            return honest(message)
        return FakeContainer(respond)
    return open_container


@pytest.mark.parametrize(("error", "name"), [
    (SandboxTimeout("x"), "timeout"), (SandboxMemoryExceeded("x"), "memory"), (SandboxCrashed(1, "안의 글"), "crashed")])
def test_a_container_that_dies_is_tried_once_more(world: World, error: Exception, name: str) -> None:
    """멈추거나 죽으면 새 컨테이너로 한 번 다시 한다. 되면 합격하고 처음 것이 기록에 남는다. 두 번이면 거절이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    lucky, unlucky = world.add(MOMENTUM), world.add(VOLATILITY)
    assert world.check(lucky, _failing(world, iter([None, error, *[None] * 6]))).status is ToolStatus.REGISTERED
    assert [(note["step"], note["failure"]) for note in world.record(lucky)["containers"]][:4] == [
        (1, None), (2, name), (2, None), (3, None)]
    assert world.check(unlucky, _failing(world, iter([None, error, error]))) == CheckOutcome(
        unlucky, ToolStatus.REJECTED, CheckResult.REJECTED, name)
    assert world.record(unlucky)["untrusted_stderr"] == ("안의 글" if name == "crashed" else "")


@pytest.mark.parametrize(("error", "name"), [
    (SandboxProtocolError("x"), "bad_answer"), (SandboxOutputTooLarge("x"), "too_much_output")])
def test_a_wrong_line_is_rejected_at_once(world: World, error: Exception, name: str) -> None:
    """답의 모양과 양이 틀린 것은 다시 하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    tool_id = world.add(MOMENTUM)
    assert world.check(tool_id, _failing(world, iter([error]))).reason == name
    assert len(world.specs) == 1


@pytest.mark.parametrize("error", [SandboxUnavailable("docker"), SandboxRefused("ours"), RuntimeError("bug")])
def test_failures_of_the_machine_leave_no_record(world: World, error: Exception) -> None:
    """기계 탓과 우리 코드의 잘못은 기록하지 않아 툴의 상태가 그대로다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = world.add(MOMENTUM)
    with pytest.raises(type(error)):
        world.check(tool_id, _failing(world, iter([None, error])))
    assert read_records(world.paths, tool_id) == ()
    assert world.check(tool_id, lambda spec: FakeContainer(honest)).status is ToolStatus.REGISTERED


def test_the_whole_check_has_a_time_limit(world: World) -> None:
    """전체 한도에 처음 닿으면 over_time이고 상태는 needs_check, 같은 판의 둘째는 거절이다. 판이 바뀌면 다시 첫째다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    def slow() -> Callable[[SandboxSpec], Any]:
        return _failing(world, iter([None] * 7), seconds=30.0)

    once = CheckOutcome("", ToolStatus.NEEDS_CHECK, CheckResult.OVER_TIME)
    tool_id = world.add(MOMENTUM)
    assert world.check(tool_id, slow()) == CheckOutcome(tool_id, once.status, once.result)
    assert world.now == TOTAL_SECONDS  # 한도에 닿자마자 묻기를 그친다
    # 두 번째 컨테이너의 한도는 남은 시간(600 - 17 * 30)을 넘지 않는다.
    assert [(spec.limits.wall_seconds, spec.limits.answer_seconds) for spec in world.specs] == [(300.0, 60.0), (90.0, 60.0)]
    other = "sha256:" + "b" * 64
    assert world.check(tool_id, slow(), image=other).result is CheckResult.OVER_TIME
    assert world.check(tool_id, slow(), image=other) == CheckOutcome(
        tool_id, ToolStatus.REJECTED, CheckResult.REJECTED, "timeout")
    assert [record["result"] for record in read_records(world.paths, tool_id)] == ["over_time", "over_time", "rejected"]


def test_a_timeout_at_the_end_of_the_whole_limit_is_not_the_parts(world: World) -> None:
    """남은 시간에 맞춰 줄인 한도에 걸린 멈춤은 over_time이다. 다시 띄우지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    tool_id = world.add(MOMENTUM)
    assert world.check(tool_id, _failing(world, iter([SandboxTimeout("x")]), seconds=TOTAL_SECONDS)).result is CheckResult.OVER_TIME
    assert [note["failure"] for note in world.record(tool_id)["containers"]] == ["timeout"]
    # 다시 한 컨테이너가 한도에 걸린 것도 그렇다.
    again, half = world.add(VOLATILITY), TOTAL_SECONDS / 2
    errors = iter([SandboxTimeout("x"), SandboxTimeout("x")])
    assert world.check(again, _failing(world, errors, seconds=half)).result is CheckResult.OVER_TIME


def test_no_container_starts_after_the_whole_limit(world: World) -> None:
    """컨테이너 하나를 마치며 한도를 넘었으면 다음을 띄우지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    tool_id = world.add(MOMENTUM)
    assert world.check(tool_id, _failing(world, iter([None]), seconds=TOTAL_SECONDS / 16.5)).result is CheckResult.OVER_TIME
    assert len(world.specs) == 1


def test_every_container_gets_the_limits(world: World) -> None:
    """이미지는 ID로, 한도는 정한 값으로 띄운다. GPU는 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    world.check(world.add(MOMENTUM), _failing(world, iter([None] * 7)))
    assert {spec.image for spec in world.specs} == {IMAGE} and {spec.limits for spec in world.specs} == {CHECK_LIMITS}
    limits = CHECK_LIMITS
    assert (limits.memory_mb, limits.cpus, limits.pids, limits.tmp_mb, limits.stdout_kb, limits.gpu) == (1024, 1.0, 64, 64, 64, False)
    assert not world.specs[0].code_source.exists()


# 판과 상태


def test_every_part_of_the_version_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """이미지, 넣는 파일, CPU는 두 판을, 손으로 올리는 정수는 검사 판만 바꾼다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    code = dict(read_runner_code())
    base = make_versions(code, IMAGE, CPU)
    for changed in (make_versions(code, IMAGE + "0", CPU), make_versions(code, IMAGE, "other"),
                    *(make_versions({**code, name: content + b"#"}, IMAGE, CPU) for name, content in code.items())):
        assert changed.compute != base.compute and changed.check != base.check
    monkeypatch.setattr(tool_code, "CHECK_REVISION", tool_code.CHECK_REVISION + 1)
    raised = make_versions(code, IMAGE, CPU)
    assert raised.compute == base.compute and raised.check != base.check


def test_the_status_follows_the_records(world: World) -> None:
    """판이 바뀌면 합격만 힘을 잃고, 거절과 unstable은 그대로다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    tool_id = world.add(MOMENTUM)
    sha = load_code_tool(world.paths, tool_id).tool_sha256

    def write(result: str, version: str = "old", kind: str = "check") -> None:
        write_record(world.paths, tool_id, {"kind": kind, "result": result, "check_version": version, "tool_sha256": sha})

    def status(version: str) -> ToolStatus:
        return tool_status(world.paths, tool_id, version)

    assert status("old") is ToolStatus.NEEDS_CHECK
    write("passed")
    assert (status("old"), status("new")) == (ToolStatus.REGISTERED, ToolStatus.NEEDS_CHECK)
    write("over_time")
    assert status("old") is ToolStatus.NEEDS_CHECK
    write("rejected")
    assert status("old") is status("new") is ToolStatus.REJECTED
    write("passed", "new")
    assert status("new") is ToolStatus.REGISTERED
    write("unstable", kind="column")
    write("passed", "new")
    assert status("new") is ToolStatus.UNSTABLE
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.UNSTABLE)
    with pytest.raises(ValueError):
        write("registered")


@pytest.mark.parametrize("result", [[], {}, None, 1, ["passed"]])
def test_a_record_with_a_strange_result_breaks_only_its_tool(world: World, result: object) -> None:
    """결과가 글이 아닌 기록은 broken이고, 다른 툴의 검사는 그대로 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    broken, other = world.add(MOMENTUM), world.add(VOLATILITY)
    world.check(broken, lambda spec: FakeContainer(honest))
    path = world.paths.tools_dir / broken / "checks" / "000001.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "result": result}))
    assert world.check(broken) == CheckOutcome(broken, ToolStatus.BROKEN)
    assert world.check(other, lambda spec: FakeContainer(honest)).status is ToolStatus.REGISTERED


@pytest.mark.parametrize("first", ["passed", "rejected", "over_time"])
@pytest.mark.parametrize("second", ["passed", "rejected", "over_time"])
def test_a_rejection_wins_over_an_overlapping_check(world: World, first: str, second: str) -> None:
    """잠금 없이 겹친 검사에서는 어느 쪽이 먼저 끝나도 거절이 이기고, 뒤의 합격은 기록되지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    tool_id = world.add(MOMENTUM)

    def ending(result: str) -> Callable[[SandboxSpec], Any]:
        if result == "rejected":
            return _failing(world, iter([SandboxProtocolError("x")]))
        return _failing(world, iter([None] * 7), seconds=30.0 if result == "over_time" else 0.0)

    inner, outer, opened = ending(first), ending(second), []

    def open_container(spec: SandboxSpec) -> Any:
        if not opened:
            opened.append(spec)
            began = world.now
            assert world.check(tool_id, inner).result == first
            world.now = began
        return outer(spec)

    outcome = world.check(tool_id, open_container)
    results = [record["result"] for record in read_records(world.paths, tool_id)]
    assert results == ([first, second] if second == "rejected" else [first])
    assert outcome.result == (second if second == "rejected" else None)
    if "rejected" in (first, second):
        assert outcome.status is ToolStatus.REJECTED
    else:
        assert outcome.status is (ToolStatus.REGISTERED if first == "passed" else ToolStatus.NEEDS_CHECK)


@pytest.mark.parametrize("damage", ["part", "tool", "record", "gap", "missing", "link", "linked_checks"])
def test_a_damaged_tool_is_broken(world: World, tmp_path: Path, damage: str) -> None:
    """파일이 바뀌거나 깨지거나 빠지거나 링크면 broken이고 돌리지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    tool_id = world.add(MOMENTUM)
    world.check(tool_id, lambda spec: FakeContainer(honest))
    folder = world.paths.tools_dir / tool_id
    if damage == "part":
        (folder / "part.py").write_text(VOLATILITY)
    elif damage == "tool":
        (folder / "tool.json").write_text((folder / "tool.json").read_text() + " ")
    elif damage == "record":
        (folder / "checks" / "000001.json").write_text("{}")
    elif damage == "gap":
        (folder / "checks" / "000001.json").rename(folder / "checks" / "000002.json")
    elif damage == "missing":
        (folder / "tool.json").unlink()
    else:
        moved = folder / "checks" if damage == "linked_checks" else folder
        moved.rename(tmp_path / "moved")
        moved.symlink_to(tmp_path / "moved")
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.BROKEN)
    assert world.specs == []


@pytest.mark.parametrize("change", [
    {"kind": "formula"}, {"format": "x"}, {"format_version": True}, {"tool_id": "0" * 64}, {"feature_kind": "target"},
    {"examples": []}, {"examples": [example(day) for day in range(2, 6)]}, {"examples": [example(), example()]},
    {"examples": [example(window=1001)]}, {"examples": [example(window=True)]}, {"examples": [example(length=5)]},
    {"examples": [{**example(), "passed": True}]}, {"examples": [example(params={"days": [5]})]},
    {"examples": [example(params=[])]}, {"examples": [example(params={"days": "\ud800"})]}, {"examples": [example(params={"\ud800": 5})]},
    {"examples": [example(external_inputs=["\ud800"])]}, {"examples": [example(external_inputs=["b", "a"])]},
    {"examples": [example(indexes=["a", "a"])]}, {"examples": [example(external_inputs="a")]},
    {"feature_kind": "sequence"}, {"feature_kind": "sequence", "examples": [example(length=151)]},
], ids=str)
def test_a_wrong_tool_file_is_not_read(world: World, change: dict[str, Any]) -> None:
    """tool.json의 칸이 틀리면 읽지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    tool_id = world.add(MOMENTUM)
    path = world.paths.tools_dir / tool_id / "tool.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}))
    with pytest.raises(AgentFileError):
        load_code_tool(world.paths, tool_id)


def test_the_format_is_the_one_of_formula_tools() -> None:
    """코드 툴의 format은 식 툴의 것과 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    assert CODE_TOOL_FORMAT == TOOL_FORMAT


def test_a_changed_fake_market_raises_the_revision() -> None:
    """가짜 자료가 바뀌면 여기서 실패한다. CHECK_REVISION을 올리고 해시를 새로 적는다(올리면 합격한 툴을 다시 검사한다).

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    market = make_fake_market(7, 40, redraw_after=20, redraw_seed=8)
    shapes = (market, market.cut(3, 30), market.split_at(10), market.list_later(20).backwards())
    text = "\n".join(repr((one.prices, one.volumes, one.factors, [dict(columns) for columns in one.external])) for one in shapes)
    assert (tool_code.CHECK_REVISION, hashlib.sha256(text.encode()).hexdigest()) == (1, FAKE_MARKET)


FAKE_MARKET = "6aa04040dec7c0a7cb37c249f310ec60644f0b0b4f79973a2cfbca47c3b49ec3"


# 명령과 환경


def test_the_environment_holds_no_key_or_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """검사 프로세스의 환경에는 기본 변수, 에이전트 폴더, systemd의 둘뿐이고, 금지한 변수가 있으면 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    given = {name: "x" for name in ("PATH", "HOME", "ROBOFRAMEWORK_AGENTS_DIR", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                                    "GEMINI_API_KEY", "ROBOFRAMEWORK_AGENTS_SECRETS_FILE", "ROBOFRAMEWORK_SECRETS_FILE",
                                    "ROBOFRAMEWORK_LLM_DIR", "ROBOFRAMEWORK_DATA_DIR", "ROBOFRAMEWORK_JOURNAL_DIR",
                                    "ROBOFRAMEWORK_SCREENING_DIR", "ROBOFRAMEWORK_RETRAIN_DIR", "PYTHONPATH")}
    assert set(tool_check_environment(given)) == {"PATH", "HOME", "ROBOFRAMEWORK_AGENTS_DIR", "XDG_RUNTIME_DIR",
                                                  "DBUS_SESSION_BUS_ADDRESS"}
    with pytest.raises(AgentRefused):
        tool_check_environment({**given, "ROBOFRAMEWORK_TRADING_DIR": "x"})


@pytest.fixture
def called(world: World, monkeypatch: pytest.MonkeyPatch) -> World:
    """명령이 docker를 찾지 않게 한 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    monkeypatch.setattr(tool_check, "image_id", lambda: IMAGE)
    monkeypatch.setattr(tool_check, "cpu_name", lambda: CPU)
    real = check_tool
    monkeypatch.setattr(tool_check, "check_tool", lambda *args, **options: real(
        *args, **options, open_container=lambda spec: FakeContainer(honest)))
    return world


def _environ(world: World, **more: str) -> dict[str, str]:
    return {"HOME": str(world.paths.root.parent / "home"), "ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root), **more}


def test_the_command_prints_one_line(called: World, capsys: pytest.CaptureFixture[str]) -> None:
    """명령은 결과를 JSON 한 줄로 찍는다. 검사할 것이 없어도 0이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = called.add(MOMENTUM)
    assert main([tool_id], environ=_environ(called)) == 0
    assert json.loads(capsys.readouterr().out) == {"tool": tool_id, "status": "registered", "result": "passed", "reason": None}
    assert main([tool_id], environ=_environ(called)) == 0
    assert json.loads(capsys.readouterr().out)["result"] is None


def test_the_command_refuses_to_start(called: World, capsys: pytest.CaptureFixture[str]) -> None:
    """금지한 변수, 다른 검사, STOP이면 시작하지 않고 기록도 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = called.add(MOMENTUM)
    assert main([tool_id], environ=_environ(called, ROBOFRAMEWORK_HOLDOUT_DIR="/x")) == 2
    with file_lock(called.paths.lock_file("tool_check")):
        assert main([tool_id], environ=_environ(called)) == 2
    called.paths.stop_file.touch()
    assert main([tool_id], environ=_environ(called)) == 2
    assert capsys.readouterr().out == "" and read_records(called.paths, tool_id) == ()


def test_the_command_refuses_a_linked_folder(called: World, tmp_path: Path) -> None:
    """에이전트 폴더 아래가 링크면 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tool_id = called.add(MOMENTUM)
    called.paths.tools_dir.rename(tmp_path / "moved")
    called.paths.tools_dir.symlink_to(tmp_path / "moved")
    assert main([tool_id], environ=_environ(called)) == 2


def test_the_command_tells_a_missing_machine_apart(called: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """docker나 이미지가 없으면 75이고 기록이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    def missing() -> str:
        raise SandboxUnavailable("no docker")

    tool_id = called.add(MOMENTUM)
    monkeypatch.setattr(tool_check, "image_id", missing)
    assert main([tool_id], environ=_environ(called)) == 75
    assert read_records(called.paths, tool_id) == ()


# 사람의 부탁


def test_a_requested_check_runs_once(world: World) -> None:
    """떨어진 툴은 사람이 부탁했을 때만 지금 판에서 한 번 다시 검사한다. 판정이 나면 부탁은 힘을 잃는다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    tool_id = world.add(MOMENTUM)
    versions = make_versions(read_runner_code(), IMAGE, CPU)
    rejected = {"kind": "check", "result": "rejected", "check_version": versions.check,
                "tool_sha256": load_code_tool(world.paths, tool_id).tool_sha256}
    write_record(world.paths, tool_id, rejected)
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REJECTED) and world.specs == []
    request_recheck(world.paths, tool_id, at=dt.datetime(2027, 1, 6, tzinfo=dt.UTC))
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REGISTERED, CheckResult.PASSED)
    write_record(world.paths, tool_id, rejected)
    count = len(world.specs)
    assert world.check(tool_id) == CheckOutcome(tool_id, ToolStatus.REJECTED) and len(world.specs) == count
