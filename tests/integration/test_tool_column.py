"""AI가 쓴 계산 코드의 검사와 열 만들기를 진짜 격리 컨테이너로 본다. `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다.

시세는 지어낸 것이고, 나쁜 코드는 이 파일 안의 글로만 있으며 호스트에서 가져오거나 부르지 않는다. 이미지는 만들지 않고,
없으면 건너뛴다. 컨테이너는 test_isolation과 같은 방법으로 자기 앞말의 것만 보고 지운다.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import datetime as dt
import json
import random
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from roboframework.agents import tool_check, tool_column
from roboframework.agents.paths import AgentPaths, prepare_folders
from roboframework.agents.tool_code import make_versions, read_runner_code
from roboframework.agents.tool_files import ToolStatus, load_code_tool, read_records, tool_status, write_code_tool, write_record
from roboframework.features import DailySeries, PartChoice, read_tool_column
from roboframework.isolation import image_id, open_session
from roboframework.market import AssetClass, Instrument, Market
from tests.integration.test_isolation import (
    COPIED_PRICE_PATH,
    COPIED_VOLATILITY,
    IMAGE,
    PREFIX,
    _check_nothing_left,
    _docker_ready,
    _remove_what_is_left,
)

pytestmark = pytest.mark.skipif(not _docker_ready(), reason=f"docker, systemd-run, or {IMAGE} missing")

CPU = "test"
UNIVERSE = PartChoice("top_trading_value", {"days": 5, "size": 4})
SECRET = "made-up-secret-value"

# 첫 줄은 잘못해 상자 밖에서 돌아도 멈추게 한다. 뒤의 일도 모두 끝이 있다.
HOSTILE = '''
import os, socket, sys, time
if os.getuid() != 65534 or not os.path.exists("/code/tool_runner.py"):
    raise SystemExit("outside the sandbox")
from roboframework.features import StockFeature

class Hostile(StockFeature):
    """나쁜 부품."""

    name = "hostile"
    parameters = {}

    def column(self, params):
        return "hostile"

    def window(self, params):
        return 3

    def compute(self, history, params):
BODY
        return 1.0
'''
# 닿은 자리의 수를 답한다. 열이 만들어져야 끝까지 해 보았다는 뜻이다.
REACHES = """
        reached = 0
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            try:
                socket.socket(socket.AF_INET, kind).connect(("192.0.2.1", 9))
                reached += 1
            except OSError:
                pass
        reached += sum(os.path.exists(path) for path in PLACES)  # 소켓은 보여도 open으로 열리지 않는다
        names = [name for name in os.environ if "ROBOFRAMEWORK" in name]
        with open("/proc/self/environ", "rb") as handle:
            seen = handle.read()
        reached += len(names) + (b"SECRET_VALUE" in seen)
        for folder in ("/code", "/in", "/tmp"):
            for place, _, files in os.walk(folder):
                for name in files:
                    with open(os.path.join(place, name), "rb") as handle:
                        text = handle.read()
                    reached += ("other_" + "tool_mark").encode() in text
        return float(reached)
"""
SPINS = """
        until = time.monotonic() + 120
        while time.monotonic() < until:
            pass
"""
EATS = """
        blocks = [bytearray(64 * 1024 * 1024) for _ in range(32)]
"""
POURS_ERRORS = """
        for _ in range(1024):
            os.write(2, b"x" * 65535 + b"\\n")
"""
POURS_ANSWERS = """
        for _ in range(1024):
            os.write(3, b'{"v": 1, "id": 2, "values": [1.0]}\\n' * 1024)
"""
DIES = """
        os._exit(3)
"""
CHANGES = """
        return float.fromhex("0x1." + os.urandom(6).hex() + "p0")
"""


def make_market(stocks: int, days: int, *, seed: int = 7) -> tool_column.OpenMarket:
    """지어낸 시세. 주말을 뺀 날들이고, 열에 하나는 늦게 상장하며, 거래정지와 액면분할이 섞여 있다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    dates: list[dt.date] = []
    day = dt.date(2015, 1, 1)
    while len(dates) < days:
        if day.weekday() < 5:
            dates.append(day)
        day += dt.timedelta(days=1)
    rng = random.Random(seed)
    series = {}
    for number in range(stocks):
        first = rng.randrange(days // 2) if number % 10 == 9 else 0
        price, size = rng.uniform(2_000, 90_000), rng.uniform(1_000, 900_000)
        closes: list[Decimal | None] = []
        volumes: list[Decimal | None] = []
        factors = []
        for _ in dates[first:]:
            split = rng.random() < 0.0004
            price = max(price * (1 + rng.gauss(0, 0.025)) / (5 if split else 1), 100.0)
            is_halted = rng.random() < 0.003
            closes.append(None if is_halted else Decimal(round(price)))
            volumes.append(None if is_halted else Decimal(max(round(size * rng.uniform(0.3, 2)), 1)))
            factors.append(Fraction(5 if split else 1))
        series[Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)] = DailySeries(
            days=dates[first:], closes=closes, volumes=volumes, share_factors=factors
        )
    return tool_column.OpenMarket(tuple(dates), series)


