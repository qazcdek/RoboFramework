"""정한 계좌의 단위 테스트. 틀린 계좌의 목표, 연결, 기록으로는 주문도 조회도 하지 않는다. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.broker import AccountMode
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import RawDailyBarStore
from roboframework.trading import OrderJournal
from roboframework.trading.accounts import ACCOUNT_ENV, AccountPaths, named_account
from roboframework.trading.cli import main

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
BAR_DAY = date(2026, 12, 23)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)


@pytest.fixture
def make_world(tmp_path: Path, broker_class):
    """이름마다 따로 된 계좌 폴더와 가짜 증권사. 조회와 주문을 부른 수를 센다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    data = tmp_path / "data"
    data.mkdir()
    price = Decimal(10_000)
    bars = [
        Bar(instrument=item, interval=BarInterval.DAY, start=datetime(2026, 12, 23, tzinfo=Market.KR.timezone),
            open=price, high=price, low=price, close=price, volume=Decimal(100))
        for item in (ALPHA, BETA)
    ]  # fmt: skip
    RawDailyBarStore(data).replace_day(Market.KR, BAR_DAY, bars, listed_shares={bar.instrument: 1_000 for bar in bars})
    (tmp_path / "risk.toml").write_text('max_position_weight = "0.5"\n', encoding="utf-8")

    class CountingBroker(broker_class):
        reads = 0

        def _get_balances(self):
            self.reads += 1
            return super()._get_balances()

        def _get_fill_summaries(self, day):
            self.reads += 1
            return super()._get_fill_summaries(day)

    def make(folder: str, name: str | None = None, mode: AccountMode = AccountMode.PAPER) -> SimpleNamespace:
        broker = CountingBroker(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
        broker.account_mode = mode
        env = {
            "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / folder),
            "ROBOFRAMEWORK_RISK_SETTINGS": str(tmp_path / "risk.toml"),
            "ROBOFRAMEWORK_DATA_DIR": str(data),
        }
        if name is not None:
            env[ACCOUNT_ENV] = name
        paths = AccountPaths(tmp_path / folder)

        def run(*argv: str, now: datetime = NOW, own_broker: bool = True) -> int:
            factory = (lambda paths, market: broker) if own_broker else None
            return main(list(argv), environ=env, clock=lambda: now, broker_factory=factory)

        return SimpleNamespace(
            broker=broker, env=env, paths=paths, run=run,
            journal=lambda: paths.journal_file.read_bytes() if paths.journal_file.exists() else b"",
            last=lambda: json.loads(paths.last_result_file.read_text(encoding="utf-8")),
        )  # fmt: skip

    return make


@pytest.fixture
def targets(tmp_path: Path):
    """계좌의 칸만 다른 그날의 목표 파일을 쓴다. 칸의 이름과 자리는 실험 설계 5.6의 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """

    def write(**named: object) -> str:
        path = tmp_path / f"targets-{len(list(tmp_path.glob('targets-*')))}.json"
        weights = [{"market": "KR", "asset_class": "stock", "symbol": "000001", "weight": "0.3"}]
        document = {
            "format": "roboframework.daily-targets", "format_version": 1, "day": "2026-12-24",
            "close_day": "2026-12-23", "attempt": 7, "target": {"weights": weights, "cash": "0.7"},
        }  # fmt: skip
        path.write_text(json.dumps(document | named), encoding="utf-8")
        return str(path)

    return write


def test_the_name_is_one_of_two(make_world, capsys: pytest.CaptureFixture[str]) -> None:
    """비면 정하지 않은 것이고, 모르는 이름이면 어느 명령도 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    assert named_account({}) is None and named_account({ACCOUNT_ENV: "  "}) is None
    assert named_account({ACCOUNT_ENV: "paper"}) is AccountMode.PAPER
    assert named_account({ACCOUNT_ENV: " live "}) is AccountMode.LIVE
    for name in ("Live", "real", "paper,live"):
        world = make_world("wrong", name)
        for command in (("status",), ("adopt",), ("transfer", "--amount", "1"), ("auto", "off"), ("fills",)):
            assert world.run(*command) == 2
            assert ACCOUNT_ENV in capsys.readouterr().err
        assert not world.paths.folder.exists() and world.broker.reads == 0


@pytest.mark.parametrize(
    ("name", "mode", "wrong", "right"),
    [
        (None, AccountMode.PAPER, {"account": "live"}, {}),
        ("paper", AccountMode.PAPER, {"account": "live"}, {"account": "paper"}),
        ("live", AccountMode.LIVE, {}, {"account": "live"}),
        ("live", AccountMode.LIVE, {"account": "paper"}, {"account": "live"}),
    ],
)
def test_targets_of_another_account_are_refused(
    make_world, targets, capsys: pytest.CaptureFixture[str], name, mode, wrong: dict, right: dict
) -> None:
    """틀린 목표는 조회도 주문도 기록도 하지 않는다. 그날의 한 번을 쓰지 않아 바른 목표는 그대로 돈다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    world = make_world("account", name, mode)
    assert world.run("adopt") == 0
    reads, journal, bad = world.broker.reads, world.journal(), targets(**wrong)

    preview = world.paths.folder / "preview.json"
    preview.write_text("old", encoding="utf-8")
    assert world.run("run", "--targets", bad, "--dry-run", "--preview-out", str(preview)) == 1
    assert not world.paths.last_result_file.exists() and not preview.exists()
    assert world.run("run", "--targets", bad) == 1
    assert "wrong_account" in capsys.readouterr().out
    assert world.last()["status"] == "wrong_account" and world.last()["run_id"] is None
    assert world.broker.reads == reads and world.broker.placed == [] and world.journal() == journal

    assert world.run("run", "--targets", targets(**right)) == 0
    assert len(world.broker.placed) == 2 and world.last()["status"] == "done"


@pytest.mark.parametrize("value", [None, "", "LIVE", 1, ["live"]])
def test_an_unknown_name_in_the_targets_is_an_input_error(make_world, targets, value: object) -> None:
    """칸은 있는데 두 이름이 아니면 모양이 틀린 목표다. 모의로 넘겨짚지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    world = make_world("account")
    world.run("adopt")
    assert world.run("run", "--targets", targets(account=value)) == 2
    assert world.broker.placed == []


def test_a_paper_broker_is_not_used_for_live(make_world, targets) -> None:
    """실전으로 정했는데 연결이 모의면 부르기 전에 멈춘다. 거꾸로는 지금처럼 LIVE_ACCOUNT다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    live = make_world("live", "live", AccountMode.LIVE)
    assert live.run("adopt") == 0
    before, reads, live.broker.account_mode = live.journal(), live.broker.reads, AccountMode.PAPER
    assert live.run("run", "--targets", targets(account="live")) == 1
    assert live.last()["status"] == "wrong_account"
    assert live.run("adopt") == 1 and live.run("fills") == 1
    assert live.broker.reads == reads and live.broker.placed == [] and live.journal() == before

    paper = make_world("paper")
    paper.run("adopt")
    paper.broker.account_mode = AccountMode.LIVE
    assert paper.run("run", "--targets", targets()) == 1
    assert paper.last()["status"] == "live_account" and paper.broker.placed == []


@pytest.mark.parametrize(("first", "then"), [("paper", "live"), ("live", "paper")])
def test_the_journal_of_another_account_is_refused(make_world, targets, first: str, then: str) -> None:
    """다른 종류의 계좌가 받아들인 폴더로는 회차도 받아들이기도 체결 적기도 하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    owner = make_world("shared", first, AccountMode(first))
    assert owner.run("adopt") == 0
    other = make_world("shared", then, AccountMode(then))
    before = owner.journal()
    assert other.run("run", "--targets", targets(account=then)) == 1
    assert other.last()["status"] == "wrong_account" and "journal" in other.last()["message"]
    assert other.run("adopt") == 1 and other.run("fills") == 1
    assert other.broker.reads == 0 and other.broker.placed == [] and other.journal() == before


def test_only_a_named_account_adds_fields(make_world, targets, capsys: pytest.CaptureFixture[str]) -> None:
    """이름을 정하지 않으면 칸이 없다. paper로 정하면 결과의 account와 status의 한 줄만 늘고 기록은 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
    """
    results, journals, shown = [], [], []
    for folder, name in (("plain", None), ("named", "paper")):
        world = make_world(folder, name)
        world.run("adopt")
        assert world.run("run", "--targets", targets()) == 0
        capsys.readouterr()
        world.run("status")
        shown.append(capsys.readouterr().out.splitlines()[1:])
        results.append(world.last())
        # 가짜 증권사의 조회 시각은 진짜 시계라 뺀다.
        records = OrderJournal(world.paths.folder).records()
        for record in records:
            record.get("snapshot", {}).pop("taken_at", None)
        journals.append(records)
    assert "account" not in results[0] and results[1] == results[0] | {"account": "paper"}
    assert journals[0] == journals[1]
    assert shown[1] == ["account: paper", *shown[0]]


def test_naming_live_reaches_no_broker(make_world, targets, monkeypatch, capsys: pytest.CaptureFixture[str]) -> None:
    """실전 구현이 없으므로 live로 정한 명령은 모의 연결도 만들지 않고 멈춘다. 주문과 조회는 0건이다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    made = []
    monkeypatch.setattr("roboframework.trading.cli._default_broker", lambda paths, market: made.append(paths))
    world = make_world("account", "live", AccountMode.LIVE)
    day = targets(account="live")
    assert world.run("adopt") == 0
    before = world.journal()
    for command in (("adopt",), ("run", "--targets", day), ("run", "--targets", day, "--dry-run"), ("fills",)):
        assert world.run(*command, own_broker=False, now=NOW + timedelta(minutes=5)) == 1
        assert "there is no broker for a live account" in capsys.readouterr().err
    assert made == [] and world.journal() == before and world.broker.placed == []
