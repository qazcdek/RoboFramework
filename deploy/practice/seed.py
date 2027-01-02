"""연습의 뿌리에 넣을 지어낸 자료: 종목 여섯의 시세, 실험 기록, 목표, 사람이 계좌를 받아들이고 묶음을 넣은 **뒤의 자리**.

뒤의 자리(받아들인 기록, `account.json`, 장부, 가리키는 파일, 켜진 스위치)는 사람의 명령을 거치지 않고 지어낸다. 그래서 이 뿌리에서 돈
것은 `look`, `enter` 같은 사람의 차례가 된다는 증거가 아니다. 그 뒤의 줄을 사람 없이 보려는 것이다.

@doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
"""

import json
import shutil
import stat
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from box import CASH, CLOCK_LIBRARY, HERE, SEOUL, _write

from roboframework.broker import AccountMode, AccountSnapshot, CashBalance, Position
from roboframework.experiments import practice_data
from roboframework.experiments.live_pointer import LivePointer, LivePrediction, LiveRule
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.services.market_days import MarketCalendar
from roboframework.storage import AdjustedDailyBarStore, AdjustedDay, IndexCloseStore, RawDailyBarStore, SecurityGroupStore
from roboframework.trading import practice
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_sources import read_target_bundle
from roboframework.trading.journal import OrderJournal
from roboframework.trading.live_ledger import enter_change, open_ledger, plan_change, pointer_digest
from roboframework.trading.live_permit import record_account
from roboframework.trading.records import encode_snapshot

HOLIDAYS = HERE.parent / "market-days-kr.json"
# 지어낸 모의의 한 달의 첫날, 실전에서 처음 도는 날, 마지막 날, 상자를 처음 띄우는 때.
# @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
MONTH = date(2027, 2, 1)
# @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
FIRST = date(2027, 3, 2)
# @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
LAST = date(2027, 6, 30)
# @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
AT = datetime(2027, 3, 1, 20, 0, tzinfo=SEOUL)
# 보유가 있던 것으로 할 때의 한 주의 값.
# @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
HELD_PRICE = 10_000
# 지어낸 달은 다음 달의 둘째 거래일부터 굳힐 수 있다. 모의의 계좌를 쓰는 상자는 이 뒤에 띄운다.
# @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
PAPER_AT = datetime(2027, 3, 3, 20, 0, tzinfo=SEOUL)
_PRICES_FROM = date(2027, 1, 4)


def stock(number: int) -> Instrument:
    """지어낸 종목 하나(1~6).

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    return Instrument(market=Market.KR, symbol=f"00{number}000", asset_class=AssetClass.STOCK)


def make_root(root: Path, clock_library: Path, *, held: Mapping[Instrument, int] | None = None) -> None:
    """빈 자리에 연습의 뿌리를 만들고 지어낸 자료와 받아들인 뒤의 자리를 넣는다. held는 받아들일 때 있던 것으로 할 보유다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    _require_seed_paths(root)
    practice.make_box(root, {}, at=AT)
    with TemporaryDirectory(prefix=f".{root.name}-source-", dir=root.parent) as folder:
        source = Path(folder)
        _write_prices(source)
        practice_data.create(root, source, MONTH, LAST, HOLIDAYS)
    _enter(root, held or {})
    shutil.copyfile(clock_library, root / CLOCK_LIBRARY)


def _require_seed_paths(root: Path) -> None:
    _require_empty_folder(root)
    _require_empty_folder(root.with_name(f"{root.name}-source"))


def _require_empty_folder(path: Path) -> None:
    """없거나 링크 없는 빈 폴더인지, 쓰기 전에 확인한다."""
    if _require_folder(path) and any(path.iterdir()):
        raise practice.PracticeRefused(f"없거나 빈 폴더여야 한다: {path}")


