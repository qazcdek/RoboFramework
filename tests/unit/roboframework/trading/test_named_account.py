"""정한 계좌의 단위 테스트. 틀린 계좌의 목표, 연결, 기록으로는 주문도 조회도 하지 않는다. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.broker import AccountMode
from roboframework.trading import OrderJournal
from roboframework.trading.accounts import ACCOUNT_ENV, named_account
from roboframework.trading.results import failure_note
from roboframework.trading.runner import RunResult, RunStatus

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
    world.begin()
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
    live.begin()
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
    owner.begin()
    other = make_world("shared", then, AccountMode(then))
    before = _bytes(other.paths.folder)
    assert other.run("run", "--targets", targets(account=then)) == 1
    assert other.run("adopt") == 1 and other.run("fills") == 1
    assert other.broker.reads == 0 and other.broker.placed == [] and _bytes(other.paths.folder) == before


def _bytes(folder: Path) -> dict[str, bytes | None]:
    """폴더 안의 모든 이름과 바이트. 새로 생긴 빈 폴더와 잠금 파일도 보인다."""
    return {str(path.relative_to(folder)): path.read_bytes() if path.is_file() else None for path in sorted(folder.rglob("*"))}


def _mark(kind: str, world, folder: Path) -> None:
    """모의(paper)나 실전(live)의 폴더 하나를 계좌의 표 하나로 짓는다."""
    if kind == "used":
        return
    journal = world.journal()
    for path in sorted(folder.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    if kind == "broken":
        (folder / "journal.jsonl").write_bytes(journal + b"broken")
    elif kind == "day":
        (folder / "service/days").mkdir(parents=True)
        (folder / "service/days/2026-12-23.json").write_text("{}", encoding="utf-8")
    else:
        (folder / kind).write_text("{}", encoding="utf-8")


@pytest.mark.parametrize(
    ("first", "then", "kind"),
    [("paper", "live", kind) for kind in (
        "used", "broken", "kis_orders.json", "last_result.json", "day", "mixed", "mixed_cut", "mixed_utf8", "mixed_json",
        "mixed_unknown",
    )]
    + [("live", "paper", kind) for kind in ("used", "account.json", "live_cut")],
)
def test_nothing_is_written_to_the_folder_of_another_account(
    make_world, targets, tmp_path: Path, capsys: pytest.CaptureFixture[str], first: str, then: str, kind: str
) -> None:
    """남의 폴더에는 결과 파일도 잠금도 기록도 남기지 않는다. 폴더의 바이트를 앞뒤로 견준다. 잠겼다고도 하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    owner = make_world("shared", first, AccountMode(first))
    owner.begin()
    assert owner.run("run", "--targets", targets(account=first)) == 0
    folder = owner.paths.folder
    other = make_world("shared", then, AccountMode(then))
    if kind.startswith("mixed"):
        owner.paths.account_file.write_text("{}", encoding="utf-8")
        corrupt = {"mixed_cut": b'{"type":', "mixed_utf8": b'{"type":"\xea\xb0', "mixed_json": b'{"type":}\n'}.get(kind)
        if corrupt is not None:
            path = owner.paths.journal_file
            path.write_bytes(path.read_bytes() + corrupt)
        if kind == "mixed_unknown":
            OrderJournal(folder).append("adopted", at=NOW, snapshot={})
    elif kind == "live_cut":
        owner.paths.account_file.unlink(missing_ok=True)
        path = owner.paths.journal_file
        path.write_bytes(path.read_bytes() + b'{"type":')
    else:
        _mark(kind, owner, folder)
    (folder / "lock").unlink(missing_ok=True)
    inside, outside = folder / "preview.json", tmp_path / "preview.json"
    inside.write_text("old", encoding="utf-8")
    before, file = _bytes(folder), targets(account=then)
    capsys.readouterr()
    for command in (
        ("run", "--targets", file), ("run", "--targets", file, "--dry-run", "--preview-out", str(inside)),
        ("run", "--targets", file, "--dry-run", "--preview-out", str(outside)), ("adopt",), ("fills",), ("transfer", "--amount", "1"),
    ):  # fmt: skip
        outside.write_text("old", encoding="utf-8")
        assert other.run(*command) == 1, command
        shown = capsys.readouterr()
        assert _bytes(folder) == before, command
        assert "locked" not in shown.out + shown.err and shown.err.startswith("stopped: ") and str(folder) not in shown.out + shown.err
        assert outside.exists() is (str(outside) not in command)
        if command[0] == "run" and kind != "account.json":
            assert shown.out.startswith("run None: wrong_account") and "message: " in shown.out
    assert other.broker.reads == 0 and other.broker.placed == []


