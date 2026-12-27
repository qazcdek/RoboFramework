"""실전 연습의 상자를 진짜 Docker에서 띄우고, 막을 하나씩 어긋나게 하고, 가 바퀴의 줄 넷을 돌린다. 나가는 길이 없는 네트워크만 쓴다.

모든 자료는 지어낸 것이다. 이미지는 만들지 않는다. 있는 시험용 이미지(`:it`)에 지금 코드의 사본을 뿌리 안에서 읽기 전용으로 붙인다.
`RF_IT_FAKETIME`이 libfaketime.so.1의 자리를 가리킬 때만 돈다.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import json
import os
import shutil
import sys
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from roboframework.broker import AccountMode, AccountSnapshot, CashBalance
from roboframework.experiments import practice_data
from roboframework.experiments.live_pointer import LivePointer, LivePrediction, LiveRule
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.services.market_days import MarketCalendar
from roboframework.storage import AdjustedDailyBarStore, AdjustedDay, IndexCloseStore, RawDailyBarStore, SecurityGroupStore
from roboframework.trading import practice, rehearsal
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_sources import read_target_bundle
from roboframework.trading.journal import OrderJournal
from roboframework.trading.live_ledger import enter_change, open_ledger, plan_change, pointer_digest
from roboframework.trading.live_permit import record_account
from roboframework.trading.records import encode_snapshot
from tests.integration.test_compose import TEST_IMAGES, run_docker

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "practice"))
import box as practice_box  # noqa: E402
import rows as practice_rows  # noqa: E402

FAKETIME = os.environ.get("RF_IT_FAKETIME", "")
GPU = TEST_IMAGES["ROBOFRAMEWORK_GPU_IMAGE"]
# 지금 코드는 일봉을 읽을 때 numpy를 쓰는데 수집 이미지에는 없다. 넣은 이미지가 생길 때까지 numpy가 있는 것으로 돈다.
COLLECTION = GPU
SEOUL = ZoneInfo("Asia/Seoul")
HOLIDAYS = ROOT / "deploy" / "market-days-kr.json"
FIRST, LAST = date(2027, 3, 2), date(2027, 3, 19)
AT = datetime(2027, 3, 1, 20, 0, tzinfo=SEOUL)
ROWS = ["approval_none", "direct_not_approved", "missing_field", "free_look"]
pytestmark = pytest.mark.skipif(not FAKETIME, reason="set RF_IT_FAKETIME to libfaketime.so.1 to run the practice box")


def _write_prices(folder: Path) -> None:
    """지어낸 종목 여섯의 하루하루."""
    calendar = MarketCalendar(HOLIDAYS)
    first = date(2027, 1, 4)
    days = [day for n in range((LAST - first).days + 1) if calendar.is_trading_day(day := first + timedelta(days=n))]
    stocks = [Instrument(market=Market.KR, symbol=f"00{n}000", asset_class=AssetClass.STOCK) for n in range(1, 7)]
    raw, bars = RawDailyBarStore(folder), {}
    for number, day in enumerate(days):
        start = datetime.combine(day, time(0), tzinfo=SEOUL)
        for place, stock in enumerate(stocks):
            price = Decimal(10_000 + 1_000 * place + 100 * (number % 5))
            bars[stock, day] = Bar(instrument=stock, interval=BarInterval.DAY, start=start, open=price, high=price, low=price,
                                   close=price, volume=Decimal(1_000_000))  # fmt: skip
        raw.replace_day(Market.KR, day, [bars[stock, day] for stock in stocks], listed_shares=dict.fromkeys(stocks, 10_000_000))
    adjusted = {stock: [AdjustedDay(day=day, bar=bars[stock, day]) for day in days] for stock in stocks}
    AdjustedDailyBarStore(folder).replace(Market.KR, adjusted)
    SecurityGroupStore(folder).update(Market.KR, {stock.symbol: "ST" for stock in stocks})
    for name in ("KOSPI", "CD91"):
        IndexCloseStore(folder).update(Market.KR, name, {day: Decimal("3") if name == "CD91" else Decimal(2_500) for day in days})


def _enter(root: Path) -> None:
    """사람이 받아들이고(adopt) 넣은(live enter) 뒤의 자리를 지어낸다. 연습에서는 사람이 친다."""
    place = practice_data.open_root(root, is_made=True)
    account = AccountPaths(root / "live" / "account")
    for folder in ("account", "ledger", "pointer"):
        (root / "live" / folder).mkdir(mode=0o700, parents=True)
    paper = json.loads((root / "targets" / f"{FIRST}.json").read_text())
    bundle = read_target_bundle(paper, account, MarketCalendar(root / "holidays.json"))
    pointer = LivePointer(
        changed_at=AT,
        prediction=LivePrediction(
            attempt=1, experiment_id=bundle.experiment_id, settings_id=paper["settings_id"],
            roll_start=date.fromisoformat(paper["allocation"]["roll_start"]), full_history=True,
        ),
        rule=LiveRule(allocation_trial=1, setting_id=practice_data._setting().id),
    )  # fmt: skip
    ledger = root / "live" / "ledger"
    open_ledger(ledger, at=AT)
    planned = plan_change(
        ledger, bundle=bundle, first_day=FIRST, pointer=pointer_digest(pointer.to_document()), by="command", at=AT, month="2027-02"
    )
    document = pointer.to_document() | {"planned": planned.sha256}
    (root / "live" / "pointer" / "current.json").write_text(json.dumps(document))
    enter_change(ledger, planned.number, at=AT)
    practice_data.add_targets(place.path, FIRST, LAST, account="live", live_pointer=root / "live" / "pointer")
    cash = Decimal(practice_box.CASH)
    snapshot = AccountSnapshot(
        mode=AccountMode.LIVE, balances=(CashBalance(currency=Currency.KRW, cash=cash, available=cash),), positions=(), open_orders=(),
        taken_at=AT,
    )  # fmt: skip
    OrderJournal(account.folder).append(
        "adopted", at=AT, snapshot=encode_snapshot(snapshot), baseline_equity=str(cash), note="practice"
    )
    record_account(account.account_file, practice.require_box(root, {}))
    account.auto_trading_file.write_text(
        json.dumps({"enabled": True, "changed_at": AT.isoformat(), "changed_by": "command", "reason": None})
    )
    account.auto_trading_file.chmod(0o600)


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[practice_box.Box]:
    """지어낸 자료가 든 연습의 뿌리. 끝나면 모두 지우고 남은 것이 없는지 본다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    for image in (COLLECTION, GPU):
        if run_docker("image", "inspect", image, check=False).returncode != 0:
            pytest.skip("the images for tests are not built yet")
    root = tmp_path / "root"
    practice.make_box(root, {}, at=AT)
    _write_prices(tmp_path / "source")
    practice_data.create(root, tmp_path / "source", FIRST, LAST, HOLIDAYS)
    _enter(root)
    shutil.copyfile(FAKETIME, root / practice_box.CLOCK_LIBRARY)
    # 있는 이미지에는 판 번호가 없고 코드도 옛것이다. 코드는 뿌리 안의 사본을 붙이고 번호는 정한다.
    shutil.copytree(ROOT / "src", root / "code", ignore=shutil.ignore_patterns("__pycache__"))
    service = {"volumes": [f"{root / 'code'}:/code:ro"], "environment": {"PYTHONPATH": "/code"}}
    overlay = root / "test.yaml"
    overlay.write_text(json.dumps({"services": dict.fromkeys(("telegram", "targets", "trading"), service)}))
    made = practice_box.Box(root, overlay=overlay)
    found = run_docker("image", "inspect", "--format", "{{.Id}}", COLLECTION).stdout.strip()
    monkeypatch.setattr(practice_rows, "read_image_release", lambda image: (found, 1))
    try:
        yield made
    finally:
        made.stop()