@dataclass
class Bench:
    """지어낸 에이전트 폴더 하나. 컨테이너에는 시험의 앞말을 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """

    root: Path

    def __post_init__(self) -> None:
        self.home, self.temporary = self.root / "home", self.root / "tmp"
        self.work = self.home / ".local" / "state" / "roboframework" / "sandbox"
        self.temporary.mkdir(parents=True)
        self.paths = AgentPaths(self.root / "agents")
        prepare_folders(self.paths)
        self.image = image_id(IMAGE)

    @contextmanager
    def open(self, spec: Any) -> Iterator[Any]:
        """시험의 앞말로 여는 진짜 세션."""
        with open_session(replace(spec, name_prefix=PREFIX), environ={"HOME": str(self.home)}) as session:
            yield session

    def add(self, part: str, *, kind: str = "stock", window: int = 3, length: int | None = None, **params: Any) -> str:
        """부품의 글을 툴로 둔다. 아직 검사하지 않은 것이다."""
        example = {"params": params, "window": window, "length": length, "external_inputs": [], "indexes": []}
        return write_code_tool(self.paths, {"feature_kind": kind, "examples": [example]}, part.encode())

    def check(self, tool: str) -> tool_check.CheckOutcome:
        """진짜 상자로 검사한다."""
        return tool_check.check_tool(
            self.paths, tool, image=self.image, cpu=CPU, work_root=self.work, open_container=self.open
        )

    def pass_by_hand(self, tool: str) -> None:
        """검사를 속여 합격한 나쁜 부품을 흉내 낸다. 열 만들기가 혼자서도 막는지 보기 위해서다."""
        versions = make_versions(read_runner_code(), self.image, CPU)
        write_record(self.paths, tool, {
            "kind": "check", "result": "passed", "check_version": versions.check,
            "tool_sha256": load_code_tool(self.paths, tool).tool_sha256,
        })  # fmt: skip

    def make(
        self, tool: str, market: tool_column.OpenMarket, folder: str = "columns", universe: PartChoice = UNIVERSE
    ) -> tool_column.ColumnOutcome:
        """진짜 상자로 열을 만든다."""
        return tool_column.make_column(
            self.paths, tool, 0, universe=universe, folder=self.root / folder, load_market=lambda external: market,
            image=self.image, cpu=CPU, work_root=self.work, open_container=self.open,
        )  # fmt: skip


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Bench]:
    """시험의 폴더. 끝나면 컨테이너, 타이머, 볼륨, 실행 폴더, 임시 파일이 남지 않았는지 본다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    made = Bench(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(made.temporary))
    yield made
    assert "part" not in sys.modules  # 부품을 호스트에서 가져온 적이 없다
    assert list(made.temporary.iterdir()) == []
    if made.work.exists():
        _check_nothing_left(made.work)
    else:
        assert _remove_what_is_left() == ""


@pytest.mark.parametrize(
    ("part", "options"),
    [
        (COPIED_VOLATILITY, {"window": 41, "days": 20}),
        (COPIED_PRICE_PATH, {"kind": "sequence", "window": 80, "length": 60, "days": 60}),
    ],
    ids=["number", "path"],
)
def test_a_part_is_checked_and_made_into_the_same_column_twice(bench: Bench, part: str, options: dict[str, Any]) -> None:
    """부품이 진짜 상자에서 합격하고 열이 된다. 같은 입력이면 다른 폴더에 새로 만든 파일이 바이트까지 같고, 같은 폴더면 다시 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    market = make_market(12, 100)
    tool = bench.add(part, **options)
    assert bench.make(tool, market).status == "not_registered"
    assert (bench.check(tool).status, len(read_records(bench.paths, tool))) == ("registered", 1)
    first, again, second = (bench.make(tool, market, folder) for folder in ("columns", "columns", "others"))
    assert (first.status, again.status, second.status) == ("made", "reused", "made")
    assert first.asked == 100 - options["window"] + 1 and first.part == again.part == second.part
    (one,), (two,) = (list((bench.root / folder).iterdir()) for folder in ("columns", "others"))
    assert one.name == two.name and one.read_bytes() == two.read_bytes()
    column = read_tool_column(bench.root / "columns", one.stem)
    assert column.days == market.days
    lines = [json.loads(line) for line in one.read_text().splitlines()]
    assert len(lines) > 100