@pytest.mark.parametrize(("first", "then"), [("paper", "live"), ("live", "paper")])
def test_foreign_folder_keeps_the_preview_link(make_world, targets, tmp_path: Path, first: str, then: str) -> None:
    """다른 계좌의 폴더 안에 있는 심볼릭 링크가 밖을 가리켜도 지우지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    owner = make_world("shared", first, AccountMode(first))
    owner.begin()
    if first == "live":
        owner.paths.account_file.write_text("{}", encoding="utf-8")
    outside = tmp_path / "outside-preview"
    outside.write_text("outside", encoding="utf-8")
    inside = owner.paths.folder / "preview.json"
    inside.symlink_to(outside)
    other = make_world("shared", then, AccountMode(then))
    assert other.run("run", "--targets", targets(account=then), "--dry-run", "--preview-out", str(inside)) == 1
    assert inside.is_symlink() and outside.read_text(encoding="utf-8") == "outside"
    assert other.broker.reads == 0 and not other.broker.placed


def test_public_failure_note_only_quotes_daily_run_names() -> None:
    """어긋난 옛 회차 이름에 붙은 글과 숫자를 보낼 설명에 옮기지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
    """
    result = RunResult(status=RunStatus.INTERRUPTED,
                       message="unfinished runs: 2026-12-22-daily, 2026-12-23-daily-private-123456789")
    note = failure_note(result)
    assert note is not None and "2026-12-22-daily" in note and "2026-12-23" not in note and "123456789" not in note
    result = RunResult(status=RunStatus.JOURNAL_ERROR,
                       message="journal /a/journal line 123456789/journal.jsonl ends with a cut line")
    note = failure_note(result)
    assert note is not None and "123456789" not in note


def test_an_own_folder_without_the_mark_is_not_called_locked(make_world, targets, capsys: pytest.CaptureFixture[str]) -> None:
    """`account.json`이 없어 잠그지 못한 실전 폴더는 결과를 남기되 잠겼다고 하지 않는다. 있으면 잠그고 그렇게 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live = make_world("live", "live", AccountMode.LIVE)
    live.begin()
    for is_marked in (False, True):
        if is_marked:
            live.paths.account_file.write_text("{}", encoding="utf-8")
        capsys.readouterr()
        assert live.run("run", "--targets", targets()) == 1
        assert ("live trading is locked" in capsys.readouterr().out) is is_marked
        assert live.last()["status"] == "wrong_account" and ("stopped" in live.last()) is is_marked
        assert live.paths.live_stop_file.exists() is is_marked
        live.paths.live_stop_file.unlink(missing_ok=True)
        if not is_marked:
            with live.paths.journal_file.open("ab") as journal:
                journal.write(b'{"type":"run_started","at":"2026-12-23T00:00:00+00:00","run":"2026-12-23-daily","day":"2026-12-23"}\n')
        assert live.run("run", "--targets", targets(account="live")) == 1
        assert ("live trading is locked" in capsys.readouterr().out) is is_marked
        assert live.last()["status"] == "interrupted" and ("stopped" in live.last()) is is_marked


@pytest.mark.parametrize("name", ["live", "paper"])
def test_a_live_run_explains_what_a_person_must_do(make_world, targets, capsys: pytest.CaptureFixture[str], name: str) -> None:
    """앞날의 회차가 끝나지 않았거나 기록이 깨졌으면 까닭과 다음 명령을 말한다. 경로는 없다. 모의의 출력과 파일은 앞과 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
    """
    is_live = name == "live"
    world = make_world(name, name, AccountMode(name))
    world.begin()
    if is_live:
        world.paths.account_file.write_text("{}", encoding="utf-8")
    whole = world.journal()
    started = b'{"type":"run_started","at":"2026-12-23T00:00:00+00:00","run":"2026-12-23-daily","day":"2026-12-23"}\n'
    cases = {
        whole + started: "2026-12-23-daily",
        whole + b"[broken\n": f"{whole.count(chr(10).encode()) + 1}번째 줄",
        whole + b"cut": "마지막 줄이 끊겼어요",
    }
    for content, reason in cases.items():
        world.paths.journal_file.write_bytes(content)
        for extra in (("--dry-run",), ()):
            capsys.readouterr()
            assert world.run("run", "--targets", targets(account=name), *extra) == 1
            lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("explain: ")]
            assert len(lines) == is_live
            if is_live:
                assert reason in lines[0] and "python -m roboframework.trading status" in lines[0]
                assert str(world.paths.folder) not in lines[0]
        assert world.last().get("explain") == (lines[0].removeprefix("explain: ") if is_live else None)
        world.paths.live_stop_file.unlink(missing_ok=True)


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
    """허가 파일이 없으므로 live로 정한 명령은 모의 연결도 만들지 않고 멈춘다. 주문과 조회는 0건이다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    made = []
    monkeypatch.setattr("roboframework.broker.kis.KisPaperBroker.from_env", lambda **options: made.append(options))
    world = make_world("account", "live", AccountMode.LIVE)
    day = targets(account="live")
    world.begin()
    before = world.journal()
    for command in (("adopt",), ("run", "--targets", day), ("run", "--targets", day, "--dry-run"), ("fills",)):
        assert world.run(*command, own_broker=False, inputs=False) == 1
        assert "쓸 수 있는 실전 허가가 없어" in capsys.readouterr().err
    for command in (("adopt",), ("run", "--targets", day), ("run", "--targets", day, "--dry-run"), ("fills",)):
        assert world.run(*command, own_broker=False, now=NOW + timedelta(minutes=5)) == 1
        assert "쓸 수 있는 실전 허가가 없어" in capsys.readouterr().err
    assert made == [] and world.journal() == before and world.broker.placed == []


@pytest.mark.parametrize(("first", "then"), [("paper", "live"), ("live", None)])
def test_other_folders_are_not_written(make_world, first: str, then: str | None) -> None:
    """다른 계좌가 받아들인 폴더에는 입출금도 스위치도 적지 않는다. 보기는 된다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    owner = make_world("shared", first, AccountMode(first))
    owner.begin()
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
        world.begin()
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
    world.begin()
    reads, journal = world.broker.reads, world.journal()
    path = tmp_path / "deep.json"
    path.write_text("[" * 100_000, encoding="utf-8")
    assert world.run("run", "--targets", str(path)) == 2 and "nested too deeply" in capsys.readouterr().err
    assert world.broker.reads == reads and world.broker.placed == [] and world.journal() == journal
