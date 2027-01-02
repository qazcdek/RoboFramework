"""실전 연습의 자료: 시세의 사본, 지어낸 기록의 자격, 날마다의 목표, 뿌리 밖을 건드리지 않음.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import json
import os
import shutil
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from roboframework.experiments import practice_data
from roboframework.experiments.candidates import judge_bundles, read_bundle
from roboframework.experiments.live_pointer import LivePointer, LivePrediction, LiveRule
from roboframework.experiments.live_pointer_change import write_live_pointer
from roboframework.experiments.practice_data import PracticeRoot, add_targets, check, create, lose_eligibility, main
from roboframework.experiments.targets import TargetsBook, TargetsRefused
from roboframework.experiments.trading_days import CalendarUnknown
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
)

KR = Market.KR
# 추석 연휴와 두 공휴일. 9월 1일과 10월 1일이 저마다 일요일과 휴장일이다.
HOLIDAYS = [date(2024, 9, 16), date(2024, 9, 17), date(2024, 9, 18), date(2024, 10, 1), date(2024, 10, 3)]
STOCKS = [Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(1, 10)]
# 거래대금이 가장 크지만 9월 10일 하루 거래가 멈춘 종목과, 너무 비싼 종목.
HALTED, HALT_DAY, DEAR = STOCKS[8], date(2024, 9, 10), STOCKS[7]
START, END = date(2024, 9, 5), date(2024, 10, 8)
SECRETS = (
    "kis_token.json", "marketdata/api_calls/KR/kis.json", "marketdata/daily_raw/KR/kis_token.json",
    "marketdata/daily_raw/KR/2024.parquet.tmp", "marketdata/master_file/KR/2024/2024-09-02/token.json",
    "marketdata/master_file/KR/2024/2024-09-02/collector.log", "marketdata/minute/KR/2024/2024-09-02.parquet",
)  # fmt: skip


def _days(start: date, end: date) -> list[date]:
    days = [start + timedelta(days=step) for step in range((end - start).days + 1)]
    return [day for day in days if day.weekday() < 5 and day not in HOLIDAYS]


def _bar(item: Instrument, day: date, close: Decimal) -> Bar:
    return Bar(
        instrument=item, interval=BarInterval.DAY, start=datetime.combine(day, time(0), tzinfo=KR.timezone), open=close,
        high=close, low=close, close=close, volume=Decimal(1000),
    )  # fmt: skip


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """2024년 7월부터 10월 8일까지의 시세와 종목 마스터, 옮기면 안 되는 파일들.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("source")
    days = _days(date(2024, 7, 1), END)
    closes = {item: Decimal(10_000 * number) for number, item in enumerate(STOCKS, 1)} | {DEAR: Decimal(500_000)}
    raw = RawDailyBarStore(folder)
    for day in days:
        halted = [HALTED] if day == HALT_DAY else []
        bars = [_bar(item, day, closes[item]) for item in STOCKS if item not in halted]
        raw.replace_day(KR, day, bars, halted, listed_shares=dict.fromkeys(STOCKS, 1000))
    AdjustedDailyBarStore(folder).replace(KR, {
        item: [
            AdjustedDay(day=day, bar=None if (item, day) == (HALTED, HALT_DAY) else _bar(item, day, closes[item]))
            for day in days
        ]
        for item in STOCKS
    })  # fmt: skip
    index = IndexCloseStore(folder)
    index.update(KR, "KOSPI", dict.fromkeys(days, Decimal(2600)))
    index.update(KR, "CD91", dict.fromkeys(days, Decimal("3.5")))
    SecurityGroupStore(folder).update(KR, {item.symbol: "ST" for item in STOCKS})
    for day in ("2024-08-01", "2024-08-30", "2024-09-02", "2024-10-09"):
        place = folder / "marketdata/master_file/KR/2024" / day
        place.mkdir(parents=True)
        for name in ("theme_code.mst.zip", "theme_code.mst.json"):
            (place / name).write_text(day, encoding="utf-8")
    for name in SECRETS:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("SECRET", encoding="utf-8")
    return folder