def _require_folder(path: Path) -> bool:
    """안전한 자리에 폴더가 있는지. 폴더가 아닌 것이 있으면 거절한다."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        mode = None
    if mode is not None and not stat.S_ISDIR(mode):
        raise practice.PracticeRefused(f"없거나 빈 폴더여야 한다: {path}")
    practice._require_place(path, {})
    return mode is not None


def _write_prices(folder: Path) -> None:
    calendar = MarketCalendar(HOLIDAYS)
    days = [day for n in range((LAST - _PRICES_FROM).days + 1) if calendar.is_trading_day(day := _PRICES_FROM + timedelta(days=n))]
    stocks = [stock(number) for number in range(1, 7)]
    raw, bars = RawDailyBarStore(folder), {}
    for number, day in enumerate(days):
        start = datetime.combine(day, time(0), tzinfo=SEOUL)
        for place, each in enumerate(stocks):
            price = Decimal(10_000 + 1_000 * place + 100 * (number % 5))
            bars[each, day] = Bar(instrument=each, interval=BarInterval.DAY, start=start, open=price, high=price, low=price,
                                  close=price, volume=Decimal(1_000_000))  # fmt: skip
        raw.replace_day(Market.KR, day, [bars[each, day] for each in stocks], listed_shares=dict.fromkeys(stocks, 10_000_000))
    adjusted = {each: [AdjustedDay(day=day, bar=bars[each, day]) for day in days] for each in stocks}
    AdjustedDailyBarStore(folder).replace(Market.KR, adjusted)
    SecurityGroupStore(folder).update(Market.KR, {each.symbol: "ST" for each in stocks})
    for name in ("KOSPI", "CD91"):
        IndexCloseStore(folder).update(Market.KR, name, {day: Decimal("3") if name == "CD91" else Decimal(2_500) for day in days})


def _enter(root: Path, held: Mapping[Instrument, int]) -> None:
    place = practice_data.open_root(root, is_made=True)
    account = AccountPaths(root / "live" / "account")
    for folder in ("account", "ledger", "pointer"):
        (root / "live" / folder).mkdir(mode=0o700, parents=True)
    paper = json.loads((root / "targets" / f"{FIRST}.json").read_text(encoding="utf-8"))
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
    planned = plan_change(ledger, bundle=bundle, first_day=FIRST, pointer=pointer_digest(pointer.to_document()), by="command",
                          at=AT, month=f"{MONTH:%Y-%m}")  # fmt: skip
    _write(root / "live" / "pointer" / "current.json", json.dumps(pointer.to_document() | {"planned": planned.sha256}))
    enter_change(ledger, planned.number, at=AT)
    practice_data.add_targets(place.path, FIRST, LAST, account="live", live_pointer=root / "live" / "pointer")
    cash = Decimal(CASH)
    positions = tuple(
        Position(instrument=each, quantity=Decimal(count), average_price=Decimal(HELD_PRICE)) for each, count in held.items()
    )
    snapshot = AccountSnapshot(
        mode=AccountMode.LIVE, balances=(CashBalance(currency=Currency.KRW, cash=cash, available=cash),), positions=positions,
        open_orders=(), taken_at=AT,
    )  # fmt: skip
    baseline = cash + HELD_PRICE * sum(held.values())
    OrderJournal(account.folder).append(
        "adopted", at=AT, snapshot=encode_snapshot(snapshot), baseline_equity=str(baseline), note="practice"
    )
    record_account(account.account_file, practice.require_box(root, {}))
    turn_on(root)


def turn_on(root: Path) -> None:
    """켜진 자동 투자 스위치를 지어낸다. 진짜로는 사람이 터미널에서 계좌의 끝자리를 쳐야 켜진다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    switch = {"enabled": True, "changed_at": AT.isoformat(), "changed_by": "command", "reason": None}
    _write(AccountPaths(root / "live" / "account").auto_trading_file, json.dumps(switch))


def make_paper(root: Path) -> Path:
    """지어낸 모의의 계좌 폴더와 그 달의 목표. 실전의 상자에 모의의 것을 잘못 붙이는 줄에 쓴다.
    지킨 달은 R79의 답 앞에 지을 수 없어 지키지 못한 달로 만든다. 여기서는 모의의 기록이 든 폴더면 된다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    targets = root / "paper-targets"
    targets.mkdir(mode=0o700)
    for path in sorted((root / "targets").glob(f"{MONTH:%Y-%m}-*.json")):
        shutil.copyfile(path, targets / path.name)
    environ = {name: value for name, value in practice_data.open_root(root, is_made=True).environment.items()}
    practice.make_month(root, environ, targets=targets, holidays=root / "holidays.json", at=PAPER_AT, is_kept=False)
    return root / practice.PAPER_FOLDER