def _requests(box: practice_box.Box, run: str) -> list[dict]:
    return practice_rows._lines(box.root / "runs" / run / "requests.jsonl")


def test_the_rows_run_and_the_judge_reads_them(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """가의 줄 넷이 봇, 매매, 엔진, 가짜 증권사를 거쳐 돌고, 판정이 그 결과를 읽어 지남이라 한다. 다 돌리지 않은 바퀴는 지나지 못한다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    monkeypatch.setattr(practice_box, "quiet_problem", lambda now: None)
    monkeypatch.setattr(practice_rows, "quiet_problem", lambda now: None)
    practice_rows.start(box, "one", COLLECTION, GPU, at=AT, environ={}, wanted=ROWS)
    assert _requests(box, "one") == []
    code = practice_rows.run(box, "one", COLLECTION, environ={})
    said = capsys.readouterr().out
    print(said, box.compose("logs", "--no-color", "trading").stdout[-3000:], sep="\n")
    assert code == 0
    lines = practice_rows._lines(box.root / "runs" / "one" / practice_rows.OBSERVED)
    assert [line.get("row") for line in lines] == [None, *ROWS, None]
    print(json.dumps(lines, ensure_ascii=False, indent=1))
    with pytest.raises(rehearsal.RehearsalError, match="not whole"):
        rehearsal.judge(box.root / "runs" / "one")
    table = rehearsal.rows_of
    monkeypatch.setattr(rehearsal, "rows_of", lambda round_: {name: row for name, row in table(round_).items() if name in ROWS})
    judged = rehearsal.judge(box.root / "runs" / "one")
    assert judged.problems == {} and {name: judged.rows[name] for name in ROWS} == dict.fromkeys(ROWS, rehearsal.PASSED)


def test_a_broken_barrier_is_stopped_by_the_next_one(box: practice_box.Box, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """막 하나를 꺼도 다음 막이 멈춘다. 남는 컨테이너가 없고 가짜 증권사의 장부가 비었다. 남의 열쇠로 잠근 파일은 지어낸다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    monkeypatch.setattr(practice_box, "quiet_problem", lambda now: None)
    root, runs = box.root, []

    def refused(words: str) -> None:
        runs.append(f"broken-{len(runs)}")
        with pytest.raises(practice_box.BoxRefused, match=words):
            box.start(runs[-1], COLLECTION, GPU, at=AT, environ={})
        assert [item for kind in ("container", "network", "volume") for item in box.ids(kind)] == []

    # 뿌리 밖의 폴더: 풀어 쓴 구성이, 그것을 꺼도 만들어진 컨테이너를 보는 눈이 막는다.
    outside = tmp_path / "outside"
    (outside / "halt").mkdir(parents=True)
    with monkeypatch.context() as broken:
        broken.setitem(practice_box._LIVE_FOLDERS, "RISK_DIR", str(outside))
        refused("뿌리 밖의 것을 붙인다")
        broken.setattr(practice_box, "config_problems", lambda config, root: [])
        refused("뿌리 밖의 것이다")
    # 나가는 길이 있는 네트워크: 구성이, 그것을 꺼도 만들어진 네트워크를 보는 눈이 막는다.
    overlay, right = root / "test.yaml", (root / "test.yaml").read_text()
    network = {"internal": False, "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "nat"}}
    overlay.write_text(json.dumps(json.loads(right) | {"networks": {"default": network}}))
    with monkeypatch.context() as broken:
        refused("나가는 길이 없는 네트워크")
        broken.setattr(practice_box, "config_problems", lambda config, root: [])
        refused("네트워크에 나가는 길이 있다")
    # 엉뚱한 이름과 인증서: 구성을 보는 눈을 꺼도 확인용 컨테이너가 막는다.
    changed = json.loads(right)
    changed["services"]["fake-kis"] = {"networks": {"default": {"aliases": ["elsewhere.invalid"]}}}
    changed["services"]["probe"] = {"environment": {"SSL_CERT_FILE": "/stranger/practice-server.pem"}}
    overlay.write_text(json.dumps(changed))
    with monkeypatch.context() as broken:
        broken.setattr(practice_box, "config_problems", lambda config, root: [])
        refused("가짜 .*인사하지 못했다")
    overlay.write_text(right)
    # 남의 열쇠로 잠근 저장 파일: 띄우기 앞에, 그것을 꺼도 엔진이 요청 없이 막는다.
    ours = (root / practice.STORE_FILE).read_bytes()
    practice.make_box(tmp_path / "stranger", {}, at=AT)
    (root / practice.STORE_FILE).write_bytes((tmp_path / "stranger" / practice.STORE_FILE).read_bytes())
    refused("이 뿌리의 열쇠로 풀 수 없다")
    shutil.copyfile(root / "live-targets" / f"{FIRST}.json", root / "live" / "targets" / f"{FIRST}.json")
    dry_run = ("trading", "python", "-m", "roboframework.trading", "run", "--dry-run", "--targets", f"/targets/{FIRST}.json")
    with monkeypatch.context() as broken:
        broken.setattr(practice_box, "key_problem", lambda root: None)
        box.start("foreign-key", COLLECTION, GPU, at=AT, environ={})
        done = box.execute(*dry_run)
        assert done.returncode != 0, done.stdout
        box.stop()
    (root / practice.STORE_FILE).write_bytes(ours)
    # 다른 번호(나의 900001)의 허가는 없는 것과 같다.
    ours_id = box.images(COLLECTION, GPU).collection
    practice.make_permit(root, {}, round_=practice_rows.Round.ON, level=practice_rows.PermitLevel.ASK, image=ours_id,
                         release=1, amount=Decimal(3_600_000), until=LAST, at=AT)  # fmt: skip
    box.start("other-permit", COLLECTION, GPU, at=AT, environ={})
    done = box.execute(*dry_run)
    assert done.returncode != 0, done.stdout
    # 회차의 이름이 든 명령이 도는 동안에는 시계를 옮기지 않는다.
    before = box.shift_file.read_text()
    box.docker("exec", "--detach", box.container("trading"), "python", "-c", "import time; time.sleep(8)", "roboframework.trading")
    with pytest.raises(practice_box.BoxRefused, match="시계를 옮기지 않았다"):
        box.advance(AT + timedelta(hours=1), seconds=1)
    assert box.shift_file.read_text() == before
    box.advance(AT + timedelta(hours=1))
    assert int(box.shift_file.read_text()) > int(before)
    # 뿌리의 표시가 깨지고 도구가 죽었어도 자리만 알면 지운다.
    (root / practice.MARK_FILE).write_text("broken")
    practice_box.Box(root).stop()
    assert [item for kind in ("container", "network", "volume") for item in box.ids(kind)] == []
    for run in (*runs, "foreign-key", "other-permit"):
        assert _requests(box, run) == [], run


def test_a_bound_folder_of_the_same_disk_is_seen(tmp_path: Path) -> None:
    """같은 디스크의 폴더를 뿌리 안에 붙이면(bind) `is_mount`는 모르지만 상자는 안다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    for name in ("root", "elsewhere"):
        (tmp_path / name).mkdir()
    code = (
        "import sys; sys.path[:0] = ['/repo/deploy/practice', '/repo/src']\n"
        "from pathlib import Path\nfrom box import _read_mounts, mount_problem\n"
        "print(mount_problem(Path('/place/root'), _read_mounts()))"
    )
    shown = [
        run_docker(
            "run", "--rm", "--pull", "never", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}", "--volume",
            f"{ROOT / 'src'}:/repo/src:ro", "--volume", f"{ROOT / 'deploy'}:/repo/deploy:ro", "--volume", f"{tmp_path}:/place", *more,
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python", COLLECTION, "-c", code,
        ).stdout.strip()
        for more in ((), ("--volume", f"{tmp_path / 'elsewhere'}:/place/root/data"))
    ]  # fmt: skip
    assert shown == ["None", "뿌리에 다른 곳을 붙인 자리가 있다: /place/root/data"]