@pytest.fixture
def holidays(tmp_path: Path) -> Path:
    """그해의 휴장일 파일.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    path = tmp_path / "market-holidays.json"
    path.write_text(json.dumps({"2024": [day.isoformat() for day in HOLIDAYS]}), encoding="utf-8")
    return path


@pytest.fixture
def build(tmp_path: Path, source: Path, holidays: Path) -> Callable[..., PracticeRoot]:
    """이름의 뿌리를 만들어 채우는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def make(name: str = "root", start: date = START, end: date = END, data: Path = source) -> PracticeRoot:
        (tmp_path / name).mkdir(exist_ok=True)
        create(tmp_path / name, data, start, end, holidays)
        return PracticeRoot(tmp_path / name)

    return make


def _tree(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


def _stamps(folder: Path) -> dict[str, tuple[int, int]]:
    return {str(path): (path.stat().st_mtime_ns, path.stat().st_ino) for path in sorted(folder.rglob("*"))}


def _targets(root: PracticeRoot, account: str | None = None) -> dict[date, dict[str, Any]]:
    paths = sorted(root.targets(account).glob("*.json"))
    return {date.fromisoformat(path.stem): json.loads(path.read_text(encoding="utf-8")) for path in paths}


def test_create(build: Callable[..., PracticeRoot], source: Path, tmp_path: Path) -> None:
    """사본은 바이트가 같은 다른 파일이고, 목표는 거래일마다 하나이며, 같은 입력이면 모든 파일이 같다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    before = _stamps(source)
    root = build()
    assert _stamps(source) == before
    copied = _tree(root.data)
    assert sorted(copied) == [
        "marketdata/daily_adjusted/KR/2024.parquet", "marketdata/daily_adjusted/KR/state.json",
        "marketdata/daily_raw/KR/2024.parquet", "marketdata/index_daily/KR/CD91.parquet",
        "marketdata/index_daily/KR/KOSPI.parquet",
        # 첫날에 볼 수 있던 가장 새 것부터 마지막 날까지다.
        "marketdata/master_file/KR/2024/2024-09-02/theme_code.mst.json",
        "marketdata/master_file/KR/2024/2024-09-02/theme_code.mst.zip", "marketdata/security_group/KR/groups.json",
    ]  # fmt: skip
    for name, content in copied.items():
        place = root.data / name
        assert content == (source / name).read_bytes() and not place.is_symlink() and place.stat().st_nlink == 1
    # 9월 5일을 주어도 그달의 첫 거래일부터다. 휴장일은 없다.
    found = _targets(root)
    assert list(found) == _days(date(2024, 9, 1), END) and found.keys().isdisjoint(HOLIDAYS)
    assert (found[date(2024, 10, 2)]["close_day"], found[date(2024, 9, 19)]["close_day"]) == ("2024-09-30", "2024-09-13")
    for day, document in found.items():
        assert (document["format"], document["format_version"], document["day"]) == ("roboframework.daily-targets", 1, str(day))
        assert document["account"] == "paper"
        weights = document["target"]["weights"]
        assert len(weights) == 5 and all(isinstance(item["weight"], str) for item in weights)
        assert sum(Decimal(item["weight"]) for item in weights) + Decimal(document["target"]["cash"]) == 1
    # 비싼 종목은 없고, 멈춘 종목은 멈춘 날의 다음 거래일부터 20거래일 동안 빠진다.
    held = {day for day, document in found.items() if HALTED.symbol in json.dumps(document["target"])}
    assert held == {day for day in found if day <= HALT_DAY}
    assert all(DEAR.symbol not in json.dumps(document) for document in found.values())
    judged = judge_bundles(root.sources, {day: read_bundle(document) for day, document in found.items()})
    assert all(item.is_qualified is True and item.shortfalls == () for item in judged.values())
    again = build("again")
    assert _tree(again.path) == _tree(root.path)
    assert b"SECRET" not in b"".join(_tree(root.path).values())
    assert not (root.path / ".practice-data.tmp").exists()
    assert sorted(item.name for item in tmp_path.iterdir()) == ["again", "market-holidays.json", "root"]


def test_the_records_say_that_they_are_made_up(build: Callable[..., PracticeRoot]) -> None:
    """기록마다 연습의 것이라는 표시가 있다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    root = build()
    records = [path for path in root.experiments.rglob("*.json") if path != root.settings]
    assert len(records) == 6
    assert all("practice" in path.read_text(encoding="utf-8") for path in records)
    assert "지어낸" in (root.path / practice_data.MARKER_FILE).read_text(encoding="utf-8")


def test_another_month_and_more_days(build: Callable[..., PracticeRoot]) -> None:
    """목표는 날을 이어 더할 수 있고, 있던 날의 내용이 다르면 하나도 쓰지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    root = build(start=date(2024, 10, 2), end=date(2024, 10, 4))
    assert list(_targets(root)) == [date(2024, 10, 2), date(2024, 10, 4)]
    before = _stamps(root.targets(None))
    made = add_targets(root.path, date(2024, 10, 2), END, account="paper")
    assert [path.stem for path in made] == ["2024-10-07", "2024-10-08"]
    after = _stamps(root.targets(None))
    assert all(after[name] == stamp for name, stamp in before.items() if name.endswith(".json"))
    assert set(check(root.path)["paper"]) == {"2024-10-02", "2024-10-04", "2024-10-07", "2024-10-08"}
    path = root.targets(None) / "2024-10-04.json"
    path.write_text(path.read_text(encoding="utf-8").replace("0.16", "0.15"), encoding="utf-8")
    (root.targets(None) / "2024-10-08.json").unlink()
    with pytest.raises(ValueError, match="already there with other targets"):
        add_targets(root.path, date(2024, 10, 2), END, account="paper")
    assert not (root.targets(None) / "2024-10-08.json").exists()
    with pytest.raises(ValueError, match="the records of this root begin on 2024-10-02"):
        add_targets(root.path, date(2024, 9, 2), END, account="paper")


@pytest.mark.parametrize("day", [date(2024, 9, 20), date(2024, 10, 2)])
def test_losing_the_eligibility(build: Callable[..., PracticeRoot], day: date) -> None:
    """그날의 주문부터 자격이 없고 앞날까지는 그대로다. 분기의 첫 거래일이어도 된다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    root = build()
    with pytest.raises(ValueError, match="must be after the first day"):
        lose_eligibility(root.path, date(2024, 9, 2))
    lose_eligibility(root.path, day)
    found = check(root.path)["paper"]
    assert {name for name, item in found.items() if item["is_qualified"]} == {name for name in found if name < str(day)}
    assert found[str(day)]["reasons"] == ["not_accepted"]
    before = _tree(root.path)
    with pytest.raises(ValueError, match="works once a quarter"):
        lose_eligibility(root.path, day + timedelta(days=5))
    assert _tree(root.path) == before


def test_the_live_account(build: Callable[..., PracticeRoot]) -> None:
    """실전의 목표는 다른 폴더에 쓰고, 뿌리 안의 가리키는 파일을 따라 규칙이나 현금을 낸다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    root = build()
    day = date(2024, 10, 2)
    folder = root.path / "live-account"
    folder.mkdir()
    journal, allocations = practice_data._journals(root)
    settings = practice_data.ResearchSettings.from_json(root.settings.read_text(encoding="utf-8"))
    pointer = LivePointer(
        changed_at=datetime(2024, 10, 1, 10, tzinfo=UTC), planned="a" * 64,
        prediction=LivePrediction(
            attempt=1, experiment_id=journal.read(1).experiment_id, settings_id=settings.id, roll_start=date(2024, 8, 1),
            full_history=True,
        ),
        rule=LiveRule(allocation_trial=1, setting_id=practice_data._setting().id),
    )  # fmt: skip
    # 실전에 넣는 진짜 함수가 이 기록을 받는다.
    write_live_pointer(
        folder, pointer, journal=journal, allocations=allocations, settings=settings,
        full_history=practice_data._full_history(root), clock=lambda: pointer.changed_at,
    )  # fmt: skip
    add_targets(root.path, day, date(2024, 10, 4), account="live", live_pointer=folder)
    made = _targets(root, "live")
    assert list(made) == [day, date(2024, 10, 4)]
    assert made[day]["account"] == "live" and made[day]["pointer"] == pointer.to_document()
    assert made[day]["target"] == _targets(root)[day]["target"]
    assert check(root.path)["live"][str(day)]["is_qualified"] is True
    cash = LivePointer(changed_at=pointer.changed_at, planned="b" * 64)
    (folder / "current.json").write_text(json.dumps(cash.to_document()), encoding="utf-8")
    add_targets(root.path, date(2024, 10, 7), date(2024, 10, 7), account="live", live_pointer=folder)
    assert _targets(root, "live")[date(2024, 10, 7)]["target"] == {"weights": [], "cash": "1"}
    with pytest.raises(ValueError, match="outside the practice root"):
        add_targets(root.path, day, day, account="live", live_pointer=root.path.parent)
    with pytest.raises(ValueError, match="only the targets of the live account"):
        add_targets(root.path, day, day, account="paper", live_pointer=folder)
    other = LivePointer(changed_at=pointer.changed_at, planned="b" * 64, prediction=pointer.prediction,
                        rule=LiveRule(allocation_trial=1, setting_id="c" * 64))  # fmt: skip
    (folder / "current.json").write_text(json.dumps(other.to_document()), encoding="utf-8")
    with pytest.raises(TargetsRefused, match="another rule or setting"):
        add_targets(root.path, END, END, account="live", live_pointer=folder)


class TestRefusals:
    """거절하면 뿌리와 원본에 아무것도 남기거나 바꾸지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """

    @pytest.mark.parametrize("kind", ["symlink", "hard"])
    @pytest.mark.parametrize("place", ["holdout", "experiments", "temporary"])
    def test_a_link_inside_the_root(
        self, build: Callable[..., PracticeRoot], tmp_path: Path, place: str, kind: str
    ) -> None:
        root = build(end=date(2024, 9, 6))
        outside = tmp_path / "outside"
        if place == "temporary":
            outside.mkdir()
            (outside / "file").write_text("PRECIOUS", encoding="utf-8")
            link = root.targets(None) / "2024-09-09.json.tmp"
            (link.symlink_to if kind == "symlink" else link.hardlink_to)(outside / "file")
        else:
            inside = root.experiments / "holdout" if place == "holdout" else root.experiments
            if kind == "symlink":
                shutil.move(inside, outside)
                inside.symlink_to(outside)
            else:
                shutil.copytree(inside, outside)
                path = next(inside.rglob("*.json"))
                path.unlink()
                path.hardlink_to(outside / path.relative_to(inside))
        before = _tree(outside)
        for call in (
            lambda: lose_eligibility(root.path, date(2024, 9, 5)),
            lambda: add_targets(root.path, START, date(2024, 9, 9), account="paper"),
            lambda: check(root.path),
        ):
            with pytest.raises(ValueError, match="must hold no links"):
                call()
        assert _tree(outside) == before and not (root.targets(None) / "2024-09-09.json").exists()

    def test_the_temporary_file_is_always_new(self, tmp_path: Path) -> None:
        """목표를 쓰는 쪽 스스로도 임시 이름의 링크를 따르지 않는다."""
        (tmp_path / "file").write_text("PRECIOUS", encoding="utf-8")
        book = TargetsBook(tmp_path / "targets")
        (tmp_path / "targets").mkdir()
        (tmp_path / "targets" / "2024-09-09.json.tmp").symlink_to(tmp_path / "file")
        book.write(date(2024, 9, 9), {"day": "2024-09-09"})
        assert (tmp_path / "file").read_text(encoding="utf-8") == "PRECIOUS"
        assert not book.path(date(2024, 9, 9)).is_symlink() and len(list((tmp_path / "targets").iterdir())) == 1

    @pytest.mark.parametrize("stop", [OSError, KeyboardInterrupt])
    def test_stopping_while_moving(
        self, build: Callable[..., PracticeRoot], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: type
    ) -> None:
        replace = os.replace

        def fail(source: Path, target: Path) -> None:
            if Path(target) == tmp_path / "root" / "targets":
                raise stop("cut")
            replace(source, target)

        monkeypatch.setattr(practice_data.os, "replace", fail)
        with pytest.raises(stop, match="cut"):
            build(end=date(2024, 9, 6))
        assert not list((tmp_path / "root").iterdir())

    @pytest.mark.parametrize("left", [".practice-data.tmp", "data", "experiments", "targets"])
    def test_what_a_killed_create_left(self, build: Callable[..., PracticeRoot], tmp_path: Path, left: str) -> None:
        (tmp_path / "root" / left).mkdir(parents=True)
        with pytest.raises(ValueError, match=f"root/{left} is already there.*delete it if it is a leftover"):
            build(end=date(2024, 9, 6))
        (tmp_path / "root" / left).rmdir()
        build(end=date(2024, 9, 6))

    @pytest.mark.parametrize("name", ["holdout", "confirmations", "portfolio_confirmations"])
    @pytest.mark.parametrize("is_direct", [True, False])
    def test_a_root_inside_real_ledgers(
        self, build: Callable[..., PracticeRoot], tmp_path: Path, name: str, is_direct: bool
    ) -> None:
        made = build("made", end=date(2024, 9, 6))
        real = tmp_path / "real"
        # 위쪽 폴더 자신은 이름이 달라도 모양으로 알아보고, 그 안에서는 정한 이름의 폴더를 본다.
        ledger = real if is_direct else real / name
        if name == "portfolio_confirmations":
            ledger.mkdir(parents=True)
            text = json.dumps({"format": "roboframework.portfolio-confirmation"})
            (ledger / f"{'a' * 64}.json").write_text(text, encoding="utf-8")
        else:
            shutil.copytree(made.experiments / name, ledger)
        # 한 단계 아래와 두 단계 아래.
        (real / "deep").mkdir()
        for place in ("practice", "deep/practice"):
            with pytest.raises(ValueError, match="experiment records"):
                build(f"real/{place}")
            assert not list((real / place).iterdir())

    def test_neighbours_that_are_not_looked_into(self, build: Callable[..., PracticeRoot], tmp_path: Path) -> None:
        """이름이 다른 이웃 폴더의 기록과, 볼 권한이 없는 숫자 이름의 폴더는 막지 않는다."""
        made = build("made", end=date(2024, 9, 6))
        for name in ("journal", "holdout", "confirmations"):
            shutil.copytree(made.experiments / name, tmp_path / f"other-{name}")
        closed = tmp_path / "123456"
        closed.mkdir()
        closed.chmod(0)
        try:
            root = build(end=date(2024, 9, 6))
            assert all(item["is_qualified"] for item in check(root.path)["paper"].values())
        finally:
            closed.chmod(0o700)

    @pytest.mark.parametrize("place", ["journal", "allocations", ".", "marketdata"])
    def test_a_root_inside_real_folders(self, build: Callable[..., PracticeRoot], tmp_path: Path, place: str) -> None:
        real = tmp_path / "real"
        if place == "marketdata":
            (real / place).mkdir(parents=True)
        else:
            (real / place / "000033").mkdir(parents=True)
            (real / place / "000033" / "proposal.json").write_text("{}", encoding="utf-8")
        (real / "a").mkdir()
        before = _tree(real)
        for name in ("real/a", "real"):
            with pytest.raises(ValueError, match="use another folder"):
                build(name)
        assert _tree(real) == before and not list((real / "a").iterdir())

    def test_the_path_of_the_root(self, tmp_path: Path, source: Path, holidays: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        (tmp_path / "root").mkdir()
        (tmp_path / "link").symlink_to(tmp_path / "root")
        monkeypatch.chdir(tmp_path)
        for path in (tmp_path / "gone", tmp_path / "link", Path("root"), tmp_path / "root" / ".." / "root"):
            with pytest.raises(ValueError, match="must be an existing folder"):
                create(path, source, START, END, holidays)
        with pytest.raises(ValueError, match="was not made by this tool"):
            lose_eligibility(tmp_path / "root", START)
        (tmp_path / "root" / "data").symlink_to(source)
        with pytest.raises(ValueError, match="data is a link"):
            create(tmp_path / "root", source, START, END, holidays)
        assert [item.name for item in (tmp_path / "root").iterdir()] == ["data"]

    @pytest.mark.parametrize("why", ["link", "folder_link", "no_file", "day", "early", "holidays", "few", "inside"])
    def test_bad_market_data(
        self, build: Callable[..., PracticeRoot], tmp_path: Path, source: Path, holidays: Path, why: str
    ) -> None:
        data = tmp_path / ("root/copy" if why == "inside" else "copy")
        shutil.copytree(source, data)
        root = tmp_path / "root"
        root.mkdir(exist_ok=True)
        group = data / "marketdata/security_group/KR/groups.json"
        changes: dict[str, Any] = {}
        message = "inside the practice root"
        if why == "link":
            group.unlink()
            group.symlink_to(source / "marketdata/security_group/KR/groups.json")
            message = "cannot copy marketdata/security_group"
        elif why == "folder_link":
            shutil.rmtree(data / "marketdata/index_daily")
            (data / "marketdata/index_daily").symlink_to(source / "marketdata/index_daily")
            message = "cannot copy marketdata/index_daily"
        elif why == "no_file":
            group.unlink()
            message = "has no security_group"
        elif why == "day":
            changes, message = {"end": date(2024, 10, 11)}, "no raw prices are stored on 2024-10-10, 2024-10-11"
            holidays.write_text(json.dumps({"2024": [str(day) for day in [*HOLIDAYS, date(2024, 10, 9)]]}), encoding="utf-8")
        elif why == "early":
            changes, message = {"start": date(2024, 7, 1)}, "are not all stored|no raw prices"
        elif why == "holidays":
            holidays.write_text('{"2023": []}', encoding="utf-8")
            message = "holidays of 2024 are not known"
        elif why == "few":
            stocks = SecurityGroupStore(data)
            stocks.update(KR, {item.symbol: "EF" for item in STOCKS[:4]})
            message = "stocks can be bought on"
        before = _tree(root)
        with pytest.raises((CalendarUnknown, ValueError), match=message):
            build(data=data, **changes)
        assert _tree(root) == before and not (root / ".practice-data.tmp").exists()

    def test_missing_adjusted_prices(self, build: Callable[..., PracticeRoot], tmp_path: Path, source: Path) -> None:
        data = tmp_path / "copy"
        shutil.copytree(source, data)
        store = AdjustedDailyBarStore(data)
        stored = store.read_days(KR, date(2024, 7, 1), END)
        store.replace(KR, {STOCKS[0]: [item for item in stored[STOCKS[0]] if item.day != date(2024, 9, 24)]})
        with pytest.raises(TargetsRefused, match="2024-09-24"):
            build(data=data)
        assert not list((tmp_path / "root").iterdir())


def test_command(source: Path, tmp_path: Path, holidays: Path, capsys: pytest.CaptureFixture) -> None:
    """네 명령과 거절의 종료 코드.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    root = tmp_path / "root"
    root.mkdir()
    common = ["--root", str(root)]
    days = ["--start", "2024-09-02", "--end", "2024-09-06"]
    made = ["create", *common, "--data-dir", str(source), "--market-holidays", str(holidays), *days]
    assert main(made) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["days"][0] == "2024-09-02" and len(said["days"]) == 5 and said["master_days"] == ["2024-09-02"]
    assert all(os.path.isdir(path) and Path(path).is_relative_to(root) for path in said["environment"].values())
    assert main(made) == 2 and "is already made" in capsys.readouterr().err
    assert main(["targets", *common, "--start", "2024-09-02", "--end", "2024-09-09"]) == 0
    assert [Path(path).name for path in json.loads(capsys.readouterr().out)["written"]] == ["2024-09-09.json"]
    assert main(["lose", *common, "--day", "2024-09-05"]) == 0
    assert json.loads(capsys.readouterr().out) == {"2024-09-04": True, "2024-09-05": False}
    assert main(["lose", *common, "--day", "2024-09-06"]) == 2
    assert len(capsys.readouterr().err.splitlines()) == 1
    assert main(["check", *common]) == 0
    found = json.loads(capsys.readouterr().out)["paper"]
    assert found["2024-09-09"] == {"is_qualified": False, "reasons": ["not_accepted"]}