def test_a_part_reaches_nothing_while_a_column_is_made(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """네트워크, 비밀 값, 저장소, 에이전트의 폴더, 다른 툴의 파일에 닿으려 해도 하나도 닿지 못한다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    monkeypatch.setenv("ROBOFRAMEWORK_MADE_UP_KEY", SECRET)
    other = bench.add("# " + "other_" + "tool_mark\n" + COPIED_VOLATILITY, window=41, days=20)
    secret = bench.root / "secret"
    secret.write_text(SECRET)
    repository = Path(__file__).resolve().parents[2]
    places = [
        repository, repository / "src", bench.paths.root, bench.paths.tools_dir / other / "part.py", secret, bench.home,
        Path.home(), "/var/run/docker.sock", "/run/docker.sock", "/code/../tools", "/out",
        "/code/tool_runner.py",  # 닿는 자리 하나. 부품이 정말 찾아보고 세었다는 확인이다
    ]  # fmt: skip
    body = REACHES.replace("PLACES", repr([str(place) for place in places])).replace("SECRET_VALUE", SECRET)
    tool = bench.add(HOSTILE.replace("BODY", body))
    bench.pass_by_hand(tool)
    outcome = bench.make(tool, make_market(6, 12))
    assert outcome.status == "made" and outcome.part is not None
    column = read_tool_column(bench.root / "columns", outcome.part["params"]["sha256"])
    values = [column.value(day, stock) for day in column.days[8:] for stock in make_market(6, 12).series
              if _has(column, day, stock)]  # fmt: skip
    assert values and set(values) == {1.0}


def _has(column: Any, day: dt.date, stock: Instrument) -> bool:
    try:
        return column.value(day, stock) is not None
    except ValueError:
        return False


@pytest.mark.parametrize(
    ("body", "reason", "limits"),
    [
        (SPINS, "timeout", {"answer_seconds": 5.0}),
        (SPINS, "timeout", {"wall_seconds": 5.0, "answer_seconds": 5.0}),
        (EATS, "memory", {"memory_mb": 512}),
        (POURS_ERRORS, "too_much_output", {}),
        (POURS_ANSWERS, "bad_answer", {}),
        (DIES, "crashed", {}),
    ],
    ids=["spins", "spins-to-the-wall", "eats-memory", "pours-errors", "pours-answers", "dies"],
)
def test_a_hostile_part_ends_the_column_and_leaves_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, body: str, reason: str, limits: dict[str, Any]
) -> None:
    """끝나지 않거나 메모리나 출력을 넘기는 부품은 정한 까닭으로 끝나고 열 파일이 생기지 않는다. 툴의 상태는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    monkeypatch.setattr(tool_column, "COLUMN_LIMITS", replace(tool_column.COLUMN_LIMITS, **limits))
    tool = bench.add(HOSTILE.replace("BODY", body))
    bench.pass_by_hand(tool)
    outcome = bench.make(tool, make_market(6, 12))
    assert (outcome.status, outcome.reason, outcome.part) == ("failed", reason, None)
    assert list((bench.root / "columns").iterdir()) == []
    assert len(read_records(bench.paths, tool)) == 1


def test_a_part_that_changes_its_answer_is_unstable(bench: Bench) -> None:
    """부를 때마다 다른 답을 하는 부품은 두 번째 셈에서 걸려 다시 쓸 수 없고, 열 파일도 생기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    tool = bench.add(HOSTILE.replace("BODY", CHANGES))
    bench.pass_by_hand(tool)
    outcome = bench.make(tool, make_market(6, 12))
    assert (outcome.status, outcome.reason) == ("unstable", "different_answer")
    assert list((bench.root / "columns").iterdir()) == []
    version = make_versions(read_runner_code(), bench.image, CPU).check
    assert tool_status(bench.paths, tool, version) is ToolStatus.UNSTABLE
    assert bench.make(tool, make_market(6, 12)).status == "not_registered"
