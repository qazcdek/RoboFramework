"""정한 계좌의 단위 테스트. 틀린 계좌의 목표, 연결, 기록으로는 주문도 조회도 하지 않는다. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from roboframework.broker import AccountMode
from roboframework.trading import OrderJournal
from roboframework.trading.accounts import ACCOUNT_ENV, named_account

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)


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
        assert world.run(*command, own_broker=False, inputs=False) == 1
        assert "there is no live permit" in capsys.readouterr().err
    for command in (("adopt",), ("run", "--targets", day), ("run", "--targets", day, "--dry-run"), ("fills",)):
        assert world.run(*command, own_broker=False, now=NOW + timedelta(minutes=5)) == 1
        assert "there is no broker for a live account" in capsys.readouterr().err
    assert made == [] and world.journal() == before and world.broker.placed == []


@pytest.mark.parametrize(("first", "then"), [("paper", "live"), ("live", None)])
def test_other_folders_are_not_written(make_world, first: str, then: str | None) -> None:
    """다른 계좌가 받아들인 폴더에는 입출금도 스위치도 적지 않는다. 보기는 된다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    owner = make_world("shared", first, AccountMode(first))
    assert owner.run("adopt") == 0
    other = make_world("shared", then)

    def files() -> dict:
        return {path: path.read_bytes() for path in owner.paths.folder.rglob("*") if path.is_file()}

    before = files()
    for command in (("transfer", "--amount", "5"), ("auto", "off"), ("auto", "on")):
        assert other.run(*command) == 1
    assert files() == before
    assert other.run("auto", "status") == 0
    assert owner.run("transfer", "--amount", "5") == 0 and owner.run("auto", "off") == 0


@pytest.mark.parametrize("snapshot", ["kept", "gone"])
def test_a_broken_line_does_not_stop_the_paper_fills(make_world, snapshot: str) -> None:
    """모양이 틀린 줄이 있어도 모의의 체결 적기, 입출금, 끄기는 앞처럼 된다. 실전은 종류를 모르면 거절하지만
    끄기는 두 계좌 모두 언제나 듣는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    for name, code in ((None, 0), ("live", 1 if snapshot == "gone" else 0)):
        world = make_world(f"folder-{name}", name, AccountMode(name or "paper"))
        assert world.run("adopt") == 0
        journal = OrderJournal(world.paths.folder)
        with journal.lock():
            journal.append("transfer", at=NOW, amount="not a number", note="")
            if snapshot == "gone":
                journal.append("adopted", at=NOW, baseline_equity="1", note="")
        assert world.run("fills") == code
        assert world.run("transfer", "--amount", "5") == code and world.run("auto", "off") == 0
    for name in (None, "live"):
        world = make_world(f"folder-{name}", name)
        for text in ("{broken", "[" * 100_000 + "\n", '{"type": "run_st'):
            world.paths.journal_file.write_text(text, encoding="utf-8")
            world.paths.auto_trading_file.unlink(missing_ok=True)
            if name == "live":
                on = {"enabled": True, "changed_at": "2026-12-23T00:00:00+00:00", "changed_by": "command"}
                world.paths.auto_trading_file.write_text(json.dumps(on), encoding="utf-8")
                world.env["ROBOFRAMEWORK_TELEGRAM_DIR"] = "relative"
            assert world.run("auto", "on") == 1  # 까닭을 말하고 켜지 않는다
            assert world.run("auto", "off") == 0
            assert json.loads(world.paths.auto_trading_file.read_text(encoding="utf-8"))["enabled"] is False


@pytest.mark.parametrize("name", [None, "live"])
def test_targets_nested_too_deeply_are_refused(make_world, tmp_path, name: str | None, capsys: pytest.CaptureFixture[str]) -> None:
    """읽다 멈추는 목표 파일은 까닭을 말하고 거절한다. 조회도 주문도 기록도 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    world = make_world("deep", name, AccountMode(name or "paper"))
    assert world.run("adopt") == 0
    reads, journal = world.broker.reads, world.journal()
    path = tmp_path / "deep.json"
    path.write_text("[" * 100_000, encoding="utf-8")
    assert world.run("run", "--targets", str(path)) == 2 and "nested too deeply" in capsys.readouterr().err
    assert world.broker.reads == reads and world.broker.placed == [] and world.journal() == journal
